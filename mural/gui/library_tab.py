# mural/gui/library_tab.py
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

"""Local wallpaper library browser tab.

Scans one or more directories for wallpapers, displays them in a
responsive card grid, and forwards selection / apply signals to the
main window's preview panel.

Scan is performed on a background QThread so the UI remains responsive
for large libraries.  Discovered wallpapers stream in as the scan
progresses via Qt signals.
"""

from __future__ import annotations

import bisect
import contextlib
import json
import logging
import os
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import fields
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QActionGroup, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from shiboken6 import isValid

from mural.backend import steam
from mural.config import config
from mural.core import ratings, used
from mural.core.library import RATINGS, SORTS, LibraryState, extra_folders
from mural.gui import look
from mural.gui.arrivals import Arrivals, arrival_of
from mural.gui.library_watch import LibraryWatch
from mural.gui.notices import EmptyLibrary, HiddenNews
from mural.gui.selection_bar import SelectionBar
from mural.gui.thumbnails import Thumbnails
from mural.gui.wallpaper_card import CardKeys, WallpaperCard, WallpaperInfo, card_height
from mural.gui.workers import Worker
from mural.utils import creation, real_picture, thumbnail_gen, workshop
from mural.utils.properties import resolve
from mural.utils.workshop import wallpaper_key

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Wallpaper type detection constants
# ---------------------------------------------------------------------------

_VIDEO_EXTS = {".mp4", ".webm", ".mkv", ".avi", ".mov"}
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}

# Card grid spacing
_CARD_SPACING = 12
_CARD_W = 200

_DIGITS = re.compile(r"(\d+)")
_WORKSHOP_LINK = re.compile(r"steamcommunity\.com/.*[?&]id=(\d+)")

_CHIP = """
QPushButton { background: palette(button); color: palette(button-text); border: 1px solid palette(mid);
    border-radius: 10px; padding: 0 8px; }
QPushButton:hover, QPushButton:focus { border-color: palette(highlight); }
QPushButton:focus { border-width: 2px; }
QPushButton:checked { background: palette(highlight); color: palette(highlighted-text); }
QPushButton:checked:focus { border-color: palette(window-text); }
"""


# ---------------------------------------------------------------------------
# Background scan worker
# ---------------------------------------------------------------------------

class _LibraryScanWorker(Worker):
    """Looks for wallpapers on a background thread.

    Args:
        directories: Folders to look in, and in their folders.
        arrivals: When the known wallpapers arrived. Only read here.
        order: Sorts them, so the first ones shown are the first ones there.
        quiet: As for :func:`~mural.backend.steam.is_complete`.
    """

    wallpaper_found: ClassVar[Signal] = Signal(WallpaperInfo)
    scan_complete: ClassVar[Signal] = Signal(int)   # total count
    scan_error: ClassVar[Signal] = Signal(str)

    def __init__(
        self, directories: list[Path], arrivals: Arrivals, order: Callable[[WallpaperInfo], tuple],
        quiet: float | None,
    ) -> None:
        super().__init__()
        self._directories = directories
        self._arrivals = arrivals
        self._order = order
        self._quiet = quiet
        # The folders that were looked in, and wallpapers that aren't complete yet.
        self.looked_in: list[Path] = []
        self.unfinished: list[Path] = []

    def run(self) -> None:
        """Emit :attr:`wallpaper_found` for each wallpaper."""
        found: list[WallpaperInfo] = []
        for directory in self._directories:
            try:
                self._look_in(directory, found)
            except OSError as exc:
                self.scan_error.emit(str(exc))
        for info in sorted(found, key=self._order):
            self.wallpaper_found.emit(info)
        self.scan_complete.emit(len(found))

    def _look_in(self, root: Path, found: list[WallpaperInfo], deeper: bool = True) -> None:
        entries = list(root.iterdir())
        self.looked_in.append(root)
        for entry in entries:
            try:
                if entry.is_file():
                    info = _classify_file(entry)
                elif entry.is_dir():
                    info = _classify_directory(entry)
                    if info is None and deeper and not (entry / creation.FILE).exists():
                        # Only one extra level to avoid scanning deep trees.
                        with contextlib.suppress(PermissionError):
                            self._look_in(entry, found, deeper=False)
                else:
                    continue
            except OSError as exc:  # just being deleted
                logger.info("Can't read %s: %s", entry, exc)
                continue
            if info is None:
                continue
            arrived = self._arrivals.date(info.path)
            if arrived is None and not steam.is_complete(entry, self._quiet):
                self.unfinished.append(entry)
                continue
            info.arrived = arrival_of(info.path) if arrived is None else arrived
            found.append(info)


def _in_order(info: WallpaperInfo, by: str, used: dict[str, float]) -> tuple:
    """Sorts wallpapers *by* one of :data:`~mural.core.library.SORTS`."""
    # w2 before w10
    name = [(0, int(part), "") if part.isdecimal() else (1, 0, part)
            for part in _DIGITS.split(info.name.strip().casefold()) if part]
    if by == "name":
        return name, info.path
    newest = (-info.arrived, name, info.path)
    return (-used.get(wallpaper_key(info.path), 0), *newest) if by == "used" else newest


def _plain(text: str) -> str:
    """Without capitals and accents."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def finds(query: str, info: WallpaperInfo) -> bool:
    """Whether *info* has every word of *query* in its name, tags, creator or Workshop number.

    The link of a page in the Workshop counts as its number.
    """
    number = workshop.workshop_id(info.path)
    known = _plain(" ".join((info.name, *info.tags, info.author)))
    for word in _plain(query).split():
        link = _WORKSHOP_LINK.search(word)
        if link:
            if link[1] != number:
                return False
        # Almost any short number is somewhere in all those long ones.
        elif word not in known and not (len(word) >= 4 and number.startswith(word)):
            return False
    return True


def _picture_of(path: Path) -> str | None:
    found = thumbnail_gen.picture_of(path)
    return str(found) if found else None


def _classify_file(path: Path) -> WallpaperInfo | None:
    """Return a :class:`WallpaperInfo` if *path* is a supported wallpaper file."""
    ext = path.suffix.lower()
    if ext in _VIDEO_EXTS:
        thumb = _picture_of(path)
        return WallpaperInfo(
            name=path.stem,
            path=str(path),
            type="video",
            thumbnail_path=thumb,
            file_size=_safe_size(path),
            source="local",
        )
    if ext in _IMAGE_EXTS:
        return WallpaperInfo(
            name=path.stem,
            path=str(path),
            type="image",
            thumbnail_path=_picture_of(path),
            file_size=_safe_size(path),
            source="local",
        )
    return None


def _get_pkg_version(wallpaper_path: Path) -> str | None:
    """Read the PKGV version string from scene.pkg, or None if absent/unreadable."""
    pkg_file = wallpaper_path / "scene.pkg"
    if not pkg_file.exists():
        return None
    try:
        with open(pkg_file, "rb") as f:
            f.seek(8)
            raw = f.read(8)
            version = raw.split(b"\x00")[0].decode("ascii", errors="ignore")
            return version if version.startswith("PKGV") else None
    except OSError:
        return None


def _pkg_compatibility_warning(version: str | None) -> str:
    """Return a warning string if *version* is known-incompatible, else ''.

    History: the original threshold (> PKGV0008) predated the Mural lwe fork.
    PKGV0001–0024 have been validated by the T2A self-validation suite
    (PKGV0001–0024) and render correctly with the fork.  We now only warn on
    formats with a *confirmed* render blocker, not merely on version number.

    Known confirmed-broken: none as of T5B.  VolumeLight objects (seen in
    Cyberpunk Lucy / 3521337568) cause a grey render but that is an unsupported
    object type, not a pkg format issue — it will get its own indicator when
    T6 object support lands.
    """
    if version is None:
        return ""
    try:
        int(version.replace("PKGV", ""))
    except ValueError:
        return ""
    # No version range is currently confirmed-incompatible with the lwe fork.
    return ""


def _check_aspect_mismatch(resolution: str) -> bool:
    """Return True if width/height < 2.0 — may not fill an ultrawide screen correctly."""
    if not resolution or "x" not in resolution.lower():
        return False
    try:
        w, h = (int(v) for v in resolution.lower().split("x", 1))
        return h > 0 and w / h < 2.0
    except (ValueError, TypeError):
        return False


def _classify_directory(path: Path) -> WallpaperInfo | None:
    """Return a :class:`WallpaperInfo` if *path* is a scene or web wallpaper folder."""
    # Scene wallpaper — linux-wallpaperengine format
    project_json = path / "project.json"
    if project_json.exists():
        meta = _parse_project_json(project_json)
        # A preset only has the values, the rest is in the wallpaper it belongs to.
        base = Path(resolve(str(path)).path)
        if base != path:
            of = _parse_project_json(base / "project.json")
            meta["type"] = of["type"]
            meta["resolution"] = meta["resolution"] or of["resolution"]
        pkg_ver = _get_pkg_version(base)
        return WallpaperInfo(
            name=meta["name"] or path.name,
            path=str(path),
            type=meta["type"],
            thumbnail_path=_picture_of(path),
            resolution=meta["resolution"],
            author=meta["author"],
            tags=meta["tags"],
            description=meta["description"],
            file_size=_dir_size(path),
            source="local",
            aspect_mismatch=_check_aspect_mismatch(meta["resolution"]),
            compatibility_warning=_pkg_compatibility_warning(pkg_ver),
        )

    made = creation.find(path)
    if made is not None:
        return WallpaperInfo(
            name=made.name,
            path=str(path),
            type="image" if made.type == creation.PICTURE else "video",
            thumbnail_path=_picture_of(path),
            author=made.creator,
            tags=list(made.tags),
            file_size=_dir_size(path),
            source="local",
        )

    # Web wallpaper — folder contains index.html
    index_html = path / "index.html"
    if index_html.exists():
        return WallpaperInfo(
            name=path.name,
            path=str(path),
            type="web",
            thumbnail_path=_picture_of(path),
            file_size=_dir_size(path),
            source="local",
        )

    return None


def _parse_project_json(json_path: Path) -> dict:
    """Extract metadata from a Wallpaper Engine project.json.

    Returns a dict with keys: name, type, resolution, author, tags,
    description, preview.  All values default to safe empty values on error.
    """
    empty: dict = {
        "name": "", "type": "scene", "resolution": "",
        "author": "", "tags": [], "description": "", "preview": "",
    }
    try:
        data: dict = json.loads(json_path.read_text(encoding="utf-8", errors="replace"))
        name = data.get("title") or data.get("name") or ""
        raw_type = (data.get("type") or "scene").lower()
        wtype = raw_type if raw_type in ("scene", "web", "video", "image") else "scene"

        resolution = ""
        if "width" in data and "height" in data:
            resolution = f"{data['width']}x{data['height']}"

        raw_tags = data.get("tags") or []
        if isinstance(raw_tags, list):
            tags = [str(t) for t in raw_tags if t]
        elif isinstance(raw_tags, str):
            tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
        else:
            tags = []

        return {
            "name": name,
            "type": wtype,
            "resolution": resolution,
            "author": str(data.get("author") or data.get("creator") or ""),
            "tags": tags,
            "description": data.get("description") or "",
            "preview": data.get("preview") or "",
        }
    except Exception:
        return empty


def _safe_size(path: Path) -> int:
    """Return file size in bytes, or 0 on error."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _dir_size(path: Path) -> int:
    """Return total size of all files directly inside *path* (non-recursive), or 0."""
    total = 0
    try:
        for entry in path.iterdir():
            if entry.is_file():
                total += _safe_size(entry)
    except OSError:
        pass
    return total


# ---------------------------------------------------------------------------
# Age ratings
# ---------------------------------------------------------------------------

class _RatingsWorker(Worker):
    """Asks Steam for the age ratings of *wallpapers*."""

    changed: ClassVar[Signal] = Signal()

    def __init__(self, wallpapers: list[str]) -> None:
        super().__init__()
        self._wallpapers = wallpapers

    def run(self) -> None:
        if ratings.refresh(self._wallpapers):
            self.changed.emit()


# ---------------------------------------------------------------------------
# Responsive card grid
# ---------------------------------------------------------------------------

class _CardGrid(QWidget):
    """A widget that lays WallpaperCards out in a wrapping grid.

    Re-computes the number of columns whenever it is resized so the cards
    always fill the available width without a horizontal scrollbar.

    Args:
        parent: Optional Qt parent.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cards: list[WallpaperCard] = []
        self._keys = CardKeys(self)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(_CARD_SPACING)
        self._current_cols = 0
        self._place: list[str] | None = None
        self._place_offset = 0

        # Single timer coalesces rapid add_card() calls and resize events.
        self._relayout_timer = QTimer(self)
        self._relayout_timer.setSingleShot(True)
        self._relayout_timer.setInterval(50)
        self._relayout_timer.timeout.connect(self._relayout)

    def add_card(self, card: WallpaperCard, at: int | None = None) -> None:
        """Put *card* in place *at*, or last, and schedule a deferred re-flow."""
        at = len(self._cards) if at is None else at
        card.setParent(self)
        card.hide()  # hidden until _relayout() places it
        self._keep_place()
        self._cards.insert(at, card)
        self._keys.add(card, at)
        self._relayout_timer.start()

    def remove_card(self, card: WallpaperCard) -> None:
        """Take *card* out and schedule a deferred re-flow."""
        self._keep_place()
        self._keys.remove(card)
        self._cards.remove(card)
        card.setParent(None)  # type: ignore[arg-type]
        card.deleteLater()
        self._relayout_timer.start()

    def _scroll_bar(self) -> QScrollBar | None:
        viewport = self.parentWidget()
        area = viewport.parentWidget() if viewport else None
        return area.verticalScrollBar() if isinstance(area, QScrollArea) else None

    def _keep_place(self) -> None:
        """Note what is at the top of the view, to find it there again after the next re-flow."""
        bar = self._scroll_bar()
        if self._place is not None or bar is None or not self._current_cols:
            return
        first = bar.value() // (card_height() + _CARD_SPACING) * self._current_cols
        # Several, because some may be gone. At the very top, what's new may appear.
        self._place = [card.info.path for card in self._cards[first:]] if bar.value() else []
        self._place_offset = bar.value() % (card_height() + _CARD_SPACING)

    def _find_place(self, cols: int) -> None:
        place, self._place = self._place, None
        bar = self._scroll_bar()
        if not place or bar is None:
            return
        at = {card.info.path: i for i, card in enumerate(self._cards)}
        first = next((at[path] for path in place if path in at), None)
        if first is None:
            return
        # The scroll area only learns the new height from this.
        self._layout.activate()
        QCoreApplication.sendPostedEvents(self, QEvent.Type.LayoutRequest)
        bar.setValue(first // cols * (card_height() + _CARD_SPACING) + self._place_offset)

    def go_to_top(self) -> None:
        self._place = []
        if (bar := self._scroll_bar()) is not None:
            bar.setValue(0)

    def clear_cards(self) -> None:
        """Remove all cards from the grid."""
        self._keep_place()
        self._keys.clear()
        for card in self._cards:
            card.setParent(None)  # type: ignore[arg-type]
            card.deleteLater()
        self._cards.clear()
        self._destroy_rows()
        self._current_cols = 0
        # Without new cards nothing else gives up the height of the old ones.
        self._relayout_timer.start()

    def schedule_relayout(self) -> None:
        """Request a deferred re-flow (safe to call from outside the grid)."""
        self._relayout_timer.stop()
        self._relayout_timer.start()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._relayout_timer.stop()
        self._relayout_timer.start()

    def changeEvent(self, event) -> None:  # type: ignore[override]  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self.schedule_relayout()  # the cards have another height

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        # Defer one tick so the scroll-area has assigned our final width.
        QTimer.singleShot(0, self._relayout)

    def _destroy_rows(self) -> None:
        """Remove all row widgets from the layout and schedule their deletion.

        Cards must already be reparented away from the row widgets before
        this is called, otherwise Qt will delete them as children.
        """
        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget() if item else None
            if w:
                w.deleteLater()

    def _relayout(self) -> None:
        """Re-flow cards into rows based on the current available width.

        When the grid is inside a QScrollArea the parent is the viewport.
        We read the *viewport* width rather than self.width() because the
        grid's own size may still reflect the previous (wider) layout while
        its row-widgets impose a large implicit minimum width — the scroll
        area can't shrink us below that, so our width doesn't update until
        after we rebuild the rows.
        """
        vp = self.parentWidget()
        raw_w = vp.width() if vp is not None else self.width()
        available = max(raw_w, _CARD_W + _CARD_SPACING)
        cols = max(2, (available + _CARD_SPACING) // (_CARD_W + _CARD_SPACING))
        if cols != self._current_cols:
            self._keep_place()
        self._current_cols = cols

        # Reparent every card to self BEFORE destroying row widgets.
        # addWidget() transfers Qt parent ownership to the row; if we delete
        # the row first the cards go with it (shiboken crash).
        focused = next((card for card in self._cards if isValid(card) and card.hasFocus()), None)
        for card in self._cards:
            if isValid(card):
                card.setParent(self)  # type: ignore[arg-type]

        self._destroy_rows()

        # Rebuild rows with the correct column count.
        row_widget: QWidget | None = None
        row_layout: QHBoxLayout | None = None
        for i, card in enumerate(self._cards):
            if i % cols == 0:
                row_widget = QWidget(self)
                row_layout = QHBoxLayout(row_widget)
                row_layout.setContentsMargins(0, 0, 0, 0)
                row_layout.setSpacing(_CARD_SPACING)
                row_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
                self._layout.addWidget(row_widget)
            if isValid(card):
                row_layout.addWidget(card)  # type: ignore[union-attr]
                card.show()

        self._layout.addStretch()

        n_rows = (len(self._cards) + cols - 1) // cols if self._cards else 0
        total_h = n_rows * card_height() + max(0, n_rows - 1) * _CARD_SPACING
        self.setMinimumHeight(max(total_h, 0))
        # Moving a card to another row takes the keyboard away from it.
        if focused is not None:
            focused.setFocus(Qt.FocusReason.OtherFocusReason)
        self._find_place(cols)
        self._keys.come_back()


# ---------------------------------------------------------------------------
# Library tab
# ---------------------------------------------------------------------------

class LibraryTab(QWidget):
    """The local wallpaper library browser tab.

    Emits signals that the main window connects to its preview panel.

    Args:
        parent: Optional Qt parent widget.
    """

    # Forwarded from individual WallpaperCards.
    wallpaper_selected: ClassVar[Signal] = Signal(WallpaperInfo)
    wallpaper_apply_requested: ClassVar[Signal] = Signal(WallpaperInfo)
    add_to_playlist_requested: ClassVar[Signal] = Signal(list)  # of WallpaperInfo
    # A wallpaper has another picture.
    thumbnail_changed: ClassVar[Signal] = Signal(WallpaperInfo)
    # A wallpaper is no longer installed.
    wallpaper_gone: ClassVar[Signal] = Signal(str)
    # Somebody wants any of the wallpapers shown here.
    surprise_requested: ClassVar[Signal] = Signal()
    # Other wallpapers may be hidden now.
    ratings_changed: ClassVar[Signal] = Signal()
    # Wallpapers came, went or were updated.
    library_changed: ClassVar[Signal] = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = LibraryState()
        self._ratings = ratings.Ratings(self._state)
        self._only_favourites = False
        self._arrivals = Arrivals()
        self._used = used.used()
        self._all_infos: list[WallpaperInfo] = []
        self._known: dict[str, WallpaperInfo] = {}
        self._visible_cards: list[WallpaperCard] = []
        # The selected wallpapers, and the one the details are about.
        self._marked: set[str] = set()
        self._chosen = ""
        self._ratings_worker: _RatingsWorker | None = None
        self._active_filter = "all"
        self._active_tags: set[str] = set()
        self._tag_buttons: dict[str, QPushButton] = {}
        self._scan_worker: _LibraryScanWorker | None = None
        self.is_fullscreen: Callable[[], bool] = lambda: False
        self.thumbnails = Thumbnails(lambda: self.is_fullscreen(), self)
        self.thumbnails.made.connect(self._on_thumbnail_made)
        self.thumbnails.failed.connect(self._on_thumbnail_failed)
        self._scanning: bool = False
        self._scan_again = False
        # What this scan found, and what it did to the library
        self._found: set[str] = set()
        self._found_real: set[str] = set()
        self._doubles = False
        self._came = self._went = self._updated = 0
        self._asked = False
        self._just_added_folder = False
        self._watch = LibraryWatch(self)
        self._watch.changed.connect(self._start_scan)
        self._path_to_card: dict[str, WallpaperCard] = {}
        # Loading these takes seconds, so filtering uses them again.
        self._thumbnails: dict[str, QPixmap] = {}

        self._build_ui()
        self._start_scan()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        root.addLayout(self._build_toolbar())
        root.addLayout(self._build_second_toolbar())
        root.addWidget(self._build_tag_row_widget())

        self._news = HiddenNews()
        self._news.show_them.connect(self._clear_filters)
        self._news.dismissed.connect(self._on_news_read)
        root.addWidget(self._news)

        # Progress bar (hidden after scan completes)
        self._progress = QProgressBar()
        self._progress.setMaximum(0)  # indeterminate
        self._progress.setFixedHeight(4)
        self._progress.setTextVisible(False)
        root.addWidget(self._progress)

        # Scrollable card grid
        self._grid = _CardGrid()
        self._grid.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )

        scroll = QScrollArea()
        scroll.setWidget(self._grid)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # its cards have it
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._empty = EmptyLibrary()
        self._empty.add_folder.connect(self.add_folder)
        self._empty.open_workshop.connect(self.open_workshop)
        self._empty.check_again.connect(self.refresh)

        self._pages = QStackedWidget()
        self._pages.addWidget(scroll)
        self._pages.addWidget(self._empty)
        root.addWidget(self._pages, 1)

        # Status bar
        self._status_label = QLabel("Scanning…")
        look.text(self._status_label, "muted", 11)
        bottom = QHBoxLayout()
        bottom.addWidget(self._status_label, 1)
        self._selection = SelectionBar()
        self._selection.favourite.connect(lambda on: self._set_favourites(self.selected(), on))
        self._selection.playlist.connect(lambda: self.add_to_playlist_requested.emit(self.selected()))
        self._selection.rating.connect(lambda rating: self._set_ratings(self.selected(), rating))
        self._selection.nothing.connect(self._select_none)
        bottom.addWidget(self._selection)
        root.addLayout(bottom)

    def _build_toolbar(self) -> QHBoxLayout:
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        # Search box
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search names, tags, creators and Workshop numbers…")
        self._search.setClearButtonEnabled(True)
        self._search.setMinimumHeight(30)
        self._search.textChanged.connect(self._apply_filter)
        toolbar.addWidget(self._search, 1)

        # Type filter buttons
        for label, key in (("All", "all"), ("Video", "video"), ("Scene", "scene"),
                           ("Web", "web"), ("Image", "image")):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setMinimumHeight(30)
            btn.clicked.connect(lambda checked, k=key: self._set_type_filter(k))
            btn.setProperty("filterKey", key)
            setattr(self, f"_btn_{key}", btn)
            toolbar.addWidget(btn)

        return toolbar

    def _build_second_toolbar(self) -> QHBoxLayout:
        """Build the row below: in one row, it wouldn't fit in a small window."""
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        self._btn_favourites = QPushButton("★ Favourites")
        self._btn_favourites.setCheckable(True)
        self._btn_favourites.setMinimumHeight(30)
        self._btn_favourites.setToolTip("Show only favourites")
        self._btn_favourites.clicked.connect(self._set_only_favourites)
        toolbar.addWidget(self._btn_favourites)

        toolbar.addWidget(self._build_rating_button())
        toolbar.addWidget(self._build_sort_button())

        self._btn_surprise = QPushButton("Surprise Me")
        self._btn_surprise.setMinimumHeight(30)
        self._btn_surprise.setToolTip("Set any of the wallpapers shown here on the chosen monitor (Ctrl+Shift+R)")
        self._btn_surprise.clicked.connect(self.surprise_requested)
        toolbar.addWidget(self._btn_surprise)

        toolbar.addStretch()

        refresh_btn = QPushButton("Refresh")
        refresh_btn.setMinimumHeight(30)
        refresh_btn.setToolTip("Look for new and removed wallpapers now (Ctrl+R)")
        refresh_btn.clicked.connect(self.refresh)
        toolbar.addWidget(refresh_btn)

        workshop_btn = QPushButton("Workshop")
        workshop_btn.setMinimumHeight(30)
        workshop_btn.setToolTip(
            "Find new wallpapers in the Steam Workshop.\n"
            "They appear here when Steam has downloaded them."
        )
        workshop_btn.clicked.connect(lambda: self.open_workshop())
        toolbar.addWidget(workshop_btn)

        folders_btn = QPushButton("Folders")
        folders_btn.setMinimumHeight(30)
        folders_btn.setToolTip("Add folders with your own wallpapers")
        self._folder_menu = QMenu(folders_btn)
        self._folder_menu.aboutToShow.connect(self._fill_folder_menu)
        folders_btn.setMenu(self._folder_menu)
        toolbar.addWidget(folders_btn)

        return toolbar

    def _build_rating_button(self) -> QPushButton:
        """Build the button with a check box for every age rating."""
        self._btn_rating = QPushButton()
        self._btn_rating.setMinimumHeight(30)
        self._btn_rating.setToolTip("Choose which age ratings the library shows")
        menu = QMenu(self._btn_rating)
        self._rating_boxes: dict[str, QCheckBox] = {}
        for rating in RATINGS:
            # Check boxes, because a menu closes after each of its own entries.
            box = QCheckBox(rating)
            box.setStyleSheet("QCheckBox { padding: 5px 14px; }")
            box.setChecked(rating not in self._state.hidden_ratings)
            box.toggled.connect(self._on_ratings_changed)
            action = QWidgetAction(menu)
            action.setDefaultWidget(box)
            menu.addAction(action)
            self._rating_boxes[rating] = box
        menu.aboutToShow.connect(self._count_ratings)
        self._btn_rating.setMenu(menu)
        self._name_rating_button()
        return self._btn_rating

    def _build_sort_button(self) -> QPushButton:
        """Build the button with the ways to sort."""
        self._btn_sort = QPushButton()
        self._btn_sort.setMinimumHeight(30)
        self._btn_sort.setToolTip("Newest means when it arrived on this PC")
        menu = QMenu(self._btn_sort)
        self._sort_actions = QActionGroup(menu)
        for key, name in SORTS.items():
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setData(key)
            self._sort_actions.addAction(action)
        self._sort_actions.triggered.connect(lambda action: self._sort_by(action.data()))
        self._btn_sort.setMenu(menu)
        self._name_sort_button()
        return self._btn_sort

    def _name_sort_button(self) -> None:
        self._btn_sort.setText(f"Sort: {SORTS[self._state.sort]}")
        for action in self._sort_actions.actions():
            action.setChecked(action.data() == self._state.sort)

    def _sort_by(self, sort: str) -> None:
        """Sort the library another way, and remember it."""
        try:
            self._state.set_sort(sort)
        except OSError as exc:
            self._cannot_save(exc)
        self._name_sort_button()
        self._apply_filter()
        self._grid.go_to_top()

    def _order(self) -> Callable[[WallpaperInfo], tuple]:
        by, used_at = self._state.sort, self._used
        return lambda info: _in_order(info, by, used_at)

    def _build_tag_row_widget(self) -> QWidget:
        """Build the tag-chip filter row (hidden until the scan finds tags)."""
        self._tag_row_widget = QWidget()
        outer = QHBoxLayout(self._tag_row_widget)
        outer.setContentsMargins(0, 2, 0, 0)
        outer.setSpacing(6)

        # Inner chip container — replaced wholesale by _rebuild_tag_row().
        self._chips_widget = QWidget()
        self._chips_layout = QHBoxLayout(self._chips_widget)
        self._chips_layout.setContentsMargins(0, 0, 0, 0)
        self._chips_layout.setSpacing(4)
        outer.addWidget(self._chips_widget)

        outer.addStretch()

        self._clear_btn = QPushButton("✕ Clear filters")
        self._clear_btn.setFlat(True)
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_btn.setFont(look.font(11))
        self._clear_btn.clicked.connect(self._clear_filters)
        self._clear_btn.hide()
        outer.addWidget(self._clear_btn)

        self._tag_row_widget.hide()
        return self._tag_row_widget

    # ------------------------------------------------------------------
    # Scanning
    # ------------------------------------------------------------------

    def _start_scan(self) -> None:
        """Look for wallpapers in the background. What is shown stays until something is different."""
        if self._scanning:
            self._scan_again = True
            return
        self._scan_again = False
        dirs = list(dict.fromkeys(steam.workshop_folders() + extra_folders(self._state)))
        self._found.clear()
        self._found_real.clear()
        self._doubles = False
        self._came = self._went = self._updated = 0
        self._used = used.used()
        self._scanning = True
        if not self._all_infos and dirs:
            self._pages.setCurrentIndex(0)
            self._progress.show()
            self._status_label.setText("Scanning…")
        elif self._asked:
            self._status_label.setText("Looking for wallpapers…")
        if not dirs:
            self._scan_worker = None
            self._on_scan_complete(0)
            return

        # Whoever has just added a folder wants to see it at once.
        quiet = 0 if self._arrivals.first_time or self._just_added_folder else None
        self._scan_worker = _LibraryScanWorker(dirs, self._arrivals, self._order(), quiet)
        self._scan_worker.wallpaper_found.connect(self._on_wallpaper_found)
        self._scan_worker.scan_complete.connect(self._on_scan_complete)
        self._scan_worker.scan_error.connect(
            lambda msg: self._status_label.setText(f"Scan error: {msg}")
        )
        self._scan_worker.start()

    def _on_wallpaper_found(self, info: WallpaperInfo) -> None:
        """Add a wallpaper, or what has changed about it (called from main thread via signal)."""
        real = os.path.realpath(info.path)
        known = self._known.get(info.path)
        if real in self._found_real:
            self._doubles = True
            return
        self._found.add(info.path)
        self._found_real.add(real)
        if known is not None:
            self._update_info(known, info)
            return
        self._rate(info)
        self._arrivals.add(info.path, info.arrived, new=not (self._arrivals.first_time or self._just_added_folder))
        info.is_new = self._arrivals.is_new(info.path)
        self._came += 1
        self._all_infos.append(info)
        self._known[info.path] = info
        if self._matches_filter(info):
            self._add_card(info)

    def _update_info(self, known: WallpaperInfo, now: WallpaperInfo) -> None:
        """Take over what an update of the wallpaper has changed."""
        for name in ("rating", "rating_source", "arrived", "is_new"):
            setattr(now, name, getattr(known, name))
        if known == now:
            return
        self._updated += 1
        for one in fields(WallpaperInfo):
            setattr(known, one.name, getattr(now, one.name))
        self._show_picture_again(known)
        card = self._path_to_card.get(known.path)
        if card is not None:
            card.show_changes()

    def _remove(self, path: str) -> None:
        """Take a wallpaper out that is no longer installed."""
        self._went += 1
        self._all_infos.remove(self._known.pop(path))
        self._thumbnails.pop(path, None)
        self._marked.discard(path)
        card = self._path_to_card.pop(path, None)
        if card is not None:
            self._visible_cards.remove(card)
            self._grid.remove_card(card)
        self.wallpaper_gone.emit(path)

    def _on_scan_complete(self, _total: int) -> None:
        """Remove what is gone, and say what has changed."""
        worker = self._scan_worker
        first = self._arrivals.first_time
        self._scanning = False
        for path in [path for path in self._known if path not in self._found]:
            self._remove(path)
        if self._went and self._doubles:
            self._scan_again = True  # the same wallpaper may still be somewhere else
        looked_in = worker.looked_in if worker else []
        self._arrivals.forget_others(self._found, looked_in)
        if self._all_infos or not first:
            self._arrivals.save()
        self._watch.watch(looked_in)
        self._watch.wait_for(worker.unfinished if worker else [])
        if self._scan_again:
            self._start_scan()
            return
        self._just_added_folder = False
        self._progress.hide()
        self._show_empty()
        if self._came or self._went or self._updated:
            self._rebuild_tag_row()
            self._show_marks()
            self._start_thumbnail_generation()
            self.library_changed.emit()
        self._update_status()
        self._say_what_changed(first)
        self.ask_steam_for_ratings()

    def _say_what_changed(self, first: bool) -> None:
        asked, self._asked = self._asked, False
        what = [f"{count} {word}" for count, word in (
            (self._came, "new"), (self._updated, "updated"), (self._went, "removed")) if count]
        # At the start, all of them have come.
        if first or self._came == len(self._all_infos) or not (what or asked):
            return
        self._status_label.setText(f"{self._status_label.text()} ({', '.join(what) or 'nothing has changed'})")

    def _show_empty(self) -> None:
        """Explain an empty library instead of showing a blank page."""
        empty = not self._all_infos
        if empty:
            self._empty.explain(self._state.folders)
        self._pages.setCurrentIndex(1 if empty else 0)

    def _start_thumbnail_generation(self) -> None:
        """Make a clear picture of every wallpaper that has none yet."""
        thumbnail_gen.forget_old(info.path for info in self._all_infos)
        real_picture.forget_others(info.path for info in self._all_infos)
        self.thumbnails.make_missing(info.path for info in self._all_infos)

    def paths(self) -> list[str]:
        """All installed wallpapers, also those that are hidden."""
        return [info.path for info in self._all_infos]

    def make_missing_thumbnails(self) -> int:
        """Look again for wallpapers without a clear picture. Returns how many there are."""
        return self.thumbnails.make_missing(info.path for info in self._all_infos)

    def _on_new_thumbnail_requested(self, info: WallpaperInfo) -> None:
        problem = self.thumbnails.make_new(info.path)
        if problem:
            QMessageBox.information(self, "No New Thumbnail", problem)
        else:
            self._status_label.setText(f"Making a new thumbnail of “{info.name}”…")

    def _on_thumbnail_made(self, wallpaper: str, picture: str) -> None:
        """Show a new picture on the card and in the details."""
        info = self._known.get(wallpaper)
        if info is None:
            return
        info.thumbnail_path = picture
        self._show_picture_again(info)
        self._update_status()

    def _show_picture_again(self, info: WallpaperInfo) -> None:
        self._thumbnails.pop(info.path, None)
        card = self._path_to_card.get(info.path)
        if card is not None:
            card.reload_thumbnail()
            if card.thumbnail is not None:
                self._thumbnails[info.path] = card.thumbnail
        self.thumbnail_changed.emit(info)

    def _on_thumbnail_failed(self, _wallpaper: str, why: str) -> None:
        self._update_status()
        QMessageBox.information(self, "No New Thumbnail", why)

    # ------------------------------------------------------------------
    # Filtering
    # ------------------------------------------------------------------

    # Wallpaper Engine tags shown first when present in the library.
    _PRIORITY_TAGS: tuple[str, ...] = (
        "Anime", "Gaming", "Nature", "Abstract", "Cyberpunk",
        "Relaxing", "Music", "Fantasy", "Dark", "Cute",
    )

    def _rebuild_tag_row(self) -> None:
        """Repopulate the tag chip row from the current library."""
        # Count how many wallpapers carry each tag.
        counts: dict[str, int] = {}
        for info in self._all_infos:
            for tag in info.tags:
                if tag:
                    counts[tag] = counts.get(tag, 0) + 1

        # Only show tags that appear on 2+ wallpapers.
        eligible = {t: c for t, c in counts.items() if c >= 2}
        if not eligible:
            self._tag_row_widget.hide()
            return

        def _sort_key(tag: str) -> tuple[int, int, str]:
            try:
                pri = self._PRIORITY_TAGS.index(tag)
            except ValueError:
                pri = len(self._PRIORITY_TAGS)
            return (pri, -eligible[tag], tag.lower())

        chosen = sorted(eligible, key=_sort_key)[:8]

        # Rebuild the chips widget from scratch.
        self._tag_buttons = {}
        while self._chips_layout.count():
            item = self._chips_layout.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()

        for tag in chosen:
            btn = QPushButton(tag)
            btn.setCheckable(True)
            btn.setChecked(tag in self._active_tags)
            btn.setMinimumHeight(24)
            btn.setStyleSheet(_CHIP)
            btn.setFont(look.font(11))
            btn.clicked.connect(lambda _chk, t=tag: self._toggle_tag(t))
            self._chips_layout.addWidget(btn)
            self._tag_buttons[tag] = btn

        self._tag_row_widget.show()
        self._update_clear_btn()

    def _toggle_tag(self, tag: str) -> None:
        """Toggle *tag* in the active-tag set and re-filter."""
        if tag in self._active_tags:
            self._active_tags.discard(tag)
        else:
            self._active_tags.add(tag)
        # Sync button checked state in case the click already toggled it.
        if tag in self._tag_buttons:
            self._tag_buttons[tag].setChecked(tag in self._active_tags)
        self._update_clear_btn()
        self._apply_filter()

    def _update_clear_btn(self) -> None:
        """Show 'Clear filters' when any filter is active."""
        active = (
            self._active_filter != "all"
            or self._only_favourites
            or bool(self._active_tags)
            or bool(self._search.text().strip())
        )
        self._clear_btn.setVisible(active)

    def _clear_filters(self) -> None:
        """Reset type, favourites, tags and search. Hidden ratings stay hidden."""
        self._only_favourites = False
        self._btn_favourites.setChecked(False)
        self._active_tags.clear()
        for btn in self._tag_buttons.values():
            btn.setChecked(False)
        self._search.blockSignals(True)
        self._search.clear()
        self._search.blockSignals(False)
        self._set_type_filter("all")  # calls _apply_filter internally

    def _set_type_filter(self, key: str) -> None:
        """Switch the active type filter and refresh the grid."""
        self._active_filter = key
        for k in ("all", "video", "scene", "web", "image"):
            btn: QPushButton = getattr(self, f"_btn_{k}")
            btn.setChecked(k == key)
        self._apply_filter()

    def _set_only_favourites(self, only: bool) -> None:
        """Show only favourites, or everything."""
        self._only_favourites = only
        self._apply_filter()

    def _on_ratings_changed(self) -> None:
        """Remember which ratings are ticked and refresh the grid."""
        hidden = [r for r, box in self._rating_boxes.items() if not box.isChecked()]
        try:
            self._state.set_hidden_ratings(hidden)
        except OSError as exc:
            self._cannot_save(exc)
            for rating, box in self._rating_boxes.items():
                box.blockSignals(True)
                box.setChecked(rating not in self._state.hidden_ratings)
                box.blockSignals(False)
        self._name_rating_button()
        self._apply_filter()

    def _name_rating_button(self) -> None:
        """Say on the button that something is hidden."""
        hidden = len(self._state.hidden_ratings)
        shown = f"{len(RATINGS) - hidden} of {len(RATINGS)}" if hidden else "all"
        self._btn_rating.setText(f"Ratings: {shown}")

    def _count_ratings(self) -> None:
        """Show how many wallpapers have each rating."""
        for rating, box in self._rating_boxes.items():
            count = sum(info.rating == rating for info in self._all_infos)
            box.setText(f"{rating} ({count})")

    def _apply_filter(self) -> None:
        """Re-populate the grid based on all active filters."""
        self._update_clear_btn()
        self._grid.clear_cards()
        self._visible_cards.clear()
        self._path_to_card.clear()  # these cards are about to be deleted

        self._all_infos.sort(key=self._order())
        for info in self._all_infos:
            if self._matches_filter(info):
                self._add_card(info, last=True)

        # Nothing may happen to wallpapers that can't be seen.
        self._marked &= set(self._path_to_card)
        self._show_marks()
        self._update_status()

    def _matches_filter(self, info: WallpaperInfo) -> bool:
        """Return ``True`` if *info* passes every filter."""
        if info.rating in self._state.hidden_ratings:
            return False
        if self._only_favourites and not self._state.is_favourite(info.path):
            return False
        # Type filter
        if self._active_filter != "all" and info.type != self._active_filter:
            return False
        # Tag filter — AND: wallpaper must carry every selected tag.
        if self._active_tags:
            card_tags = {t.lower() for t in info.tags}
            if not all(t.lower() in card_tags for t in self._active_tags):
                return False
        return finds(self._search.text(), info)

    # ------------------------------------------------------------------
    # Card management
    # ------------------------------------------------------------------

    def _add_card(self, info: WallpaperInfo, last: bool = False) -> None:
        """Create a card for *info* and add it to the grid where it belongs, or *last*."""
        card = WallpaperCard(
            info,
            favourite=self._state.is_favourite(info.path),
            thumbnail=self._thumbnails.get(info.path),
        )
        if card.thumbnail is not None:
            self._thumbnails[info.path] = card.thumbnail
        card.selected.connect(self._on_card_selected)
        card.apply_requested.connect(self.wallpaper_apply_requested)
        card.add_to_playlist_requested.connect(lambda info: self.add_to_playlist_requested.emit(self._with(info)))
        card.favourite_changed.connect(self._on_favourite_changed)
        card.favourites_requested.connect(lambda info, on: self._set_favourites(self._with(info), on))
        card.workshop_requested.connect(self._on_workshop_requested)
        card.mark_requested.connect(self._on_mark_requested)
        card.rating_requested.connect(self._on_rating_requested)
        card.new_thumbnail_requested.connect(self._on_new_thumbnail_requested)
        at, order = len(self._visible_cards), self._order()
        if not last and at and order(info) < order(self._visible_cards[-1].info):
            at = bisect.bisect(self._visible_cards, order(info), key=lambda card: order(card.info))
        self._grid.add_card(card, at)
        self._visible_cards.insert(at, card)
        self._path_to_card[info.path] = card

    def _on_favourite_changed(self, info: WallpaperInfo, favourite: bool) -> None:
        """Remember a favourite and show it on its card."""
        self._set_favourites([info], favourite)

    def _set_favourites(self, infos: list[WallpaperInfo], favourite: bool) -> None:
        try:
            self._state.set_favourites((info.path for info in infos), favourite)
        except OSError as exc:
            self._cannot_save(exc)
            return
        for info in infos:
            if info.path in self._path_to_card:
                self._path_to_card[info.path].set_favourite(favourite)
        self._update_status()
        if self._only_favourites:
            # Later, because the card that sent this is one of those replaced.
            QTimer.singleShot(0, self._apply_filter)

    def _on_workshop_requested(self, info: WallpaperInfo) -> None:
        self.open_workshop(workshop.workshop_id(info.path))

    def open_workshop(self, item: str = "") -> None:
        """Show *item*, or the whole Workshop, in Steam."""
        if not workshop.open_page(item):
            QMessageBox.information(
                self, "Not Available",
                "xdg-open is missing, so Mural can't open this page:\n" + workshop.page_urls(item)[1],
            )

    def _cannot_save(self, exc: OSError) -> None:
        logger.error("Can't save the library's settings: %s", exc)
        QMessageBox.warning(self, "Not Saved", f"Mural couldn't save this:\n{exc}")

    def _on_card_selected(self, info: WallpaperInfo) -> None:
        """Update selection state and forward the signal."""
        self._marked, self._chosen = {info.path}, info.path
        self._see(info)
        self._show_marks()
        self._update_status()
        self.wallpaper_selected.emit(info)

    def select(self, path: str) -> WallpaperInfo | None:
        """Mark the wallpaper at *path*, if it can be seen here. Returns what is known about it."""
        key = wallpaper_key(path)
        info = self._known.get(path) or next((i for i in self._all_infos if wallpaper_key(i.path) == key), None)
        if info is None:  # not from a folder of the library
            info = _classify_directory(Path(path)) if Path(path).is_dir() else _classify_file(Path(path))
            if info is not None:
                self._rate(info)
        else:
            self._marked, self._chosen = {info.path} & set(self._path_to_card), info.path
            self._see(info)
            self._show_marks()
            self._update_status()
        return info

    def shown(self) -> list[WallpaperInfo]:
        """The wallpapers that pass all filters, in their order."""
        return [card.info for card in self._visible_cards]

    def selected(self) -> list[WallpaperInfo]:
        """The selected wallpapers, in the order they are shown."""
        return [info for info in self.shown() if info.path in self._marked]

    def _with(self, info: WallpaperInfo) -> list[WallpaperInfo]:
        """All selected wallpapers if *info* is one of them, or else only that."""
        return self.selected() if info.path in self._marked else [info]

    def select_nothing(self) -> None:
        self._marked, self._chosen = set(), ""
        self._show_marks()
        self._update_status()

    def _see(self, info: WallpaperInfo) -> None:
        """*info* isn't new any more."""
        if info.is_new:
            info.is_new = False
            self._arrivals.set_seen(info.path)
            if info.path in self._path_to_card:
                self._path_to_card[info.path].show_changes()
            self._update_status()

    def _hidden_news(self) -> list[WallpaperInfo]:
        """New wallpapers that aren't shown, unless somebody has read that."""
        return [info for info in self._all_infos
                if info.is_new and info.path not in self._path_to_card and not self._arrivals.is_told(info.path)]

    def _on_news_read(self) -> None:
        self._arrivals.set_told(info.path for info in self._hidden_news())
        self._update_status()

    def _show_marks(self) -> None:
        for path, card in self._path_to_card.items():
            card.set_selected(path in self._marked, len(self._marked))

    def _on_mark_requested(self, info: WallpaperInfo, up_to_here: bool) -> None:
        """Select several wallpapers. The details stay those of the last single one."""
        if up_to_here and self._chosen in self._path_to_card:
            order = [card.info.path for card in self._visible_cards]
            first, last = sorted((order.index(self._chosen), order.index(info.path)))
            self._marked = set(order[first:last + 1])
        else:
            self._marked ^= {info.path}
            self._chosen = info.path
            self._see(info)
        self._show_marks()
        self._update_status()

    def keyPressEvent(self, event) -> None:  # type: ignore[override]  # noqa: N802
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self._marked = set(self._path_to_card)
            self._show_marks()
            self._update_status()
        elif event.key() == Qt.Key.Key_Escape and len(self._marked) > 1:
            self._select_none()
        else:
            super().keyPressEvent(event)

    def _select_none(self) -> None:
        """Go back to the wallpaper whose details are shown."""
        self._marked = set()
        self._show_marks()
        self._update_status()

    # ------------------------------------------------------------------
    # Age ratings
    # ------------------------------------------------------------------

    def _rate(self, info: WallpaperInfo) -> None:
        info.rating, info.rating_source = self._ratings.of(info.path)

    def _rate_again(self) -> None:
        """Show ratings that changed, here and in the details."""
        for info in self._all_infos:
            self._rate(info)
        self._apply_filter()
        self.ratings_changed.emit()

    def _on_rating_requested(self, info: WallpaperInfo, rating: str) -> None:
        """Give *info*, or all selected wallpapers if it's one of them, an age rating."""
        self._set_ratings(self._with(info), rating)

    def _set_ratings(self, infos: list[WallpaperInfo], rating: str) -> None:
        try:
            self._state.set_ratings((info.path for info in infos), rating)
        except OSError as exc:
            self._cannot_save(exc)
            return
        # Later, because the card that sent this is one of those replaced.
        QTimer.singleShot(0, self, self._rate_again)

    def read_again(self) -> None:
        """Show favourites, ratings, folders and the order as they are saved now."""
        self._state.reload()
        for rating, box in self._rating_boxes.items():
            box.blockSignals(True)
            box.setChecked(rating not in self._state.hidden_ratings)
            box.blockSignals(False)
        self._name_rating_button()
        self._name_sort_button()
        self._rate_again()
        self._start_scan()

    def ask_steam_for_ratings(self) -> None:
        """Learn the ratings Steam has, if that's allowed. Nothing waits for it."""
        if self._ratings_worker and self._ratings_worker.isRunning():
            return
        config.load()
        if not config.steam_ratings:
            return
        self._ratings_worker = _RatingsWorker([info.path for info in self._all_infos])
        self._ratings_worker.changed.connect(self._on_steam_answered)
        self._ratings_worker.start()

    def _on_steam_answered(self) -> None:
        self._ratings.reload()
        self._rate_again()

    # ------------------------------------------------------------------
    # Folder management
    # ------------------------------------------------------------------

    def add_folder(self, parent: QWidget | None = None) -> None:
        """Open a directory picker and add the chosen folder to the scan list."""
        directory = QFileDialog.getExistingDirectory(
            parent or self,
            "Add Wallpaper Folder",
            str(Path.home()),
        )
        if directory:
            self._set_folders([*self._state.folders, Path(directory)])

    def _fill_folder_menu(self) -> None:
        """List the added folders, each with a way to take it out again."""
        self._folder_menu.clear()
        self._folder_menu.addAction("Add Folder…").triggered.connect(lambda: self.add_folder())
        if self._state.folders:
            self._folder_menu.addSeparator()
        for folder in self._state.folders:
            # Qt would take a single & for a shortcut.
            name = str(folder).replace("&", "&&")
            action = self._folder_menu.addAction(f"Remove {name} from the Library")
            action.setToolTip("Nothing on the disk is deleted")
            action.triggered.connect(
                lambda _=False, f=folder: self._set_folders(x for x in self._state.folders if x != f)
            )

    def _set_folders(self, folders: Iterable[Path]) -> None:
        """Remember the added folders and look for wallpapers again."""
        before = self._state.folders
        try:
            self._state.set_folders(folders)
        except OSError as exc:
            self._cannot_save(exc)
            return
        if self._state.folders != before:
            self._just_added_folder = True  # nobody needs to be told what is in it
            self._start_scan()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _update_status(self) -> None:
        hidden_news = self._hidden_news()
        by_rating = sorted({info.rating for info in hidden_news if info.rating in self._state.hidden_ratings})
        self._news.tell(
            sum(info.rating in by_rating for info in hidden_news), by_rating,
            sum(info.rating not in by_rating for info in hidden_news),
        )
        self._selection.show_for(self.selected(), self._state.is_favourite)
        if len(self._marked) > 1:
            self._status_label.setText(f"{len(self._marked)} wallpapers selected")
            return
        shown = len(self._visible_cards)
        total = len(self._all_infos)
        count_new = sum(card.info.is_new for card in self._visible_cards)
        new = f", {count_new} new" if count_new else ""
        if shown == total:
            self._status_label.setText(f"{total} wallpaper{'s' if total != 1 else ''}{new}")
        else:
            text = f"{shown} of {total} wallpapers{new}"
            hidden = sum(info.rating in self._state.hidden_ratings for info in self._all_infos)
            if hidden:
                text += f" ({hidden} hidden by age rating)"
            elif self._only_favourites and not shown and not self._scanning:
                text += ". To add a favourite, click the star on a wallpaper."
            self._status_label.setText(text)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        # Trigger grid relayout when the outer container changes width (e.g. splitter
        # moved, window un-maximized).  The grid itself may not receive a resize event
        # if its current width exceeds the viewport width due to row-widget constraints.
        self._grid.schedule_relayout()

    def refresh(self) -> None:
        """Look for wallpapers because somebody asked for it."""
        self._asked = True
        self._start_scan()

    def refresh_soon(self) -> None:
        """Look for wallpapers because Mural itself has changed some."""
        self._just_added_folder = True  # they are complete
        self._start_scan()

    def hidden_ratings(self) -> set[str]:
        return set(self._state.hidden_ratings)

    def refresh_card_indicators(self, path: str) -> None:
        """Recompute dynamic indicators for the card at *path* after its options changed."""
        card = self._path_to_card.get(path)
        if card is not None:
            card.refresh_indicators()
