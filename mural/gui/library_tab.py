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

import json
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QPixmap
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
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from shiboken6 import isValid

from mural.backend import steam
from mural.config import config
from mural.core import ratings
from mural.core.library import RATINGS, LibraryState, extra_folders
from mural.gui import look
from mural.gui.notices import EmptyLibrary
from mural.gui.wallpaper_card import CardKeys, WallpaperCard, WallpaperInfo, card_height
from mural.gui.workers import Worker
from mural.utils import workshop
from mural.utils.properties import resolve

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Wallpaper type detection constants
# ---------------------------------------------------------------------------

_VIDEO_EXTS = {".mp4", ".webm", ".mkv", ".avi", ".mov"}
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}

_THUMBNAIL_NAMES = ("preview.jpg", "preview.png", "preview.gif", "thumbnail.jpg")

# Card grid spacing
_CARD_SPACING = 12
_CARD_W = 200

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
    """Scans a list of directories for wallpapers on a background thread.

    Emits :attr:`wallpaper_found` for each discovered wallpaper so the
    grid can stream results in as the scan progresses.

    Args:
        directories: Paths to scan recursively for wallpapers.
    """

    wallpaper_found: ClassVar[Signal] = Signal(WallpaperInfo)
    scan_complete: ClassVar[Signal] = Signal(int)   # total count
    scan_error: ClassVar[Signal] = Signal(str)

    def __init__(self, directories: list[Path]) -> None:
        super().__init__()
        self._directories = directories

    def run(self) -> None:
        """Scan directories and emit :attr:`wallpaper_found` for each hit."""
        count = 0
        for directory in self._directories:
            if not directory.exists():
                continue
            try:
                count += self._scan_directory(directory)
            except PermissionError as exc:
                self.scan_error.emit(str(exc))
        self.scan_complete.emit(count)

    def _scan_directory(self, root: Path) -> int:
        """Recursively scan *root*; returns number of wallpapers found."""
        found = 0
        try:
            entries = list(root.iterdir())
        except PermissionError:
            return 0

        for entry in entries:
            if entry.is_file():
                info = _classify_file(entry)
                if info:
                    self.wallpaper_found.emit(info)
                    found += 1
            elif entry.is_dir():
                info = _classify_directory(entry)
                if info:
                    self.wallpaper_found.emit(info)
                    found += 1
                else:
                    # Recurse only one extra level to avoid scanning deep trees.
                    found += self._scan_directory(entry)

        return found


def _classify_file(path: Path) -> WallpaperInfo | None:
    """Return a :class:`WallpaperInfo` if *path* is a supported wallpaper file."""
    ext = path.suffix.lower()
    if ext in _VIDEO_EXTS:
        thumb = _find_sibling_thumbnail(path)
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
            thumbnail_path=str(path),  # image is its own thumbnail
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
        # Prefer the preview filename from project.json, fall back to known names.
        thumb: str | None = None
        if meta["preview"]:
            candidate = path / meta["preview"]
            # Only accept the project.json preview if it is an image file;
            # some wallpapers set the preview to a video file which QPixmap
            # cannot load, and we don't want that to block the image fallback.
            if candidate.exists() and candidate.suffix.lower() in _IMAGE_EXTS:
                thumb = str(candidate)
        if thumb is None:
            thumb = _find_directory_thumbnail(path)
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
            thumbnail_path=thumb,
            resolution=meta["resolution"],
            author=meta["author"],
            tags=meta["tags"],
            description=meta["description"],
            file_size=_dir_size(path),
            source="local",
            aspect_mismatch=_check_aspect_mismatch(meta["resolution"]),
            compatibility_warning=_pkg_compatibility_warning(pkg_ver),
        )

    # Web wallpaper — folder contains index.html
    index_html = path / "index.html"
    if index_html.exists():
        thumb = _find_directory_thumbnail(path)
        return WallpaperInfo(
            name=path.name,
            path=str(path),
            type="web",
            thumbnail_path=thumb,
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
            "author": data.get("author") or data.get("workshopid") or "",
            "tags": tags,
            "description": data.get("description") or "",
            "preview": data.get("preview") or "",
        }
    except Exception:
        return empty


def _find_directory_thumbnail(path: Path) -> str | None:
    """Return the path to a preview image inside *path*, or ``None``."""
    for name in _THUMBNAIL_NAMES:
        candidate = path / name
        if candidate.exists():
            return str(candidate)
    return None


def _find_sibling_thumbnail(video_path: Path) -> str | None:
    """Look for a thumbnail image next to *video_path* with the same stem."""
    parent = video_path.parent
    stem = video_path.stem
    for ext in (".jpg", ".png", ".jpeg", ".webp"):
        candidate = parent / (stem + ext)
        if candidate.exists():
            return str(candidate)
    return None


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
# Background thumbnail generation worker
# ---------------------------------------------------------------------------

class _ThumbnailGenWorker(Worker):
    """Generates thumbnails for wallpapers that have no preview image.

    Runs lwe --screenshot in a background thread for each candidate.
    Emits ``thumbnail_ready(wallpaper_path, thumbnail_path)`` on success.
    """

    thumbnail_ready: ClassVar[Signal] = Signal(str, str)

    def __init__(self, candidates: list[tuple[str, str]], lwe_binary: str) -> None:
        super().__init__()
        self._candidates = candidates
        self._lwe_binary = lwe_binary

    def run(self) -> None:
        from mural.utils.thumbnail_gen import generate_thumbnail
        for wallpaper_path, out_path in self._candidates:
            if generate_thumbnail(self._lwe_binary, wallpaper_path, out_path):
                self.thumbnail_ready.emit(wallpaper_path, out_path)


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

        # Single timer coalesces rapid add_card() calls and resize events.
        self._relayout_timer = QTimer(self)
        self._relayout_timer.setSingleShot(True)
        self._relayout_timer.setInterval(50)
        self._relayout_timer.timeout.connect(self._relayout)

    def add_card(self, card: WallpaperCard) -> None:
        """Append *card* and schedule a deferred re-flow."""
        card.setParent(self)
        card.hide()  # hidden until _relayout() places it
        self._cards.append(card)
        self._keys.add(card)
        self._relayout_timer.start()

    def clear_cards(self) -> None:
        """Remove all cards from the grid."""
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
    add_to_playlist_requested: ClassVar[Signal] = Signal(WallpaperInfo)
    # Other wallpapers may be hidden now.
    ratings_changed: ClassVar[Signal] = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = LibraryState()
        self._ratings = ratings.Ratings(self._state)
        self._only_favourites = False
        self._all_infos: list[WallpaperInfo] = []
        self._visible_cards: list[WallpaperCard] = []
        # The selected wallpapers, and the one the details are about.
        self._marked: set[str] = set()
        self._chosen = ""
        self._ratings_worker: _RatingsWorker | None = None
        self._active_filter = "all"
        self._active_tags: set[str] = set()
        self._tag_buttons: dict[str, QPushButton] = {}
        self._scan_worker: _LibraryScanWorker | None = None
        self._thumb_worker: _ThumbnailGenWorker | None = None
        self._scanning: bool = False
        self._scan_again = False
        self._seen_paths: set[str] = set()
        self._seen_real_paths: set[str] = set()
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
        root.addWidget(self._status_label)

    def _build_toolbar(self) -> QHBoxLayout:
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        # Search box
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search wallpapers…")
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

        toolbar.addStretch()

        workshop_btn = QPushButton("Workshop")
        workshop_btn.setMinimumHeight(30)
        workshop_btn.setToolTip(
            "Find new wallpapers in the Steam Workshop.\n"
            "Press Ctrl+R here when Steam has downloaded them."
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
        """Begin a background scan of default + user-added directories."""
        if self._scanning:
            self._scan_again = True
            return
        self._scan_again = False
        seen_dirs: set[str] = set()
        dirs: list[Path] = []
        for d in steam.workshop_folders() + extra_folders(self._state):
            key = str(d)
            if key not in seen_dirs:
                seen_dirs.add(key)
                dirs.append(d)
        if self._scan_worker and self._scan_worker.isRunning():
            self._scan_worker.quit()
            self._scan_worker.wait()

        self._grid.clear_cards()
        self._all_infos.clear()
        self._visible_cards.clear()
        self._path_to_card.clear()
        self._thumbnails.clear()
        self._active_tags.clear()
        self._tag_buttons.clear()
        self._tag_row_widget.hide()
        self._clear_btn.hide()
        self._seen_paths.clear()
        self._seen_real_paths.clear()

        if not dirs:
            self._progress.hide()
            self._show_empty()
            self._update_status()
            return

        self._scanning = True
        self._pages.setCurrentIndex(0)

        self._progress.show()
        self._status_label.setText("Scanning…")

        self._scan_worker = _LibraryScanWorker(dirs)
        self._scan_worker.wallpaper_found.connect(self._on_wallpaper_found)
        self._scan_worker.scan_complete.connect(self._on_scan_complete)
        self._scan_worker.scan_error.connect(
            lambda msg: self._status_label.setText(f"Scan error: {msg}")
        )
        self._scan_worker.start()

    def _on_wallpaper_found(self, info: WallpaperInfo) -> None:
        """Add a discovered wallpaper to the grid (called from main thread via signal)."""
        if info.path in self._seen_paths:
            return
        try:
            real_path = str(Path(info.path).resolve())
        except OSError:
            real_path = info.path
        if real_path in self._seen_real_paths:
            return
        self._seen_paths.add(info.path)
        self._seen_real_paths.add(real_path)
        self._rate(info)
        self._all_infos.append(info)
        if self._matches_filter(info):
            self._add_card(info)

    def _on_scan_complete(self, total: int) -> None:
        """Hide the progress bar, rebuild tag chips, and update the status label."""
        self._scanning = False
        if self._scan_again:
            self._start_scan()
            return
        self._progress.hide()
        self._show_empty()
        self._rebuild_tag_row()
        self._update_status()
        self._start_thumbnail_generation()
        self.ask_steam_for_ratings()

    def _show_empty(self) -> None:
        """Explain an empty library instead of showing a blank page."""
        empty = not self._all_infos
        if empty:
            self._empty.explain(self._state.folders)
        self._pages.setCurrentIndex(1 if empty else 0)

    def _start_thumbnail_generation(self) -> None:
        """Start a background thread to generate thumbnails for wallpapers that lack one."""
        from mural.backend.discovery import find_lwe_binary
        from mural.utils.thumbnail_gen import thumbnail_cache_path

        binary = find_lwe_binary()
        if not binary:
            return

        candidates: list[tuple[str, str]] = []
        for info in self._all_infos:
            if info.thumbnail_path:
                continue
            out = thumbnail_cache_path(info.path)
            if not out.exists():
                candidates.append((info.path, str(out)))

        if not candidates:
            return

        if self._thumb_worker and self._thumb_worker.isRunning():
            self._thumb_worker.quit()

        self._thumb_worker = _ThumbnailGenWorker(candidates, str(binary))
        self._thumb_worker.thumbnail_ready.connect(self._on_thumbnail_ready)
        self._thumb_worker.start(priority=self._thumb_worker.Priority.LowestPriority)

    def _on_thumbnail_ready(self, wallpaper_path: str, thumbnail_path: str) -> None:
        """Update the card for *wallpaper_path* with the newly generated thumbnail."""
        card = self._path_to_card.get(wallpaper_path)
        if card is None:
            return
        px = QPixmap(thumbnail_path)
        if not px.isNull():
            card.set_thumbnail(px)
            self._thumbnails[wallpaper_path] = card.thumbnail
        card.info.thumbnail_path = thumbnail_path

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

        for info in self._all_infos:
            if self._matches_filter(info):
                self._add_card(info)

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
        # Search text
        query = self._search.text().strip().lower()
        if query and query not in info.name.lower():
            return False
        return True

    # ------------------------------------------------------------------
    # Card management
    # ------------------------------------------------------------------

    def _add_card(self, info: WallpaperInfo) -> None:
        """Create a card for *info* and add it to the grid."""
        card = WallpaperCard(
            info,
            favourite=self._state.is_favourite(info.path),
            thumbnail=self._thumbnails.get(info.path),
        )
        if card.thumbnail is not None:
            self._thumbnails[info.path] = card.thumbnail
        card.selected.connect(self._on_card_selected)
        card.apply_requested.connect(self.wallpaper_apply_requested)
        card.add_to_playlist_requested.connect(self.add_to_playlist_requested)
        card.favourite_changed.connect(self._on_favourite_changed)
        card.workshop_requested.connect(self._on_workshop_requested)
        card.mark_requested.connect(self._on_mark_requested)
        card.rating_requested.connect(self._on_rating_requested)
        self._grid.add_card(card)
        self._visible_cards.append(card)
        self._path_to_card[info.path] = card

    def _on_favourite_changed(self, info: WallpaperInfo, favourite: bool) -> None:
        """Remember a favourite and show it on its card."""
        try:
            self._state.set_favourite(info.path, favourite)
        except OSError as exc:
            self._cannot_save(exc)
            return
        card = self._path_to_card.get(info.path)
        if card is not None:
            card.set_favourite(favourite)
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
        self._show_marks()
        self.wallpaper_selected.emit(info)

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
        self._show_marks()
        self._update_status()

    def keyPressEvent(self, event) -> None:  # type: ignore[override]  # noqa: N802
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self._marked = set(self._path_to_card)
            self._show_marks()
            self._update_status()
        else:
            super().keyPressEvent(event)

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
        paths = self._marked if info.path in self._marked else {info.path}
        try:
            self._state.set_ratings(paths, rating)
        except OSError as exc:
            self._cannot_save(exc)
            return
        # Later, because the card that sent this is one of those replaced.
        QTimer.singleShot(0, self, self._rate_again)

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
            self._start_scan()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _update_status(self) -> None:
        if len(self._marked) > 1:
            self._status_label.setText(f"{len(self._marked)} wallpapers selected. Right-click one of them to rate them all.")
            return
        shown = len(self._visible_cards)
        total = len(self._all_infos)
        if shown == total:
            self._status_label.setText(f"{total} wallpaper{'s' if total != 1 else ''}")
        else:
            text = f"{shown} of {total} wallpapers"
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
        """Re-scan all directories (called by the main window's refresh action)."""
        self._start_scan()

    def refresh_card_indicators(self, path: str) -> None:
        """Recompute dynamic indicators for the card at *path* after its options changed."""
        card = self._path_to_card.get(path)
        if card is not None:
            card.refresh_indicators()
