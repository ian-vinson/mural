# mural/gui/monitor_map.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What is on each monitor now, on a small map of the monitors."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from mural.core import options
from mural.gui import look, monitors, placed
from mural.gui.automation import title_of
from mural.utils import real_picture, thumbnail_gen
from mural.utils.properties import resolve
from mural.utils.real_picture import Wanted

_GAP = 6
_LARGEST_HEIGHT = 420
# A monitor's shape if nobody knows it
_USUAL = QSize(1920, 1080)


@dataclass(frozen=True)
class Showing:
    """What a monitor shows.

    Attributes:
        wallpaper: Its path, or an empty text.
        playlist: Name of the playlist it comes from.
        state: "Paused", "Stopped" and the like, or an empty text.
        across: The size of all monitors together, if the wallpaper goes across them.
        options_of: The monitor whose options count, if it isn't this one.
    """

    wallpaper: str = ""
    playlist: str = ""
    state: str = ""
    across: QSize | None = None
    options_of: str = ""


class _Tile(QAbstractButton):
    """One monitor."""

    def __init__(self, monitor: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.monitor = monitor
        self.chosen = False
        self._showing: Showing | None = None
        self._title = ""
        self.wanted: Wanted | None = None
        # All monitors together, seen from this one
        self.whole = QRectF()
        self._shown = placed.Shown()
        self._file: tuple[Path | None, bool] = None, False
        self._size = self._screen = _USUAL
        self._display: dict[str, Any] = {}
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def tell(self, showing: Showing) -> None:
        """Show *showing*. The picture is only read again if it's another one."""
        self._find_picture(showing)
        if showing != self._showing:
            self._showing = showing
            self._title = title_of(showing.wallpaper) or "No wallpaper"
            self.update()
        self.name_it()

    def _find_picture(self, showing: Showing) -> None:
        path = showing.wallpaper
        if not path or not Path(path).exists():
            self.wanted = None
            self._show_file(None, False)
            return
        # The first monitor has the options of a wallpaper that goes across all of them.
        chosen = options.load(path, showing.options_of or self.monitor)
        screen = showing.across or monitors.layout().pixels(self.monitor)
        project = resolve(path)
        display = placed.as_shown(
            {**project.display, **chosen.display}, placed.fills_the_screen(project.path))
        if (display, screen) != (self._display, self._screen):
            self._display, self._screen = display, screen
            self.update()
        self.wanted = real_picture.wanted(path, (screen.width(), screen.height()), chosen.properties)
        found = real_picture.find(self.wanted, similar=True)
        if found is not None:
            self._size = QSize(*found.size)
            self._show_file(found.file, True)
        else:
            self._show_file(thumbnail_gen.preview_of(path), False)

    def _show_file(self, file: Path | None, is_real: bool) -> None:
        if (file, is_real) != self._file:
            self._file = file, is_real
            self._shown.set(placed.read(file), is_real)
            self.update()

    def _note(self) -> str:
        return "" if self._shown.is_null() or self._shown.is_real else placed.CREATORS

    def name_it(self) -> None:
        """For the tooltip and screen readers."""
        text = f"{monitors.called(self.monitor)}: {', '.join(filter(None, (self._title, self.below(), self._note())))}"
        self.setAccessibleName(text)
        self.setToolTip(text)

    def below(self) -> str:
        """The line under the wallpaper's name."""
        showing = self._showing or Showing()
        playlist = f"Playlist: {showing.playlist}" if showing.playlist else ""
        return " · ".join(filter(None, (playlist, showing.state)))

    def paintEvent(self, _event) -> None:  # noqa: ANN001, N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        shape = QPainterPath()
        shape.addRoundedRect(area, 5, 5)
        painter.setClipPath(shape)
        on_picture = not self._shown.is_null()
        if on_picture:
            self._draw_picture(painter)
        else:
            painter.fillRect(self.rect(), look.mixed(0.10))
        self._draw_text(painter, on_picture)
        painter.setClipping(False)
        marked = self.chosen or self.hasFocus()
        colour = self.palette().highlight().color() if marked else look.mixed(0.6 if self.underMouse() else 0.3)
        painter.setPen(QPen(colour, 3 if marked else 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(area, 5, 5)

    def _draw_picture(self, painter: QPainter) -> None:
        area = QRectF(self.rect())
        painter.fillRect(area, QColor(self._display.get("border") or "#000000"))
        if self._shown.is_real:
            if self._showing and self._showing.across:
                area = self.whole
            area = placed.target(area, self._screen, self._size, self._display)
        self._shown.draw(painter, area, self._display)
        if self._showing and self._showing.state:
            painter.fillRect(self.rect(), QColor(0, 0, 0, 110))  # not moving
        # Only behind the text
        shade = QLinearGradient(0, 0, 0, self.height())
        for at, dark in ((0, 170), (0.3, 0), (0.55, 0), (1, 190)):
            shade.setColorAt(at, QColor(0, 0, 0, dark))
        painter.fillRect(self.rect(), shade)

    def _draw_text(self, painter: QPainter, on_picture: bool) -> None:
        plain = QColor("#ffffff") if on_picture else look.colour("plain")
        muted = QColor("#dddddd") if on_picture else look.colour("muted")
        room = self.rect().adjusted(8, 5, -8, -6)
        name, small, title = look.font(12, bold=True), look.font(10), look.font(12)
        heights = [QFontMetrics(font).height() for font in (name, title, small)]
        left = int(Qt.AlignmentFlag.AlignLeft)

        def _line(top: int, font, colour: QColor, text: str, x: int = 0) -> None:  # noqa: ANN001
            metrics = QFontMetrics(font)
            painter.setFont(font)
            painter.setPen(colour)
            width = room.width() - x
            painter.drawText(QRect(room.x() + x, top, width, metrics.height()), left,
                             metrics.elidedText(text, Qt.TextElideMode.ElideRight, width))

        _line(room.top(), name, plain, self.monitor)
        beside = QFontMetrics(name).horizontalAdvance(self.monitor) + 7
        if beside < room.width():
            _line(room.top() + heights[0] - heights[2], small, muted, monitors.layout().place(self.monitor), beside)
        if self._note() and self.height() > sum(heights) + 2 * heights[2] + 16:
            _line(room.top() + heights[0] + 2, small, muted, self._note())
        # What fits below; the rest is in the tooltip.
        lines = [(small, muted, self.below()), (title, plain, self._title)]
        bottom = room.bottom() + 1
        for font, colour, text in lines:
            height = QFontMetrics(font).height()
            if text and bottom - height >= room.top() + heights[0]:
                bottom -= height
                _line(bottom, font, colour, text)


class MonitorMap(QWidget):
    """The monitors as they stand.

    Signals:
        clicked: Name of a monitor.
    """

    clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tiles: dict[str, _Tile] = {}
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setAccessibleName("Monitors")
        monitors.layout().changed.connect(self._place)

    def tell(self, showing: Mapping[str, Showing], chosen: str = "") -> None:
        """Show what is on each monitor, and which one is *chosen*."""
        if set(showing) != set(self.tiles):
            for tile in self.tiles.values():
                tile.hide()
                tile.deleteLater()
            self.tiles = {monitor: _Tile(monitor, self) for monitor in showing}
            for monitor, tile in self.tiles.items():
                tile.clicked.connect(lambda _=False, m=monitor: self.clicked.emit(m))
                tile.show()
            self._place()
        for monitor, tile in self.tiles.items():
            tile.tell(showing[monitor])
            if tile.chosen != (monitor == chosen):
                tile.chosen = monitor == chosen
                tile.update()

    def wanted(self) -> list[Wanted]:
        """The pictures it would like to show."""
        return [tile.wanted for tile in self.tiles.values() if tile.wanted is not None]

    def _rects(self) -> dict[str, QRect]:
        """Where the monitors are. One Qt doesn't know is put on the right."""
        known = {name: rect for name, rect in monitors.layout().monitors.items() if name in self.tiles}
        right = max((rect.right() + 1 for rect in known.values()), default=0)
        for name in self.tiles:
            if name not in known:
                known[name] = QRect(right, 0, _USUAL.width(), _USUAL.height())
                right += _USUAL.width()
        return known

    def _whole(self, rects: dict[str, QRect]) -> QRect:
        whole = QRect()
        for rect in rects.values():
            whole = whole.united(rect)
        return whole if not whole.isEmpty() else QRect(0, 0, _USUAL.width(), _USUAL.height())

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        whole = self._whole(self._rects())
        return min(_LARGEST_HEIGHT, max(1, round(width * whole.height() / whole.width())))

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(320, self.heightForWidth(320))

    def resizeEvent(self, event) -> None:  # noqa: ANN001, N802
        super().resizeEvent(event)
        self._place()

    def _place(self) -> None:
        """Put each tile where its monitor is."""
        rects = self._rects()
        whole = self._whole(rects)
        height = self.heightForWidth(self.width())
        if self.height() != height:
            self.setFixedHeight(height)
        scale = min(self.width() / whole.width(), height / whole.height())
        left = (self.width() - whole.width() * scale) / 2
        half = _GAP // 2 if len(rects) > 1 else 0
        # For the keyboard, from the top left
        order = sorted(rects, key=lambda name: (rects[name].y(), rects[name].x()))
        for name, rect in rects.items():
            x, y = left + (rect.x() - whole.x()) * scale, (rect.y() - whole.y()) * scale
            self.tiles[name].setGeometry(
                QRectF(x, y, rect.width() * scale, rect.height() * scale).toRect().adjusted(half, half, -half, -half))
            corner = self.tiles[name].pos()
            self.tiles[name].whole = QRectF(
                left - corner.x(), -corner.y(), whole.width() * scale, whole.height() * scale)
            self.tiles[name].name_it()
            self.tiles[name].update()
        for before, after in zip(order, order[1:], strict=False):
            QWidget.setTabOrder(self.tiles[before], self.tiles[after])
