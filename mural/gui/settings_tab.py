# mural/gui/settings_tab.py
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

"""Settings tab — monitor assignments, playback, performance, and autostart.

Sections
--------
Monitors    — per-monitor wallpaper enable/disable and current assignment.
Playback    — FPS cap, audio mute, battery pause, fullscreen detection.
Performance — picture quality of scenes, priority and video decoding.
Autostart   — systemd ``--user enable/disable`` for mural-core.service.

Settings are persisted to ``~/.config/mural/settings.json`` and applied
to the Core Service immediately via D-Bus when Save is clicked.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from PySide6.QtCore import Qt, QSize, QTime, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from mural.backend import quality, transitions
from mural.backend.discovery import find_assets_path, find_lwe_binary
from mural.backend.features import engine_problem
from mural.backend.runner import DECODERS, RENDER_DEBUG_TYPES
from mural.core import login_screen, shortcuts
from mural.gui import look
from mural.gui.backup_box import BackupBox
from mural.gui.automation import AutomationBox, WallpaperChooser, title_of
from mural.gui.monitors import NAME, MonitorDelegate, called
from mural.gui.monitors import layout as layout_of_monitors
from mural.gui.settings_pages import ALSO, SettingsPages
from mural.gui.transition_picker import TransitionPicker, can_show_transitions
from mural.gui.workers import Worker
from mural.utils import hyprland, matugen, openrgb, thumbnail_gen
from mural.utils.tools import ToolError, find

logger = logging.getLogger(__name__)

_POWER_PRESETS = {
    "Gaming":  {
        "fps_limit": 0, "mute_audio": False, "volume": 100, "no_automute": True,
        "disable_particles": False, "fullscreen_pause": True, "quality_profile": "High",
    },
    "Work":    {
        "fps_limit": 30, "mute_audio": False, "volume": 50,
        "disable_particles": False, "fullscreen_pause": True, "quality_profile": "Medium",
    },
    "Battery": {
        "fps_limit": 15, "mute_audio": True, "disable_particles": True,
        "fullscreen_pause": True, "no_audio_processing": True, "quality_profile": "Low",
    },
}

# Shown when the quality settings are none of the profiles.
_CUSTOM_QUALITY = "Custom"

_CONFIG_DIR = Path("~/.config/mural").expanduser()
_SETTINGS_JSON = _CONFIG_DIR / "settings.json"
_SYSTEMD_UNIT = "mural-core.service"

# The settings for how good scenes look: what they are called, their levels and what to know about them.
_QUALITY_CHOICES: dict[str, tuple[str, tuple[tuple[str, str], ...], str]] = {
    "antialiasing": (
        "Anti-aliasing:", (("Off", "none"), ("x2", "x2"), ("x4", "x4"), ("x8", "x8")),
        "Smooth edges in wallpapers with 3D models. x8 rarely looks better than x4 and costs much more.",
    ),
    "texture_resolution": (
        "Texture resolution:", (("Full", "full"), ("Half", "half")),
        "Half needs less graphics memory, but pictures can look blurry.",
    ),
    "post_processing": (
        "Glow:", (("Off", "disabled"), ("Simple", "enabled"), ("Best (HDR)", "ultra")),
        "Light around bright things. HDR is only for wallpapers made for it, and needs more graphics memory.",
    ),
    "reflections": (
        "Reflections:", (("On", "on"), ("Off", "off")), "Water and shiny things that mirror the rest of the wallpaper.",
    ),
}

_SCHEDULE_SLOTS = [
    ("morning",   "Morning",   "06:00"),
    ("afternoon", "Afternoon", "12:00"),
    ("evening",   "Evening",   "18:00"),
    ("night",     "Night",     "22:00"),
]

_DEFAULT_SETTINGS: dict[str, Any] = {
    "fps_limit": 30,
    "mute_audio": False,
    "volume": 80,
    "no_automute": False,
    "no_audio_processing": False,
    "pause_on_battery": True,
    "fullscreen_pause": True,
    "fullscreen_pause_only_active": False,
    "fullscreen_ignore_appids": [],
    "disable_mouse": False,
    "engine_path": "",
    "disable_parallax": False,
    "disable_particles": False,
    "screen_span": False,
    "clamping": "clamp",
    "render_debug": False,
    "render_debug_type": "full",
    **quality.DEFAULTS,
    "autostart": True,
    "steam_ratings": True,
    "playlist_interval_minutes": 0,
    "monitor_assignments": {},
    "pywal_source": "disabled",
    "show_now_playing": True,
    "mpris_to_wallpaper": False,
    "matugen_sync": False,
    "hyprland_sync": False,
    "openrgb_sync": False,
    "openrgb_color_source": "dominant",
    "show_all_tools": False,
    "screensaver_enabled": False,
    "screensaver_timeout_minutes": 5,
    "auto_sddm_update": False,
    "plasma_desktop_integration": True,
    "fade_transition": True,
    "fade_duration_ms": 400,
    "transition_mode": "auto",
    "activity_sync_enabled": False,
    "activity_wallpapers": {},
    "pause_app_list": [],
    "on_app_focused": "keep",
    "on_app_maximized": "keep",
    "on_app_fullscreen": "pause",
    "on_display_sleep": "stop",
    "process_priority": "normal",
    "pause_on_vram_exhausted": False,
    "vram_threshold_mb": 256,
    "video_hwaccel": "auto",
    "time_schedule_enabled": False,
    "time_schedule": [
        {"slot": "morning",   "time": "06:00", "path": ""},
        {"slot": "afternoon", "time": "12:00", "path": ""},
        {"slot": "evening",   "time": "18:00", "path": ""},
        {"slot": "night",     "time": "22:00", "path": ""},
    ],
}


# The pages, in the order they are shown.
GENERAL = "General"
MONITORS = "Monitors"
PAUSING = "Pausing"
PICTURE = "Picture and Speed"
CHANGING = "Changing Wallpapers"
COLOURS = "Colours and Lights"
DESKTOP = "Desktop"
ADVANCED = "Advanced"

_ON_PAGE: dict[str, tuple[str, ...]] = {
    GENERAL: ("autostart", "mute_audio", "volume", "no_automute", "no_audio_processing", "fps_limit",
              "steam_ratings"),
    MONITORS: ("screen_span", "monitor_assignments"),
    PAUSING: (
        "pause_on_battery", "on_display_sleep", "on_app_fullscreen", "fullscreen_pause",
        "fullscreen_pause_only_active", "fullscreen_ignore_appids", "on_app_focused", "on_app_maximized",
        "pause_app_list", "pause_on_vram_exhausted", "vram_threshold_mb",
    ),
    PICTURE: (*quality.DEFAULTS, "disable_particles", "disable_mouse", "disable_parallax", "video_hwaccel",
              "process_priority"),
    CHANGING: (
        "transition", "transition_ms", "transition_pool", "playlist_interval_minutes", "time_schedule_enabled",
        "time_schedule", "activity_sync_enabled", "activity_wallpapers",
    ),
    COLOURS: ("pywal_source", "matugen_sync", "hyprland_sync", "openrgb_sync", "openrgb_color_source",
              "show_all_tools"),
    DESKTOP: (
        "plasma_desktop_integration", "show_now_playing", "mpris_to_wallpaper", "auto_sddm_update",
        "screensaver_enabled", "screensaver_timeout_minutes",
    ),
    ADVANCED: (
        "engine_path", "clamping", "fade_transition", "fade_duration_ms", "transition_mode", "render_debug",
        "render_debug_type",
    ),
}
_PAGE_OF = {key: page for page, keys in _ON_PAGE.items() for key in keys}
_UNSAVED = "You have changes that aren't saved."


def _load_settings() -> dict[str, Any]:
    """Load settings from disk, falling back to defaults for missing keys."""
    if not _SETTINGS_JSON.exists():
        return dict(_DEFAULT_SETTINGS)
    try:
        data = json.loads(_SETTINGS_JSON.read_text(encoding="utf-8"))
        return {**_DEFAULT_SETTINGS, **data}
    except Exception:
        return dict(_DEFAULT_SETTINGS)


def _save_settings(settings: dict[str, Any]) -> None:
    """Persist *settings* to ``~/.config/mural/settings.json``."""
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _SETTINGS_JSON.write_text(
        json.dumps(settings, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _systemctl_user(*args: str) -> bool:
    """Run ``systemctl --user <args>`` and return ``True`` on success."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", *args],
            capture_output=True,
            timeout=10,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _service_is_enabled() -> bool:
    """Return ``True`` if mural-core.service is enabled for autostart."""
    return _systemctl_user("is-enabled", "--quiet", _SYSTEMD_UNIT)


# ---------------------------------------------------------------------------
# Settings tab
# ---------------------------------------------------------------------------

class _LoginWorker(Worker):
    """Changes the login screen, which can take as long as typing a password."""

    done = Signal(str)

    def __init__(self, change: Callable[[], str]) -> None:
        super().__init__()
        self._change = change

    def run(self) -> None:
        try:
            self.done.emit(f"✓ {self._change()}")
        except ToolError as exc:
            self.done.emit(f"⚠ {exc}")
        except Exception as exc:
            logger.exception("The login screen couldn't be changed")
            self.done.emit(f"⚠ The login screen couldn't be changed: {exc}")


class _Tool(NamedTuple):
    """A program that can match the wallpaper."""

    name: str
    box: QGroupBox
    installed: Callable[[], bool]
    is_on: Callable[[], bool]
    setting: str = ""


def _has_openrgb() -> bool:
    # As a Flatpak or AppImage it isn't a program one can find, but it has an entry in the menu or is running.
    return bool(
        find("openrgb") or shortcuts.app_name("org.openrgb.OpenRGB.desktop") or shortcuts.app_name("OpenRGB.desktop")
    ) or openrgb.is_available()


def _form(title: str) -> tuple[QGroupBox, QFormLayout]:
    """A group of settings, one in each row."""
    box = QGroupBox(title)
    form = QFormLayout(box)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
    form.setHorizontalSpacing(16)
    form.setVerticalSpacing(8)
    return box, form


def _note(text: str) -> QLabel:
    """A small explanation below a setting."""
    label = QLabel(text)
    label.setWordWrap(True)
    look.text(label, "muted", 11)
    # In a form it would otherwise be as narrow as its longest word.
    label.setMinimumWidth(420)
    return label


def _row(*widgets: QWidget) -> QHBoxLayout:
    row = QHBoxLayout()
    for widget in widgets:
        row.addWidget(widget)
    row.addStretch()
    return row


def _what_to_do() -> QComboBox:
    """What wallpapers do while something else happens."""
    combo = QComboBox()
    combo.addItem("Keep running", "keep")
    combo.addItem("Pause", "pause")
    combo.addItem("Stop (free memory)", "stop")
    return combo


class SettingsTab(QWidget):
    """Application settings panel.

    Args:
        core_proxy: dasbus proxy for ``com.mural.Core``.  May be ``None``
            when the Core Service is not running; the tab still loads but
            live monitor data is unavailable.
        parent: Optional Qt parent widget.
    """

    settings_saved: Signal = Signal(dict)   # emitted after a successful save
    welcome_requested: Signal = Signal()
    thumbnails_requested: Signal = Signal()

    def __init__(self, core_proxy: Any | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._core = core_proxy
        self._settings = _load_settings()
        self._engine: dict[str, Any] | None = None
        self._missing_widgets: set[QWidget] = set()

        self._build_ui()
        self._populate_from_settings()
        self._refresh_monitors()

        # What the page showed when it was last saved or loaded.
        self._unchanged = self._values()
        self._changed_pages: set[str] = set()
        self._watch = QTimer(self)
        self._watch.setInterval(400)
        self._watch.timeout.connect(self._show_unsaved)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._tool_results: dict[str, tuple[QLabel, str]] = {}
        self._automation = AutomationBox(self._core)
        self.backup = BackupBox(self._core)
        self._dev_section = self._build_developer_section()
        self._dev_section.hide()
        self._pages = SettingsPages()
        for name, groups in (
            (GENERAL, (self._build_autostart_section(), self._build_sound_section(), self._build_frame_rate_section(),
                       self._build_ratings_section(), self.backup)),
            (MONITORS, (self._build_monitors_section(), self._build_profiles_section())),
            (PAUSING, (self._build_power_section(), self._build_other_apps_section(),
                       self._build_app_rules_section(), self._build_memory_section())),
            (PICTURE, (self._build_presets_section(), self._build_quality_section(),
                       self._build_movement_section(), self._build_speed_section())),
            (CHANGING, (self._build_transition_section(), self._build_playlist_section(),
                        self._build_schedule_section(), self._automation, self._build_activities_section())),
            (COLOURS, (*self._build_tools(), self._build_all_tools_section())),
            (DESKTOP, (self._build_icons_section(), self._build_now_playing_section(), self._build_hotkeys_section(),
                       self._build_login_section(), self._build_screensaver_section())),
            (ADVANCED, (self._build_engine_section(), self._build_textures_section(), self._build_older_section(),
                        self._build_library_section(), self._dev_section)),
        ):
            self._pages.add(name, groups)
        outer.addWidget(self._pages, 1)
        # The tools run in the service, and some take a few seconds.
        self._results_timer = QTimer(self)
        self._results_timer.setInterval(1500)
        self._results_timer.timeout.connect(self._show_tool_results)
        self._pages.list.currentRowChanged.connect(self._show_tool_results)

        # Save / Reset bar pinned at the bottom.
        btn_bar = QHBoxLayout()
        btn_bar.setContentsMargins(16, 6, 16, 10)

        self._status_label = QLabel()
        look.text(self._status_label, "muted", 11)
        btn_bar.addWidget(self._status_label)
        btn_bar.addStretch()

        reset_btn = QPushButton("Reset to Defaults")
        reset_btn.clicked.connect(self._reset_to_defaults)
        btn_bar.addWidget(reset_btn)

        save_btn = QPushButton("Save")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._save)
        btn_bar.addWidget(save_btn)

        outer.addLayout(btn_bar)

    # ------------------------------------------------------------------
    # Monitors section
    # ------------------------------------------------------------------

    def _build_monitors_section(self) -> QGroupBox:
        box = QGroupBox("Monitors")
        layout = QVBoxLayout(box)

        self._screen_span_chk = QCheckBox("Span single wallpaper across all monitors")
        layout.addWidget(self._screen_span_chk)
        span_note = QLabel("Uses the primary monitor's wallpaper stretched across all displays")
        look.text(span_note, "muted", 11)
        span_note.setIndent(20)
        layout.addWidget(span_note)

        self._monitor_table = QTableWidget(0, 4)
        self._monitor_table.setAccessibleName("Monitors")
        # Tab leaves the table instead of going round in it; the arrow keys move inside.
        self._monitor_table.setTabKeyNavigation(False)
        self._monitor_table.setHorizontalHeaderLabels(["Output", "Current Wallpaper", "Enabled", "Playlist"])
        self._monitor_table.horizontalHeader().setStretchLastSection(False)
        self._monitor_table.horizontalHeader().setMinimumSectionSize(70)
        self._monitor_table.setColumnWidth(0, look.grown(170))
        self._monitor_table.setItemDelegateForColumn(0, MonitorDelegate(self._monitor_table))
        layout_of_monitors().changed.connect(self._name_monitors)
        self._monitor_table.setColumnWidth(1, 280)
        self._monitor_table.setColumnWidth(2, 70)
        self._monitor_table.setColumnWidth(3, 150)
        self._monitor_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._monitor_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._monitor_table.setAlternatingRowColors(True)
        self._monitor_table.setFixedHeight(look.grown(130))
        layout.addWidget(self._monitor_table)

        detect_btn = QPushButton("Re-detect Monitors")
        detect_btn.setFixedWidth(look.grown(160))
        detect_btn.clicked.connect(self._detect_monitors)
        layout.addWidget(detect_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        return box

    def _build_profiles_section(self) -> QGroupBox:
        box = QGroupBox("Profiles")
        layout = QVBoxLayout(box)
        layout.addWidget(_note("A profile remembers which wallpaper every monitor shows."))

        save_profile_btn = QPushButton("Save current as profile…")
        save_profile_btn.setMinimumHeight(28)
        save_profile_btn.clicked.connect(self._on_save_profile)
        layout.addWidget(save_profile_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        self._profile_list = QListWidget()
        self._profile_list.setAccessibleName("Profiles")
        self._profile_list.setFixedHeight(look.grown(160))
        self._profile_list.setAlternatingRowColors(True)
        self._profile_list.currentItemChanged.connect(self._on_profile_selection_changed)
        self._profile_list.itemDoubleClicked.connect(lambda _item: self._on_load_profile())
        layout.addWidget(self._profile_list)

        self._profile_empty_label = QLabel(
            "No profiles saved yet.\n"
            "Click 'Save current as profile…' to create one."
        )
        self._profile_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        look.text(self._profile_empty_label, "muted", 11)
        self._profile_empty_label.hide()
        layout.addWidget(self._profile_empty_label)

        profile_btn_row = QHBoxLayout()
        self._profile_load_btn = QPushButton("Load")
        self._profile_load_btn.setMinimumHeight(26)
        self._profile_load_btn.setEnabled(False)
        self._profile_load_btn.clicked.connect(self._on_load_profile)
        profile_btn_row.addWidget(self._profile_load_btn)

        self._profile_rename_btn = QPushButton("Rename")
        self._profile_rename_btn.setMinimumHeight(26)
        self._profile_rename_btn.setEnabled(False)
        self._profile_rename_btn.clicked.connect(self._on_rename_profile)
        profile_btn_row.addWidget(self._profile_rename_btn)

        self._profile_delete_btn = QPushButton("Delete")
        self._profile_delete_btn.setMinimumHeight(26)
        self._profile_delete_btn.setEnabled(False)
        self._profile_delete_btn.clicked.connect(self._on_delete_profile)
        profile_btn_row.addWidget(self._profile_delete_btn)

        profile_btn_row.addStretch()
        layout.addLayout(profile_btn_row)

        return box

    def _detect_monitors(self) -> None:
        """Have the Core Service look for monitors again, then show them."""
        if self._core:
            try:
                self._core.DetectMonitors()
            except Exception as exc:
                self._status_label.setText(f"Could not look for monitors: {exc}")
        self._refresh_monitors()

    def _name_monitors(self) -> None:
        """Say where the monitors are now. Changes that aren't saved yet stay."""
        for row in range(self._monitor_table.rowCount()):
            item = self._monitor_table.item(row, 0)
            if item is not None and item.data(NAME):
                item.setText(called(item.data(NAME)))
        self._monitor_table.viewport().update()

    def _refresh_monitors(self) -> None:
        """Query the Core Service for monitor list and populate the table."""
        self._monitor_table.setRowCount(0)

        monitors: list[str] = []
        playlists: list[dict] = []
        if self._core:
            try:
                monitors = list(self._core.GetMonitors())
            except Exception:
                pass
            try:
                playlists = json.loads(self._core.GetPlaylists())
            except Exception:
                pass

        # Build monitor → playlist name map
        mon_to_playlist: dict[str, str] = {}
        for pl in playlists:
            for mon in pl.get("monitor_assignments", []):
                mon_to_playlist[mon] = pl.get("id", "")

        if not monitors:
            self._monitor_table.setRowCount(1)
            placeholder = QTableWidgetItem("No monitors found. Is Mural's helper running?")
            placeholder.setForeground(Qt.GlobalColor.darkGray)
            self._monitor_table.setItem(0, 0, placeholder)
            self._monitor_table.setSpan(0, 0, 1, 4)
            return

        assignments: dict = self._settings.get("monitor_assignments", {})

        for row, name in enumerate(monitors):
            self._monitor_table.insertRow(row)

            # Output name
            item = QTableWidgetItem(called(name))
            item.setData(NAME, name)
            self._monitor_table.setItem(row, 0, item)

            # Current wallpaper
            wallpaper = ""
            if self._core:
                try:
                    wallpaper = self._core.GetCurrentWallpaper(name) or ""
                except Exception:
                    pass
            wp_item = QTableWidgetItem(wallpaper or "(none)")
            wp_item.setToolTip(wallpaper)
            self._monitor_table.setItem(row, 1, wp_item)

            # Enabled checkbox
            enabled = assignments.get(name, {}).get("enabled", True)
            chk = QCheckBox()
            chk.setChecked(enabled)
            chk.setProperty("monitorName", name)
            chk.setAccessibleName(f"{called(name)} enabled")
            chk_widget = QWidget()
            chk_layout = QHBoxLayout(chk_widget)
            chk_layout.addWidget(chk)
            chk_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chk_layout.setContentsMargins(0, 0, 0, 0)
            self._monitor_table.setCellWidget(row, 2, chk_widget)

            # Playlist dropdown
            combo = QComboBox()
            combo.addItem("— None —", "")
            for pl in playlists:
                combo.addItem(pl.get("name", "?"), pl.get("id", ""))
            current_pl_id = mon_to_playlist.get(name, "")
            for idx in range(combo.count()):
                if combo.itemData(idx) == current_pl_id:
                    combo.setCurrentIndex(idx)
                    break
            combo.setProperty("monitorName", name)
            combo.setAccessibleName(f"Playlist on {called(name)}")
            combo.currentIndexChanged.connect(
                lambda _idx, m=name, cb=combo: self._on_monitor_playlist_changed(m, cb)
            )
            self._monitor_table.setCellWidget(row, 3, combo)

    def _on_monitor_playlist_changed(self, monitor: str, combo: QComboBox) -> None:
        """Called when the user changes a monitor's playlist dropdown."""
        if not self._core:
            return
        playlist_id: str = combo.currentData() or ""
        try:
            if playlist_id:
                self._core.AssignPlaylistToMonitor(playlist_id, monitor)
            else:
                # "None" selected — unassign from whichever playlist owns it.
                playlists = json.loads(self._core.GetPlaylists())
                for pl in playlists:
                    if monitor in pl.get("monitor_assignments", []):
                        self._core.UnassignPlaylistFromMonitor(pl["id"], monitor)
                        break
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Profile management
    # ------------------------------------------------------------------

    def _refresh_profiles(self) -> None:
        if not self._core:
            return
        try:
            profiles: list[dict] = json.loads(self._core.GetProfiles())
        except Exception:
            return

        self._profile_list.clear()
        if not profiles:
            self._profile_list.hide()
            self._profile_empty_label.show()
            return

        self._profile_empty_label.hide()
        self._profile_list.show()

        for p in profiles:
            assignments: dict = p.get("assignments", {})
            summary = "  ".join(
                f"{mon}: {Path(wp).name}"
                for mon, wp in assignments.items()
                if wp
            ) or "(no assignments)"

            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 48))
            item.setData(Qt.ItemDataRole.UserRole, p["id"])
            item.setToolTip(f"Created: {p.get('created_at', '')}")
            self._profile_list.addItem(item)

            widget = QWidget()
            vbox = QVBoxLayout(widget)
            vbox.setContentsMargins(6, 4, 6, 4)
            vbox.setSpacing(2)
            name_lbl = QLabel(p["name"])
            look.text(name_lbl, "plain", 12, bold=True)
            vbox.addWidget(name_lbl)
            sum_lbl = QLabel(summary)
            look.text(sum_lbl, "muted", 11)
            vbox.addWidget(sum_lbl)
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._profile_list.setItemWidget(item, widget)

    def _on_profile_selection_changed(self) -> None:
        has = self._profile_list.currentItem() is not None
        self._profile_load_btn.setEnabled(has)
        self._profile_rename_btn.setEnabled(has)
        self._profile_delete_btn.setEnabled(has)

    def _current_profile_id(self) -> str | None:
        item = self._profile_list.currentItem()
        if not item:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _current_profile_name(self) -> str:
        item = self._profile_list.currentItem()
        if not item:
            return ""
        widget = self._profile_list.itemWidget(item)
        if widget:
            lbl = widget.findChild(QLabel)
            if lbl:
                return lbl.text()
        return ""

    def _on_save_profile(self) -> None:
        if not self._core:
            self._status_label.setText("Mural's helper isn't running")
            return
        name, ok = QInputDialog.getText(self, "Save Profile", "Profile name:")
        if not ok or not name.strip():
            return
        name = name.strip()
        try:
            self._core.SaveProfile(name)
        except Exception as exc:
            self._status_label.setText(f"Save failed: {exc}")
            return
        self._refresh_profiles()
        self._status_label.setText(f"Profile '{name}' saved")

    def _on_load_profile(self) -> None:
        if not self._core:
            return
        profile_id = self._current_profile_id()
        name = self._current_profile_name()
        if not profile_id:
            return
        try:
            ok = bool(self._core.LoadProfile(profile_id))
        except Exception as exc:
            self._status_label.setText(f"Load failed: {exc}")
            return
        if ok:
            self._status_label.setText(f"Profile '{name}' loaded — wallpapers applied")
            self._refresh_monitors()
        else:
            self._status_label.setText("Profile not found or failed to load")

    def _on_rename_profile(self) -> None:
        if not self._core:
            return
        profile_id = self._current_profile_id()
        current_name = self._current_profile_name()
        if not profile_id:
            return
        new_name, ok = QInputDialog.getText(
            self, "Rename Profile", "New name:", text=current_name
        )
        if not ok or not new_name.strip():
            return
        new_name = new_name.strip()
        try:
            ok = bool(self._core.RenameProfile(profile_id, new_name))
        except Exception as exc:
            self._status_label.setText(f"Rename failed: {exc}")
            return
        if ok:
            self._refresh_profiles()
            self._status_label.setText(f"Profile renamed to '{new_name}'")

    def _on_delete_profile(self) -> None:
        if not self._core:
            return
        profile_id = self._current_profile_id()
        name = self._current_profile_name()
        if not profile_id:
            return
        reply = QMessageBox.question(
            self,
            "Delete Profile",
            f"Delete profile '{name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            ok = bool(self._core.DeleteProfile(profile_id))
        except Exception as exc:
            self._status_label.setText(f"Delete failed: {exc}")
            return
        if ok:
            self._refresh_profiles()
            self._status_label.setText("Profile deleted")

    def _collect_monitor_assignments(self) -> dict[str, dict]:
        """Read enabled state from the monitor table; monitors that aren't there now keep theirs."""
        assignments: dict[str, dict] = dict(self._settings.get("monitor_assignments", {}))
        for row in range(self._monitor_table.rowCount()):
            cell = self._monitor_table.cellWidget(row, 2)
            box = cell.findChild(QCheckBox) if cell else None
            if box:  # otherwise it's the line that says there are none
                assignments[box.property("monitorName")] = {"enabled": box.isChecked()}
        return assignments

    # ------------------------------------------------------------------
    # Playback section
    # ------------------------------------------------------------------

    def _build_sound_section(self) -> QGroupBox:
        box, form = _form("Sound")

        self._mute_chk = QCheckBox("Mute wallpapers")
        form.addRow("", self._mute_chk)

        self._volume_slider = QSlider(Qt.Orientation.Horizontal)
        self._volume_slider.setAccessibleName("Volume")
        self._volume_slider.setRange(0, 100)
        self._volume_slider.setValue(80)
        self._volume_slider.setFixedWidth(look.grown(160))
        self._volume_label = QLabel("80")
        self._volume_label.setFixedWidth(look.grown(28))
        self._volume_slider.valueChanged.connect(
            lambda v: self._volume_label.setText(str(v))
        )
        form.addRow("Volume:", _row(self._volume_slider, self._volume_label))

        self._no_automute_chk = QCheckBox("Keep playing when other apps play sound")
        self._no_automute_chk.setProperty(ALSO, "automute")
        form.addRow("", self._no_automute_chk)

        self._no_audio_processing_chk = QCheckBox("Don't let wallpapers react to music")
        self._no_audio_processing_chk.setProperty(ALSO, "disable audio processing")
        form.addRow("", self._no_audio_processing_chk)
        form.addRow("", _note("Saves some work for the processor. Wallpapers that move to music then stay still."))

        self._mute_chk.toggled.connect(self._on_mute_toggled)
        return box

    def _build_frame_rate_section(self) -> QGroupBox:
        box, form = _form("Smoothness")
        self._fps_spin = QSpinBox()
        self._fps_spin.setRange(0, 240)
        self._fps_spin.setValue(30)
        self._fps_spin.setSuffix(" fps")
        self._fps_spin.setFixedWidth(look.grown(100))
        self._fps_spin.setProperty(ALSO, "frame rate frames per second")
        form.addRow("FPS limit:", _row(self._fps_spin, QLabel("(0 = unlimited)")))
        form.addRow("", _note("More pictures per second look smoother, and need more power."))
        return box

    def _build_power_section(self) -> QGroupBox:
        box, form = _form("Battery and Display")
        self._battery_chk = QCheckBox("Pause when on battery")
        self._battery_status_label = QLabel()
        look.text(self._battery_status_label, "muted", 11)
        form.addRow("Battery:", _row(self._battery_chk, self._battery_status_label))

        self._on_display_sleep_combo = QComboBox()
        self._on_display_sleep_combo.addItem("Stop (free memory)", "stop")
        self._on_display_sleep_combo.addItem("Keep running", "keep")
        form.addRow("Display asleep:", self._on_display_sleep_combo)
        form.addRow("", _note("Wallpapers that were stopped start again when the display wakes up."))
        return box

    def _build_other_apps_section(self) -> QGroupBox:
        box, form = _form("Other Apps")

        # Fullscreen pause block
        fs_widget = QWidget()
        fs_layout = QVBoxLayout(fs_widget)
        fs_layout.setContentsMargins(0, 0, 0, 0)
        fs_layout.setSpacing(4)

        self._on_app_fullscreen_combo = _what_to_do()
        fs_layout.addWidget(self._on_app_fullscreen_combo, alignment=Qt.AlignmentFlag.AlignLeft)

        self._fs_options_widget = QWidget()
        fs_opts = QVBoxLayout(self._fs_options_widget)
        fs_opts.setContentsMargins(16, 0, 0, 0)
        fs_opts.setSpacing(4)

        self._fs_all_radio = QRadioButton("For every fullscreen app")
        self._fs_active_radio = QRadioButton(
            "Only while the fullscreen app is the one in use"
        )
        self._fs_all_radio.setChecked(True)
        self._fs_btn_group = QButtonGroup(self)
        self._fs_btn_group.addButton(self._fs_all_radio)
        self._fs_btn_group.addButton(self._fs_active_radio)
        fs_opts.addWidget(self._fs_all_radio)
        fs_opts.addWidget(self._fs_active_radio)

        except_label = QLabel("Except for these apps (one per line):")
        fs_opts.addWidget(except_label)
        self._fs_ignore_edit = QPlainTextEdit()
        self._fs_ignore_edit.setPlaceholderText("e.g.\n570\nmpv")
        self._fs_ignore_edit.setFixedHeight(look.grown(58))
        self._fs_ignore_edit.setTabChangesFocus(True)
        except_label.setBuddy(self._fs_ignore_edit)
        fs_opts.addWidget(self._fs_ignore_edit)
        fs_opts.addWidget(_note("The app's name, or its Steam App ID, e.g. 570 for Dota 2"))

        fs_layout.addWidget(self._fs_options_widget)
        self._on_app_fullscreen_combo.currentIndexChanged.connect(
            lambda _: self._fs_options_widget.setEnabled(
                self._on_app_fullscreen_combo.currentData() != "keep"
            )
        )
        form.addRow("Fullscreen app:", fs_widget)

        self._on_app_focused_combo = _what_to_do()
        form.addRow("Other app in use:", self._on_app_focused_combo)
        self._on_app_focused_combo.setProperty(ALSO, "focused")
        self._on_app_maximized_combo = _what_to_do()
        form.addRow("Other app maximized:", self._on_app_maximized_combo)
        form.addRow("", _note("Works on KDE Plasma, and on X11 with xdotool installed."))
        return box

    def _build_movement_section(self) -> QGroupBox:
        box, form = _form("Movement")
        self._disable_mouse_chk = QCheckBox("Don't react to the mouse")
        self._disable_mouse_chk.setProperty(ALSO, "disable mouse")
        form.addRow("Mouse:", self._disable_mouse_chk)
        self._disable_parallax_chk = QCheckBox("Turn off the parallax effect (layers that shift for depth)")
        self._disable_parallax_chk.setProperty(ALSO, "disable")
        form.addRow("Depth:", self._disable_parallax_chk)
        return box

    def _build_transition_section(self) -> QGroupBox:
        box, form = _form("Transition")
        self._transition_form = form
        self._transition_picker = TransitionPicker()
        form.addRow("From one to the next:", self._transition_picker)
        self._no_transitions_note = _note(
            "Your engine can't show transitions. What it can do is on the Advanced page, under Older Engines."
        )
        form.addRow("", self._no_transitions_note)
        form.setRowVisible(self._no_transitions_note, False)
        return box

    def _build_older_section(self) -> QGroupBox:
        """What was there before engines could show transitions."""
        box, form = _form("Older Engines")
        self._older_box = box

        self._fade_transition_chk = QCheckBox("Fade to black while changing wallpapers")
        self._fade_transition_chk.setProperty(ALSO, "transition")
        form.addRow("Fade:", self._fade_transition_chk)

        self._fade_duration_spin = QSpinBox()
        self._fade_duration_spin.setRange(50, 2000)
        self._fade_duration_spin.setValue(400)
        self._fade_duration_spin.setSuffix(" ms")
        self._fade_duration_spin.setFixedWidth(look.grown(100))
        form.addRow("Fade duration:", _row(self._fade_duration_spin))

        self._transition_mode_combo = QComboBox()
        self._transition_mode_combo.addItem("Automatic", "auto")
        self._transition_mode_combo.addItem("One after the other (KDE Plasma)", "sequential")
        self._transition_mode_combo.addItem("Both at once (Hyprland and others)", "overlap")
        self._transition_mode_combo.setProperty(ALSO, "transition mode sequential overlap")
        form.addRow("Old and new wallpaper:", self._transition_mode_combo)

        self._gapless_note = _note(
            "Not used: your engine changes wallpapers without a gap, so there is nothing to hide."
        )
        form.addRow("", self._gapless_note)
        self._transition_note = _note("On KDE Plasma, Automatic shows one after the other, which avoids stripes.")
        form.addRow("", self._transition_note)
        self._older_form = form
        form.setRowVisible(self._gapless_note, False)
        return box

    def _on_mute_toggled(self, checked: bool) -> None:
        self._volume_slider.setEnabled(not checked)
        self._volume_label.setEnabled(not checked)
        self._no_automute_chk.setEnabled(not checked)
        self._no_audio_processing_chk.setEnabled(not checked)

    # ------------------------------------------------------------------
    # Performance section
    # ------------------------------------------------------------------

    def _build_engine_section(self) -> QGroupBox:
        box = QGroupBox("Engine")
        layout = QVBoxLayout(box)
        note = QLabel("The program that draws the wallpapers. Usually Mural finds it on its own.")
        note.setWordWrap(True)
        look.text(note, "muted", 11)
        layout.addWidget(note)
        row = QHBoxLayout()
        self._engine_path_edit = QLineEdit()
        self._engine_path_edit.setPlaceholderText("Find automatically")
        self._engine_path_edit.editingFinished.connect(self._check_engine)
        row.addWidget(self._engine_path_edit, 1)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._on_browse_engine)
        row.addWidget(browse)
        automatic = QPushButton("Automatic")
        automatic.setToolTip("Find the engine automatically again")
        automatic.clicked.connect(lambda: self._set_engine_path(""))
        row.addWidget(automatic)
        layout.addLayout(row)
        self._engine_path_note = QLabel()
        self._engine_path_note.setWordWrap(True)
        look.text(self._engine_path_note, "warning", 11)
        self._engine_path_note.hide()
        layout.addWidget(self._engine_path_note)
        self._engine_in_use = QLabel("In use: unknown")
        self._engine_in_use.setWordWrap(True)
        self._engine_in_use.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        look.text(self._engine_in_use, "muted", 11)
        layout.addWidget(self._engine_in_use)
        return box

    def _on_browse_engine(self) -> None:
        start = self._engine_path_edit.text() or str(Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Choose the engine's program", start)
        if path:
            self._set_engine_path(path)

    def starts_at_login(self) -> bool:
        return _service_is_enabled()

    def start_at_login(self) -> bool:
        """Start the service at every login, without saving other changes on this page."""
        if not _systemctl_user("enable", _SYSTEMD_UNIT):
            return False
        self._autostart_chk.setChecked(True)
        self._settings["autostart"] = self._unchanged["autostart"] = True
        _save_settings({**_load_settings(), "autostart": True})
        return True

    def choose_engine(self, parent: QWidget | None = None) -> str | None:
        """Ask for the engine's program and use it, without saving other changes on this page.

        Returns:
            Why it can't be used, empty if it can, ``None`` if nothing was chosen.
        """
        path, _ = QFileDialog.getOpenFileName(
            parent or self, "Choose the engine's program", str(Path.home())
        )
        if not path:
            return None
        problem = engine_problem(Path(path))
        if problem:
            return problem
        self._set_engine_path(path)
        self._settings["engine_path"] = self._unchanged["engine_path"] = path
        _save_settings({**_load_settings(), "engine_path": path})
        return ""

    def _set_engine_path(self, path: str) -> None:
        self._engine_path_edit.setText(path)
        self._check_engine()

    def _check_engine(self) -> bool:
        """Whether what was typed is an engine. Says so if it isn't."""
        path = self._engine_path_edit.text().strip()
        problem = engine_problem(Path(path).expanduser()) if path else ""
        self._engine_path_note.setText(problem)
        self._engine_path_note.setVisible(bool(problem))
        return not problem

    def _build_presets_section(self) -> QGroupBox:
        box = QGroupBox("Presets")
        layout = QVBoxLayout(box)
        buttons = [QPushButton(label) for label in _POWER_PRESETS]
        for button, preset in zip(buttons, _POWER_PRESETS.values(), strict=True):
            button.clicked.connect(lambda _checked=False, p=preset: self._apply_preset(p))
        layout.addLayout(_row(*buttons))
        layout.addWidget(_note(
            "Fills in frame rate, sound, pausing for fullscreen apps, picture quality and particles at once. "
            "Nothing changes until you click Save."
        ))
        return box

    def _build_quality_section(self) -> QGroupBox:
        box, form = _form("Picture Quality")
        self._quality_combo = QComboBox()
        self._quality_combo.addItems([*quality.PROFILES, _CUSTOM_QUALITY])
        # only a sign that the settings below are none of the profiles
        self._quality_combo.model().item(len(quality.PROFILES)).setEnabled(False)
        self._quality_combo.textActivated.connect(self._on_quality_profile)
        form.addRow("All together:", self._quality_combo)
        self._quality_combo.setProperty(ALSO, "picture quality profile low medium high ultra")
        self._quality_combos: dict[str, QComboBox] = {}
        for setting, (label, levels, hint) in _QUALITY_CHOICES.items():
            combo = QComboBox()
            for text, value in levels:
                combo.addItem(text, value)
            combo.setToolTip(hint)
            combo.currentIndexChanged.connect(self._show_quality_profile)
            form.addRow(label, combo)
            self._quality_combos[setting] = combo

        self._disable_particles_chk = QCheckBox("Turn off particles (rain, snow, sparks)")
        self._disable_particles_chk.setProperty(ALSO, "disable particle effects")
        form.addRow("Particles:", self._disable_particles_chk)

        form.addRow("", _note(
            "Only for scenes, not for videos and web wallpapers. Saving a change restarts the wallpapers."
        ))
        self._engine_label = _note("")
        form.addRow("", self._engine_label)
        self._show_quality(quality.DEFAULTS)
        return box

    def _build_speed_section(self) -> QGroupBox:
        box, form = _form("Speed")
        self._video_hwaccel_combo = QComboBox()
        self._video_hwaccel_combo.addItem("Automatic", "auto")
        self._video_hwaccel_combo.addItem("NVIDIA graphics card (NVDEC)", "nvdec")
        self._video_hwaccel_combo.addItem("Intel or AMD graphics card (VAAPI)", "vaapi")
        self._video_hwaccel_combo.addItem("Processor only", "disabled")
        self._video_hwaccel_combo.setProperty(ALSO, "hardware acceleration nvdec vaapi")
        form.addRow("Videos are decoded by:", self._video_hwaccel_combo)
        form.addRow("", _note("Automatic is right for most PCs."))

        self._process_priority_combo = QComboBox()
        self._process_priority_combo.addItem("Normal", "normal")
        self._process_priority_combo.addItem("Lower", "below_normal")
        self._process_priority_combo.addItem("Lowest", "idle")
        self._process_priority_combo.setProperty(ALSO, "process priority nice")
        form.addRow("Priority of wallpapers:", self._process_priority_combo)
        form.addRow("", _note("If lower, games and other apps come first when the processor is busy."))
        return box

    def _build_memory_section(self) -> QGroupBox:
        box, form = _form("Graphics Memory")
        self._pause_on_vram_chk = QCheckBox("Pause when graphics memory (VRAM) runs low")
        form.addRow("", self._pause_on_vram_chk)
        self._vram_threshold_spin = QSpinBox()
        self._vram_threshold_spin.setRange(64, 4096)
        self._vram_threshold_spin.setSuffix(" MiB")
        self._vram_threshold_spin.setFixedWidth(look.grown(110))
        self._pause_on_vram_chk.toggled.connect(self._vram_threshold_spin.setEnabled)
        form.addRow("When less is free than:", _row(self._vram_threshold_spin))
        self._gpu_info_label = _note("")
        form.addRow("", self._gpu_info_label)
        return box

    def _build_textures_section(self) -> QGroupBox:
        box, form = _form("Textures")
        self._clamping_combo = QComboBox()
        self._clamping_combo.addItems(["clamp", "border", "repeat"])
        form.addRow("Texture clamping:", self._clamping_combo)
        form.addRow("", _note(
            "What is drawn beyond the edge of a picture: its last pixels (clamp), nothing (border) or the picture "
            "again (repeat). Only change it if a wallpaper has wrong edges."
        ))
        return box

    def _apply_preset(self, preset: dict) -> None:
        """Populate settings fields from a power-profile preset dict."""
        self._show_quality(quality.PROFILES[preset["quality_profile"]])
        self._fps_spin.setValue(preset["fps_limit"])
        self._mute_chk.setChecked(preset.get("mute_audio", False))
        if preset.get("fullscreen_pause", True):
            idx = self._on_app_fullscreen_combo.findData("pause")
        else:
            idx = self._on_app_fullscreen_combo.findData("keep")
        if idx >= 0:
            self._on_app_fullscreen_combo.setCurrentIndex(idx)
        if "volume" in preset:
            self._volume_slider.setValue(preset["volume"])
        if "no_automute" in preset:
            self._no_automute_chk.setChecked(preset["no_automute"])
        if "no_audio_processing" in preset:
            self._no_audio_processing_chk.setChecked(preset["no_audio_processing"])
        if "disable_particles" in preset:
            self._disable_particles_chk.setChecked(preset["disable_particles"])

    def _on_quality_profile(self, name: str) -> None:
        self._show_quality(quality.PROFILES.get(name, {}))

    def _show_quality(self, chosen: Mapping[str, str]) -> None:
        for setting, value in chosen.items():
            index = self._quality_combos[setting].findData(value)
            if index >= 0:
                self._quality_combos[setting].setCurrentIndex(index)
        self._show_quality_profile()

    def _chosen_quality(self) -> dict[str, str]:
        return {setting: combo.currentData() for setting, combo in self._quality_combos.items()}

    def _show_quality_profile(self) -> None:
        self._quality_combo.setCurrentText(quality.profile_of(self._chosen_quality()) or _CUSTOM_QUALITY)

    # ------------------------------------------------------------------
    # Playlist section
    # ------------------------------------------------------------------

    def _build_playlist_section(self) -> QGroupBox:
        box = QGroupBox("Change Regularly")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)

        interval_row = QHBoxLayout()
        self._playlist_spin = QSpinBox()
        self._playlist_spin.setRange(0, 1440)
        self._playlist_spin.setValue(0)
        self._playlist_spin.setSuffix(" min")
        self._playlist_spin.setFixedWidth(look.grown(90))
        interval_row.addWidget(self._playlist_spin)
        interval_row.addWidget(QLabel("(0 = off)"))
        interval_row.addStretch()
        form.addRow("Change every:", interval_row)
        self._playlist_spin.setProperty(ALSO, "rotate interval playlist")

        note = QLabel(
            "For playlists without a time of their own. Choose their wallpapers and monitors on the Playlist page."
        )
        note.setWordWrap(True)
        look.text(note, "muted", 11)
        form.addRow("", note)

        self._playlist_status_label = QLabel()
        look.text(self._playlist_status_label, "muted", 11)
        form.addRow("Status:", self._playlist_status_label)
        self._refresh_playlist_status()

        return box

    def _refresh_playlist_status(self) -> None:
        """Query the Core Service for the current playlist status and update the label."""
        if not self._core:
            self._playlist_status_label.setText("Mural's helper isn't running")
            return
        try:
            data = json.loads(self._core.GetPlaylistStatus())
        except Exception:
            self._playlist_status_label.setText("")
            return
        running = data.get("timer_running", False)
        global_interval = data.get("global_interval_minutes", 0)
        playlists = data.get("playlists", [])
        active = [p for p in playlists if p.get("monitors")]
        if running and active:
            self._playlist_status_label.setText(
                f"Auto-rotating · {len(active)} playlist(s) active · global interval: {global_interval} min"
            )
            look.text(self._playlist_status_label, "good", 11)
        elif global_interval > 0:
            self._playlist_status_label.setText(
                f"Timer active (every {global_interval} min) · no playlists assigned to monitors"
            )
            look.text(self._playlist_status_label, "warning", 11)
        else:
            self._playlist_status_label.setText("Auto-rotate disabled")
            look.text(self._playlist_status_label, "muted", 11)

    # ------------------------------------------------------------------
    # Time-of-day schedule section
    # ------------------------------------------------------------------

    def _build_schedule_section(self) -> QGroupBox:
        box = QGroupBox("Time of Day")
        outer = QVBoxLayout(box)
        outer.setSpacing(8)

        self._sched_enabled_chk = QCheckBox("Change with the time of day")
        self._sched_enabled_chk.toggled.connect(self._on_sched_enabled_changed)
        outer.addWidget(self._sched_enabled_chk)

        # One row per slot
        self._sched_rows: list[dict] = []
        self._sched_slots_widget = QWidget()
        slots_layout = QVBoxLayout(self._sched_slots_widget)
        slots_layout.setContentsMargins(0, 0, 0, 0)
        slots_layout.setSpacing(6)

        for slot_key, slot_label, default_time in _SCHEDULE_SLOTS:
            row: dict = {"slot_key": slot_key, "path": ""}
            h = QHBoxLayout()
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)

            lbl = QLabel(slot_label)
            lbl.setFixedWidth(look.grown(68))
            h.addWidget(lbl)

            te = QTimeEdit()
            te.setAccessibleName(f"Start of {lbl.text()}")
            te.setDisplayFormat("HH:mm")
            te.setFixedWidth(look.grown(68))
            dh, dm = map(int, default_time.split(":"))
            te.setTime(QTime(dh, dm))
            row["time_edit"] = te
            h.addWidget(te)

            thumb = QLabel()
            thumb.setFixedSize(look.grown(60), look.grown(40))
            thumb.setFrameShape(QFrame.Shape.StyledPanel)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row["thumb_label"] = thumb
            h.addWidget(thumb)

            path_lbl = QLabel("(not set)")
            look.text(path_lbl, "muted", 11)
            path_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            row["path_label"] = path_lbl
            h.addWidget(path_lbl, 1)

            pick_btn = QPushButton("Pick…")
            pick_btn.setAccessibleName(f"Pick a wallpaper for {lbl.text()}")
            pick_btn.setMinimumHeight(26)
            pick_btn.setFixedWidth(look.grown(48))
            pick_btn.clicked.connect(
                lambda _c=False, r=row: self._pick_schedule_wallpaper(r)
            )
            h.addWidget(pick_btn)

            clear_btn = QPushButton("×")
            clear_btn.setToolTip("Use none")
            clear_btn.setAccessibleName(f"No wallpaper for {lbl.text()}")
            clear_btn.setFixedSize(look.grown(26), look.grown(26))
            clear_btn.clicked.connect(
                lambda _c=False, r=row: self._set_schedule_path(r, "")
            )
            h.addWidget(clear_btn)

            slots_layout.addLayout(h)
            self._sched_rows.append(row)

        outer.addWidget(self._sched_slots_widget)

        self._sched_status_label = QLabel()
        look.text(self._sched_status_label, "muted", 11)
        outer.addWidget(self._sched_status_label)

        return box

    def _on_sched_enabled_changed(self, checked: bool) -> None:
        self._sched_slots_widget.setEnabled(checked)

    def _pick_schedule_wallpaper(self, row: dict) -> None:
        dlg = WallpaperChooser(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            path = dlg.path()
            if path:
                self._set_schedule_path(row, path)

    def _set_schedule_path(self, row: dict, path: str) -> None:
        row["path"] = path
        if path:
            row["path_label"].setText(title_of(path))
            look.text(row["path_label"], "plain", 11)
            preview = thumbnail_gen.picture_of(path)
            if preview:
                px = QPixmap(str(preview))
                if not px.isNull():
                    row["thumb_label"].setPixmap(
                        look.fitted(px, look.grown(60), look.grown(40), Qt.AspectRatioMode.KeepAspectRatioByExpanding)
                    )
                    return
            row["thumb_label"].clear()
            row["thumb_label"].setText("?")
        else:
            row["path_label"].setText("(not set)")
            look.text(row["path_label"], "muted", 11)
            row["thumb_label"].clear()

    def _refresh_schedule_status(self) -> None:
        if not self._core:
            self._sched_status_label.setText("")
            return
        try:
            active = self._core.GetScheduleStatus()
        except Exception:
            self._sched_status_label.setText("")
            return
        if active and active != "none":
            self._sched_status_label.setText(f"Active slot: {active.capitalize()}")
            look.text(self._sched_status_label, "good", 11)
        elif self._sched_enabled_chk.isChecked():
            self._sched_status_label.setText("Scheduling enabled — no slot active yet")
            look.text(self._sched_status_label, "muted", 11)
        else:
            self._sched_status_label.setText("Time scheduling disabled")
            look.text(self._sched_status_label, "muted", 11)

    # ------------------------------------------------------------------
    # KDE Activities section
    # ------------------------------------------------------------------

    def _build_activities_section(self) -> QGroupBox:
        box = QGroupBox("KDE Activities")
        outer = QVBoxLayout(box)
        outer.setSpacing(8)

        self._activity_sync_chk = QCheckBox(
            "Switch wallpaper when KDE activity changes"
        )
        outer.addWidget(self._activity_sync_chk)

        self._activities_container = QWidget()
        self._activities_layout = QVBoxLayout(self._activities_container)
        self._activities_layout.setContentsMargins(0, 0, 0, 0)
        self._activities_layout.setSpacing(4)
        outer.addWidget(self._activities_container)

        self._activity_rows: list[dict] = []

        refresh_btn = QPushButton("Refresh activities")
        refresh_btn.setMinimumHeight(26)
        refresh_btn.clicked.connect(self._refresh_activities)
        outer.addWidget(refresh_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        self._activities_status_label = QLabel(
            "KDE Activities integration — requires KDE Plasma desktop"
        )
        self._activities_status_label.setWordWrap(True)
        look.text(self._activities_status_label, "muted", 11)
        outer.addWidget(self._activities_status_label)

        return box

    def _collect_activity_wallpapers(self) -> dict[str, str]:
        """The wallpaper of each activity; activities that aren't shown keep theirs."""
        chosen = dict(self._settings.get("activity_wallpapers", {}))
        for row in self._activity_rows:
            chosen.pop(row["activity_id"], None)
            if row.get("path"):
                chosen[row["activity_id"]] = row["path"]
        return chosen

    def _refresh_activities(self) -> None:
        """Query GetActivities() and rebuild per-activity wallpaper picker rows."""
        if not self._core:
            self._activities_status_label.setText("Mural's helper isn't running")
            return
        try:
            raw = self._core.GetActivities()
            activities: list[dict] = json.loads(raw) if raw else []
        except Exception as exc:
            self._activities_status_label.setText(f"GetActivities error: {exc}")
            return

        # Preserve existing wallpaper selections
        existing: dict[str, str] = {
            row["activity_id"]: row.get("path", "") for row in self._activity_rows
        }

        # Clear rows
        for row in self._activity_rows:
            w = row.get("widget")
            if w:
                w.setParent(None)  # type: ignore[call-arg]
        self._activity_rows.clear()

        # Also take from current settings
        saved_wallpapers: dict[str, str] = self._settings.get("activity_wallpapers", {})

        for act in activities:
            act_id = act.get("id", "")
            act_name = act.get("name", act_id)
            path = existing.get(act_id) or saved_wallpapers.get(act_id, "")

            row: dict = {"activity_id": act_id, "path": path}
            h = QHBoxLayout()
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)

            lbl = QLabel(act_name)
            lbl.setFixedWidth(look.grown(120))
            look.text(lbl, "plain", 11)
            h.addWidget(lbl)

            path_lbl = QLabel(Path(path).name if path else "(not set)")
            look.text(path_lbl, "plain" if path else "muted", 11)
            path_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            row["path_label"] = path_lbl
            h.addWidget(path_lbl, 1)

            pick_btn = QPushButton("Pick…")
            pick_btn.setAccessibleName(f"Pick a wallpaper for {lbl.text()}")
            pick_btn.setMinimumHeight(24)
            pick_btn.setFixedWidth(look.grown(48))
            pick_btn.clicked.connect(
                lambda _c=False, r=row: self._pick_activity_wallpaper(r)
            )
            h.addWidget(pick_btn)

            clear_btn = QPushButton("×")
            clear_btn.setToolTip("Use none")
            clear_btn.setAccessibleName(f"No wallpaper for {lbl.text()}")
            clear_btn.setFixedSize(look.grown(24), look.grown(24))
            clear_btn.clicked.connect(
                lambda _c=False, r=row: self._set_activity_path(r, "")
            )
            h.addWidget(clear_btn)

            container = QWidget()
            container.setLayout(h)
            row["widget"] = container
            self._activities_layout.addWidget(container)
            self._activity_rows.append(row)

        if activities:
            self._activities_status_label.setText(
                f"{len(activities)} activit{'y' if len(activities)==1 else 'ies'} found"
            )
            look.text(self._activities_status_label, "good", 11)
        else:
            self._activities_status_label.setText("No KDE activities found — is KDE Plasma running?")
            look.text(self._activities_status_label, "muted", 11)

    def _pick_activity_wallpaper(self, row: dict) -> None:
        dlg = WallpaperChooser(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            path = dlg.path()
            if path:
                self._set_activity_path(row, path)

    def _set_activity_path(self, row: dict, path: str) -> None:
        row["path"] = path
        lbl: QLabel = row["path_label"]
        if path:
            lbl.setText(title_of(path))
            look.text(lbl, "plain", 11)
        else:
            lbl.setText("(not set)")
            look.text(lbl, "muted", 11)

    # ------------------------------------------------------------------
    # Linux Integration section
    # ------------------------------------------------------------------

    def _build_icons_section(self) -> QGroupBox:
        box, form = _form("Desktop Icons")
        self._plasma_desktop_chk = QCheckBox("Show desktop icons in front of the wallpaper")
        form.addRow("KDE Plasma:", self._plasma_desktop_chk)
        self._plasma_desktop_note = _note("")
        form.addRow("", self._plasma_desktop_note)
        return box

    def _build_tools(self) -> list[QGroupBox]:
        """The programs that can match the wallpaper: their names, settings, and how to tell what's in use."""
        self._tools: list[_Tool] = [
            _Tool("OpenRGB", self._build_openrgb_section(), _has_openrgb, self._openrgb_sync_chk.isChecked,
                  "openrgb_sync"),
            _Tool("pywal", self._build_pywal_section(), lambda: bool(find("wal")),
                  lambda: self._pywal_source_combo.currentData() != "disabled", "pywal_source"),
            _Tool("matugen", self._build_matugen_section(), lambda: bool(find("matugen")),
                  self._matugen_sync_chk.isChecked, "matugen_sync"),
            _Tool("Waybar", self._build_waybar_section(), lambda: bool(find("waybar")),
                  self._WAYBAR_MODULE_PATH.exists),
            _Tool("Hyprland", self._build_hyprland_section(),
                  lambda: bool(find("Hyprland") or find("hyprland")) or hyprland.is_running(),
                  self._hyprland_sync_chk.isChecked, "hyprland_sync"),
        ]
        return [tool.box for tool in self._tools]

    def _build_all_tools_section(self) -> QGroupBox:
        box, form = _form("Tools")
        self._all_tools_chk = QCheckBox("Show all tools")
        self._all_tools_chk.setProperty(ALSO, " ".join(tool.name for tool in self._tools) + " lights terminal colours")
        self._all_tools_chk.toggled.connect(self._show_tools)
        form.addRow("", self._all_tools_chk)
        self._hidden_tools_note = _note("")
        form.addRow("", self._hidden_tools_note)
        return box

    def _show_tools(self) -> None:
        """Hide the tools this PC doesn't have, but none that is switched on."""
        absent = [
            tool for tool in self._tools
            if not tool.is_on() and not self._is_saved_on(tool) and not tool.installed()
        ]
        show_all = self._all_tools_chk.isChecked()
        for tool in self._tools:
            tool.box.setVisible(show_all or tool not in absent)
        names = ", ".join(tool.name for tool in absent)
        self._hidden_tools_note.setText(
            "All tools Mural can work with are shown." if not absent
            else f"Not installed: {names}." if show_all
            else f"Hidden, because they aren't installed: {names}."
        )

    def _is_saved_on(self, tool: _Tool) -> bool:
        """Whether Mural's helper still uses *tool*, because a change isn't saved."""
        return self._settings.get(tool.setting, "disabled") not in (False, "disabled")

    def _tool_result(self, tool: str, form: QFormLayout, missing: str = "") -> None:
        """A line that says what a tool did the last time, or *missing* if it isn't there."""
        label = _note(missing)
        self._tool_results[tool] = (label, missing)
        form.addRow("", label)

    def _show_tool_results(self) -> None:
        """Show what the service's tools for colours and lights said."""
        if not self.isVisible() or self._pages.current() != COLOURS:
            return
        try:
            said = json.loads(self._core.GetThemeStatus()) if self._core else {}
        except Exception:
            said = {}
        for tool, (label, missing) in self._tool_results.items():
            result = said.get(tool)
            text = missing if result is None else f"{'✓' if result['ok'] else '⚠'} {result['text']}"
            if label.text() != text:
                label.setText(text)

    def _build_pywal_section(self) -> QGroupBox:
        box, form = _form("Terminal Colours (pywal)")
        self._pywal_source_combo = QComboBox()
        self._pywal_source_combo.addItem("Off", userData="disabled")
        self._pywal_source_combo.addItem("Primary monitor only", userData="primary")
        self._pywal_source_combo.addItem("Last monitor that changed", userData="last")
        form.addRow("Match colours to:", self._pywal_source_combo)
        self._tool_result("pywal", form, "" if find("wal") else "pywal isn't installed.")

        self._pywal_guide_btn = QPushButton("Setup Guide")
        self._pywal_guide_btn.setCheckable(True)
        form.addRow("", _row(self._pywal_guide_btn))
        guide = _note(
            "1. Install pywal, for example with <tt>pipx install pywal</tt>.<br>"
            "2. Choose a monitor above and save. Terminals that are open change at once.<br>"
            "3. For new terminals, add this line to <tt>~/.config/fish/config.fish</tt>, "
            "<tt>~/.bashrc</tt> or <tt>~/.zshrc</tt>:<br><tt>cat ~/.cache/wal/sequences</tt>"
        )
        guide.setTextFormat(Qt.TextFormat.RichText)
        guide.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        guide.hide()
        self._pywal_guide_btn.toggled.connect(guide.setVisible)
        form.addRow("", guide)
        return box

    def _build_matugen_section(self) -> QGroupBox:
        box, form = _form("Material You Colours (matugen)")
        self._matugen_sync_chk = QCheckBox("Match the programs in matugen's settings to the wallpaper")
        form.addRow("", self._matugen_sync_chk)
        self._tool_result(
            "matugen", form,
            "matugen isn't installed." if not find("matugen") else "" if matugen.has_config() else matugen.NO_TEMPLATES,
        )
        return box

    def _build_hyprland_section(self) -> QGroupBox:
        box, form = _form("Window Borders (Hyprland)")
        self._hyprland_sync_chk = QCheckBox("Match window borders to the wallpaper")
        form.addRow("", self._hyprland_sync_chk)
        self._tool_result("hyprland", form, "" if hyprland.is_running() else "This only works in Hyprland.")
        return box

    def _build_now_playing_section(self) -> QGroupBox:
        box, form = _form("Music")
        self._show_now_playing_chk = QCheckBox("Show what is playing next to the preview")
        self._show_now_playing_chk.setProperty(ALSO, "mpris now playing")
        form.addRow("", self._show_now_playing_chk)
        self._mpris_to_wallpaper_chk = QCheckBox("Tell wallpapers which song is playing")
        self._mpris_to_wallpaper_chk.setProperty(ALSO, "mpris media metadata")
        form.addRow("", self._mpris_to_wallpaper_chk)
        form.addRow("", _note(
            "Only for wallpapers with the properties mediametadata_title or mediametadata_artist."
        ))
        return box

    def _build_openrgb_section(self) -> QGroupBox:
        box, form = _form("Lights (OpenRGB)")
        self._openrgb_sync_chk = QCheckBox("Match the lights in your PC to the wallpaper")
        form.addRow("", self._openrgb_sync_chk)

        self._openrgb_status_label = _note("")
        form.addRow("Status:", self._openrgb_status_label)
        self._tool_result("openrgb", form)

        self._openrgb_color_source_combo = QComboBox()
        self._openrgb_color_source_combo.addItems(["dominant", "secondary", "tertiary", "average"])
        form.addRow("Colour:", self._openrgb_color_source_combo)

        test_rgb_btn = QPushButton("Test Lights")
        test_rgb_btn.setMinimumHeight(26)
        test_rgb_btn.clicked.connect(self._on_test_rgb)
        form.addRow("", test_rgb_btn)

        self._refresh_openrgb_status()

        return box

    def _build_waybar_section(self) -> QGroupBox:
        box, form = _form("Waybar")
        self._waybar_status_label = QLabel()
        look.text(self._waybar_status_label, "plain", 11)
        form.addRow("Status:", self._waybar_status_label)
        self._refresh_waybar_status()

        wb_btn_row = QHBoxLayout()
        wb_config_btn = QPushButton("Copy Waybar config snippet")
        wb_config_btn.setMinimumHeight(26)
        wb_config_btn.clicked.connect(self._on_copy_waybar_config)
        wb_btn_row.addWidget(wb_config_btn)

        wb_css_btn = QPushButton("Copy CSS snippet")
        wb_css_btn.setMinimumHeight(26)
        wb_css_btn.clicked.connect(self._on_copy_waybar_css)
        wb_btn_row.addWidget(wb_css_btn)

        wb_install_btn = QPushButton("Install module")
        wb_install_btn.setMinimumHeight(26)
        wb_install_btn.clicked.connect(self._on_install_waybar_module)
        wb_btn_row.addWidget(wb_install_btn)

        wb_btn_row.addStretch()
        form.addRow("", wb_btn_row)

        wb_info = _note(
            "The module shows the name of your wallpaper with a dot in its main colour, a few seconds "
            "after it changes. Install it, then paste both parts into Waybar's settings, "
            "and add \"custom/mural\" to one of its lists of modules."
        )
        form.addRow("", wb_info)

        return box

    def _refresh_openrgb_status(self) -> None:
        self._openrgb_status_label.setText(
            "OpenRGB is running." if openrgb.is_available()
            else "OpenRGB isn't running, or its SDK server is off. You can turn that on in OpenRGB."
        )

    def _on_test_rgb(self) -> None:
        try:
            count = openrgb.set_all_devices_color(255, 0, 128)
        except ToolError as exc:
            self._openrgb_status_label.setText(f"⚠ {exc}")
            return
        self._openrgb_status_label.setText(
            f"✓ {count} {'device' if count == 1 else 'devices'} should be pink now. "
            "The next wallpaper brings its own colour."
        )

    _WAYBAR_MODULE_PATH = Path("~/.local/share/mural/waybar/mural-waybar.py").expanduser()
    _WAYBAR_CONFIG_SNIPPET = """\
"custom/mural": {
    "exec": "~/.local/share/mural/waybar/mural-waybar.py",
    "interval": 5,
    "format": "{}",
    "tooltip": true,
    "return-type": "json"
}"""
    _WAYBAR_CSS_SNIPPET = """\
#custom-mural {
    color: inherit;
    padding: 0 8px;
}"""

    def _refresh_waybar_status(self) -> None:
        if self._WAYBAR_MODULE_PATH.exists():
            self._waybar_status_label.setText(
                f"Installed at {self._WAYBAR_MODULE_PATH}"
            )
            look.text(self._waybar_status_label, "good", 11)
        else:
            self._waybar_status_label.setText(
                "Not installed"
            )
            look.text(self._waybar_status_label, "muted", 11)

    def _on_copy_waybar_config(self) -> None:
        QApplication.clipboard().setText(self._WAYBAR_CONFIG_SNIPPET)
        self._waybar_status_label.setText("Waybar config snippet copied to clipboard")
        look.text(self._waybar_status_label, "good", 11)

    def _on_copy_waybar_css(self) -> None:
        QApplication.clipboard().setText(self._WAYBAR_CSS_SNIPPET)
        self._waybar_status_label.setText("CSS snippet copied to clipboard")
        look.text(self._waybar_status_label, "good", 11)

    def _on_install_waybar_module(self) -> None:
        import shutil as _shutil
        src_dir = Path(__file__).parent.parent / "waybar"
        src_script = src_dir / "mural-waybar.py"
        src_css = src_dir / "mural-waybar.css"
        dest_dir = self._WAYBAR_MODULE_PATH.parent
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            if src_script.exists():
                _shutil.copy2(str(src_script), str(dest_dir / "mural-waybar.py"))
                (dest_dir / "mural-waybar.py").chmod(0o755)
            if src_css.exists():
                _shutil.copy2(str(src_css), str(dest_dir / "mural-waybar.css"))
            self._refresh_waybar_status()
        except Exception as exc:
            self._waybar_status_label.setText(f"Install failed: {exc}")
            look.text(self._waybar_status_label, "bad", 11)

    # ------------------------------------------------------------------
    # Screensaver section
    # ------------------------------------------------------------------

    def _build_login_section(self) -> QGroupBox:
        box, form = _form("Login Screen")
        self._login_screen = login_screen.detect()
        self._login_set_btn = QPushButton("Show Wallpaper on Login Screen")
        self._login_set_btn.setProperty(ALSO, "sddm plasma login manager lightdm gdm background")
        self._login_set_btn.clicked.connect(self._on_set_login_background)
        self._login_undo_btn = QPushButton("Undo")
        self._login_undo_btn.setToolTip("Put the login screen back as it was")
        self._login_undo_btn.clicked.connect(self._on_undo_login_background)
        form.addRow("", _row(self._login_set_btn, self._login_undo_btn))
        self._auto_sddm_update_chk = QCheckBox("Update the login screen's picture whenever the screen locks")
        self._auto_sddm_update_chk.setProperty(ALSO, "sddm lock screen auto-update")
        form.addRow("", self._auto_sddm_update_chk)
        self._login_status_label = _note(self._login_screen.problem or (
            f"Your login screen comes from {self._login_screen.name}. Mural takes a picture of the wallpaper on your "
            "primary monitor, in a window that opens for a few seconds. It asks for your password the first time only."
        ))
        form.addRow("", self._login_status_label)
        self._login_worker: _LoginWorker | None = None
        self._show_login_buttons()
        return box

    def _show_login_buttons(self) -> None:
        busy = self._login_worker is not None
        self._login_set_btn.setEnabled(not busy and not self._login_screen.problem)
        self._auto_sddm_update_chk.setEnabled(not self._login_screen.problem)
        self._login_undo_btn.setEnabled(not busy)
        self._login_undo_btn.setVisible(login_screen.can_undo())

    def _on_set_login_background(self) -> None:
        engine = find_lwe_binary()
        try:
            wallpaper = str(self._core.GetCurrentWallpaper(self._primary_monitor())) if self._core else ""
        except Exception:
            wallpaper = ""
        if engine is None or not wallpaper:
            self._login_status_label.setText(
                "⚠ The program that draws wallpapers is missing." if engine is None else "⚠ Show a wallpaper first.")
            return
        assets = find_assets_path()
        screen = QApplication.primaryScreen()
        size = screen.size() * screen.devicePixelRatio()

        def change() -> str:
            picture = login_screen.picture_of(
                wallpaper, str(engine), str(assets) if assets else None, (size.width(), size.height()))
            login_screen.set_background(picture, self._login_screen)
            return "Your login screen shows this wallpaper from the next login on."

        self._change_login_screen("Taking a picture of the wallpaper…", change)

    def _on_undo_login_background(self) -> None:
        self._change_login_screen("Putting the login screen back…", login_screen.undo)

    def _change_login_screen(self, doing: str, change: Callable[[], str]) -> None:
        self._login_status_label.setText(doing)
        self._login_worker = worker = _LoginWorker(change)
        worker.done.connect(self._on_login_screen_changed)
        worker.finished.connect(worker.deleteLater)
        self._show_login_buttons()
        worker.start()

    def _on_login_screen_changed(self, text: str) -> None:
        self._login_worker = None
        self._login_status_label.setText(text)
        self._show_login_buttons()

    def _primary_monitor(self) -> str:
        monitors = [str(monitor) for monitor in self._core.GetMonitors()]
        primary = QApplication.primaryScreen().name()
        return primary if primary in monitors else (monitors or [""])[0]

    def _build_screensaver_section(self) -> QGroupBox:
        box, form = _form("Screensaver")
        warning = QLabel("Doesn't work on Plasma 6.")
        form.addRow("", warning)
        self._screensaver_enabled_chk = QCheckBox("Use the wallpaper as KDE's screensaver")
        form.addRow("", self._screensaver_enabled_chk)
        self._screensaver_timeout_spin = QSpinBox()
        self._screensaver_timeout_spin.setRange(1, 120)
        self._screensaver_timeout_spin.setSuffix(" min")
        self._screensaver_timeout_spin.setFixedWidth(look.grown(100))
        form.addRow("Start after:", _row(self._screensaver_timeout_spin))
        install_btn = QPushButton("Install Screensaver")
        install_btn.clicked.connect(self._on_install_screensaver)
        form.addRow("", _row(install_btn))
        self._screensaver_status_label = _note("")
        form.addRow("", self._screensaver_status_label)
        return box

    def _on_install_screensaver(self) -> None:
        dest = Path("~/.local/share/kservices5/ScreenSavers").expanduser()
        try:
            dest.mkdir(parents=True, exist_ok=True)
            desktop_file = dest / "mural.desktop"
            desktop_file.write_text(
                "[Desktop Entry]\n"
                "Encoding=UTF-8\n"
                "Name=Mural\n"
                "Comment=Animated wallpaper as screensaver\n"
                "Exec=mural --screensaver\n"
                "Type=ScreenSaver\n"
                "X-KDE-Type=KDEScreenSaver\n",
                encoding="utf-8",
            )
            self._screensaver_status_label.setText(
                f"Installed: {desktop_file}\n"
                "Configure in System Settings → Display → Screensaver"
            )
            look.text(self._screensaver_status_label, "good", 11)
        except Exception as exc:
            self._screensaver_status_label.setText(f"Install failed: {exc}")
            look.text(self._screensaver_status_label, "bad", 11)

    # ------------------------------------------------------------------
    # App Rules section
    # ------------------------------------------------------------------

    def _build_app_rules_section(self) -> QGroupBox:
        box = QGroupBox("While Certain Apps Run")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)

        self._app_list_edit = QPlainTextEdit()
        self._app_list_edit.setPlaceholderText(
            "one program name per line, e.g.\nsteam\nobs\nblender"
        )
        self._app_list_edit.setFixedHeight(look.grown(72))
        self._app_list_edit.setTabChangesFocus(True)
        form.addRow("Pause while these\napps are running:", self._app_list_edit)

        note = QLabel("Large and small letters don't matter. Checked every 10 seconds.")
        note.setWordWrap(True)
        look.text(note, "muted", 11)
        form.addRow("", note)

        self._app_rule_status_label = QLabel()
        look.text(self._app_rule_status_label, "muted", 11)
        form.addRow("Status:", self._app_rule_status_label)

        return box

    def _refresh_battery_status(self) -> None:
        if not self._core:
            self._battery_status_label.setText("")
            return
        try:
            status = self._core.GetPowerStatus()
        except Exception:
            self._battery_status_label.setText("")
            return
        if status == "battery":
            self._battery_status_label.setText("On battery")
            look.text(self._battery_status_label, "warning", 11)
        elif status == "ac":
            self._battery_status_label.setText("On AC power")
            look.text(self._battery_status_label, "good", 11)
        else:
            self._battery_status_label.setText("Unknown power source")
            look.text(self._battery_status_label, "muted", 11)

    def _refresh_app_rule_status(self) -> None:
        if not self._core:
            self._app_rule_status_label.setText("")
            return
        try:
            status = self._core.GetAppRuleStatus()
        except Exception:
            self._app_rule_status_label.setText("")
            return
        if status.startswith("paused:"):
            app_name = status.split(":", 1)[1]
            self._app_rule_status_label.setText(f"Paused — {app_name} is running")
            look.text(self._app_rule_status_label, "warning", 11)
        else:
            self._app_rule_status_label.setText("Running")
            look.text(self._app_rule_status_label, "good", 11)

    # ------------------------------------------------------------------
    # Library section
    # ------------------------------------------------------------------

    def _build_library_section(self) -> QGroupBox:
        box = QGroupBox("Library")
        layout = QVBoxLayout(box)
        layout.setSpacing(6)

        btn_row = QHBoxLayout()
        gen_btn = QPushButton("Make Missing Thumbnails")
        gen_btn.setMinimumHeight(28)
        gen_btn.clicked.connect(self.thumbnails_requested)
        btn_row.addWidget(gen_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self._thumb_gen_label = QLabel()
        look.text(self._thumb_gen_label, "muted", 11)
        self._thumb_gen_label.hide()
        layout.addWidget(self._thumb_gen_label)

        return box

    def show_thumbnail_progress(self, done: int, total: int) -> None:
        """Say how far the pictures are."""
        text = f"Making thumbnails: {done} of {total}" if done < total else "All thumbnails are ready."
        self._thumb_gen_label.setText(text)
        self._thumb_gen_label.show()

    # ------------------------------------------------------------------
    # Developer section (hidden; toggled via Ctrl+Shift+D)
    # ------------------------------------------------------------------

    def _build_developer_section(self) -> QGroupBox:
        box = QGroupBox("Developer")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)

        self._render_debug_chk = QCheckBox("Enable render debug output")
        form.addRow("Render debug:", self._render_debug_chk)

        self._render_debug_type_combo = QComboBox()
        self._render_debug_type_combo.addItems(RENDER_DEBUG_TYPES)
        form.addRow("Debug type:", self._render_debug_type_combo)

        note = QLabel("Ctrl+Shift+D shows or hides this. Restart the wallpapers after saving.")
        look.text(note, "muted", 11)
        form.addRow("", note)

        return box

    def toggle_dev_mode(self) -> None:
        """Show or hide the Developer section (called from MainWindow)."""
        self._dev_section.setVisible(self._dev_section.isHidden())
        if not self._dev_section.isHidden():
            self._pages.open(ADVANCED)

    # ------------------------------------------------------------------
    # Autostart section
    # ------------------------------------------------------------------

    def _build_autostart_section(self) -> QGroupBox:
        box = QGroupBox("Start")
        layout = QVBoxLayout(box)

        self._autostart_chk = QCheckBox(
            "Show wallpapers as soon as I log in"
        )
        self._autostart_chk.setProperty(ALSO, "autostart core service mural-core.service systemd")
        layout.addWidget(self._autostart_chk)

        service_row = QHBoxLayout()
        self._service_status_label = QLabel()
        look.text(self._service_status_label, "plain", 11)
        service_row.addWidget(self._service_status_label)
        service_row.addStretch()

        restart_btn = QPushButton("Restart Mural's Helper")
        restart_btn.setMinimumHeight(28)
        restart_btn.clicked.connect(self._restart_service)
        service_row.addWidget(restart_btn)

        stop_btn = QPushButton("Stop Mural's Helper")
        stop_btn.setMinimumHeight(28)
        stop_btn.clicked.connect(self._stop_service)
        service_row.addWidget(stop_btn)

        layout.addLayout(service_row)
        layout.addWidget(_note(
            "The helper (mural-core.service) shows the wallpapers, also while this window is closed."
        ))
        welcome_btn = QPushButton("Show Welcome Guide")
        welcome_btn.clicked.connect(self.welcome_requested)
        layout.addWidget(welcome_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        self._refresh_service_status()
        return box

    def _build_ratings_section(self) -> QGroupBox:
        box = QGroupBox("Age Ratings")
        layout = QVBoxLayout(box)
        self._steam_ratings_chk = QCheckBox("Ask Steam for the age ratings of Workshop wallpapers")
        self._steam_ratings_chk.setProperty(ALSO, "mature questionable everyone privacy internet online nsfw")
        layout.addWidget(self._steam_ratings_chk)
        layout.addWidget(_note(
            "Some authors give a wallpaper a stricter rating on Steam than in the wallpaper itself. Mural uses the "
            "stricter one, unless you chose a rating yourself.\n"
            "Mural sends Steam the Workshop numbers of your wallpapers, about once a week, and nothing about you or "
            "your account. Like every website, Steam sees your internet address. If this is off, nothing is sent; "
            "answers that are already saved are still used."
        ))
        return box

    # ------------------------------------------------------------------
    # Keyboard Shortcuts section
    # ------------------------------------------------------------------

    def _build_hotkeys_section(self) -> QGroupBox:
        box = QGroupBox("Keyboard Shortcuts (KDE)")
        layout = QVBoxLayout(box)

        is_kde = (
            "plasma" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
            or bool(os.environ.get("KDE_FULL_SESSION"))
        )
        if not is_kde:
            non_kde_note = QLabel(
                "Global shortcuts require KDE Plasma. "
                "On other desktops, use your compositor's key-binding tools with the commands below."
            )
            non_kde_note.setWordWrap(True)
            look.text(non_kde_note, "muted", 11)
            layout.addWidget(non_kde_note)

        commands = (
            ("Pause / Resume", "mural-cli toggle"),
            ("Stop / Start", "mural-cli stop toggle"),
            ("Mute / Unmute", "mural-cli mute"),
            ("Hide / Show desktop icons", "mural-cli icons"),
            ("Next wallpaper", "mural-cli next"),
            ("Previous wallpaper", "mural-cli previous"),
            ("Random wallpaper", "mural-cli random"),
        )
        table = QTableWidget(len(commands), 2)
        table.setAccessibleName("Commands")
        table.setTabKeyNavigation(False)
        table.setHorizontalHeaderLabels(["Action", "CLI command"])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        table.setFixedHeight(look.grown(240))
        for row, (action, cmd) in enumerate(commands):
            table.setItem(row, 0, QTableWidgetItem(action))
            table.setItem(row, 1, QTableWidgetItem(cmd))
        layout.addWidget(table)

        btn_row = QHBoxLayout()
        install_btn = QPushButton("Install KDE Shortcuts")
        install_btn.setMinimumHeight(26)
        install_btn.clicked.connect(self._on_install_hotkeys)
        btn_row.addWidget(install_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self._hotkeys_status_label = QLabel()
        look.text(self._hotkeys_status_label, "muted", 11)
        layout.addWidget(self._hotkeys_status_label)

        instructions = QLabel(
            "After installing, open System Settings → Keyboard → Shortcuts → "
            "\"Mural Wallpaper Controls\" to assign keys."
        )
        instructions.setWordWrap(True)
        look.text(instructions, "muted", 11)
        layout.addWidget(instructions)

        return box

    def _on_install_hotkeys(self) -> None:
        src_dir = Path(__file__).parent.parent / "hotkeys"
        desktop_src = src_dir / "mural-hotkeys.desktop"
        # The only folder where KDE looks for them
        data_home = Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser()
        target = data_home / "kglobalaccel" / "mural-hotkeys.desktop"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # KDE may not look where the command is.
            command = shutil.which("mural-cli") or "mural-cli"
            text = desktop_src.read_text(encoding="utf-8")
            target.write_text(text.replace("Exec=mural-cli", f"Exec={command}"), encoding="utf-8")
            for kbuildsycoca in ("kbuildsycoca6", "kbuildsycoca5"):
                if shutil.which(kbuildsycoca):
                    subprocess.run(
                        [kbuildsycoca, "--noincremental"],
                        capture_output=True, timeout=10,
                    )
                    break
            self._hotkeys_status_label.setText(
                "Installed. Open System Settings → Keyboard → Shortcuts to assign keys. "
                "If Mural isn't in the list yet, log out and in once."
            )
            look.text(self._hotkeys_status_label, "good", 11)
        except Exception as exc:
            self._hotkeys_status_label.setText(f"Install failed: {exc}")
            look.text(self._hotkeys_status_label, "bad", 11)

    def _refresh_gpu_info(self) -> None:
        try:
            from mural.utils.gpu_monitor import get_gpu_memory
            info = get_gpu_memory()
            if info:
                self._gpu_info_label.setText(
                    f"GPU ({info.vendor.upper()}): {info.used_mb} / {info.total_mb} MiB used"
                    f"  ({info.free_mb} MiB free)"
                )
            else:
                self._gpu_info_label.setText(
                    "Mural can't see how much graphics memory is free on this PC, so this has no effect. "
                    "It can with AMD cards, and with NVIDIA cards if nvidia-smi is installed."
                )
        except Exception:
            self._gpu_info_label.setText("GPU: query failed")

    def _refresh_service_status(self) -> None:
        """Update the service status label."""
        running = False
        if self._core:
            try:
                status = self._core.GetStatus()
                running = bool(status.get("running", False))
            except Exception:
                pass

        self._service_status_label.setText(
            "Wallpapers are running" if running else "Wallpapers are stopped" if self._core
            else "Mural's helper isn't running"
        )
        look.text(self._service_status_label, "good" if running else "bad", 11)

    def _restart_service(self) -> None:
        ok = _systemctl_user("restart", _SYSTEMD_UNIT)
        self._status_label.setText(
            "Mural's helper was restarted." if ok else "Mural's helper couldn't be restarted."
        )
        self._refresh_service_status()

    def _stop_service(self) -> None:
        ok = _systemctl_user("stop", _SYSTEMD_UNIT)
        self._status_label.setText(
            "Mural's helper was stopped." if ok else "Mural's helper couldn't be stopped."
        )
        self._refresh_service_status()

    # ------------------------------------------------------------------
    # Populate / collect / save
    # ------------------------------------------------------------------

    def _populate_from_settings(self) -> None:
        """Fill all widgets from the current settings dict."""
        s = self._settings
        self._fps_spin.setValue(s.get("fps_limit", 30))
        self._mute_chk.setChecked(s.get("mute_audio", False))
        self._volume_slider.setValue(s.get("volume", 80))
        self._no_automute_chk.setChecked(s.get("no_automute", False))
        self._no_audio_processing_chk.setChecked(s.get("no_audio_processing", False))
        self._battery_chk.setChecked(s.get("pause_on_battery", True))
        if s.get("fullscreen_pause_only_active", False):
            self._fs_active_radio.setChecked(True)
        else:
            self._fs_all_radio.setChecked(True)
        self._fs_ignore_edit.setPlainText(
            "\n".join(s.get("fullscreen_ignore_appids", []))
        )
        self._screen_span_chk.setChecked(s.get("screen_span", False))
        self._disable_mouse_chk.setChecked(s.get("disable_mouse", False))
        self._disable_parallax_chk.setChecked(s.get("disable_parallax", False))
        self._disable_particles_chk.setChecked(s.get("disable_particles", False))
        clamping = s.get("clamping", "clamp")
        ci = self._clamping_combo.findText(clamping)
        if ci >= 0:
            self._clamping_combo.setCurrentIndex(ci)
        self._engine_path_edit.setText(s.get("engine_path", ""))
        self._render_debug_chk.setChecked(s.get("render_debug", False))
        rd_type = s.get("render_debug_type", RENDER_DEBUG_TYPES[0])
        ri = self._render_debug_type_combo.findText(rd_type)
        if ri >= 0:
            self._render_debug_type_combo.setCurrentIndex(ri)
        self._autostart_chk.setChecked(s.get("autostart", True))
        self._steam_ratings_chk.setChecked(s.get("steam_ratings", True))
        self._playlist_spin.setValue(s.get("playlist_interval_minutes", 0))
        pywal_source = s.get("pywal_source", "disabled")
        idx = self._pywal_source_combo.findData(pywal_source)
        self._pywal_source_combo.setCurrentIndex(max(idx, 0))
        self._show_now_playing_chk.setChecked(s.get("show_now_playing", True))
        self._mpris_to_wallpaper_chk.setChecked(s.get("mpris_to_wallpaper", False))
        self._matugen_sync_chk.setChecked(s.get("matugen_sync", False))
        self._hyprland_sync_chk.setChecked(s.get("hyprland_sync", False))
        self._openrgb_sync_chk.setChecked(s.get("openrgb_sync", False))
        self._all_tools_chk.setChecked(s.get("show_all_tools", False))
        self._show_tools()
        rgb_src = s.get("openrgb_color_source", "dominant")
        rgb_idx = self._openrgb_color_source_combo.findText(rgb_src)
        if rgb_idx >= 0:
            self._openrgb_color_source_combo.setCurrentIndex(rgb_idx)
        self._screensaver_enabled_chk.setChecked(s.get("screensaver_enabled", False))
        self._screensaver_timeout_spin.setValue(s.get("screensaver_timeout_minutes", 5))
        self._auto_sddm_update_chk.setChecked(s.get("auto_sddm_update", False))
        self._plasma_desktop_chk.setChecked(s.get("plasma_desktop_integration", True))
        self._fade_transition_chk.setChecked(s.get("fade_transition", True))
        self._transition_picker.show_choice(*transitions.in_settings(s))
        self._fade_duration_spin.setValue(s.get("fade_duration_ms", 400))
        tm = s.get("transition_mode", "auto")
        tm_idx = self._transition_mode_combo.findData(tm)
        if tm_idx >= 0:
            self._transition_mode_combo.setCurrentIndex(tm_idx)
        for combo, key, default in (
            (self._on_app_fullscreen_combo, "on_app_fullscreen", "pause"),
            (self._on_app_focused_combo,    "on_app_focused",    "keep"),
            (self._on_app_maximized_combo,  "on_app_maximized",  "keep"),
            (self._on_display_sleep_combo,  "on_display_sleep",  "stop"),
        ):
            val = s.get(key, default)
            idx = combo.findData(val)
            if idx >= 0:
                combo.setCurrentIndex(idx)
        self._fs_options_widget.setEnabled(
            self._on_app_fullscreen_combo.currentData() != "keep"
        )
        prio = s.get("process_priority", "normal")
        prio_idx = self._process_priority_combo.findData(prio)
        if prio_idx >= 0:
            self._process_priority_combo.setCurrentIndex(prio_idx)
        vram_pause = bool(s.get("pause_on_vram_exhausted", False))
        self._pause_on_vram_chk.setChecked(vram_pause)
        self._vram_threshold_spin.setValue(s.get("vram_threshold_mb", 256))
        self._vram_threshold_spin.setEnabled(vram_pause)
        hwaccel = s.get("video_hwaccel", "auto")
        hwaccel_idx = self._video_hwaccel_combo.findData(hwaccel)
        if hwaccel_idx >= 0:
            self._video_hwaccel_combo.setCurrentIndex(hwaccel_idx)
        self._activity_sync_chk.setChecked(s.get("activity_sync_enabled", False))
        self._app_list_edit.setPlainText(
            "\n".join(s.get("pause_app_list", []))
        )

        # an old "quality_profile" only ever changed the frame rate, so it doesn't count
        self._show_quality(quality.chosen(s))

        # Time-of-day schedule
        enabled = bool(s.get("time_schedule_enabled", False))
        self._sched_enabled_chk.setChecked(enabled)
        self._on_sched_enabled_changed(enabled)
        schedule = s.get("time_schedule", [])
        slot_map = {
            e.get("slot", ""): e
            for e in schedule
            if isinstance(e, dict)
        }
        for row in self._sched_rows:
            entry = slot_map.get(row["slot_key"], {})
            time_str = entry.get("time", "00:00")
            try:
                th, tm = map(int, time_str.split(":"))
            except (ValueError, AttributeError):
                th, tm = 0, 0
            row["time_edit"].setTime(QTime(th, tm))
            self._set_schedule_path(row, entry.get("path", ""))

        for row in self._activity_rows:
            self._set_activity_path(row, s.get("activity_wallpapers", {}).get(row["activity_id"], ""))

        self._refresh_battery_status()
        self._refresh_app_rule_status()
        self._refresh_schedule_status()

    def _collect_settings(self) -> dict[str, Any]:
        """What to save: all values, but no engine that can't be used."""
        values = self._values()
        # Without a working engine there would be no wallpaper at all.
        if not self._check_engine():
            values["engine_path"] = self._settings.get("engine_path", "")
        return values

    def _values(self) -> dict[str, Any]:
        """Read all widget values into a settings dict."""
        raw_app_text = self._app_list_edit.toPlainText()
        pause_app_list = [
            line.strip() for line in raw_app_text.splitlines() if line.strip()
        ]
        fs_ignore = [
            line.strip()
            for line in self._fs_ignore_edit.toPlainText().splitlines()
            if line.strip()
        ]
        schedule = [
            {
                "slot": row["slot_key"],
                "time": row["time_edit"].time().toString("HH:mm"),
                "path": row.get("path", ""),
            }
            for row in self._sched_rows
        ]
        return {
            "engine_path": self._engine_path_edit.text().strip(),
            "fps_limit": self._fps_spin.value(),
            "mute_audio": self._mute_chk.isChecked(),
            "volume": self._volume_slider.value(),
            "no_automute": self._no_automute_chk.isChecked(),
            "no_audio_processing": self._no_audio_processing_chk.isChecked(),
            "pause_on_battery": self._battery_chk.isChecked(),
            "fullscreen_pause_only_active": self._fs_active_radio.isChecked(),
            "fullscreen_ignore_appids": fs_ignore,
            "screen_span": self._screen_span_chk.isChecked(),
            "disable_mouse": self._disable_mouse_chk.isChecked(),
            "disable_parallax": self._disable_parallax_chk.isChecked(),
            "disable_particles": self._disable_particles_chk.isChecked(),
            "clamping": self._clamping_combo.currentText(),
            "render_debug": self._render_debug_chk.isChecked(),
            "render_debug_type": self._render_debug_type_combo.currentText(),
            **self._chosen_quality(),
            "autostart": self._autostart_chk.isChecked(),
            "steam_ratings": self._steam_ratings_chk.isChecked(),
            "playlist_interval_minutes": self._playlist_spin.value(),
            "monitor_assignments": self._collect_monitor_assignments(),
            "pywal_source": self._pywal_source_combo.currentData(),
            "show_now_playing": self._show_now_playing_chk.isChecked(),
            "mpris_to_wallpaper": self._mpris_to_wallpaper_chk.isChecked(),
            "matugen_sync": self._matugen_sync_chk.isChecked(),
            "hyprland_sync": self._hyprland_sync_chk.isChecked(),
            "openrgb_sync": self._openrgb_sync_chk.isChecked(),
            "openrgb_color_source": self._openrgb_color_source_combo.currentText(),
            "show_all_tools": self._all_tools_chk.isChecked(),
            "screensaver_enabled": self._screensaver_enabled_chk.isChecked(),
            "screensaver_timeout_minutes": self._screensaver_timeout_spin.value(),
            "auto_sddm_update": self._auto_sddm_update_chk.isChecked(),
            "plasma_desktop_integration": self._plasma_desktop_chk.isChecked(),
            "fade_transition": self._fade_transition_chk.isChecked(),
            **dict(zip(("transition", "transition_ms", "transition_pool"), self._transition_picker.choice(), strict=True)),
            "fade_duration_ms": self._fade_duration_spin.value(),
            "transition_mode": self._transition_mode_combo.currentData(),
            "on_app_fullscreen": self._on_app_fullscreen_combo.currentData(),
            "on_app_focused": self._on_app_focused_combo.currentData(),
            "on_app_maximized": self._on_app_maximized_combo.currentData(),
            "on_display_sleep": self._on_display_sleep_combo.currentData(),
            "fullscreen_pause": self._on_app_fullscreen_combo.currentData() != "keep",
            "process_priority": self._process_priority_combo.currentData(),
            "pause_on_vram_exhausted": self._pause_on_vram_chk.isChecked(),
            "vram_threshold_mb": self._vram_threshold_spin.value(),
            "video_hwaccel": self._video_hwaccel_combo.currentData(),
            "activity_sync_enabled": self._activity_sync_chk.isChecked(),
            "activity_wallpapers": self._collect_activity_wallpapers(),
            "pause_app_list": pause_app_list,
            "time_schedule_enabled": self._sched_enabled_chk.isChecked(),
            "time_schedule": schedule,
        }

    def _show_unsaved(self) -> None:
        """Mark the pages with changes that aren't saved."""
        values = self._values()
        changed = {page for key, page in _PAGE_OF.items() if values[key] != self._unchanged[key]}
        if changed == self._changed_pages:
            return
        self._pages.mark(changed)
        if bool(changed) != bool(self._changed_pages):
            self._status_label.setText(_UNSAVED if changed else "")
        self._changed_pages = changed

    def _save(self) -> None:
        """Write settings to disk and apply changes to the Core Service."""
        # Keep what has no control here, like the library folders.
        self._settings = {**_load_settings(), **self._collect_settings()}
        _save_settings(self._settings)
        self._unchanged = {**self._values(), "engine_path": self._settings["engine_path"]}
        self._show_unsaved()

        errors: list[str] = []

        # Restart lwe with new playback flags via Core Service.
        if self._core:
            try:
                self._core.ApplySettings()
            except Exception as exc:
                errors.append(f"D-Bus: {exc}")

        errors += self._apply_autostart()

        self._refresh_service_status()
        self._refresh_playlist_status()
        self._refresh_battery_status()
        self._refresh_app_rule_status()
        self._refresh_schedule_status()

        if not self._check_engine():
            errors.append("the engine was not changed, the chosen file can't be used")

        if errors:
            self._status_label.setText("Saved with warnings: " + "; ".join(errors))
        else:
            self._status_label.setText("Settings saved.")

        self.settings_saved.emit(self._settings)

    def read_again(self) -> None:
        """Show what is saved now. Changes that weren't saved are gone."""
        self._settings = _load_settings()
        self._populate_from_settings()
        self.set_core_proxy(self._core)
        self._unchanged = self._values()
        self._show_unsaved()
        self._apply_autostart()
        self.settings_saved.emit(self._settings)

    def _apply_autostart(self) -> list[str]:
        """Start the helper at login, or not. Returns what went wrong."""
        errors = []
        want_autostart = self._settings["autostart"]
        current_enabled = _service_is_enabled()
        if want_autostart and not current_enabled:
            if not _systemctl_user("enable", _SYSTEMD_UNIT):
                errors.append("Could not enable mural-core.service")
        elif not want_autostart and current_enabled:
            if not _systemctl_user("disable", _SYSTEMD_UNIT):
                errors.append("Could not disable mural-core.service")
        return errors

    def _reset_to_defaults(self) -> None:
        """Reset all widgets to default values (does not save until Save is clicked)."""
        self._settings = dict(_DEFAULT_SETTINGS)
        self._populate_from_settings()
        self._show_unsaved()
        self._status_label.setText("Defaults loaded — click Save to apply.")

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._results_timer.start()
        self._show_tools()
        self._show_tool_results()
        self._refresh_profiles()
        self._refresh_gpu_info()
        if self._core and not self._activity_rows:
            self._refresh_activities()
        self._watch.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._watch.stop()
        self._results_timer.stop()

    def show_engine_abilities(self, status: dict[str, Any]) -> None:
        """Show which settings matter with the engine and desktop in use.

        Args:
            status: What the Core Service's ``GetStatus`` returned.
        """
        gapless = bool(status.get("switches_live", False))
        for widget in (
            self._fade_transition_chk, self._fade_duration_spin, self._transition_mode_combo,
        ):
            widget.setEnabled(not gapless)
        # The old fade and the ways to hide a gap make no sense where there's something better.
        transitions_too = can_show_transitions(status)
        self._older_box.setVisible(not transitions_too)
        self._transition_form.setRowVisible(self._transition_picker, transitions_too)
        self._transition_form.setRowVisible(self._no_transitions_note, not transitions_too)
        self._older_form.setRowVisible(self._gapless_note, gapless)
        self._older_form.setRowVisible(self._transition_note, not gapless)

        self._show_missing_options(status)

        plasma = status.get("desktop") == "plasma" and status.get("session") == "wayland"
        running = bool(status.get("running", False))
        self._plasma_desktop_chk.setEnabled(plasma and (gapless or not running))
        if not plasma:
            note = "Only for KDE Plasma on Wayland."
        elif running and not gapless:
            note = "Your engine can't do this. Mural's own engine can."
        else:
            note = "If off, the wallpaper covers the desktop icons and the right-click menu."
        self._plasma_desktop_note.setText(note)

    def _show_missing_options(self, status: dict[str, Any]) -> None:
        """Turn off settings the installed engine has no option for."""
        try:
            engine = json.loads(status.get("engine", "{}"))
        except ValueError:
            engine = {}
        if engine == self._engine:
            return
        self._engine = engine
        name = f"{engine.get('name') or 'an engine that does not say its name'} {engine.get('version', '')}"
        self._engine_in_use.setText(
            f"In use: {name.strip()}\n{engine['path']}" if engine.get("path")
            else "No engine was found."
        )

        options = set(engine.get("options", []))
        needed = {
            "--screen-span": (self._screen_span_chk,),
            "--noautomute": (self._no_automute_chk,),
            "--no-audio-processing": (self._no_audio_processing_chk,),
            "--fullscreen-pause-only-active": (self._fs_active_radio,),
            "--fullscreen-pause-ignore-appid": (self._fs_ignore_edit,),
            "--disable-mouse": (self._disable_mouse_chk,),
            "--disable-parallax": (self._disable_parallax_chk,),
            "--disable-particles": (self._disable_particles_chk,),
            "--clamp": (self._clamping_combo,),
            "--hwdec": (self._video_hwaccel_combo,),
            "--render-debug": (self._render_debug_chk, self._render_debug_type_combo),
            **{quality.OPTIONS[setting]: (combo,) for setting, combo in self._quality_combos.items()},
        }
        for option, widgets in needed.items():
            # An engine that says nothing about itself may well have it.
            missing = bool(options) and option not in options
            for widget in widgets:
                if missing:
                    self._missing_widgets.add(widget)
                    widget.setEnabled(False)
                    widget.setToolTip("Your engine can't do this.")
                elif widget in self._missing_widgets:
                    self._missing_widgets.discard(widget)
                    widget.setEnabled(True)
                    widget.setToolTip("")

        decoders = engine.get("choices", {}).get("--hwdec")
        for index in range(self._video_hwaccel_combo.count()):
            value = DECODERS.get(self._video_hwaccel_combo.itemData(index))
            usable = not decoders or value is None or value in decoders
            self._video_hwaccel_combo.model().item(index).setEnabled(usable)

        if not options:
            text = "Engine: not found, or it doesn't say what it can do."
        elif engine.get("version"):
            text = f"Engine: {engine['name']} {engine['version']} (Mural's own)."
        else:
            text = "Engine: another linux-wallpaperengine. Settings it doesn't have are turned off."
        if options and "set-playback" not in engine.get("commands", []):
            text += " Pausing stops it, and changing the volume restarts it."
        self._engine_label.setText(text)

    def show_muted(self, muted: bool) -> None:
        """Show that the sound was turned off or on elsewhere. Other unsaved changes stay."""
        if muted != self._settings.get("mute_audio", False):
            self._settings["mute_audio"] = self._unchanged["mute_audio"] = muted
            self._mute_chk.setChecked(muted)

    def refresh_monitors(self) -> None:
        """Show the monitors that are connected now."""
        self._refresh_monitors()

    def set_core_proxy(self, proxy: Any) -> None:
        """Update the Core Service proxy (called when service becomes available).

        Args:
            proxy: A dasbus proxy for ``com.mural.Core``.
        """
        self._core = self.backup.core = proxy
        self._automation.set_core(proxy)
        self._refresh_monitors()
        self._refresh_service_status()
        self._refresh_playlist_status()
        self._refresh_battery_status()
        self._refresh_app_rule_status()
        self._refresh_schedule_status()
        self._refresh_activities()
        self._refresh_profiles()
