# mural/gui/mainwindow.py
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

"""Main application window.

Layout (mirrors the DEVGUIDE specification)::

    ┌──────────────────────────────────────────────────┐
    │  [Library] [Create] [Playlist] [Community] [...] │
    ├────────────────────────┬─────────────────────────┤
    │                        │  Preview Panel          │
    │  Wallpaper grid        │  ┌───────────────────┐  │
    │  (active tab content)  │  │  Thumbnail        │  │
    │                        │  └───────────────────┘  │
    │                        │  Name · Type · Author   │
    │                        │  Resolution · Tags      │
    │                        │                         │
    │                        │  [Set as Wallpaper ▼]   │
    │                        │  [Download]             │
    └────────────────────────┴─────────────────────────┘
    │ Status bar                                       │
    └──────────────────────────────────────────────────┘

The other tabs use the full width; the preview panel belongs to the Library.

Connections
-----------
LibraryTab.wallpaper_selected   → _PreviewPanel.show_wallpaper
_PreviewPanel "Set as Wallpaper"→ core.SetWallpaper(monitor, path)
"""

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import replace
from html import escape
from pathlib import Path
from collections.abc import Callable
from typing import Any, ClassVar

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtCore import Signal
from PySide6.QtGui import QAction, QCursor, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedLayout,
    QStackedWidget,
    QStatusBar,
    QSystemTrayIcon,
    QTabBar,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from mural.backend import discovery, steam
from mural.core import history, options, pausing, wallpapers
from mural.core.library import extra_folders
from mural.core.monitor_manager import normalize_monitor_name
from mural.gui import look, monitors, notices, placed
from mural.gui.fade_overlay import FadeOverlay
from mural.gui import community_tab
from mural.gui.community_tab import CommunityTab
from mural.gui.library_tab import LibraryTab
from mural.gui.automation import title_of
from mural.gui.icon import app_icon
from mural.gui.monitor_map import MonitorMap, Showing
from mural.gui.monitors import MonitorCombo, called
from mural.gui.monitors_dialog import MonitorsDialog
from mural.gui.create_tab import CreateTab
from mural.gui.notices import ENGINE_MISSING, EngineNotice
from mural.gui.options_panel import OptionsPanel, PositionPreview
from mural.gui.preview_run import PreviewRun
from mural.gui.platform_tab import PlatformTab
from mural.gui.playlist_tab import PlaylistTab
from mural.gui.settings_tab import SettingsTab
from mural.gui.thumbnails import Thumbnails
from mural.gui.wallpaper_card import WallpaperInfo
from mural.gui.welcome import Checks, WelcomeGuide, is_new_user
from mural.gui.window_size import WindowSize
from mural.gui.workers import Worker
from mural.utils import creation, real_picture, thumbnail_gen
from mural.utils.properties import resolve
from mural.utils.workshop import wallpaper_key, workshop_id

_MAP_MS = 2000
_PICTURE_MS = 1200
_PREVIEW_MIN_W = 320
_PREVIEW_MAX_W = 620
_WIN_MIN_W     = 1100
_WIN_MIN_H     = 680


# ---------------------------------------------------------------------------
# Background palette worker
# ---------------------------------------------------------------------------

logger = logging.getLogger(__name__)

# The tabs, with their keys in the View menu
_PAGES = ("&Library", "&Create", "&Playlist", "C&ommunity", "&Settings")
LIBRARY, CREATE, PLAYLIST, COMMUNITY, SETTINGS = range(len(_PAGES))


class _PaletteWorker(Worker):
    """Extracts a color palette from an image in a background thread."""

    palette_ready = Signal(list)  # list[str] of hex colors, empty on failure

    def __init__(self, image_path: str) -> None:
        super().__init__()
        self._image_path = image_path

    def run(self) -> None:
        try:
            from mural.utils.palette import extract_palette
            colors = extract_palette(self._image_path)
        except Exception:
            colors = []
        self.palette_ready.emit(colors)


# ---------------------------------------------------------------------------
# Preview panel
# ---------------------------------------------------------------------------

class _PreviewPanel(QWidget):
    """The right-hand panel showing metadata and apply controls for the
    currently selected wallpaper.

    Args:
        core_proxy: dasbus proxy for ``com.mural.Core``.  May be ``None``.
        platform_tab: Reference used to trigger downloads.
        parent: Optional Qt parent.
    """

    # The wallpaper whose saved options changed.
    options_changed: ClassVar[Signal] = Signal(str)
    applied: ClassVar[Signal] = Signal()
    # Somebody wants the options of this wallpaper, which is on the chosen monitor.
    wallpaper_wanted: ClassVar[Signal] = Signal(str)
    # Somebody wants what this monitor showed before.
    previous_wanted: ClassVar[Signal] = Signal(str)
    # Nothing is selected any more.
    left_details: ClassVar[Signal] = Signal()

    def __init__(
        self,
        core_proxy: Any | None,
        platform_tab: PlatformTab | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._core = core_proxy
        self._platform_tab = platform_tab
        self._current_info: WallpaperInfo | None = None
        self._current_palette: list[str] = []
        self._palette_gen: int = 0
        self._active_worker: _PaletteWorker | None = None
        self._engine: dict[str, Any] = {}
        # The real size of a wallpaper is only known once the engine has shown it.
        self._picture_sizes: dict[str, QSize] = {}
        self._preview_run: PreviewRun | None = None
        self._earlier: dict[str, str] = {}  # what each monitor showed before
        self._previous_btns: list[QPushButton] = []

        self.setMinimumWidth(look.grown(_PREVIEW_MIN_W))
        self.setMaximumWidth(look.grown(_PREVIEW_MAX_W))
        self._build_ui()
        self._refresh_monitor_list()
        # Only while the map can be seen, see showEvent().
        self._map_timer = QTimer(self)
        self._map_timer.setInterval(_MAP_MS)
        self._map_timer.timeout.connect(self.refresh_map)
        # Makes the pictures. Without it, the ones that are there are shown.
        self.pictures: Thumbnails | None = None
        self._picture_shown: tuple[Path | None, bool] | None = None
        self._real_sizes: dict[str, QSize] = {}
        # Another option can change the picture. Wait until it's chosen.
        self._picture_timer = QTimer(self)
        self._picture_timer.setSingleShot(True)
        self._picture_timer.setInterval(_PICTURE_MS)
        self._picture_timer.timeout.connect(self._show_picture)
        self.show_map()

        self._np_timer = QTimer(self)
        self._np_timer.setInterval(5000)
        self._np_timer.timeout.connect(self._refresh_now_playing)
        if core_proxy is not None:
            self._np_timer.start()

        self._fade_overlay = FadeOverlay()

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    def _build_map_page(self) -> QWidget:
        """What is on each monitor, while nothing is selected."""
        page = QWidget()
        self._map_layout = layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        title = QLabel("Now Showing")
        look.text(title, "plain", 14, bold=True)
        layout.addWidget(title)
        self._map = MonitorMap()
        self._map.clicked.connect(self._on_monitor_clicked)
        layout.addWidget(self._map)
        self._map_note = QLabel()
        self._map_note.setWordWrap(True)
        look.text(self._map_note, "muted", 11)
        layout.addWidget(self._map_note)
        self._map_buttons = QHBoxLayout()
        self._map_buttons.addWidget(self._new_previous_button())
        self._map_buttons.addStretch()
        layout.addLayout(self._map_buttons)
        layout.addStretch()
        return page

    def _build_ui(self) -> None:
        self._pages = QStackedLayout(self)
        self._pages.addWidget(self._build_map_page())
        details = QWidget()
        self._pages.addWidget(details)
        layout = QVBoxLayout(details)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self._back_btn = QPushButton("‹ Now Showing")
        self._back_btn.setToolTip("Show what is on each monitor (Alt+Left)")
        self._back_btn.setShortcut(QKeySequence("Alt+Left"))
        self._back_btn.clicked.connect(self.show_map)
        layout.addWidget(self._back_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        # Where the wallpaper is on its monitor
        self._position = PositionPreview()
        layout.addWidget(self._position)

        # Everything between the picture and the buttons can be longer than the window.
        outer = layout
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(10)
        scroll = QScrollArea()
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # its controls have it
        outer.addWidget(scroll, 1)

        # Metadata
        meta_frame = QFrame()
        meta_frame.setFrameShape(QFrame.Shape.NoFrame)
        meta_layout = QVBoxLayout(meta_frame)
        meta_layout.setContentsMargins(0, 0, 0, 0)
        meta_layout.setSpacing(4)

        self._name_label = QLabel()
        self._name_label.setWordWrap(True)
        look.text(self._name_label, "plain", 14, bold=True)
        layout.addWidget(self._name_label)
        # Up here, so that it's seen without scrolling.
        self._rating_label = _meta_row("Age rating:", "")
        layout.addWidget(self._rating_label)

        self._type_label  = _meta_row("Type:", "")
        self._author_label = _meta_row("Creator:", "")
        self._number_label = _meta_row("Workshop number:", "")
        self._res_label   = _meta_row("Resolution:", "")
        self._size_label  = _meta_row("Size:", "")
        self._tags_label  = _meta_row("Tags:", "")
        self._desc_label  = _meta_row("Description:", "")
        for lbl in (self._type_label, self._author_label, self._number_label,
                    self._res_label, self._size_label, self._tags_label,
                    self._desc_label):
            meta_layout.addWidget(lbl)

        self._compat_label = QLabel()
        self._compat_label.setWordWrap(True)
        look.text(self._compat_label, "warning", 11)
        self._compat_label.hide()
        meta_layout.addWidget(self._compat_label)

        # Color palette swatches row
        self._colors_row = QWidget()
        cr_layout = QHBoxLayout(self._colors_row)
        cr_layout.setContentsMargins(0, 2, 0, 2)
        cr_layout.setSpacing(4)
        cr_lbl = QLabel("<b>Colors:</b>")
        look.text(cr_lbl, "plain", 12)
        cr_layout.addWidget(cr_lbl)
        self._swatches: list[QPushButton] = []
        for _ in range(6):
            swatch = QPushButton()
            swatch.setFixedSize(look.grown(22), look.grown(22))
            swatch.setFlat(True)
            swatch.setCursor(Qt.CursorShape.PointingHandCursor)
            self._swatches.append(swatch)
            cr_layout.addWidget(swatch)
        cr_layout.addSpacing(4)
        self._export_btn = QPushButton("Export")
        self._export_btn.setMinimumHeight(22)
        self._export_btn.setFixedWidth(look.grown(54))
        self._export_btn.setFont(look.font(10))
        self._export_btn.clicked.connect(self._export_palette)
        cr_layout.addWidget(self._export_btn)
        cr_layout.addStretch()
        self._colors_row.hide()
        meta_layout.addWidget(self._colors_row)

        self._options = OptionsPanel(self._position)
        self._options.changed.connect(self._on_options_changed)
        layout.addWidget(self._options)
        layout.addWidget(meta_frame)

        self._np_widget = self._build_now_playing_widget()
        layout.addWidget(self._np_widget)

        layout.addStretch()
        self._details_layout = layout
        layout = outer

        # Preview button
        self._preview_btn = QPushButton("▶ Preview")
        self._preview_btn.setMinimumHeight(30)
        self._preview_btn.setEnabled(False)
        self._preview_btn.clicked.connect(self._on_preview_clicked)
        small_buttons = QHBoxLayout()
        small_buttons.addWidget(self._preview_btn)
        layout.addLayout(small_buttons)

        # Separator
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(sep)

        # Monitor selector
        monitor_row = QHBoxLayout()
        monitor_row.addWidget(QLabel("Monitor:"))
        self._monitor_combo = MonitorCombo()
        self._monitor_combo.setMinimumHeight(28)
        self._monitor_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._monitor_combo.chosen.connect(self._on_monitor_changed)
        monitor_row.addWidget(self._monitor_combo, 1)
        self._monitor_res_label = QLabel()
        look.text(self._monitor_res_label, "muted", 11)
        monitor_row.addWidget(self._monitor_res_label)
        self._arrange_btn = QPushButton("Arrange")
        self._arrange_btn.setMinimumHeight(28)
        self._arrange_btn.setToolTip("Show a wallpaper on several monitors, or copy and swap what they show")
        self._arrange_menu = QMenu(self._arrange_btn)
        self._arrange_menu.aboutToShow.connect(self._fill_arrange_menu)
        self._arrange_btn.setMenu(self._arrange_menu)
        self._arrange_btn.hide()
        monitor_row.addWidget(self._arrange_btn)
        layout.addLayout(monitor_row)

        # Action buttons
        self._apply_btn = QPushButton("Set as Wallpaper")
        self._apply_btn.setMinimumHeight(34)
        self._apply_btn.clicked.connect(self._on_apply)
        row = QHBoxLayout()
        row.addWidget(self._apply_btn, 1)
        row.addWidget(self._new_previous_button("Previous"))
        layout.addLayout(row)

        self._download_btn = QPushButton("Download to Library")
        self._download_btn.setMinimumHeight(30)
        self._download_btn.hide()
        self._download_btn.clicked.connect(self._on_download)
        layout.addWidget(self._download_btn)

        self._open_btn = QPushButton("Open in File Manager")
        self._open_btn.setMinimumHeight(30)
        self._open_btn.hide()
        self._open_btn.clicked.connect(self._on_open_folder)
        small_buttons.addWidget(self._open_btn)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def show_wallpaper(self, info: WallpaperInfo) -> None:
        """Populate the panel with metadata from *info*.

        Args:
            info: The selected :class:`~mural.gui.wallpaper_card.WallpaperInfo`.
        """
        self._current_info = info
        self._show_page(1)
        self.stop_preview()

        # Metadata labels
        self._name_label.setText(info.name or "Untitled")
        _set_meta(self._type_label, "Type:", info.type.capitalize())
        _set_meta(self._author_label, "Creator:", info.author or "not saved in the wallpaper")
        number = workshop_id(info.path)
        _set_meta(self._number_label, "Workshop number:", number)
        self._number_label.setVisible(bool(number))
        _set_meta(self._res_label, "Resolution:", info.resolution or "—")
        _set_meta(self._size_label, "Size:", _fmt_size(info.file_size) if info.file_size else "—")
        _set_meta(self._rating_label, "Age rating:", "" if info.source == "platform" else _rating_text(info))
        _set_meta(self._tags_label, "Tags:", ", ".join(info.tags) if info.tags else "—")
        desc = info.description
        if len(desc) > 280:
            desc = desc[:280].rstrip() + "…"
        _set_meta(self._desc_label, "Description:", desc)

        if info.compatibility_warning:
            self._compat_label.setText("⚠ " + info.compatibility_warning)
            self._compat_label.show()
        else:
            self._compat_label.hide()

        # Show/hide action buttons based on source
        is_platform = info.source == "platform"
        self._download_btn.setVisible(is_platform)
        self._open_btn.setVisible(not is_platform)
        self._apply_btn.setEnabled(True)
        self._preview_btn.setEnabled(True)

        self._refresh_monitor_list()

        # Extract color palette in background; hide stale swatches immediately.
        self._current_palette = []
        self._colors_row.hide()
        if info.thumbnail_path and Path(info.thumbnail_path).exists():
            self._start_palette_extraction(info.thumbnail_path)

        self._load_options()

    def show_new_picture(self, info: WallpaperInfo) -> None:
        """Show the new picture of a wallpaper if it's the current one."""
        if info is self._current_info:
            self._show_picture()
            self._start_palette_extraction(info.thumbnail_path)

    def forget(self, path: str) -> None:
        """Show nothing instead of a wallpaper that is gone."""
        if self._current_info is not None and self._current_info.path == path:
            self.show_map()

    def refresh_rating(self) -> None:
        """Show the age rating of the current wallpaper as it is now."""
        info = self._current_info
        if info is not None and info.source != "platform":
            _set_meta(self._rating_label, "Age rating:", _rating_text(info))

    def _new_previous_button(self, text: str = "Previous Wallpaper") -> QPushButton:
        button = QPushButton(text)
        button.setAccessibleName("Previous Wallpaper")
        button.setMinimumHeight(34)
        button.setEnabled(False)
        button.clicked.connect(lambda: self.previous_wanted.emit(self._monitor_combo.monitor()))
        self._previous_btns.append(button)
        return button

    def show_earlier(self, earlier: dict[str, str]) -> None:
        """Offer to go back on the chosen monitor. *earlier* is what each one showed before."""
        self._earlier = earlier
        monitor = self._monitor_combo.monitor()
        path = earlier.get(monitor, "")
        tip = (
            f"Go back to “{title_of(path)}” on {called(monitor)}" if path
            else f"{called(monitor)} has shown nothing else yet" if monitor else ""
        )
        for button in self._previous_btns:
            button.setEnabled(bool(path))
            button.setToolTip(tip)

    def refresh_monitors(self) -> None:
        """Re-query the Core Service for the current monitor list."""
        self._refresh_monitor_list()

    def set_core_proxy(self, proxy: Any) -> None:
        """Update the Core Service proxy reference.

        Args:
            proxy: A live dasbus proxy for ``com.mural.Core``.
        """
        self._core = proxy
        self._refresh_monitor_list()
        if proxy is not None:
            self._np_timer.start()
            self._refresh_now_playing()
        else:
            self._np_timer.stop()
            self._np_widget.hide()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _build_now_playing_widget(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 6, 0, 0)
        v.setSpacing(4)

        header = QHBoxLayout()
        icon = QLabel("♪")
        look.text(icon, "muted")
        header.addWidget(icon)
        lbl = QLabel("Now Playing")
        look.text(lbl, "muted", 11, bold=True)
        header.addWidget(lbl)
        header.addStretch()
        v.addLayout(header)

        content = QHBoxLayout()
        content.setSpacing(8)
        self._np_art_label = QLabel()
        self._np_art_label.setFixedSize(look.grown(40), look.grown(40))
        self._np_art_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        look.text(self._np_art_label, "muted", 18)
        self._np_art_label.setText("♪")
        content.addWidget(self._np_art_label)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        self._np_title_label = QLabel()
        look.text(self._np_title_label, "plain", 12, bold=True)
        self._np_title_label.setWordWrap(True)
        text_col.addWidget(self._np_title_label)
        self._np_artist_label = QLabel()
        look.text(self._np_artist_label, "muted", 11)
        self._np_artist_label.setWordWrap(True)
        text_col.addWidget(self._np_artist_label)
        content.addLayout(text_col, 1)
        v.addLayout(content)

        w.hide()
        return w

    def _refresh_now_playing(self) -> None:
        """Poll the Core Service for MPRIS media and update the Now Playing widget."""
        from mural.gui.settings_tab import _load_settings
        if not _load_settings().get("show_now_playing", True):
            self._np_widget.hide()
            return
        if not self._core:
            self._np_widget.hide()
            return
        try:
            json_str = str(self._core.GetNowPlaying())
        except Exception:
            self._np_widget.hide()
            return
        if not json_str:
            self._np_widget.hide()
            return
        import json as _json
        try:
            media = _json.loads(json_str)
        except Exception:
            self._np_widget.hide()
            return

        self._np_title_label.setText(media.get("title") or "Unknown Track")
        self._np_artist_label.setText(media.get("artist") or "")

        art_url = media.get("art_url", "")
        if art_url and art_url.startswith("file://"):
            px = QPixmap(art_url[7:])
            if not px.isNull():
                self._np_art_label.setPixmap(
                    px.scaled(40, 40, Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
                )
                self._np_art_label.setText("")
            else:
                self._np_art_label.setPixmap(QPixmap())
                self._np_art_label.setText("♪")
        else:
            self._np_art_label.setPixmap(QPixmap())
            self._np_art_label.setText("♪")

        self._np_widget.show()

    # ------------------------------------------------------------------
    # The map of the monitors
    # ------------------------------------------------------------------

    def _show_page(self, page: int) -> None:
        """0 is the map, 1 the details of a wallpaper. What is playing is on both."""
        self._want_pictures("map" if page else "details", [])
        layout = self._details_layout if page else self._map_layout
        if layout.indexOf(self._np_widget) < 0:
            layout.insertWidget(layout.count() - 1, self._np_widget)
        self._pages.setCurrentIndex(page)
        self._watch_map()

    def show_map(self) -> None:
        """Show what is on each monitor instead of a wallpaper's details."""
        had_focus = self.isAncestorOf(QApplication.focusWidget()) if QApplication.focusWidget() else False
        if self._current_info is not None:
            self._options.flush()
        self.stop_preview()
        self._current_info = None
        self._current_palette = []
        self._show_page(0)
        self.refresh_map()
        if had_focus and (tile := self._map.tiles.get(self.selected_monitor())):
            tile.setFocus(Qt.FocusReason.OtherFocusReason)
        self.left_details.emit()

    def _watch_map(self) -> None:
        if self.isVisible() and self._pages.currentIndex() == 0:
            self._map_timer.start()
        else:
            self._map_timer.stop()

    def showEvent(self, event) -> None:  # type: ignore[override]  # noqa: N802
        super().showEvent(event)
        self._watch_map()
        self._show_picture()
        self.refresh_map()

    def hideEvent(self, event) -> None:  # type: ignore[override]  # noqa: N802
        super().hideEvent(event)
        self._watch_map()
        self._want_pictures("map", [])
        self._want_pictures("details", [])

    def refresh_map(self) -> None:
        """Ask what is on each monitor, if the map is what can be seen."""
        if self._pages.currentIndex() != 0:
            return
        try:
            status = _read_status(self._core) if self._core else None
            showing = _showing(status, self._core) if status is not None else None
        except Exception:
            logger.debug("Could not ask what the monitors show", exc_info=True)
            showing = None
        if showing is None:
            # Where they are is known without the helper.
            self._map.tell({monitor: Showing() for monitor in monitors.layout().monitors})
            self._map_note.setText("Mural's helper isn't running, so nobody knows what is on the monitors.")
            return
        if self._is_across():
            whole = monitors.layout().together().size()
            showing = {
                monitor: replace(now, across=whole, options_of=self._options_of(monitor))
                for monitor, now in showing.items()
            }
        self._map.tell(showing, self.selected_monitor())
        self._want_pictures("map", self._map.wanted() if self.isVisible() else [])
        if set(showing) != set(self._monitor_combo.monitors()):
            self._refresh_monitor_list()
        here = self.selected_monitor()
        if here and not showing.get(here, Showing()).wallpaper:
            self._map_note.setText(f"Double-click a wallpaper in the library to show it on {called(here)}.")
        else:
            self._map_note.setText(
                "Click a monitor to change the options of its wallpaper, or double-click another wallpaper in the "
                f"library to show it on {called(here)}." if here else "There are no monitors.")

    def _on_monitor_clicked(self, monitor: str) -> None:
        """Choose *monitor*, and open the options of what it shows."""
        self.select_monitor(monitor)
        self.refresh_map()
        try:
            wallpaper = str(self._core.GetCurrentWallpaper(monitor) or "") if self._core else ""
        except Exception:
            logger.debug("Could not ask what %s shows", monitor, exc_info=True)
            return
        if wallpaper and not Path(wallpaper).exists():
            self._map_note.setText(f"The wallpaper on {called(monitor)} isn't installed any more.")
        elif wallpaper:
            self.wallpaper_wanted.emit(wallpaper)

    def stop_preview(self) -> None:
        """Close the preview window, if there is one."""
        run, self._preview_run = self._preview_run, None
        if run:
            run.stop()
        self._show_preview_button()

    def _show_preview_button(self) -> None:
        self._preview_btn.setText("■ Stop" if self._preview_run else "▶ Preview")

    def _on_preview_clicked(self) -> None:
        """Show the selected wallpaper in a window, or close that window."""
        if self._preview_run:
            self.stop_preview()
            return
        if not self._current_info:
            return
        from mural.backend.discovery import find_lwe_binary
        binary = find_lwe_binary()
        if not binary:
            QMessageBox.warning(self, "Engine Missing", ENGINE_MISSING)
            return
        window = ["--window", "0x0x1280x720"]
        if "--window-title" in self._engine.get("options", ()):
            window.append(f"--window-title={self._current_info.name or 'Untitled'}")
        try:
            run = PreviewRun([str(binary), *window, *self._preview_arguments()])
        except OSError as exc:
            QMessageBox.critical(self, "Preview Error", str(exc))
            return
        self._preview_run = run
        run.ended.connect(self._on_preview_ended)
        self._show_preview_button()

    def _on_preview_ended(self) -> None:
        # The one before may only be heard of after the next has started.
        if self.sender() is self._preview_run:
            self._preview_run = None
            self._show_preview_button()

    def _preview_arguments(self) -> list[str]:
        """The wallpaper, with the options chosen for this monitor."""
        path = self._current_info.path
        project = resolve(path)
        chosen = options.load(path, self.selected_monitor())
        properties = {**project.properties, **chosen.properties}
        display = {**project.display, **chosen.display}
        return [
            *(("--display", json.dumps(display)) if display and "--display" in self._engine.get("options", ()) else ()),
            *(word for key, value in properties.items() for word in ("--set-property", f"{key}={value}")),
            project.path,
        ]

    def _refresh_monitor_list(self) -> None:
        """Offer the monitors the Core Service knows."""
        before = self.selected_monitor()
        known: list[str] = []
        if self._core:
            try:
                known = list(map(str, self._core.GetMonitors()))
            except Exception:
                logger.debug("Could not ask for the monitors", exc_info=True)
        self._monitor_combo.set_monitors(known)
        self._arrange_btn.setVisible(len(known) > 1)
        self._refresh_monitor_res()
        if self.selected_monitor() != before:
            self._load_options()

    def _refresh_monitor_res(self) -> None:
        """Show the pixel resolution of the currently selected monitor."""
        rect = monitors.layout().monitors.get(self.selected_monitor())
        self._monitor_res_label.setText(f"{rect.width()}×{rect.height()}" if rect else "")

    # ------------------------------------------------------------------
    # Options
    # ------------------------------------------------------------------

    def selected_monitor(self) -> str:
        """The monitor chosen here, or an empty text if there is none."""
        return self._monitor_combo.monitor()

    def known_monitors(self) -> list[str]:
        return self._monitor_combo.monitors()

    def select_monitor(self, monitor: str) -> None:
        """Choose *monitor*, if it's connected."""
        self._monitor_combo.choose(monitor)

    def set_engine(self, engine: dict[str, Any]) -> None:
        """Only offer what the engine in use can do."""
        if engine != self._engine:
            self._engine = engine
            self._options.set_engine(engine)

    def _on_monitor_changed(self, _name: str) -> None:
        self.show_earlier(self._earlier)
        self._refresh_monitor_res()
        self._load_options()

    def _load_options(self) -> None:
        """Show the options of this wallpaper on the chosen monitor."""
        info = self._current_info
        if info is None:
            return
        available = info.source != "platform" or Path(info.path).exists()
        self._options.setVisible(available)
        self._picture_shown = None
        if not available:
            self._show_picture()
            self._position.set_editable(False)
            return
        self._options.show_wallpaper(info.path, info.type.lower(), self.selected_monitor())
        self._options.set_engine(self._engine)
        self.refresh_size()
        self._show_picture()

    def _show_picture(self) -> None:
        """Show the wallpaper as it really looks, and until that's possible its creator's preview."""
        self._picture_timer.stop()
        info, monitor = self._current_info, self.selected_monitor()
        if info is None or self._pages.currentIndex() == 0:
            self._want_pictures("details", [])
            return
        if not Path(info.path).exists():  # in the Workshop
            self._show_file(info.thumbnail_path, False)
            self._want_pictures("details", [])
            return
        screen = self._screen_size(monitor)
        wanted = real_picture.wanted(
            info.path, (screen.width(), screen.height()), options.load(info.path, self._options_of(monitor)).properties)
        found = real_picture.find(wanted, similar=True)
        if found is not None:
            self._real_sizes[info.path] = QSize(*found.size)
            self._show_file(found.file, True)
            self.refresh_size()
        else:
            self._real_sizes.pop(info.path, None)
            self._show_file(thumbnail_gen.preview_of(info.path), False)
        self._want_pictures("details", [wanted] if self.isVisible() else [])

    def _show_file(self, file: str | Path | None, is_real: bool) -> None:
        file = Path(file) if file else None
        if self._picture_shown == (file, is_real):
            return
        self._picture_shown = file, is_real
        if is_real:
            self._position.show_image(placed.read(file))
        else:
            self._position.show_preview(file)

    def _want_pictures(self, who: str, wanted: list[real_picture.Wanted]) -> None:
        if self.pictures is not None:
            self.pictures.want_real(who, wanted)

    def on_picture_made(self, _what: object) -> None:
        """A picture somebody waited for is there."""
        self._show_picture()
        self.refresh_map()

    @staticmethod
    def _is_across() -> bool:
        """Whether one wallpaper goes across all monitors."""
        from mural.gui.settings_tab import _load_settings

        return len(monitors.layout().monitors) > 1 and bool(_load_settings().get("screen_span", False))

    def _options_of(self, monitor: str) -> str:
        """The monitor whose options count: a wallpaper across all has those of the first."""
        first = QApplication.primaryScreen()
        return normalize_monitor_name(first.name()) if first and self._is_across() else monitor

    def _screen_size(self, monitor: str) -> QSize:
        """What a wallpaper on *monitor* has to fill."""
        return monitors.layout().together().size() if self._is_across() else monitors.layout().pixels(monitor)

    def refresh_size(self) -> None:
        """Ask how large the wallpaper and its monitor are."""
        info, monitor = self._current_info, self.selected_monitor()
        if info is None:
            return
        if self._core and monitor:
            try:
                if self._core.GetCurrentWallpaper(monitor) == info.path:
                    size = list(self._core.GetPictureSize(monitor))
                    if len(size) == 2:
                        self._picture_sizes[info.path] = QSize(*size)
            except Exception:
                logger.debug("Could not ask for the wallpaper's size", exc_info=True)
        self._position.set_sizes(
            self._real_sizes.get(info.path) or self._picture_sizes.get(info.path) or _size(info.resolution)
            or QSize(1920, 1080),
            self._screen_size(monitor),
        )

    def _on_options_changed(self, monitor: str, path: str) -> None:
        """Options were saved. Show them if the wallpaper is on that monitor."""
        self.options_changed.emit(path)
        self._picture_timer.start()
        if not self._core or not monitor:
            return
        try:
            self._core.ApplyOptions(monitor, path)
        except Exception:
            logger.warning("Could not apply the options", exc_info=True)

    # ------------------------------------------------------------------
    # Palette helpers
    # ------------------------------------------------------------------

    def _start_palette_extraction(self, image_path: str) -> None:
        self._palette_gen += 1
        gen = self._palette_gen
        worker = _PaletteWorker(image_path)
        worker.palette_ready.connect(
            lambda colors, g=gen: self._on_palette_ready(colors, g)
        )
        worker.finished.connect(worker.deleteLater)
        worker.start()
        self._active_worker = worker

    def _on_palette_ready(self, colors: list[str], gen: int) -> None:
        if gen != self._palette_gen:
            return  # stale result from a previously selected wallpaper
        self._update_swatches(colors)

    def _update_swatches(self, colors: list[str]) -> None:
        if not colors:
            self._colors_row.hide()
            self._current_palette = []
            return
        self._current_palette = colors
        for i, btn in enumerate(self._swatches):
            if i < len(colors):
                hex_c = colors[i]
                btn.setStyleSheet(
                    f"background-color: {hex_c};"
                    "border: 1px solid palette(mid);"
                    "border-radius: 3px;"
                )
                btn.setToolTip(hex_c)
                btn.setAccessibleName(f"Copy the colour {hex_c}")
                old_fn = getattr(btn, "_swatch_fn", None)
                if old_fn is not None:
                    try:
                        btn.clicked.disconnect(old_fn)
                    except RuntimeError:
                        pass

                def fn(_checked: bool = False, c: str = hex_c) -> None:
                    self._copy_swatch(c)

                btn._swatch_fn = fn
                btn.clicked.connect(fn)
                btn.show()
            else:
                btn.hide()
        self._colors_row.show()

    def _copy_swatch(self, hex_color: str) -> None:
        QApplication.clipboard().setText(hex_color)
        QToolTip.showText(QCursor.pos(), f"Copied {hex_color}", self)

    def _export_palette(self) -> None:
        if not self._current_palette or not self._current_info:
            return
        QApplication.clipboard().setText("\n".join(self._current_palette))
        self._export_btn.setText("✓ Copied")
        QTimer.singleShot(1500, lambda: self._export_btn.setText("Export"))

    def _on_apply(self) -> None:
        """Apply the current wallpaper to the selected monitor via D-Bus."""
        if not self._can_apply():
            return
        monitor, path = self.selected_monitor(), self._current_info.path
        self._options.flush()
        scaling = self._options.display()["scaling"]
        self._apply(lambda: self._core.SetWallpaper(monitor, path, scaling), path)

    def _can_apply(self) -> bool:
        """Whether there is a wallpaper and a monitor; says what's missing."""
        if not self._current_info:
            return False

        if not self.selected_monitor():
            QMessageBox.warning(self, "No Monitor", "No monitor selected.")
            return False

        if self._current_info.source == "platform" and not Path(self._current_info.path).exists():
            QMessageBox.information(
                self,
                "Download First",
                "Download this wallpaper to your library before applying it.",
            )
            return False

        if not self._core:
            QMessageBox.warning(
                self,
                "Service Unavailable",
                "The Mural Core Service is not running.\n"
                "Start it with: systemctl --user start mural-core.service",
            )
            return False
        return True

    def _apply(self, change: Callable[[], bool], path: str) -> None:
        """Do *change*, behind a fade if there would be a gap, and say if it failed."""
        self.stop_preview()

        from mural.gui.settings_tab import _load_settings as _ls
        _st = _ls()
        fade_enabled = bool(_st.get("fade_transition", True))
        fade_ms = int(_st.get("fade_duration_ms", 400))
        # The fade to black hides a gap. Without a gap it would only add one.
        if fade_enabled and self._switches_live():
            fade_enabled = False

        def _do_set() -> None:
            try:
                if not change():
                    self.say_not_applied(path)
            except Exception as exc:
                QMessageBox.critical(self, "D-Bus Error", str(exc))

        if fade_enabled:
            self._fade_overlay.do_transition(duration_ms=fade_ms, on_peak=_do_set)
        else:
            _do_set()
        self.applied.emit()

    def say_not_applied(self, path: str) -> None:
        """Say why the wallpaper at *path* couldn't be shown."""
        why = "Mural couldn't show this wallpaper."
        if not Path(path).exists():
            why = "This wallpaper was deleted or moved."
        else:
            try:
                if _engine_missing(json.loads(_read_status(self._core).get("engine", "{}"))):
                    why = ENGINE_MISSING
            except Exception:
                logger.debug("Could not read the service's status", exc_info=True)
        QMessageBox.warning(self, "Apply Failed", why)

    def _fill_arrange_menu(self) -> None:
        """Offer what can be done with the chosen monitor and each other one."""
        menu, here = self._arrange_menu, self.selected_monitor()
        menu.clear()
        several = menu.addAction("Show This Wallpaper on Several Monitors…")
        several.setEnabled(self._current_info is not None)
        several.triggered.connect(self._on_several_monitors)
        try:
            used = {m: bool(self._core.GetCurrentWallpaper(m)) for m in self._monitor_combo.monitors()}
        except Exception:
            logger.warning("Could not ask what the monitors show", exc_info=True)
            return
        for other in self._monitor_combo.monitors():
            if other == here:
                continue
            menu.addSeparator()
            for text, able, change in (
                (f"Copy {called(here)} to {called(other)}", used[here], lambda o=other: self._core.CopyMonitor(here, o)),
                (f"Copy {called(other)} to {called(here)}", used[other], lambda o=other: self._core.CopyMonitor(o, here)),
                (f"Swap {called(here)} and {called(other)}", used[here] or used[other],
                 lambda o=other: self._core.SwapMonitors(here, o)),
            ):
                action = menu.addAction(text)
                action.setEnabled(able)
                action.triggered.connect(lambda _=False, c=change: self._arrange(c))

    def _arrange(self, change: Callable[[], bool]) -> None:
        """Copy or swap, and show the options as they are afterwards."""
        self._options.flush()

        def _change() -> bool:
            ok = change()
            self._load_options()
            return ok

        self._apply(_change, "")

    def _on_several_monitors(self) -> None:
        """Ask where to show the current wallpaper, and show it there."""
        if not self._can_apply():
            return
        self._options.flush()
        info, here = self._current_info, self.selected_monitor()
        by_default = resolve(info.path).display.get("flip-x", False)
        dialog = MonitorsDialog(
            info.name,
            {m: options.load(info.path, m).display.get("flip-x", by_default) for m in self._monitor_combo.monitors()},
            here, self,
        )
        if dialog.exec() != MonitorsDialog.DialogCode.Accepted:
            return
        chosen = dialog.chosen()
        try:
            for monitor, flip in chosen.items():
                before = options.load(info.path, monitor)
                new = options.load(info.path, here if dialog.same_options.isChecked() else monitor)
                new.display.pop("flip-x", None)
                if flip != by_default:
                    new.display["flip-x"] = flip
                if new != before:
                    options.save(info.path, monitor, new)
        except OSError as exc:
            QMessageBox.warning(self, "Not Saved", f"Mural couldn't save the options:\n{exc}")
            return
        self._load_options()
        self.options_changed.emit(info.path)
        self._apply(lambda: self._core.SetWallpaperOn(list(chosen), info.path), info.path)

    def _switches_live(self) -> bool:
        """Whether the running engine changes wallpapers without a gap."""
        try:
            value = self._core.GetStatus().get("switches_live", False)
            return bool(value.unpack() if hasattr(value, "unpack") else value)
        except Exception:
            return False

    def _on_download(self) -> None:
        """Let the Community tab download it."""
        if self._current_info and self._platform_tab:
            self._platform_tab.download_selected(self._current_info)

    def _on_open_folder(self) -> None:
        """Open the wallpaper's parent directory in the system file manager."""
        if not self._current_info:
            return
        path = Path(self._current_info.path)
        folder = path.parent if path.is_file() else path
        try:
            subprocess.Popen(["xdg-open", str(folder)])
        except FileNotFoundError:
            QMessageBox.information(self, "Not Available",
                                    "xdg-open not found — open the folder manually.")


# ---------------------------------------------------------------------------
# Helper functions for metadata rows
# ---------------------------------------------------------------------------

def _meta_row(key: str, value: str) -> QLabel:
    """Return a styled metadata label showing ``key value``."""
    lbl = QLabel()
    lbl.setWordWrap(True)
    look.text(lbl, "plain", 12)
    _set_meta(lbl, key, value)
    return lbl


def _rating_text(info: WallpaperInfo) -> str:
    return f"{info.rating} ({info.rating_source})" if info.rating_source else info.rating


def _set_meta(label: QLabel, key: str, value: str) -> None:
    if value:
        label.setText(f"<b>{key}</b> {escape(value)}")  # it can be from anybody
        label.show()
    else:
        label.hide()


def _size(resolution: str) -> QSize | None:
    """The size in a text like ``"3840x2160"``."""
    try:
        width, height = (int(part) for part in resolution.lower().split("x"))
    except ValueError:
        return None
    return QSize(width, height)


def _read_status(core: Any) -> dict[str, Any]:
    """What the Core Service says about itself, as ordinary values."""
    return {
        key: value.unpack() if hasattr(value, "unpack") else value
        for key, value in core.GetStatus().items()
    }


def _engine_missing(about: dict[str, Any]) -> bool:
    """Whether the service has no engine, or its program is gone. *about* is what it said about it."""
    return not about.get("path") or not discovery.is_program(Path(about["path"]))


def _fmt_size(size_bytes: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size_bytes < 1024:
            return f"{size_bytes:.0f} {unit}"
        size_bytes //= 1024
    return f"{size_bytes:.0f} GB"


def _showing(status: dict[str, Any], core: Any) -> dict[str, Showing]:
    """What each monitor shows, from the service's *status*."""
    said = status.get("shown")
    if said is None:  # a helper that was started before an update
        shown = {str(m): {"wallpaper": str(core.GetCurrentWallpaper(m) or "")} for m in core.GetMonitors()}
    else:
        shown = json.loads(said)
    state = (
        pausing.sentence(status) if status.get("paused")
        else "" if status.get("running", True)
        else "Not running"
    )
    return {
        monitor: Showing(
            now["wallpaper"], now.get("playlist", ""),
            "" if not now["wallpaper"] else state if now.get("enabled", True) else "Turned off in Settings",
        )
        for monitor, now in shown.items()
    }


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):
    """The Mural main application window.

    Owns the tab bar, left content stack, and right preview panel.
    Wires signals between tabs and the Core Service proxy.

    Args:
        core_proxy: Live dasbus proxy for ``com.mural.Core``, or ``None``
            when the Core Service is unavailable.
        parent: Optional Qt parent widget.
    """

    def __init__(
        self,
        core_proxy: Any | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._core = core_proxy

        from mural import __version__
        self.setWindowTitle(f"Mural {__version__}")
        self._size = WindowSize(self, QSize(_WIN_MIN_W, _WIN_MIN_H))
        screen = QApplication.primaryScreen()
        if screen:
            geo = screen.geometry()
            self.move(
                geo.x() + (geo.width() - self.width()) // 2,
                geo.y() + (geo.height() - self.height()) // 2,
            )

        self._known_monitors: list[str] | None = None
        self._shown_problem = ""
        self._surprised: dict[str, list[str]] = {}  # by monitor, the newest first
        self._leaving = False
        self.tray: QSystemTrayIcon | None = None
        self._welcome: WelcomeGuide | None = None

        self._build_ui()
        self._build_menu()
        self._build_status_bar()
        self._connect_signals()

        # Poll service status every 10 seconds.
        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self._update_status_bar)
        self._status_timer.start(10_000)
        self._update_status_bar()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Custom tab bar
        root.addWidget(self._build_tab_bar())

        self._engine_notice = EngineNotice()
        self._engine_notice.choose.connect(self._choose_engine)
        self._engine_notice.check_again.connect(self._look_for_engine)
        root.addWidget(self._engine_notice)

        # Main splitter: left content | right preview
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setHandleWidth(1)
        self._splitter.setChildrenCollapsible(False)
        root.addWidget(self._splitter, 1)

        # Left: the pages, in the order of _PAGES
        self._stack = QStackedWidget()
        self._splitter.addWidget(self._stack)

        self._library_tab = LibraryTab()
        self._create_tab = CreateTab(
            self._shown_on, lambda rating: rating in self._library_tab.hidden_ratings())
        # The browser asks its server for wallpapers as soon as it exists.
        self._platform_tab = PlatformTab() if community_tab.IS_OPEN else None
        self._community_tab = self._platform_tab or CommunityTab()
        self._playlist_tab = PlaylistTab(core_proxy=self._core)
        self._settings_tab = SettingsTab(core_proxy=self._core)

        for page in (
            self._library_tab, self._create_tab, self._playlist_tab, self._community_tab, self._settings_tab,
        ):
            self._stack.addWidget(page)

        # Right: preview panel
        self._preview = _PreviewPanel(
            core_proxy=self._core,
            platform_tab=self._platform_tab,
        )
        preview_frame = QFrame()
        preview_frame.setFrameShape(QFrame.Shape.NoFrame)
        pf_layout = QVBoxLayout(preview_frame)
        pf_layout.setContentsMargins(0, 0, 0, 0)
        pf_layout.addWidget(self._preview)
        self._splitter.addWidget(preview_frame)

        # Splitter proportions: ~70 / 30
        total = _WIN_MIN_W
        self._splitter.setSizes([int(total * 0.68), int(total * 0.32)])

    def _build_tab_bar(self) -> QWidget:
        bar_widget = QWidget()
        layout = QHBoxLayout(bar_widget)
        layout.setContentsMargins(8, 4, 8, 0)
        layout.setSpacing(0)

        self._tabs = QTabBar()
        self._tabs.setAccessibleName("Pages")
        self._tabs.setDocumentMode(True)
        self._tabs.setDrawBase(False)
        self._tabs.setExpanding(False)
        for label in _PAGES:
            self._tabs.addTab(label.replace("&", ""))
        self._tabs.currentChanged.connect(self._switch_tab)
        layout.addWidget(self._tabs)

        layout.addStretch()

        self._service_status = QLabel()
        layout.addWidget(self._service_status)
        # Only while nothing else than the user holds the wallpapers
        self._resume_btn = QPushButton("Resume")
        self._resume_btn.setToolTip("Let the wallpapers move again")
        self._resume_btn.clicked.connect(self._toggle_pause)
        self._resume_btn.hide()
        layout.addSpacing(8)
        layout.addWidget(self._resume_btn)

        return bar_widget

    def _build_menu(self) -> None:
        menubar = self.menuBar()

        file_menu = menubar.addMenu("&File")
        refresh_action = QAction("&Refresh Library", self)
        refresh_action.setShortcut(QKeySequence("Ctrl+R"))
        refresh_action.triggered.connect(self._library_tab.refresh)
        file_menu.addAction(refresh_action)
        file_menu.addSeparator()
        self.close_action = QAction("&Close Mural", self)
        self.close_action.setShortcut(QKeySequence("Ctrl+Q"))
        self.close_action.setToolTip("The wallpapers keep running")
        self.close_action.triggered.connect(self.leave)
        self.quit_action = QAction("Stop Wallpapers and &Quit", self)
        self.quit_action.triggered.connect(self.stop_and_leave)
        file_menu.addActions([self.close_action, self.quit_action])
        file_menu.setToolTipsVisible(True)

        view_menu = menubar.addMenu("&View")
        for at, label in enumerate(_PAGES):
            action = view_menu.addAction(label)
            action.setShortcut(QKeySequence(f"Ctrl+{at + 1}"))
            action.triggered.connect(lambda _=False, page=at: self._switch_tab(page))

        service_menu = menubar.addMenu("&Wallpapers")
        self.next_action = QAction("&Next Wallpaper", self)
        self.next_action.setEnabled(False)
        self.next_action.triggered.connect(self._next_wallpaper)
        service_menu.addAction(self.next_action)
        self.previous_action = QAction("Pre&vious Wallpaper", self)
        self.previous_action.setShortcut(QKeySequence("Ctrl+Backspace"))
        self.previous_action.setEnabled(False)
        self.previous_action.triggered.connect(lambda: self._previous_wallpaper(""))
        service_menu.addAction(self.previous_action)
        self.surprise_action = QAction("Surprise M&e", self)
        self.surprise_action.setShortcut(QKeySequence("Ctrl+Shift+R"))
        self.surprise_action.triggered.connect(self._surprise)
        service_menu.addAction(self.surprise_action)
        self.pause_action = QAction("&Pause Wallpapers", self)
        self.pause_action.setShortcut(QKeySequence("Ctrl+P"))
        self.pause_action.setEnabled(False)
        self.pause_action.triggered.connect(self._toggle_pause)
        service_menu.addAction(self.pause_action)
        self.stop_action = QAction("S&top Wallpapers", self)
        self.mute_action = QAction("&Mute Wallpapers", self)
        self.icons_action = QAction("&Hide Desktop Icons", self)
        for action, method in (
            (self.stop_action, "SetStopped"), (self.mute_action, "SetMuted"),
            (self.icons_action, "SetIconsHidden"),
        ):
            action.setCheckable(True)
            action.setEnabled(False)
            action.triggered.connect(lambda on, name=method: self._switch(name, on))
            service_menu.addAction(action)
        service_menu.addSeparator()
        start_action = QAction("Start Mural's Helper", self)
        start_action.triggered.connect(self._start_service)
        restart_action = QAction("Restart Mural's Helper", self)
        restart_action.triggered.connect(self._restart_service)
        stop_action = QAction("Stop Mural's Helper", self)
        stop_action.triggered.connect(self._stop_service)
        service_menu.addActions([start_action, restart_action, stop_action])

        help_menu = menubar.addMenu("&Help")
        self.welcome_action = QAction("&Welcome Guide", self)
        self.welcome_action.triggered.connect(self.show_welcome)
        help_menu.addAction(self.welcome_action)
        about_action = QAction("&About Mural", self)
        about_action.triggered.connect(self._show_about)
        help_menu.addAction(about_action)

    def _build_status_bar(self) -> None:
        bar = QStatusBar()
        self.setStatusBar(bar)
        self._status_bar_label = QLabel("Ready")
        bar.addWidget(self._status_bar_label)

    # ------------------------------------------------------------------
    # Signal wiring
    # ------------------------------------------------------------------

    def _connect_signals(self) -> None:
        # Loading takes a moment, and only then it's known whether it worked.
        self._preview.applied.connect(lambda: QTimer.singleShot(2500, self._update_status_bar))
        self._preview.applied.connect(lambda: QTimer.singleShot(2500, self._preview.refresh_size))

        # Both content tabs feed the same preview panel.
        self._library_tab.wallpaper_selected.connect(self._preview.show_wallpaper)
        self._library_tab.ratings_changed.connect(self._preview.refresh_rating)
        self._library_tab.thumbnail_changed.connect(self._preview.show_new_picture)
        self._library_tab.wallpaper_gone.connect(self._preview.forget)
        self._preview.wallpaper_wanted.connect(self._on_wallpaper_wanted)
        self._preview.previous_wanted.connect(self._previous_wallpaper)
        self._preview.left_details.connect(self._library_tab.select_nothing)
        self._library_tab.is_fullscreen = self._something_is_fullscreen
        self._preview.pictures = self._library_tab.thumbnails
        self._library_tab.thumbnails.real_made.connect(self._preview.on_picture_made)
        self._library_tab.thumbnails.progress.connect(self._settings_tab.show_thumbnail_progress)
        self._settings_tab.thumbnails_requested.connect(self._make_missing_thumbnails)
        self._library_tab.ratings_changed.connect(self._playlist_tab.show_ratings)
        self._playlist_tab.installed = self._library_tab.paths
        self._library_tab.library_changed.connect(self._playlist_tab.on_library_changed)
        self._library_tab.ratings_changed.connect(self._playlist_tab.on_library_changed)
        self._library_tab.wallpaper_apply_requested.connect(self._on_quick_apply)
        self._library_tab.surprise_requested.connect(self._surprise)
        if self._platform_tab:
            self._platform_tab.wallpaper_selected.connect(self._preview.show_wallpaper)
            self._platform_tab.wallpaper_apply_requested.connect(self._on_quick_apply)
            # Downloaded → refresh the library.
            self._platform_tab.wallpaper_downloaded.connect(self._on_download_complete)
        else:
            self._community_tab.workshop_wanted.connect(self._library_tab.open_workshop)
            self._community_tab.create_wanted.connect(lambda: self._switch_tab(CREATE))
        self._create_tab.changed.connect(self._on_creations_changed)
        self._create_tab.apply_wanted.connect(self._apply_creation)

        # Right-click "Add to Playlist" in Library → playlist chooser.
        self._library_tab.add_to_playlist_requested.connect(self._on_add_to_playlist)

        # Options saved → refresh the library card indicator.
        self._preview.options_changed.connect(self._library_tab.refresh_card_indicators)

        # Settings saved → propagate to service and preview panel.
        self._settings_tab.settings_saved.connect(self._on_settings_saved)
        self._settings_tab.welcome_requested.connect(self.show_welcome)
        self._settings_tab.backup.about_to_read.connect(self._preview.show_map)
        self._settings_tab.backup.restored.connect(self._read_everything_again)

        # Developer mode toggle: Ctrl+Shift+D
        from PySide6.QtGui import QShortcut
        dev_shortcut = QShortcut(QKeySequence("Ctrl+Shift+D"), self)
        dev_shortcut.activated.connect(self._on_toggle_dev_mode)

    def _on_wallpaper_wanted(self, path: str) -> None:
        """Show the options of a wallpaper that was clicked on the map."""
        info = self._library_tab.select(path)
        if info is not None:
            self._preview.show_wallpaper(info)

    def _something_is_fullscreen(self) -> bool:
        return self._core is not None and bool(_read_status(self._core).get("fullscreen", False))

    def _make_missing_thumbnails(self) -> None:
        if not self._library_tab.make_missing_thumbnails():
            self._settings_tab.show_thumbnail_progress(0, 0)

    def _on_toggle_dev_mode(self) -> None:
        """Toggle the hidden Developer section in Settings."""
        self._settings_tab.toggle_dev_mode()

    # ------------------------------------------------------------------
    # Tab switching
    # ------------------------------------------------------------------

    def _switch_tab(self, index: int) -> None:
        """Switch the left stack to *index* and update tab button states."""
        self._stack.setCurrentIndex(index)
        self._tabs.setCurrentIndex(index)

        if index == CREATE:
            self._create_tab.refresh()
            self._create_tab.editor.set_monitors(self._preview.known_monitors(), self._preview.selected_monitor())
        has_wallpapers = index == LIBRARY or (index == COMMUNITY and self._platform_tab is not None)
        self._splitter.widget(1).setVisible(has_wallpapers)

    # ------------------------------------------------------------------
    # Service menu actions
    # ------------------------------------------------------------------

    def _start_service(self) -> None:
        subprocess.Popen(
            ["systemctl", "--user", "start", "mural-core.service"],
            start_new_session=True,
        )
        QTimer.singleShot(2000, self._update_status_bar)

    def _restart_service(self) -> None:
        subprocess.Popen(
            ["systemctl", "--user", "restart", "mural-core.service"],
            start_new_session=True,
        )
        QTimer.singleShot(2000, self._update_status_bar)

    def _stop_service(self) -> None:
        subprocess.Popen(
            ["systemctl", "--user", "stop", "mural-core.service"],
            start_new_session=True,
        )
        QTimer.singleShot(1000, self._update_status_bar)

    def _show_about(self) -> None:
        from mural import __version__
        QMessageBox.about(
            self,
            "About Mural",
            f"<b>Mural</b> {__version__}<br><br>"
            "Animated wallpaper platform for Linux.<br>"
            "Rendering backend: linux-wallpaperengine by Almamu<br><br>"
            "<a href='https://github.com/ian-vinson/mural'>"
            "github.com/ian-vinson/mural</a><br><br>"
            "Licensed under GPL v3",
        )

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _on_quick_apply(self, info: WallpaperInfo) -> None:
        """Apply *info* immediately to the chosen monitor on double-click."""
        if not self._core:
            return
        try:
            known = list(map(str, self._core.GetMonitors()))
        except Exception:
            return
        if known:
            monitor = self._preview.selected_monitor() or known[0]
            try:
                if not self._core.SetWallpaper(monitor, info.path, options.scaling(info.path, monitor)):
                    self._preview.say_not_applied(info.path)
                    return
                QTimer.singleShot(2500, self._update_status_bar)
                self._preview.refresh_map()
                self.statusBar().showMessage(
                    f"Applied '{info.name}' to {called(monitor)}", 4000
                )
            except Exception as exc:
                self.statusBar().showMessage(f"Apply failed: {exc}", 5000)

    def _on_add_to_playlist(self, infos: list[WallpaperInfo]) -> None:
        """Add *infos* to a playlist; ask which one if there are several."""
        if not self._core:
            self.statusBar().showMessage(
                "Mural's helper isn't running. Start it in the Wallpapers menu.", 5000
            )
            return
        try:
            playlists = json.loads(self._core.GetPlaylists())
        except Exception:
            return

        if not playlists:
            self._switch_tab(PLAYLIST)
            self.statusBar().showMessage(
                "No playlists yet — create one in the Playlist tab first.", 5000
            )
            return
        if len(playlists) == 1:
            self._add_to_playlist(infos, playlists[0])
            return

        menu = QMenu(self)
        for playlist in playlists:
            menu.addAction(playlist["name"].replace("&", "&&")).setData(playlist)
        # Somebody who uses the keyboard looks at what has it, not at the pointer.
        here = QApplication.focusWidget()
        away = here is not None and not here.underMouse()
        chosen = menu.exec(here.mapToGlobal(here.rect().center()) if away else QCursor.pos())
        if chosen:
            self._add_to_playlist(infos, chosen.data())

    def _add_to_playlist(self, infos: list[WallpaperInfo], playlist: dict) -> None:
        try:
            added = self._playlist_tab.add_to_playlist(infos, playlist["id"])
        except Exception as exc:
            logger.error("Can't add to a playlist: %s", exc)
            added = -1
        name, already = playlist["name"], len(infos) - added
        if added < 0:
            text = f"Couldn't add to '{name}'"
        elif len(infos) == 1:
            text = f"Added '{infos[0].name}' to '{name}'" if added else f"'{infos[0].name}' is already in '{name}'"
        else:
            text = f"Added {added} wallpapers to '{name}'" + (f", {already} were already in it" if already else "")
        self.statusBar().showMessage(text, 5000)

    def _shown_on(self, path: str) -> list[str]:
        """The monitors with the wallpaper at *path*, by the names people know."""
        return [called(monitor) for monitor in self._monitors_with(path)]

    def _monitors_with(self, path: str) -> list[str]:
        try:
            return [name for name in self._preview.known_monitors()
                    if self._core and self._core.GetCurrentWallpaper(name) == path]
        except Exception:
            logger.debug("Could not ask what is shown", exc_info=True)
            return []

    def _on_creations_changed(self, path: str) -> None:
        """A creation was saved, added or deleted."""
        self._library_tab.refresh_soon()
        for monitor in self._monitors_with(path) if path else ():
            try:
                self._core.ApplyOptions(monitor, path)
            except Exception:
                logger.warning("Could not show the new look", exc_info=True)

    def _apply_creation(self, path: str, monitor: str) -> None:
        made = creation.find(path)
        if made is None:
            return
        if not self._core:
            self.statusBar().showMessage("Mural's helper isn't running, so it can't be shown.", 5000)
            return
        try:
            shown = self._core.SetWallpaper(monitor, path, options.scaling(path, monitor))
        except Exception as exc:
            self.statusBar().showMessage(f"It couldn't be shown: {exc}", 5000)
            return
        if not shown:
            self._preview.say_not_applied(path)
            return
        QTimer.singleShot(2500, self._update_status_bar)
        self._preview.refresh_map()
        text = f"“{made.name}” is on {called(monitor)}"
        if options.load(path, monitor).display:
            text += ". What you changed for it beside the Library still counts more"
        self.statusBar().showMessage(text, 8000)

    def _on_download_complete(self, local_path: str) -> None:
        """Refresh the library and show a status message after a download."""
        self._library_tab.refresh()
        name = Path(local_path).stem
        self.statusBar().showMessage(f"Downloaded '{name}' to library.", 5000)

    def _read_everything_again(self) -> None:
        """A backup was restored."""
        self._preview.show_map()
        self._library_tab.read_again()
        self._playlist_tab.set_core_proxy(self._core)
        self._settings_tab.read_again()

    def _on_settings_saved(self, settings: dict) -> None:
        """Propagate relevant settings changes to the Core Service."""
        self._library_tab.ask_steam_for_ratings()
        self._preview.refresh_monitors()
        self._update_status_bar()

    def _name_pause_action(self, status: dict) -> None:
        """Offer what pressing it does now."""
        # If something else pauses them too, "Resume" would change nothing one can see.
        others = bool(status.get("paused")) and not pausing.can_resume(status)
        self.pause_action.setEnabled(True)
        self.pause_action.setCheckable(others)
        self.pause_action.setChecked(others and bool(status.get("paused_by_user", False)))
        self.pause_action.setText(
            "Keep Wallpapers &Paused" if others
            else "&Resume Wallpapers" if status.get("paused") else "&Pause Wallpapers"
        )

    def _toggle_pause(self) -> None:
        try:
            self._core.TogglePause()
        except Exception as exc:
            self._status_bar_label.setText(f"Could not pause: {exc}")
        self._update_status_bar()

    def _switch(self, method: str, on: bool) -> None:
        try:
            getattr(self._core, method)(on)
        except Exception as exc:
            self._status_bar_label.setText(f"That didn't work: {exc}")
        self._update_status_bar()

    def _next_wallpaper(self) -> None:
        try:
            if not self._core.NextWallpaper():
                self._tell("There is no other wallpaper to show")
        except Exception as exc:
            self._tell(f"That didn't work: {exc}")

    def _surprise(self) -> None:
        """Set any wallpaper the library shows now on the chosen monitor, but none it had recently."""
        monitor = self._preview.selected_monitor()
        recent = [*self._surprised.get(monitor, []), *history.recent([monitor])]
        shown = {info.path: info for info in self._library_tab.shown()}
        path = wallpapers.surprise(list(shown), recent)
        if not path:
            self._tell("The library shows no other wallpaper to choose from")
            return
        # The helper only notes it once it's on the monitor.
        self._surprised[monitor] = [wallpaper_key(path), *self._surprised.get(monitor, [])][:history.LONGEST]
        self._on_quick_apply(shown[path])

    def _previous_wallpaper(self, monitor: str) -> None:
        """Go back on *monitor*, or where something changed last."""
        try:
            if not self._core.PreviousWallpaper(monitor):
                self._tell("There is no earlier wallpaper")
        except Exception as exc:
            self._tell(f"That didn't work: {exc}")
        self._update_status_bar()

    def _tell(self, message: str) -> None:
        """Say something, beside the tray icon if the window is closed."""
        self.statusBar().showMessage(message, 6000)
        if self.tray and not self.isVisible():
            self.tray.showMessage("Mural", message, app_icon())

    def _show_status(self, status: dict) -> None:
        """Show changes that happened outside this window."""
        self._settings_tab.show_engine_abilities(status)
        self._playlist_tab.show_engine_abilities(status)
        # A service from before an update may not know these.
        for action, key, able in (
            (self.stop_action, "stopped_by_user", "stopped_by_user" in status),
            (self.mute_action, "muted", "muted" in status),
            (self.icons_action, "icons_hidden", bool(status.get("can_hide_icons", False))),
        ):
            action.setEnabled(able)
            action.setChecked(bool(status.get(key, False)))
        if "muted" in status:
            self._settings_tab.show_muted(bool(status["muted"]))

        before = {monitor: now.get("before", "") for monitor, now in json.loads(status.get("shown", "{}")).items()}
        self.previous_action.setEnabled(any(before.values()))
        self._preview.show_earlier(before)

        known = list(status.get("monitors", []))
        if known != self._known_monitors:
            if self._known_monitors is not None:
                self._preview.refresh_monitors()
                self._settings_tab.refresh_monitors()
            self._known_monitors = known

        problem = str(status.get("problem", ""))
        if problem != self._shown_problem:
            self._shown_problem = problem
            self._status_bar_label.setText(problem or "Ready")

    # ------------------------------------------------------------------
    # Welcome guide
    # ------------------------------------------------------------------

    def welcome_if_new(self) -> None:
        """Open the guide if Mural was never used here."""
        if is_new_user():
            self.show_welcome()

    def show_welcome(self) -> None:
        if self._welcome is None:
            self._welcome = guide = WelcomeGuide(self._welcome_checks(), self)
            guide.finished.connect(self._welcome_closed)
        self._welcome.open()

    def _welcome_closed(self) -> None:
        self._welcome.deleteLater()
        self._welcome = None

    def _welcome_checks(self) -> Checks:
        def count() -> int:
            return len(wallpapers.installed([*steam.workshop_folders(), *extra_folders()]))

        return Checks(
            steam=lambda: bool(steam.installations()),
            wallpaper_engine=lambda: discovery.find_assets_path() is not None,
            wallpapers=count,
            engine=self._has_engine,
            helper=self._helper_answers,
            at_login=self._settings_tab.starts_at_login,
            get_steam=lambda: notices.open_link(notices.STEAM_PAGE),
            show_in_store=lambda: notices.open_link(notices.STORE_PAGE),
            open_workshop=self._library_tab.open_workshop,
            add_folder=lambda: self._library_tab.add_folder(self._welcome),
            how_to_install=lambda: notices.open_link(notices.ENGINE_PAGE),
            choose_engine=lambda: self._choose_engine(self._welcome),
            look_for_engine=self._look_for_engine,
            start_helper=self._start_helper,
            start_at_login=self._start_at_login,
            open_library=lambda: self._switch_tab(LIBRARY),
        )

    def _helper_answers(self) -> bool:
        try:
            return bool(_read_status(self._core))
        except Exception:
            return False

    def _has_engine(self) -> bool:
        try:
            return not _engine_missing(json.loads(_read_status(self._core).get("engine", "{}")))
        except Exception:
            return discovery.find_lwe_binary() is not None

    def _start_helper(self) -> None:
        """Start the service like at start-up, and use it."""
        from mural.main import _ensure_service_running
        core = _ensure_service_running(self._welcome or self)
        if core is not None:
            self._use_core(core)

    def _use_core(self, core: Any) -> None:
        self._core = core
        for part in (self._preview, self._playlist_tab, self._settings_tab):
            part.set_core_proxy(core)
        self._update_status_bar()

    def _start_at_login(self) -> None:
        if not self._settings_tab.start_at_login():
            QMessageBox.warning(
                self._welcome or self, "Not Changed",
                "Mural's helper can't be started at login. Was Mural installed with its install script?",
            )

    def _choose_engine(self, parent: QWidget | None = None) -> None:
        problem = self._settings_tab.choose_engine(parent)
        if problem:
            QMessageBox.warning(parent or self, "Not an Engine", problem)
        elif problem is not None:
            self._look_for_engine()

    def _look_for_engine(self) -> None:
        """Let the service look for its engine again, and say so if it's still missing."""
        try:
            self._core.ApplySettings()
        except Exception:
            logger.debug("The service couldn't look for the engine", exc_info=True)
        self._update_status_bar()
        if self._engine_notice.isVisible():
            self._engine_notice.show_missing(True, again=True)

    def _update_status_bar(self) -> None:
        """Poll the Core Service for status and show it."""
        answers = running = False
        paused, can_resume = "", False
        engine = ""
        if self._core:
            try:
                status = _read_status(self._core)
                running = bool(status.get("running", False))
                paused, can_resume = pausing.sentence(status), pausing.can_resume(status)
                about = json.loads(status.get("engine", "{}"))
                discovery.remember_engine(about.get("path", ""))
                self._engine_notice.show_missing(_engine_missing(about))
                self._preview.set_engine(about)
                self._create_tab.editor.set_engine(about)
                engine = f"\nEngine: {about.get('name') or 'unknown'} {about.get('version', '')}"
                answers = True
                self._name_pause_action(status)
                self._show_status(status)
                self._preview.refresh_map()
            except Exception:
                logger.debug("Could not read the service's status", exc_info=True)

        self.next_action.setEnabled(answers)
        if not answers:
            self.previous_action.setEnabled(False)
            self._preview.show_earlier({})
        shown, tone = (
            ("Mural's helper isn't running", "bad") if not answers
            else (paused, "warning") if paused
            else ("Wallpapers running", "good") if running
            else ("No wallpaper is running", "bad")
        )
        self._resume_btn.setVisible(can_resume)
        if self.tray:
            self.tray.setToolTip(f"Mural\n{shown}")
        self._service_status.setText(f"● {shown}")
        look.text(self._service_status, tone, 12)
        self._service_status.setToolTip(engine.strip())

    # ------------------------------------------------------------------
    # Window close
    # ------------------------------------------------------------------

    def changeEvent(self, event) -> None:  # type: ignore[override]  # noqa: N802
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.FontChange):
            # Later, when every control has the new colours.
            QTimer.singleShot(0, self, lambda: look.refresh(self))
        super().changeEvent(event)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        """Hide while there is a tray icon to come back from, unless Mural is being closed."""
        self._preview.stop_preview()
        if self.tray and self.tray.isVisible() and not self._leaving:
            self._create_tab.stop()
            self.hide()
            event.ignore()
        elif self._leaving or QApplication.instance().isSavingSession() or self._create_tab.may_leave():
            self._create_tab.stop()
            event.accept()
        else:
            event.ignore()

    def leave(self) -> None:
        """Close Mural, also its tray icon. The wallpapers are the helper's and stay."""
        if not self._leaving and not self._may_leave():
            return
        self._leaving = True
        self._preview.stop_preview()
        QApplication.quit()

    def _may_leave(self) -> bool:
        """Whether nothing would be lost, or somebody wants that."""
        if self._create_tab.is_editing and not self.isVisible():
            self.show()  # it's about something in there
        if not self._create_tab.may_leave():
            self._switch_tab(CREATE)
            return False
        self._leaving = True
        return True

    def stop_and_leave(self) -> None:
        """Stop the wallpapers until the next login or until somebody starts them, and close Mural."""
        if not self._may_leave():
            return
        try:
            if self._core:
                self._core.SetStopped(True)
        except Exception as exc:
            # Without its helper Mural has no wallpapers to stop.
            if self._helper_answers():
                self._leaving = False
                self._tell(f"The wallpapers couldn't be stopped, so Mural stays open: {exc}")
                return
        self.leave()
