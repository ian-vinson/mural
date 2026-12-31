# mural/gui/wallpaper_card.py
#
# Mural — Animated Wallpaper Platform for Linux
# Copyright (C) 2024  Mural Contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Wallpaper card widget — the individual tile shown in the library grid.

Each card displays:
  - A thumbnail image (or placeholder when none is available)
  - A type badge: VIDEO / SCENE / WEB / IMAGE
  - The wallpaper name, truncated with ellipsis
  - On hover: duration or file size in a translucent overlay

Signals:
  ``selected``       — emitted on single click; carries the :class:`WallpaperInfo`
  ``apply_requested``— emitted on double click; carries the :class:`WallpaperInfo`
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImageReader,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QMenu, QScrollArea, QSizePolicy, QWidget

from mural.core import options
from mural.core.library import RATINGS, UNRATED
from mural.gui import look
from mural.utils.properties import has_properties
from mural.utils.workshop import workshop_id

# Card geometry constants
_CARD_W = 200
_THUMB_H = 115       # height of the thumbnail area
_BADGE_MARGIN = 6    # distance from top-right corner to badge edge
_CORNER_RADIUS = 6


def card_height() -> int:
    """The picture and, below it, the name in the desktop's font."""
    return _THUMB_H + max(35, QFontMetrics(look.font(12)).height() + 14)


# The star, in the bottom-right corner of the thumbnail
_STAR = QRect(_CARD_W - 32, _THUMB_H - 30, 28, 26)

# Badge colours per wallpaper type
_BADGE_COLOURS: dict[str, QColor] = {
    "video": QColor("#1F5FD0"),
    "scene": QColor("#1B7F3B"),
    "web":   QColor("#B84700"),
    "image": QColor("#616161"),
}
_BADGE_DEFAULT = QColor("#455A64")

# Hover overlay
_HOVER_OVERLAY = QColor(0, 0, 0, 130)

# The borders of the selected card, and of the one the keyboard is on
_SELECT_WIDTH = 2


@dataclass
class WallpaperInfo:
    """Metadata for a single wallpaper entry.

    Attributes:
        name: Display name of the wallpaper.
        path: Absolute path to the wallpaper directory or file.
        type: One of ``"video"``, ``"scene"``, ``"web"``, ``"image"``.
        thumbnail_path: Path to a preview image, or ``None``.
        duration: Human-readable duration string, e.g. ``"0:32"``.
        file_size: Size in bytes; 0 when unknown.
        resolution: Resolution string, e.g. ``"3440x1440"``.
        author: Author / creator name.
        tags: List of tag strings.
        source: ``"local"`` or ``"platform"``.
        description: Long-form description from project.json, or ``""``.
        rating: Age rating, one of :data:`mural.core.library.RATINGS`.
        rating_source: Where that comes from, in words.
        arrived: When it came to this PC, in seconds since 1970.
        is_new: Whether nobody has selected it since then.
    """

    name: str
    path: str
    type: str = "video"
    thumbnail_path: str | None = None
    duration: str | None = None
    file_size: int = 0
    resolution: str = ""
    author: str = ""
    tags: list[str] = field(default_factory=list)
    source: str = "local"
    description: str = ""
    rating: str = UNRATED
    rating_source: str = ""
    arrived: float = 0
    is_new: bool = False
    aspect_mismatch: bool = False
    compatibility_warning: str = ""

    def type_label(self) -> str:
        """Return the uppercase badge label for this type."""
        return self.type.upper()

    def hover_detail(self) -> str:
        """Return the string shown in the hover overlay (duration or size)."""
        if self.duration:
            return self.duration
        if self.file_size:
            return _format_size(self.file_size)
        return ""


def _format_size(size_bytes: int) -> str:
    """Return a human-readable file size string."""
    for unit in ("B", "KB", "MB", "GB"):
        if size_bytes < 1024:
            return f"{size_bytes:.0f} {unit}"
        size_bytes //= 1024
    return f"{size_bytes:.0f} GB"


# ---------------------------------------------------------------------------
# Wallpaper card widget
# ---------------------------------------------------------------------------

def _covering(picture: QPixmap) -> QPixmap:
    """*picture*, just large enough to cover the thumbnail's area."""
    return look.fitted(picture, _CARD_W, _THUMB_H, Qt.AspectRatioMode.KeepAspectRatioByExpanding)


def fill_with_ratings(menu: QMenu, choose: Callable[[str], None], now: str = "") -> None:
    """Add the age ratings to *menu*, with a tick at the one it has *now*."""
    for name in RATINGS:
        if name != UNRATED:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name == now)
            action.triggered.connect(lambda _=False, rating=name: choose(rating))
    menu.addSeparator()
    menu.addAction("As Given by the Author").triggered.connect(lambda: choose(""))


class CardKeys(QObject):
    """Moves between the cards on *area* with the arrow keys.

    With Shift everything on the way is selected, with Ctrl nothing. For the Tab key they are one stop, or it would take hundreds to get past a library.
    """

    def __init__(self, area: QWidget) -> None:
        super().__init__(area)
        self._area = area
        self._cards: list[WallpaperCard] = []
        self._here: WallpaperCard | None = None
        self._left_at: int | None = None
        # Not for every card on the way while a key is held down.
        self._select = QTimer(self)
        self._select.setSingleShot(True)
        self._select.setInterval(150)
        self._select.timeout.connect(self._select_here)

    def add(self, card: WallpaperCard, at: int | None = None) -> None:
        card.keys = self
        self._cards.insert(len(self._cards) if at is None else at, card)
        if self._here is None:
            self.arrived(card)

    def remove(self, card: WallpaperCard) -> None:
        """Forget *card*. If the keyboard was on it, it goes to the next one."""
        at = self._cards.index(card)
        if card.hasFocus():
            self._left_at = at
        card.keys = None
        del self._cards[at]
        if self._here is card:
            self._here = None
            if self._cards:
                self.arrived(self._cards[min(at, len(self._cards) - 1)])

    def clear(self) -> None:
        """Forget the cards, but not where the keyboard was, for :meth:`come_back`."""
        self._left_at = next((i for i, card in enumerate(self._cards) if card.hasFocus()), self._left_at)
        self._select.stop()
        for card in self._cards:
            card.keys = None
        self._cards.clear()
        self._here = None

    def come_back(self) -> None:
        """Put the keyboard back where it was, if the cards were replaced under it."""
        if self._left_at is not None and self._cards:
            self._go(self._cards[min(self._left_at, len(self._cards) - 1)])
        self._left_at = None

    def arrived(self, card: WallpaperCard) -> None:
        """Make *card* the one the Tab key goes to."""
        if self._here is not None:
            self._here.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._here = card
        card.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def move(
        self, card: WallpaperCard, key: int, how: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    ) -> bool:
        """Go from *card* where *key* leads. ``False`` if it isn't a key for this."""
        at, last = self._cards.index(card), len(self._cards) - 1
        tops = [c.mapTo(self._area, QPoint()).y() for c in self._cards]
        columns = max(1, tops.count(tops[0]))
        steps = {
            Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: -columns, Qt.Key.Key_Down: columns,
            Qt.Key.Key_PageUp: -3 * columns, Qt.Key.Key_PageDown: 3 * columns,
            Qt.Key.Key_Home: -at, Qt.Key.Key_End: last - at,
        }
        if key not in steps:
            return False
        to = at + steps[key]
        if key == Qt.Key.Key_Up and to < 0:
            to = at
        elif key == Qt.Key.Key_Down and to > last and tops[at] == tops[last]:
            to = at
        there = self._cards[max(0, min(last, to))]
        self._go(there)
        self._select.stop()
        if how & Qt.KeyboardModifier.ShiftModifier:
            there.mark_requested.emit(there.info, True)
        elif not how & Qt.KeyboardModifier.ControlModifier:
            self._select.start()
        return True

    def _go(self, card: WallpaperCard) -> None:
        card.setFocus(Qt.FocusReason.TabFocusReason)
        parent = self._area.parentWidget()
        scroll = parent.parentWidget() if parent else None
        if isinstance(scroll, QScrollArea):
            scroll.ensureWidgetVisible(card, 0, 12)

    def _select_here(self) -> None:
        if self._here is not None:
            self._here.selected.emit(self._here.info)


class WallpaperCard(QWidget):
    """A single wallpaper tile for use in the library and platform grids.

    Args:
        info: Metadata for the wallpaper this card represents.
        parent: Optional Qt parent widget.
    """

    # Emitted when the card is clicked (single).
    selected: ClassVar[Signal] = Signal(WallpaperInfo)
    # Emitted when the card is double-clicked.
    apply_requested: ClassVar[Signal] = Signal(WallpaperInfo)
    # Emitted when "Add to Playlist" is chosen from the right-click menu.
    add_to_playlist_requested: ClassVar[Signal] = Signal(WallpaperInfo)

    # Emitted when the wallpaper becomes a favourite, or no longer is one.
    favourite_changed: ClassVar[Signal] = Signal(WallpaperInfo, bool)
    # Emitted to do that for this wallpaper, or all selected ones.
    favourites_requested: ClassVar[Signal] = Signal(WallpaperInfo, bool)
    # Emitted to show the wallpaper's page in the Steam Workshop.
    workshop_requested: ClassVar[Signal] = Signal(WallpaperInfo)
    # Emitted to let the engine take a new picture.
    new_thumbnail_requested: ClassVar[Signal] = Signal(WallpaperInfo)
    # Emitted to select several: this one too or not any more, or with True everything up to it.
    mark_requested: ClassVar[Signal] = Signal(WallpaperInfo, bool)
    # Emitted to give this wallpaper, or all selected ones, an age rating; an empty one takes it back.
    rating_requested: ClassVar[Signal] = Signal(WallpaperInfo, str)

    def __init__(
        self,
        info: WallpaperInfo,
        parent: QWidget | None = None,
        favourite: bool | None = None,
        thumbnail: QPixmap | None = None,
    ) -> None:
        """*favourite* is ``None`` where there are no favourites, and no star.

        *thumbnail* is that of an earlier card, so it isn't loaded again.
        """
        super().__init__(parent)
        self._info = info
        self._favourite = favourite
        self._thumbnail = thumbnail
        self._hovered = False
        self._selected = False
        self._together = 1
        self._keyboard_here = False
        self.keys: CardKeys | None = None
        self._has_props = self._check_has_props()
        self._has_custom_options = self._check_has_custom_options()

        self.setFixedSize(_CARD_W, card_height())
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._name_for_screen_readers()
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        if thumbnail is None:
            self._load_thumbnail()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def info(self) -> WallpaperInfo:
        """The wallpaper metadata this card represents."""
        return self._info

    def set_selected(self, selected: bool, together: int = 1) -> None:
        """Mark this card as selected (draws a highlight border).

        Args:
            selected: ``True`` to show the selection border.
            together: How many cards are selected.
        """
        self._together = together if selected else 1
        if self._selected != selected:
            self._selected = selected
            self.update()

    @property
    def thumbnail(self) -> QPixmap | None:
        """The picture as it's drawn, or ``None`` without one."""
        return self._thumbnail

    @property
    def favourite(self) -> bool:
        """Whether the star is lit."""
        return bool(self._favourite)

    def set_favourite(self, favourite: bool) -> None:
        """Light the star, or put it out."""
        if self._favourite is not None and self._favourite != favourite:
            self._favourite = favourite
            self.update()

    def show_changes(self) -> None:
        """The wallpaper's data has changed."""
        self._name_for_screen_readers()
        self.refresh_indicators()

    def _name_for_screen_readers(self) -> None:
        new = ", new" if self._info.is_new else ""
        self.setAccessibleName(f"{self._info.name}, {self._info.type_label().lower()}{new}")

    def refresh_indicators(self) -> None:
        """Recompute disk-backed indicators and repaint the card."""
        self._has_props = self._check_has_props()
        self._has_custom_options = self._check_has_custom_options()
        self.update()

    def reload_thumbnail(self) -> None:
        """Show the picture the wallpaper has now."""
        self._load_thumbnail()
        self.update()

    def set_thumbnail(self, pixmap: QPixmap) -> None:
        """Replace the thumbnail with an externally-supplied pixmap.

        Useful for async thumbnail loading from the platform tab.

        Args:
            pixmap: The thumbnail image to display.
        """
        self._thumbnail = _covering(pixmap)
        self.update()

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        """Draw the card: thumbnail, overlay, badge, name, selection border."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        # Rounded clip region for the whole card.
        clip = QPainterPath()
        clip.addRoundedRect(0, 0, _CARD_W, self.height(), _CORNER_RADIUS, _CORNER_RADIUS)
        painter.setClipPath(clip)

        self._draw_thumbnail(painter)
        self._draw_name_bar(painter)

        if self._hovered:
            self._draw_hover_overlay(painter)

        self._draw_type_badge(painter)

        if self._info.is_new:
            self._draw_new_badge(painter)
        elif self._info.compatibility_warning:
            self._draw_compat_badge(painter)

        if self._has_props:
            self._draw_props_indicator(painter)

        if self._has_custom_options:
            self._draw_scaling_indicator(painter)
        elif self._info.aspect_mismatch:
            self._draw_aspect_mismatch_indicator(painter)

        if self._favourite or (self._hovered and self._favourite is not None):
            self._draw_star(painter)

        if self._keyboard_here:
            self._draw_border(painter, look.colour("plain"), 0)
        if self._selected:
            self._draw_border(painter, self.palette().highlight().color(), _SELECT_WIDTH if self._keyboard_here else 0)

        painter.end()

    def _draw_thumbnail(self, p: QPainter) -> None:
        """Fill the thumbnail area with the pixmap, or say that there is none."""
        if self._thumbnail:
            # Centre-crop the pixmap into the thumbnail area.
            ratio = self._thumbnail.devicePixelRatio()
            shown = QRectF(0, 0, _CARD_W * ratio, _THUMB_H * ratio)
            shown.moveCenter(QRectF(self._thumbnail.rect()).center())
            p.drawPixmap(QRectF(0, 0, _CARD_W, _THUMB_H), self._thumbnail, shown)
        else:
            p.fillRect(0, 0, _CARD_W, _THUMB_H, look.mixed(0.14))
            p.setPen(look.colour("muted"))
            p.drawText(
                0, 0, _CARD_W, _THUMB_H,
                Qt.AlignmentFlag.AlignCenter,
                "No preview",
            )

    def _draw_name_bar(self, p: QPainter) -> None:
        """Draw the name at the bottom of the card."""
        bar_top = _THUMB_H
        bar_h = self.height() - _THUMB_H
        p.fillRect(0, bar_top, _CARD_W, bar_h, look.mixed(0.06))

        font = look.font(12)
        p.setFont(font)
        p.setPen(look.colour("plain"))

        fm = QFontMetrics(font)
        text = fm.elidedText(
            self._info.name, Qt.TextElideMode.ElideRight, _CARD_W - 12
        )
        p.drawText(6, bar_top + 4, _CARD_W - 12, bar_h - 8, Qt.AlignmentFlag.AlignVCenter, text)

    def _draw_hover_overlay(self, p: QPainter) -> None:
        """Draw a translucent overlay over the thumbnail showing the detail string."""
        p.fillRect(0, 0, _CARD_W, _THUMB_H, _HOVER_OVERLAY)

        detail = self._info.hover_detail()
        if detail:
            font = QFont()
            font.setPixelSize(14)
            font.setBold(True)
            p.setFont(font)
            p.setPen(Qt.GlobalColor.white)
            p.drawText(
                0, 0, _CARD_W, _THUMB_H,
                Qt.AlignmentFlag.AlignCenter,
                detail,
            )

    def _draw_compat_badge(self, p: QPainter) -> None:
        """Draw an amber ⚠ badge in the top-left corner for compatibility warnings."""
        font = QFont()
        font.setPixelSize(10)
        font.setBold(True)
        p.setFont(font)

        fm = QFontMetrics(font)
        label = "⚠"
        text_w = fm.horizontalAdvance(label)
        pad_x, pad_y = 6, 3
        badge_w = text_w + pad_x * 2
        badge_h = fm.height() + pad_y * 2

        badge_path = QPainterPath()
        badge_path.addRoundedRect(_BADGE_MARGIN, _BADGE_MARGIN, badge_w, badge_h, 3, 3)
        p.fillPath(badge_path, QColor(220, 140, 0, 64))
        p.setPen(QColor("#FFA500"))
        p.drawText(_BADGE_MARGIN + pad_x, _BADGE_MARGIN + pad_y, text_w, fm.height(), 0, label)

    def _draw_new_badge(self, p: QPainter) -> None:
        """Say in the top-left corner that nobody has selected this wallpaper yet."""
        font = QFont()
        font.setPixelSize(10)
        font.setBold(True)
        p.setFont(font)
        fm = QFontMetrics(font)
        shown = QRect(_BADGE_MARGIN, _BADGE_MARGIN, fm.horizontalAdvance("NEW") + 12, fm.height() + 6)
        background = QPainterPath()
        background.addRoundedRect(shown, 3, 3)
        p.fillPath(background, QColor("#FFD54F"))
        p.setPen(QColor("#2B2100"))
        p.drawText(shown, Qt.AlignmentFlag.AlignCenter, "NEW")

    def _draw_type_badge(self, p: QPainter) -> None:
        """Draw the coloured type badge in the top-right corner."""
        label = self._info.type_label()
        colour = _BADGE_COLOURS.get(self._info.type.lower(), _BADGE_DEFAULT)

        font = QFont()
        font.setPixelSize(10)
        font.setBold(True)
        p.setFont(font)

        fm = QFontMetrics(font)
        text_w = fm.horizontalAdvance(label)
        pad_x, pad_y = 6, 3
        badge_w = text_w + pad_x * 2
        badge_h = fm.height() + pad_y * 2

        bx = _CARD_W - badge_w - _BADGE_MARGIN
        by = _BADGE_MARGIN

        # Badge background
        badge_path = QPainterPath()
        badge_path.addRoundedRect(bx, by, badge_w, badge_h, 3, 3)
        p.fillPath(badge_path, colour)

        # Badge text
        p.setPen(Qt.GlobalColor.white)
        p.drawText(bx + pad_x, by + pad_y, text_w, fm.height(), 0, label)

    def _draw_props_indicator(self, p: QPainter) -> None:
        """Draw a ⚙ icon in the bottom-left corner for scene wallpapers with properties."""
        font = QFont()
        font.setPixelSize(13)
        p.setFont(font)
        p.fillRect(2, _THUMB_H - 20, 20, 18, QColor(0, 0, 0, 120))
        p.setPen(QColor("#FFD54F"))
        p.drawText(2, _THUMB_H - 20, 20, 18, Qt.AlignmentFlag.AlignCenter, "⚙")

    def _draw_scaling_indicator(self, p: QPainter) -> None:
        """Draw a ↔ icon when a non-default scaling is saved for this wallpaper."""
        x = 24 if self._has_props else 2
        font = QFont()
        font.setPixelSize(13)
        p.setFont(font)
        p.fillRect(x, _THUMB_H - 20, 20, 18, QColor(0, 0, 0, 120))
        p.setPen(QColor("#80DEEA"))
        p.drawText(x, _THUMB_H - 20, 20, 18, Qt.AlignmentFlag.AlignCenter, "↔")

    def _draw_aspect_mismatch_indicator(self, p: QPainter) -> None:
        """Draw a ⚠ icon for wallpapers whose aspect ratio may not fill the screen."""
        x = 24 if self._has_props else 2
        font = QFont()
        font.setPixelSize(13)
        p.setFont(font)
        p.fillRect(x, _THUMB_H - 20, 20, 18, QColor(0, 0, 0, 120))
        p.setPen(QColor("#FFD54F"))
        p.drawText(x, _THUMB_H - 20, 20, 18, Qt.AlignmentFlag.AlignCenter, "⚠")

    def _draw_star(self, p: QPainter) -> None:
        """Draw the star of favourites, or its outline to click on."""
        font = QFont()
        font.setPixelSize(18)
        p.setFont(font)
        background = QPainterPath()
        background.addRoundedRect(_STAR, 4, 4)
        p.fillPath(background, QColor(0, 0, 0, 150))
        p.setPen(QColor("#FFD54F") if self._favourite else QColor("#E0E0E0"))
        p.drawText(_STAR, Qt.AlignmentFlag.AlignCenter, "★" if self._favourite else "☆")

    def _draw_border(self, p: QPainter, colour: QColor, inside: int) -> None:
        """Draw a border around the card, *inside* pixels from its edge."""
        p.setPen(QPen(colour, _SELECT_WIDTH))
        p.setBrush(Qt.BrushStyle.NoBrush)
        edge = inside + _SELECT_WIDTH // 2
        p.drawRoundedRect(self.rect().adjusted(edge, edge, -edge, -edge), _CORNER_RADIUS, _CORNER_RADIUS)

    # ------------------------------------------------------------------
    # Keyboard and mouse
    # ------------------------------------------------------------------

    def keyPressEvent(self, event) -> None:  # type: ignore[override]  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.selected.emit(self._info)
            self.apply_requested.emit(self._info)
        elif event.key() == Qt.Key.Key_Space and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.mark_requested.emit(self._info, False)
        elif event.key() == Qt.Key.Key_Space and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.mark_requested.emit(self._info, True)
        elif event.key() == Qt.Key.Key_Space:
            self.selected.emit(self._info)
        elif not (self.keys and self.keys.move(self, event.key(), event.modifiers())):
            super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # type: ignore[override]  # noqa: N802
        # Somebody who clicks sees where they are.
        self._keyboard_here = event.reason() != Qt.FocusReason.MouseFocusReason
        if self.keys:
            self.keys.arrived(self)
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # type: ignore[override]  # noqa: N802
        self._keyboard_here = False
        self.update()
        super().focusOutEvent(event)

    def changeEvent(self, event) -> None:  # type: ignore[override]  # noqa: N802
        if event.type() == QEvent.Type.FontChange:
            self.setFixedSize(_CARD_W, card_height())
        super().changeEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            if self._on_star(event):
                self._toggle_favourite()
                return
            if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
                self.mark_requested.emit(self._info, bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            else:
                self.selected.emit(self._info)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            if self._on_star(event):
                # The second of two quick clicks, not a wish to change the wallpaper.
                self._toggle_favourite()
                return
            self.apply_requested.emit(self._info)
        super().mouseDoubleClickEvent(event)

    def _on_star(self, event) -> bool:
        return self._favourite is not None and _STAR.contains(event.position().toPoint())

    def _toggle_favourite(self) -> None:
        self.favourite_changed.emit(self._info, not self._favourite)

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def contextMenuEvent(self, event) -> None:  # type: ignore[override]
        menu = QMenu(self)
        self._fill_menu(menu)
        menu.exec(event.globalPos())

    def _fill_menu(self, menu: QMenu) -> None:
        """Add what can be done with this wallpaper, or all selected ones, to *menu*."""
        these = f" {self._together} Wallpapers" if self._together > 1 else ""
        if self._favourite is not None:
            text = f"Remove{these} from Favourites" if self._favourite else f"Add{these} to Favourites"
            menu.addAction(text).triggered.connect(
                lambda: self.favourites_requested.emit(self._info, not self._favourite)
            )
        menu.addAction(f"Add{these} to Playlist").triggered.connect(
            lambda: self.add_to_playlist_requested.emit(self._info)
        )
        if self._favourite is not None and workshop_id(self._info.path):
            menu.addAction("Show in Steam Workshop").triggered.connect(
                lambda: self.workshop_requested.emit(self._info)
            )
        if self._favourite is not None:
            self._add_rating_menu(menu)
            menu.addAction("Make New Thumbnail").triggered.connect(
                lambda: self.new_thumbnail_requested.emit(self._info)
            )

    def _add_rating_menu(self, menu: QMenu) -> None:
        several = f" of {self._together} Wallpapers" if self._together > 1 else ""
        ratings = menu.addMenu(f"Set Age Rating{several}")
        fill_with_ratings(
            ratings, lambda rating: self.rating_requested.emit(self._info, rating),
            self._info.rating if self._together == 1 else "",
        )

    # ------------------------------------------------------------------
    # Thumbnail loading
    # ------------------------------------------------------------------

    def _load_thumbnail(self) -> None:
        """Load the thumbnail image and store a pre-scaled copy for painting."""
        thumb = self._info.thumbnail_path
        if not thumb:
            return
        path = Path(thumb)
        if not path.exists():
            return
        try:
            # QImageReader detects format from file content (magic bytes), not
            # just the extension.  This correctly handles animated GIFs (loads
            # the first frame), JPEG, PNG, and WebP without relying on the
            # extension matching the actual format — common in Steam Workshop.
            reader = QImageReader(str(path))
            reader.setAutoTransform(True)  # honour EXIF rotation for JPEGs
            image = reader.read()
            if not image.isNull():
                px = QPixmap.fromImage(image)
            else:
                # Fall back to the extension-based loader as a last resort.
                px = QPixmap(str(path))
            if px.isNull():
                return
            self._thumbnail = _covering(px)
        except Exception:
            pass

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return QSize(_CARD_W, card_height())

    def _check_has_props(self) -> bool:
        """Return True if the author provided options for this wallpaper."""
        return has_properties(self._info.path)

    def _check_has_custom_options(self) -> bool:
        """Return True if anything was changed for this wallpaper on some monitor."""
        return options.is_customised(self._info.path)
