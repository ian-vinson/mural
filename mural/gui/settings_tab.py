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
import os
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QSize, QTime, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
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
    QScrollArea,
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
from mural.backend.features import engine_problem
from mural.backend.runner import DECODERS, RENDER_DEBUG_TYPES
from mural.gui.automation import AutomationBox, WallpaperChooser, title_of
from mural.gui.transition_picker import TransitionPicker, can_show_transitions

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
    "playlist_interval_minutes": 0,
    "monitor_assignments": {},
    "pywal_source": "disabled",
    "show_now_playing": True,
    "mpris_to_wallpaper": False,
    "openrgb_sync": False,
    "openrgb_color_source": "dominant",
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


def _schedule_preview_image(wallpaper_path: str) -> str | None:
    """Return a path to a preview image for *wallpaper_path*, or None."""
    p = Path(wallpaper_path)
    if not p.is_dir():
        return None
    for name in ("preview.jpg", "preview.png", "preview.gif",
                 "preview.webp", "thumbnail.jpg", "thumbnail.png"):
        candidate = p / name
        if candidate.exists():
            return str(candidate)
    proj = p / "project.json"
    if proj.exists():
        try:
            data = json.loads(proj.read_text(encoding="utf-8"))
            preview = data.get("preview", "")
            if preview and (p / preview).exists():
                return str(p / preview)
        except Exception:
            pass
    return None


def _scan_library_dirs() -> list[Path]:
    """All installed wallpapers, each once."""
    from mural.config import DOWNLOAD_DIR
    from mural.core.library import extra_folders
    from mural.core.wallpapers import installed

    steam = [
        Path(root).expanduser() / "steamapps/workshop/content/431960"
        for root in ("~/.steam/steam", "~/.local/share/Steam",
                     "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
                     "~/snap/steam/common/.local/share/Steam")
    ]
    return installed([*steam, DOWNLOAD_DIR, *extra_folders()])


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

class SettingsTab(QWidget):
    """Application settings panel.

    Args:
        core_proxy: dasbus proxy for ``com.mural.Core``.  May be ``None``
            when the Core Service is not running; the tab still loads but
            live monitor data is unavailable.
        parent: Optional Qt parent widget.
    """

    settings_saved: Signal = Signal(dict)   # emitted after a successful save

    def __init__(self, core_proxy: Any | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._core = core_proxy
        self._settings = _load_settings()
        self._engine: dict[str, Any] | None = None
        self._missing_widgets: set[QWidget] = set()

        self._build_ui()
        self._populate_from_settings()
        self._refresh_monitors()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Scrollable content area so the tab works at any window height.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(scroll.Shape.NoFrame)
        outer.addWidget(scroll, 1)

        content = QWidget()
        scroll.setWidget(content)

        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(14)

        layout.addWidget(self._build_monitors_section())
        layout.addWidget(self._build_playback_section())
        layout.addWidget(self._build_engine_section())
        layout.addWidget(self._build_performance_section())
        layout.addWidget(self._build_playlist_section())
        layout.addWidget(self._build_schedule_section())
        layout.addWidget(self._build_screensaver_section())
        layout.addWidget(self._build_activities_section())
        layout.addWidget(self._build_linux_integration_section())
        self._automation = AutomationBox(self._core)
        layout.addWidget(self._automation)
        layout.addWidget(self._build_app_rules_section())
        layout.addWidget(self._build_library_section())
        layout.addWidget(self._build_autostart_section())
        layout.addWidget(self._build_hotkeys_section())
        self._dev_section = self._build_developer_section()
        self._dev_section.hide()
        layout.addWidget(self._dev_section)
        layout.addStretch()

        # Save / Reset bar pinned at the bottom.
        btn_bar = QHBoxLayout()
        btn_bar.setContentsMargins(16, 6, 16, 10)

        self._status_label = QLabel()
        self._status_label.setStyleSheet("color: #888; font-size: 11px;")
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
        span_note.setStyleSheet("font-size: 11px; color: #888; padding-left: 20px;")
        layout.addWidget(span_note)

        self._monitor_table = QTableWidget(0, 4)
        self._monitor_table.setHorizontalHeaderLabels(["Output", "Current Wallpaper", "Enabled", "Playlist"])
        self._monitor_table.horizontalHeader().setStretchLastSection(False)
        self._monitor_table.horizontalHeader().setMinimumSectionSize(70)
        self._monitor_table.setColumnWidth(0, 110)
        self._monitor_table.setColumnWidth(1, 280)
        self._monitor_table.setColumnWidth(2, 70)
        self._monitor_table.setColumnWidth(3, 150)
        self._monitor_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._monitor_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._monitor_table.setAlternatingRowColors(True)
        self._monitor_table.setFixedHeight(130)
        layout.addWidget(self._monitor_table)

        detect_btn = QPushButton("Re-detect Monitors")
        detect_btn.setFixedWidth(160)
        detect_btn.clicked.connect(self._detect_monitors)
        layout.addWidget(detect_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        # ── Profiles ──
        sep = QLabel("── Profiles ──")
        sep.setStyleSheet("color: #666; font-size: 11px; padding-top: 6px;")
        layout.addWidget(sep)

        save_profile_btn = QPushButton("Save current as profile…")
        save_profile_btn.setFixedHeight(28)
        save_profile_btn.clicked.connect(self._on_save_profile)
        layout.addWidget(save_profile_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        self._profile_list = QListWidget()
        self._profile_list.setFixedHeight(160)
        self._profile_list.setAlternatingRowColors(True)
        self._profile_list.currentItemChanged.connect(self._on_profile_selection_changed)
        self._profile_list.itemDoubleClicked.connect(lambda _item: self._on_load_profile())
        layout.addWidget(self._profile_list)

        self._profile_empty_label = QLabel(
            "No profiles saved yet.\n"
            "Click 'Save current as profile…' to create one."
        )
        self._profile_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._profile_empty_label.setStyleSheet("color: #666; font-size: 11px;")
        self._profile_empty_label.hide()
        layout.addWidget(self._profile_empty_label)

        profile_btn_row = QHBoxLayout()
        self._profile_load_btn = QPushButton("Load")
        self._profile_load_btn.setFixedHeight(26)
        self._profile_load_btn.setEnabled(False)
        self._profile_load_btn.clicked.connect(self._on_load_profile)
        profile_btn_row.addWidget(self._profile_load_btn)

        self._profile_rename_btn = QPushButton("Rename")
        self._profile_rename_btn.setFixedHeight(26)
        self._profile_rename_btn.setEnabled(False)
        self._profile_rename_btn.clicked.connect(self._on_rename_profile)
        profile_btn_row.addWidget(self._profile_rename_btn)

        self._profile_delete_btn = QPushButton("Delete")
        self._profile_delete_btn.setFixedHeight(26)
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
            placeholder = QTableWidgetItem("No monitors detected — start Core Service first")
            placeholder.setForeground(Qt.GlobalColor.darkGray)
            self._monitor_table.setItem(0, 0, placeholder)
            self._monitor_table.setSpan(0, 0, 1, 4)
            return

        assignments: dict = self._settings.get("monitor_assignments", {})

        for row, name in enumerate(monitors):
            self._monitor_table.insertRow(row)

            # Output name
            self._monitor_table.setItem(row, 0, QTableWidgetItem(name))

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
            name_lbl.setStyleSheet("font-size: 12px; font-weight: bold;")
            vbox.addWidget(name_lbl)
            sum_lbl = QLabel(summary)
            sum_lbl.setStyleSheet("font-size: 11px; color: #888;")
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
            self._status_label.setText("Core Service not connected")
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
        """Read enabled state from the monitor table into a dict."""
        assignments: dict[str, dict] = {}
        for row in range(self._monitor_table.rowCount()):
            name_item = self._monitor_table.item(row, 0)
            if not name_item or not name_item.text():
                continue
            name = name_item.text()
            chk_widget = self._monitor_table.cellWidget(row, 2)
            enabled = True
            if chk_widget:
                chk: QCheckBox | None = chk_widget.findChild(QCheckBox)
                if chk:
                    enabled = chk.isChecked()
            assignments[name] = {"enabled": enabled}
        return assignments

    # ------------------------------------------------------------------
    # Playback section
    # ------------------------------------------------------------------

    def _build_playback_section(self) -> QGroupBox:
        box = QGroupBox("Playback")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)

        # FPS limit
        fps_row = QHBoxLayout()
        self._fps_spin = QSpinBox()
        self._fps_spin.setRange(0, 240)
        self._fps_spin.setValue(30)
        self._fps_spin.setSuffix(" fps")
        self._fps_spin.setFixedWidth(90)
        fps_row.addWidget(self._fps_spin)
        fps_row.addWidget(QLabel("(0 = unlimited)"))
        fps_row.addStretch()
        form.addRow("FPS limit:", fps_row)

        # Audio block
        audio_widget = QWidget()
        audio_layout = QVBoxLayout(audio_widget)
        audio_layout.setContentsMargins(0, 0, 0, 0)
        audio_layout.setSpacing(4)

        self._mute_chk = QCheckBox("Mute wallpaper audio")
        audio_layout.addWidget(self._mute_chk)

        vol_row = QHBoxLayout()
        vol_row.addWidget(QLabel("Volume:"))
        self._volume_slider = QSlider(Qt.Orientation.Horizontal)
        self._volume_slider.setRange(0, 100)
        self._volume_slider.setValue(80)
        self._volume_slider.setFixedWidth(120)
        vol_row.addWidget(self._volume_slider)
        self._volume_label = QLabel("80")
        self._volume_label.setFixedWidth(28)
        vol_row.addWidget(self._volume_label)
        vol_row.addStretch()
        self._volume_slider.valueChanged.connect(
            lambda v: self._volume_label.setText(str(v))
        )
        audio_layout.addLayout(vol_row)

        self._no_automute_chk = QCheckBox(
            "Don't automute when other apps play audio"
        )
        audio_layout.addWidget(self._no_automute_chk)

        self._no_audio_processing_chk = QCheckBox(
            "Disable audio processing (disables audio-reactive features)"
        )
        audio_layout.addWidget(self._no_audio_processing_chk)

        self._mute_chk.toggled.connect(self._on_mute_toggled)
        form.addRow("Audio:", audio_widget)

        # Battery
        battery_row = QHBoxLayout()
        self._battery_chk = QCheckBox("Pause when on battery")
        battery_row.addWidget(self._battery_chk)
        self._battery_status_label = QLabel()
        self._battery_status_label.setStyleSheet("font-size: 11px; color: #888;")
        battery_row.addWidget(self._battery_status_label)
        battery_row.addStretch()
        form.addRow("Battery:", battery_row)

        # Fullscreen pause block
        fs_widget = QWidget()
        fs_layout = QVBoxLayout(fs_widget)
        fs_layout.setContentsMargins(0, 0, 0, 0)
        fs_layout.setSpacing(4)

        self._on_app_fullscreen_combo = QComboBox()
        self._on_app_fullscreen_combo.addItem("Keep running", "keep")
        self._on_app_fullscreen_combo.addItem("Pause", "pause")
        self._on_app_fullscreen_combo.addItem("Stop (free memory)", "stop")
        fs_layout.addWidget(self._on_app_fullscreen_combo)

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

        fs_opts.addWidget(QLabel("Except for these apps (one per line):"))
        self._fs_ignore_edit = QPlainTextEdit()
        self._fs_ignore_edit.setPlaceholderText("e.g.\n570\nmpv")
        self._fs_ignore_edit.setFixedHeight(58)
        fs_opts.addWidget(self._fs_ignore_edit)
        hint = QLabel("The app's name, or its Steam App ID, e.g. 570 for Dota 2")
        hint.setStyleSheet("font-size: 11px; color: #888;")
        fs_opts.addWidget(hint)

        fs_layout.addWidget(self._fs_options_widget)
        self._on_app_fullscreen_combo.currentIndexChanged.connect(
            lambda _: self._fs_options_widget.setEnabled(
                self._on_app_fullscreen_combo.currentData() != "keep"
            )
        )
        self._fs_options_widget.setEnabled(True)
        form.addRow("Fullscreen:", fs_widget)

        # Application behavior
        app_behavior_lbl = QLabel("── Application Behavior ──")
        app_behavior_lbl.setStyleSheet("color: #666; font-size: 11px; padding-top: 4px;")
        form.addRow("", app_behavior_lbl)

        self._on_app_focused_combo = QComboBox()
        self._on_app_focused_combo.addItem("Keep running", "keep")
        self._on_app_focused_combo.addItem("Pause", "pause")
        self._on_app_focused_combo.addItem("Stop (free memory)", "stop")
        form.addRow("Other app focused:", self._on_app_focused_combo)

        self._on_app_maximized_combo = QComboBox()
        self._on_app_maximized_combo.addItem("Keep running", "keep")
        self._on_app_maximized_combo.addItem("Pause", "pause")
        self._on_app_maximized_combo.addItem("Stop (free memory)", "stop")
        form.addRow("Other app maximized:", self._on_app_maximized_combo)

        app_behavior_note = QLabel(
            "Works on KDE Plasma, and on X11 with xdotool installed."
        )
        app_behavior_note.setWordWrap(True)
        app_behavior_note.setStyleSheet("color: #666; font-size: 10px;")
        form.addRow("", app_behavior_note)

        # Display sleep
        self._on_display_sleep_combo = QComboBox()
        self._on_display_sleep_combo.addItem("Stop (free memory)", "stop")
        self._on_display_sleep_combo.addItem("Keep running", "keep")
        form.addRow("Display asleep:", self._on_display_sleep_combo)

        sleep_note = QLabel("Stops the wallpaper when the display sleeps to free video memory, and starts it again on wake.")
        sleep_note.setWordWrap(True)
        sleep_note.setStyleSheet("color: #666; font-size: 10px;")
        form.addRow("", sleep_note)

        self._disable_mouse_chk = QCheckBox("Disable mouse parallax effects")
        form.addRow("Mouse:", self._disable_mouse_chk)

        self._disable_parallax_chk = QCheckBox("Disable parallax depth effect")
        form.addRow("Parallax:", self._disable_parallax_chk)

        self._transition_picker = TransitionPicker()
        form.addRow("Transition:", self._transition_picker)
        self._transition_form = form

        self._fade_transition_chk = QCheckBox("Fade transition when switching wallpapers")
        form.addRow("Fade:", self._fade_transition_chk)

        fade_dur_row = QHBoxLayout()
        self._fade_duration_spin = QSpinBox()
        self._fade_duration_spin.setRange(50, 2000)
        self._fade_duration_spin.setValue(400)
        self._fade_duration_spin.setSuffix(" ms")
        self._fade_duration_spin.setFixedWidth(90)
        fade_dur_row.addWidget(self._fade_duration_spin)
        fade_dur_row.addStretch()
        form.addRow("Duration:", fade_dur_row)
        self._fade_duration_row = fade_dur_row

        self._transition_mode_combo = QComboBox()
        self._transition_mode_combo.addItem("Auto (detect compositor)", "auto")
        self._transition_mode_combo.addItem("Sequential (KDE / KWin)", "sequential")
        self._transition_mode_combo.addItem("Overlap (Hyprland / non-KDE)", "overlap")
        self._transition_mode_combo.setFixedWidth(230)
        form.addRow("Transition mode:", self._transition_mode_combo)

        self._gapless_note = QLabel(
            "Not used: your engine changes wallpapers without a gap, so there is nothing to hide."
        )
        self._gapless_note.setWordWrap(True)
        self._gapless_note.setStyleSheet("color: #888; font-size: 11px;")
        self._gapless_note.hide()
        form.addRow("", self._gapless_note)

        self._transition_note = transition_note = QLabel(
            "Auto uses sequential mode on KDE to prevent surface scan-line artifacts "
            "caused by KWin holding the previous frame buffer."
        )
        transition_note.setWordWrap(True)
        transition_note.setStyleSheet("color: #888; font-size: 11px;")
        form.addRow("", transition_note)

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
        note.setStyleSheet("font-size: 11px; color: #888;")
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
        self._engine_path_note.setStyleSheet("font-size: 11px; color: #FFB74D;")
        self._engine_path_note.hide()
        layout.addWidget(self._engine_path_note)
        self._engine_in_use = QLabel("In use: unknown")
        self._engine_in_use.setWordWrap(True)
        self._engine_in_use.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._engine_in_use.setStyleSheet("font-size: 11px; color: #888;")
        layout.addWidget(self._engine_in_use)
        return box

    def _on_browse_engine(self) -> None:
        start = self._engine_path_edit.text() or str(Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Choose the engine's program", start)
        if path:
            self._set_engine_path(path)

    def choose_engine(self) -> str | None:
        """Ask for the engine's program and use it, without saving other changes on this page.

        Returns:
            Why it can't be used, empty if it can, ``None`` if nothing was chosen.
        """
        path, _ = QFileDialog.getOpenFileName(self, "Choose the engine's program", str(Path.home()))
        if not path:
            return None
        problem = engine_problem(Path(path))
        if problem:
            return problem
        self._set_engine_path(path)
        self._settings["engine_path"] = path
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

    def _build_performance_section(self) -> QGroupBox:
        box = QGroupBox("Performance")
        layout = QVBoxLayout(box)

        # Power-profile preset buttons
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Presets:"))
        _btn_style = (
            "QPushButton { border: 1px solid #555; border-radius: 3px; "
            "padding: 2px 10px; font-size: 11px; background: transparent; } "
            "QPushButton:hover { border-color: #888; background: #2a2a2a; }"
        )
        for label, preset in _POWER_PRESETS.items():
            btn = QPushButton(label)
            btn.setFixedHeight(24)
            btn.setStyleSheet(_btn_style)
            btn.clicked.connect(lambda _checked=False, p=preset: self._apply_preset(p))
            preset_row.addWidget(btn)
        preset_row.addStretch()
        layout.addLayout(preset_row)

        self._quality_combo = QComboBox()
        self._quality_combo.addItems([*quality.PROFILES, _CUSTOM_QUALITY])
        # only a sign that the settings below are none of the profiles
        self._quality_combo.model().item(len(quality.PROFILES)).setEnabled(False)
        self._quality_combo.textActivated.connect(self._on_quality_profile)

        quality_form = QFormLayout()
        quality_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
        quality_form.addRow("Picture quality:", self._quality_combo)
        self._quality_combos: dict[str, QComboBox] = {}
        for setting, (label, levels, hint) in _QUALITY_CHOICES.items():
            combo = QComboBox()
            for text, value in levels:
                combo.addItem(text, value)
            combo.setToolTip(hint)
            combo.currentIndexChanged.connect(self._show_quality_profile)
            quality_form.addRow(label, combo)
            self._quality_combos[setting] = combo
        layout.addLayout(quality_form)

        quality_note = QLabel("Only for scenes, not for videos and web wallpapers. Saving a change restarts the wallpapers.")
        quality_note.setStyleSheet("color: #888; font-size: 11px;")
        quality_note.setWordWrap(True)
        layout.addWidget(quality_note)

        self._engine_label = QLabel()
        self._engine_label.setStyleSheet("color: #888; font-size: 11px;")
        self._engine_label.setWordWrap(True)
        layout.addWidget(self._engine_label)

        self._disable_particles_chk = QCheckBox("Disable particle effects")
        layout.addWidget(self._disable_particles_chk)

        priority_row = QHBoxLayout()
        priority_row.addWidget(QLabel("Process priority:"))
        self._process_priority_combo = QComboBox()
        self._process_priority_combo.addItem("Normal", "normal")
        self._process_priority_combo.addItem("Below normal (nice +5)", "below_normal")
        self._process_priority_combo.addItem("Idle (nice +10)", "idle")
        priority_row.addWidget(self._process_priority_combo)
        priority_row.addStretch()
        layout.addLayout(priority_row)
        prio_note = QLabel("Lower priority reduces Mural's impact on game and app performance.")
        prio_note.setStyleSheet("font-size: 11px; color: #888;")
        layout.addWidget(prio_note)

        # GPU Memory / VRAM exhaustion pause
        self._pause_on_vram_chk = QCheckBox("Pause when VRAM is low")
        layout.addWidget(self._pause_on_vram_chk)

        vram_threshold_row = QHBoxLayout()
        vram_threshold_row.addSpacing(20)
        vram_threshold_row.addWidget(QLabel("Free VRAM threshold:"))
        self._vram_threshold_spin = QSpinBox()
        self._vram_threshold_spin.setRange(64, 4096)
        self._vram_threshold_spin.setSuffix(" MiB")
        self._vram_threshold_spin.setFixedWidth(110)
        vram_threshold_row.addWidget(self._vram_threshold_spin)
        vram_threshold_row.addStretch()
        layout.addLayout(vram_threshold_row)
        self._pause_on_vram_chk.toggled.connect(self._vram_threshold_spin.setEnabled)

        self._gpu_info_label = QLabel("GPU: click Save to detect")
        self._gpu_info_label.setStyleSheet("font-size: 11px; color: #888;")
        layout.addWidget(self._gpu_info_label)

        # Video decoding (hardware acceleration)
        hwaccel_row = QHBoxLayout()
        hwaccel_row.addWidget(QLabel("Video decoding:"))
        self._video_hwaccel_combo = QComboBox()
        self._video_hwaccel_combo.addItem("Auto (let mpv decide)", "auto")
        self._video_hwaccel_combo.addItem("NVDEC (NVIDIA)", "nvdec")
        self._video_hwaccel_combo.addItem("VAAPI (Intel/AMD)", "vaapi")
        self._video_hwaccel_combo.addItem("Disabled (software only)", "disabled")
        hwaccel_row.addWidget(self._video_hwaccel_combo)
        hwaccel_row.addStretch()
        layout.addLayout(hwaccel_row)
        hwaccel_note = QLabel("What decodes video wallpapers. Auto is right for most PCs. NVDEC only works with NVIDIA cards.")
        hwaccel_note.setStyleSheet("font-size: 11px; color: #888;")
        layout.addWidget(hwaccel_note)

        # Advanced collapsible group
        adv_toggle = QPushButton("▶ Advanced")
        adv_toggle.setFlat(True)
        adv_toggle.setStyleSheet(
            "QPushButton { font-size: 11px; color: #aaa; text-align: left;"
            " padding: 0; border: none; background: transparent; }"
            "QPushButton:hover { color: #ddd; }"
        )
        adv_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(adv_toggle)

        self._adv_widget = QWidget()
        adv_form = QFormLayout(self._adv_widget)
        adv_form.setContentsMargins(8, 0, 0, 0)
        adv_form.setVerticalSpacing(6)
        self._clamping_combo = QComboBox()
        self._clamping_combo.addItems(["clamp", "border", "repeat"])
        adv_form.addRow("Texture clamping:", self._clamping_combo)
        self._adv_widget.hide()
        layout.addWidget(self._adv_widget)

        def _toggle_adv() -> None:
            visible = not self._adv_widget.isVisible()
            self._adv_widget.setVisible(visible)
            adv_toggle.setText(("▼" if visible else "▶") + " Advanced")

        adv_toggle.clicked.connect(_toggle_adv)

        self._show_quality(quality.DEFAULTS)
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
        box = QGroupBox("Playlist / Auto-Rotate")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)

        interval_row = QHBoxLayout()
        self._playlist_spin = QSpinBox()
        self._playlist_spin.setRange(0, 1440)
        self._playlist_spin.setValue(0)
        self._playlist_spin.setSuffix(" min")
        self._playlist_spin.setFixedWidth(90)
        interval_row.addWidget(self._playlist_spin)
        interval_row.addWidget(QLabel("(0 = disabled)"))
        interval_row.addStretch()
        form.addRow("Rotate every:", interval_row)

        note = QLabel(
            "When enabled, Mural picks a random wallpaper from your library at each interval.\n"
            "Full playlist editor coming in a later release."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #888; font-size: 11px;")
        form.addRow("", note)

        self._playlist_status_label = QLabel()
        self._playlist_status_label.setStyleSheet("font-size: 11px; color: #888;")
        form.addRow("Status:", self._playlist_status_label)
        self._refresh_playlist_status()

        return box

    def _refresh_playlist_status(self) -> None:
        """Query the Core Service for the current playlist status and update the label."""
        if not self._core:
            self._playlist_status_label.setText("Core Service not connected")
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
            self._playlist_status_label.setStyleSheet("font-size: 11px; color: #00C853;")
        elif global_interval > 0:
            self._playlist_status_label.setText(
                f"Timer active (every {global_interval} min) · no playlists assigned to monitors"
            )
            self._playlist_status_label.setStyleSheet("font-size: 11px; color: #FFA000;")
        else:
            self._playlist_status_label.setText("Auto-rotate disabled")
            self._playlist_status_label.setStyleSheet("font-size: 11px; color: #888;")

    # ------------------------------------------------------------------
    # Time-of-day schedule section
    # ------------------------------------------------------------------

    def _build_schedule_section(self) -> QGroupBox:
        box = QGroupBox("Time of Day")
        outer = QVBoxLayout(box)
        outer.setSpacing(8)

        self._sched_enabled_chk = QCheckBox("Enable time of day scheduling")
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
            lbl.setFixedWidth(68)
            h.addWidget(lbl)

            te = QTimeEdit()
            te.setDisplayFormat("HH:mm")
            te.setFixedWidth(68)
            dh, dm = map(int, default_time.split(":"))
            te.setTime(QTime(dh, dm))
            row["time_edit"] = te
            h.addWidget(te)

            thumb = QLabel()
            thumb.setFixedSize(60, 40)
            thumb.setStyleSheet(
                "background: #1a1a2e; border: 1px solid #333; border-radius: 2px;"
            )
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row["thumb_label"] = thumb
            h.addWidget(thumb)

            path_lbl = QLabel("(not set)")
            path_lbl.setStyleSheet("color: #888; font-size: 11px;")
            path_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            row["path_label"] = path_lbl
            h.addWidget(path_lbl, 1)

            pick_btn = QPushButton("Pick…")
            pick_btn.setFixedHeight(26)
            pick_btn.setFixedWidth(48)
            pick_btn.clicked.connect(
                lambda _c=False, r=row: self._pick_schedule_wallpaper(r)
            )
            h.addWidget(pick_btn)

            clear_btn = QPushButton("×")
            clear_btn.setFixedSize(26, 26)
            clear_btn.clicked.connect(
                lambda _c=False, r=row: self._set_schedule_path(r, "")
            )
            h.addWidget(clear_btn)

            slots_layout.addLayout(h)
            self._sched_rows.append(row)

        outer.addWidget(self._sched_slots_widget)

        self._sched_status_label = QLabel()
        self._sched_status_label.setStyleSheet("font-size: 11px; color: #888;")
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
            row["path_label"].setStyleSheet("font-size: 11px; color: #e0e0e0;")
            preview = _schedule_preview_image(path)
            if preview:
                px = QPixmap(preview)
                if not px.isNull():
                    row["thumb_label"].setPixmap(
                        px.scaled(
                            60, 40,
                            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    )
                    return
            row["thumb_label"].clear()
            row["thumb_label"].setText("?")
        else:
            row["path_label"].setText("(not set)")
            row["path_label"].setStyleSheet("color: #888; font-size: 11px;")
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
            self._sched_status_label.setStyleSheet("font-size: 11px; color: #00C853;")
        elif self._sched_enabled_chk.isChecked():
            self._sched_status_label.setText("Scheduling enabled — no slot active yet")
            self._sched_status_label.setStyleSheet("font-size: 11px; color: #888;")
        else:
            self._sched_status_label.setText("Time scheduling disabled")
            self._sched_status_label.setStyleSheet("font-size: 11px; color: #888;")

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
        refresh_btn.setFixedHeight(26)
        refresh_btn.clicked.connect(self._refresh_activities)
        outer.addWidget(refresh_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        self._activities_status_label = QLabel(
            "KDE Activities integration — requires KDE Plasma desktop"
        )
        self._activities_status_label.setWordWrap(True)
        self._activities_status_label.setStyleSheet("font-size: 11px; color: #888;")
        outer.addWidget(self._activities_status_label)

        return box

    def _refresh_activities(self) -> None:
        """Query GetActivities() and rebuild per-activity wallpaper picker rows."""
        if not self._core:
            self._activities_status_label.setText("Core Service not connected")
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
            lbl.setFixedWidth(120)
            lbl.setStyleSheet("font-size: 11px;")
            h.addWidget(lbl)

            path_lbl = QLabel(Path(path).name if path else "(not set)")
            path_lbl.setStyleSheet("font-size: 11px; color: #888;" if not path else "font-size: 11px;")
            path_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            row["path_label"] = path_lbl
            h.addWidget(path_lbl, 1)

            pick_btn = QPushButton("Pick…")
            pick_btn.setFixedHeight(24)
            pick_btn.setFixedWidth(48)
            pick_btn.clicked.connect(
                lambda _c=False, r=row: self._pick_activity_wallpaper(r)
            )
            h.addWidget(pick_btn)

            clear_btn = QPushButton("×")
            clear_btn.setFixedSize(24, 24)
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
            self._activities_status_label.setStyleSheet("font-size: 11px; color: #00C853;")
        else:
            self._activities_status_label.setText("No KDE activities found — is KDE Plasma running?")
            self._activities_status_label.setStyleSheet("font-size: 11px; color: #888;")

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
            lbl.setStyleSheet("font-size: 11px;")
        else:
            lbl.setText("(not set)")
            lbl.setStyleSheet("font-size: 11px; color: #888;")

    # ------------------------------------------------------------------
    # Linux Integration section
    # ------------------------------------------------------------------

    def _build_linux_integration_section(self) -> QGroupBox:
        box = QGroupBox("Linux Integration")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)

        self._plasma_desktop_chk = QCheckBox("Show desktop icons in front of the wallpaper")
        form.addRow("Plasma desktop:", self._plasma_desktop_chk)
        self._plasma_desktop_note = QLabel()
        self._plasma_desktop_note.setWordWrap(True)
        self._plasma_desktop_note.setStyleSheet("color: #888; font-size: 11px;")
        form.addRow("", self._plasma_desktop_note)

        self._pywal_source_combo = QComboBox()
        self._pywal_source_combo.addItem("Disabled", userData="disabled")
        self._pywal_source_combo.addItem("Primary monitor only", userData="primary")
        self._pywal_source_combo.addItem("Any monitor change", userData="last")
        form.addRow("Pywal source:", self._pywal_source_combo)

        pywal_status = QLabel()
        if shutil.which("wal"):
            pywal_status.setText("pywal detected")
            pywal_status.setStyleSheet("font-size: 11px; color: #00C853;")
        else:
            pywal_status.setText("pywal not found — install python-pywal")
            pywal_status.setStyleSheet("font-size: 11px; color: #888;")
        form.addRow("", pywal_status)

        setup_toggle = QPushButton("▶ Setup guide")
        setup_toggle.setFlat(True)
        setup_toggle.setStyleSheet(
            "QPushButton { font-size: 11px; color: #aaa; text-align: left;"
            " padding: 0; border: none; background: transparent; }"
            "QPushButton:hover { color: #ddd; }"
        )
        setup_toggle.setCursor(Qt.CursorShape.PointingHandCursor)

        self._pywal_guide = QLabel(
            "1. Install pywal: <tt>pip install pywal</tt><br>"
            "2. Run once to generate a scheme: <tt>wal -i /path/to/image.jpg</tt><br>"
            "3. Add <tt>~/.config/wpg/formats/colors.sh</tt> to your shell profile.<br>"
            "4. Set Pywal source above and apply a wallpaper — Mural will call <tt>wal</tt> automatically."
        )
        self._pywal_guide.setWordWrap(True)
        self._pywal_guide.setStyleSheet("font-size: 11px; color: #888; padding-left: 8px;")
        self._pywal_guide.hide()

        def _toggle_guide() -> None:
            visible = not self._pywal_guide.isVisible()
            self._pywal_guide.setVisible(visible)
            setup_toggle.setText(("▼" if visible else "▶") + " Setup guide")

        setup_toggle.clicked.connect(_toggle_guide)
        form.addRow("", setup_toggle)
        form.addRow("", self._pywal_guide)

        # MPRIS now playing
        form.addRow(QLabel(""))  # spacer
        mpris_header = QLabel("<b>MPRIS Now Playing</b>")
        mpris_header.setStyleSheet("font-size: 12px; color: #ccc;")
        form.addRow("", mpris_header)

        self._show_now_playing_chk = QCheckBox("Show now playing info in preview panel")
        form.addRow("", self._show_now_playing_chk)

        self._mpris_to_wallpaper_chk = QCheckBox(
            "Pass media metadata to wallpaper properties"
        )
        form.addRow("", self._mpris_to_wallpaper_chk)

        mpris_note = QLabel(
            "Requires the wallpaper to define mediametadata_title / mediametadata_artist properties."
        )
        mpris_note.setWordWrap(True)
        mpris_note.setStyleSheet("font-size: 11px; color: #666; padding-left: 8px;")
        form.addRow("", mpris_note)

        # OpenRGB sync
        form.addRow(QLabel(""))  # spacer
        rgb_header = QLabel("<b>OpenRGB Sync</b>")
        rgb_header.setStyleSheet("font-size: 12px; color: #ccc;")
        form.addRow("", rgb_header)

        self._openrgb_sync_chk = QCheckBox("Sync RGB lighting to wallpaper colors")
        form.addRow("", self._openrgb_sync_chk)

        self._openrgb_status_label = QLabel()
        self._openrgb_status_label.setStyleSheet("font-size: 11px; color: #888;")
        form.addRow("Status:", self._openrgb_status_label)

        self._openrgb_color_source_combo = QComboBox()
        self._openrgb_color_source_combo.addItems(["dominant", "secondary", "tertiary", "average"])
        form.addRow("Color source:", self._openrgb_color_source_combo)

        test_rgb_btn = QPushButton("Test RGB")
        test_rgb_btn.setFixedHeight(26)
        test_rgb_btn.clicked.connect(self._on_test_rgb)
        form.addRow("", test_rgb_btn)

        self._refresh_openrgb_status()

        # ── Waybar ──
        form.addRow(QLabel(""))
        wb_header = QLabel("<b>Waybar</b>")
        wb_header.setStyleSheet("font-size: 12px; color: #ccc;")
        form.addRow("", wb_header)

        self._waybar_status_label = QLabel()
        self._waybar_status_label.setStyleSheet("font-size: 11px;")
        form.addRow("Status:", self._waybar_status_label)
        self._refresh_waybar_status()

        wb_btn_row = QHBoxLayout()
        wb_config_btn = QPushButton("Copy Waybar config snippet")
        wb_config_btn.setFixedHeight(26)
        wb_config_btn.clicked.connect(self._on_copy_waybar_config)
        wb_btn_row.addWidget(wb_config_btn)

        wb_css_btn = QPushButton("Copy CSS snippet")
        wb_css_btn.setFixedHeight(26)
        wb_css_btn.clicked.connect(self._on_copy_waybar_css)
        wb_btn_row.addWidget(wb_css_btn)

        wb_install_btn = QPushButton("Install module")
        wb_install_btn.setFixedHeight(26)
        wb_install_btn.clicked.connect(self._on_install_waybar_module)
        wb_btn_row.addWidget(wb_install_btn)

        wb_btn_row.addStretch()
        form.addRow("", wb_btn_row)

        wb_info = QLabel(
            "The module shows your current wallpaper name with a colored dot matching "
            "its dominant color. Updates every 5 seconds."
        )
        wb_info.setWordWrap(True)
        wb_info.setStyleSheet("font-size: 11px; color: #888; padding-left: 8px;")
        form.addRow("", wb_info)

        return box

    def _refresh_openrgb_status(self) -> None:
        from mural.utils.openrgb import is_available
        if is_available():
            self._openrgb_status_label.setText("Connected to OpenRGB")
            self._openrgb_status_label.setStyleSheet("font-size: 11px; color: #00C853;")
        else:
            self._openrgb_status_label.setText(
                "OpenRGB not running — enable SDK server in OpenRGB settings"
            )
            self._openrgb_status_label.setStyleSheet("font-size: 11px; color: #888;")

    def _on_test_rgb(self) -> None:
        from mural.utils.openrgb import is_available, set_all_devices_color
        self._refresh_openrgb_status()
        if not is_available():
            return
        ok = set_all_devices_color(255, 0, 128)
        if ok:
            self._openrgb_status_label.setText("Test sent — Mural pink (255, 0, 128)")
            self._openrgb_status_label.setStyleSheet("font-size: 11px; color: #00C853;")
        else:
            self._openrgb_status_label.setText("Failed to send color")
            self._openrgb_status_label.setStyleSheet("font-size: 11px; color: #FF5252;")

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
}
#custom-mural.active {
    color: @foreground;
}"""

    def _refresh_waybar_status(self) -> None:
        if self._WAYBAR_MODULE_PATH.exists():
            self._waybar_status_label.setText(
                f"Installed at {self._WAYBAR_MODULE_PATH}"
            )
            self._waybar_status_label.setStyleSheet("font-size: 11px; color: #00C853;")
        else:
            self._waybar_status_label.setText(
                "Not installed — click 'Install module' to install"
            )
            self._waybar_status_label.setStyleSheet("font-size: 11px; color: #888;")

    def _on_copy_waybar_config(self) -> None:
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(self._WAYBAR_CONFIG_SNIPPET)
        self._waybar_status_label.setText("Waybar config snippet copied to clipboard")
        self._waybar_status_label.setStyleSheet("font-size: 11px; color: #00C853;")

    def _on_copy_waybar_css(self) -> None:
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(self._WAYBAR_CSS_SNIPPET)
        self._waybar_status_label.setText("CSS snippet copied to clipboard")
        self._waybar_status_label.setStyleSheet("font-size: 11px; color: #00C853;")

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
            self._waybar_status_label.setStyleSheet("font-size: 11px; color: #FF5252;")

    # ------------------------------------------------------------------
    # Screensaver section
    # ------------------------------------------------------------------

    def _build_screensaver_section(self) -> QGroupBox:
        box = QGroupBox("Screensaver")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)

        self._screensaver_enabled_chk = QCheckBox("Enable as KDE screensaver")
        form.addRow("Screensaver:", self._screensaver_enabled_chk)

        self._screensaver_timeout_spin = QSpinBox()
        self._screensaver_timeout_spin.setRange(1, 120)
        self._screensaver_timeout_spin.setSuffix(" min")
        self._screensaver_timeout_spin.setFixedWidth(90)
        form.addRow("Delay:", self._screensaver_timeout_spin)

        self._auto_sddm_update_chk = QCheckBox(
            "Auto-update SDDM login screen when display locks"
        )
        form.addRow("", self._auto_sddm_update_chk)

        sddm_info = QLabel(
            "When your screen locks, Mural captures a still frame of your current "
            "wallpaper and sets it as the SDDM login background. "
            "Requires polkit authentication."
        )
        sddm_info.setWordWrap(True)
        sddm_info.setStyleSheet("font-size: 11px; color: #888; padding-left: 8px;")
        form.addRow("", sddm_info)

        self._sddm_lock_status_label = QLabel("Not yet captured")
        self._sddm_lock_status_label.setStyleSheet("font-size: 11px; color: #888;")
        form.addRow("Lock snapshot:", self._sddm_lock_status_label)

        capture_btn = QPushButton("Capture SDDM Screenshot Now")
        capture_btn.setFixedHeight(26)
        capture_btn.clicked.connect(self._on_capture_sddm_now)
        form.addRow("", capture_btn)

        btn_row = QHBoxLayout()
        install_btn = QPushButton("Install KDE Screensaver")
        install_btn.setFixedHeight(26)
        install_btn.clicked.connect(self._on_install_screensaver)
        btn_row.addWidget(install_btn)

        sddm_btn = QPushButton("Set SDDM Background")
        sddm_btn.setFixedHeight(26)
        sddm_btn.clicked.connect(self._on_set_sddm_background)
        btn_row.addWidget(sddm_btn)
        btn_row.addStretch()
        form.addRow("", btn_row)

        self._screensaver_status_label = QLabel()
        self._screensaver_status_label.setWordWrap(True)
        self._screensaver_status_label.setStyleSheet("font-size: 11px; color: #888;")
        form.addRow("", self._screensaver_status_label)

        self._sddm_copy_cmd: str = ""
        copy_row = QHBoxLayout()
        self._sddm_copy_btn = QPushButton("Copy sudo command")
        self._sddm_copy_btn.setFixedHeight(24)
        self._sddm_copy_btn.hide()
        self._sddm_copy_btn.clicked.connect(self._on_copy_sddm_cmd)
        copy_row.addWidget(self._sddm_copy_btn)
        copy_row.addStretch()
        form.addRow("", copy_row)

        return box

    @staticmethod
    def _detect_sddm_theme() -> str:
        import configparser
        for conf_path in (
            Path("/etc/sddm.conf"),
            Path("/etc/sddm.conf.d/sddm.conf"),
            Path("/usr/lib/sddm/sddm.conf.d/sddm.conf"),
        ):
            if conf_path.exists():
                try:
                    cfg = configparser.ConfigParser()
                    cfg.read(str(conf_path))
                    theme = cfg.get("Theme", "Current", fallback="")
                    if theme:
                        return theme
                except Exception:
                    pass
        return ""

    def _on_capture_sddm_now(self) -> None:
        """Trigger an immediate SDDM screenshot via the Core Service."""
        if not self._core:
            self._sddm_lock_status_label.setText("Core Service not connected")
            self._sddm_lock_status_label.setStyleSheet("font-size: 11px; color: #FF5252;")
            return
        self._sddm_lock_status_label.setText("Capturing…")
        self._sddm_lock_status_label.setStyleSheet("font-size: 11px; color: #888;")
        try:
            ok = bool(self._core.CaptureSddmScreenshot())
        except Exception as exc:
            self._sddm_lock_status_label.setText(f"Error: {exc}")
            self._sddm_lock_status_label.setStyleSheet("font-size: 11px; color: #FF5252;")
            return
        import datetime
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        if ok:
            self._sddm_lock_status_label.setText(f"Last updated: {ts}")
            self._sddm_lock_status_label.setStyleSheet("font-size: 11px; color: #00C853;")
        else:
            self._sddm_lock_status_label.setText(f"Capture failed at {ts}")
            self._sddm_lock_status_label.setStyleSheet("font-size: 11px; color: #FF5252;")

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
            self._screensaver_status_label.setStyleSheet("font-size: 11px; color: #00C853;")
        except Exception as exc:
            self._screensaver_status_label.setText(f"Install failed: {exc}")
            self._screensaver_status_label.setStyleSheet("font-size: 11px; color: #FF5252;")

    def _on_set_sddm_background(self) -> None:
        import threading
        from mural.backend.discovery import find_lwe_binary

        binary = find_lwe_binary()
        if not binary:
            self._screensaver_status_label.setText("lwe binary not found.")
            return

        wallpaper = ""
        if self._core:
            try:
                monitors = list(self._core.GetMonitors())
                if monitors:
                    wallpaper = self._core.GetCurrentWallpaper(monitors[0]) or ""
            except Exception:
                pass

        if not wallpaper:
            self._screensaver_status_label.setText("No wallpaper currently active.")
            return

        output_dir = Path("~/.local/share/mural").expanduser()
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / "sddm_background.jpg"
        self._screensaver_status_label.setText("Capturing screenshot…")
        self._screensaver_status_label.setStyleSheet("font-size: 11px; color: #888;")
        self._sddm_copy_btn.hide()

        def _worker() -> None:
            import subprocess as _sp
            try:
                result = _sp.run(
                    [str(binary), "--screenshot", str(output_path),
                     "--screenshot-delay", "2", "--bg", wallpaper],
                    timeout=15, capture_output=True,
                )
                if result.returncode == 0 and output_path.exists():
                    theme = self._detect_sddm_theme()
                    if theme:
                        cmd = (
                            f"sudo cp {output_path} "
                            f"/usr/share/sddm/themes/{theme}/background.jpg"
                        )
                        self._sddm_copy_cmd = cmd
                        msg = f"Saved: {output_path}\nTheme: {theme}\nRun: {cmd}"
                        self._sddm_copy_btn.show()
                    else:
                        msg = f"Saved: {output_path}\n(SDDM theme not detected — copy manually)"
                    self._screensaver_status_label.setText(msg)
                    self._screensaver_status_label.setStyleSheet(
                        "font-size: 11px; color: #00C853;"
                    )
                else:
                    self._screensaver_status_label.setText("Screenshot failed.")
                    self._screensaver_status_label.setStyleSheet(
                        "font-size: 11px; color: #FF5252;"
                    )
            except _sp.TimeoutExpired:
                self._screensaver_status_label.setText("Screenshot timed out.")
                self._screensaver_status_label.setStyleSheet(
                    "font-size: 11px; color: #FF5252;"
                )
            except Exception as exc:
                self._screensaver_status_label.setText(f"Error: {exc}")
                self._screensaver_status_label.setStyleSheet(
                    "font-size: 11px; color: #FF5252;"
                )

        threading.Thread(target=_worker, daemon=True, name="sddm-screenshot").start()

    def _on_copy_sddm_cmd(self) -> None:
        if self._sddm_copy_cmd:
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText(self._sddm_copy_cmd)
            self._screensaver_status_label.setText(
                self._screensaver_status_label.text() + "\n✓ Copied to clipboard"
            )

    # ------------------------------------------------------------------
    # App Rules section
    # ------------------------------------------------------------------

    def _build_app_rules_section(self) -> QGroupBox:
        box = QGroupBox("App Rules")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)

        self._app_list_edit = QPlainTextEdit()
        self._app_list_edit.setPlaceholderText(
            "one process name per line, e.g.\nsteam\nobs\nblender"
        )
        self._app_list_edit.setFixedHeight(72)
        form.addRow("Pause when these\napps are running:", self._app_list_edit)

        note = QLabel("Process names are matched case-insensitively. "
                       "Checked every 10 seconds.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #888; font-size: 11px;")
        form.addRow("", note)

        self._app_rule_status_label = QLabel()
        self._app_rule_status_label.setStyleSheet("font-size: 11px; color: #888;")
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
            self._battery_status_label.setStyleSheet("font-size: 11px; color: #FFA000;")
        elif status == "ac":
            self._battery_status_label.setText("On AC power")
            self._battery_status_label.setStyleSheet("font-size: 11px; color: #00C853;")
        else:
            self._battery_status_label.setText("Unknown power source")
            self._battery_status_label.setStyleSheet("font-size: 11px; color: #888;")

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
            self._app_rule_status_label.setStyleSheet("font-size: 11px; color: #FFA000;")
        else:
            self._app_rule_status_label.setText("Running")
            self._app_rule_status_label.setStyleSheet("font-size: 11px; color: #00C853;")

    # ------------------------------------------------------------------
    # Library section
    # ------------------------------------------------------------------

    def _build_library_section(self) -> QGroupBox:
        box = QGroupBox("Library")
        layout = QVBoxLayout(box)
        layout.setSpacing(6)

        btn_row = QHBoxLayout()
        gen_btn = QPushButton("Generate missing thumbnails")
        gen_btn.setFixedHeight(28)
        gen_btn.clicked.connect(self._on_generate_thumbnails)
        btn_row.addWidget(gen_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self._thumb_gen_label = QLabel()
        self._thumb_gen_label.setStyleSheet("font-size: 11px; color: #888;")
        self._thumb_gen_label.hide()
        layout.addWidget(self._thumb_gen_label)

        return box

    def _on_generate_thumbnails(self) -> None:
        """Generate thumbnails for wallpapers that have none, in a background thread."""
        import threading
        from mural.backend.discovery import find_lwe_binary
        from mural.utils.thumbnail_gen import generate_thumbnail, thumbnail_cache_path

        binary = find_lwe_binary()
        if not binary:
            self._thumb_gen_label.setText("lwe binary not found — cannot generate thumbnails")
            self._thumb_gen_label.show()
            return

        dirs = _scan_library_dirs()
        candidates: list[str] = []
        for wp_dir in dirs:
            proj = wp_dir / "project.json"
            if not proj.exists():
                continue
            for name in ("preview.jpg", "preview.png", "preview.gif", "thumbnail.jpg"):
                if (wp_dir / name).exists():
                    break
            else:
                out_path = thumbnail_cache_path(str(wp_dir))
                if not out_path.exists():
                    candidates.append(str(wp_dir))

        if not candidates:
            self._thumb_gen_label.setText("All wallpapers already have thumbnails.")
            self._thumb_gen_label.show()
            return

        total = len(candidates)
        self._thumb_gen_label.setText(f"Generating thumbnails: 0/{total}…")
        self._thumb_gen_label.show()
        done: list[int] = [0]
        lwe_str = str(binary)

        def _worker() -> None:
            for path in candidates:
                out = thumbnail_cache_path(path)
                generate_thumbnail(lwe_str, path, str(out))
                done[0] += 1
                self._thumb_gen_label.setText(
                    f"Generating thumbnails: {done[0]}/{total}…"
                )
            self._thumb_gen_label.setText(
                f"Done — generated thumbnails for {done[0]} wallpaper(s)."
            )

        threading.Thread(target=_worker, daemon=True, name="thumb-gen").start()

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

        note = QLabel("Toggled via Ctrl+Shift+D. Restart lwe after saving.")
        note.setStyleSheet("font-size: 11px; color: #888;")
        form.addRow("", note)

        return box

    def toggle_dev_mode(self) -> None:
        """Show or hide the Developer section (called from MainWindow)."""
        self._dev_section.setVisible(not self._dev_section.isVisible())

    # ------------------------------------------------------------------
    # Autostart section
    # ------------------------------------------------------------------

    def _build_autostart_section(self) -> QGroupBox:
        box = QGroupBox("Autostart")
        layout = QVBoxLayout(box)

        self._autostart_chk = QCheckBox(
            "Start Mural Core Service automatically at login\n"
            "(enables/disables the mural-core.service systemd user unit)"
        )
        layout.addWidget(self._autostart_chk)

        service_row = QHBoxLayout()
        self._service_status_label = QLabel()
        self._service_status_label.setStyleSheet("font-size: 11px;")
        service_row.addWidget(self._service_status_label)
        service_row.addStretch()

        restart_btn = QPushButton("Restart Core Service")
        restart_btn.setFixedHeight(28)
        restart_btn.clicked.connect(self._restart_service)
        service_row.addWidget(restart_btn)

        stop_btn = QPushButton("Stop Core Service")
        stop_btn.setFixedHeight(28)
        stop_btn.clicked.connect(self._stop_service)
        service_row.addWidget(stop_btn)

        layout.addLayout(service_row)
        self._refresh_service_status()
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
            non_kde_note.setStyleSheet("color: #888; font-size: 11px;")
            layout.addWidget(non_kde_note)

        commands = (
            ("Pause / Resume", "mural-cli toggle"),
            ("Stop / Start", "mural-cli stop toggle"),
            ("Mute / Unmute", "mural-cli mute"),
            ("Hide / Show desktop icons", "mural-cli icons"),
            ("Next wallpaper", "mural-cli next"),
            ("Random wallpaper", "mural-cli random"),
        )
        table = QTableWidget(len(commands), 2)
        table.setHorizontalHeaderLabels(["Action", "CLI command"])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        table.setFixedHeight(210)
        for row, (action, cmd) in enumerate(commands):
            table.setItem(row, 0, QTableWidgetItem(action))
            table.setItem(row, 1, QTableWidgetItem(cmd))
        layout.addWidget(table)

        btn_row = QHBoxLayout()
        install_btn = QPushButton("Install KDE Shortcuts")
        install_btn.setFixedHeight(26)
        install_btn.clicked.connect(self._on_install_hotkeys)
        btn_row.addWidget(install_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self._hotkeys_status_label = QLabel()
        self._hotkeys_status_label.setStyleSheet("font-size: 11px; color: #888;")
        layout.addWidget(self._hotkeys_status_label)

        instructions = QLabel(
            "After installing, open System Settings → Keyboard → Shortcuts → "
            "\"Mural Wallpaper Controls\" to assign keys."
        )
        instructions.setWordWrap(True)
        instructions.setStyleSheet("color: #888; font-size: 11px;")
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
            self._hotkeys_status_label.setStyleSheet("font-size: 11px; color: #4CAF50;")
        except Exception as exc:
            self._hotkeys_status_label.setText(f"Install failed: {exc}")
            self._hotkeys_status_label.setStyleSheet("font-size: 11px; color: #FF5252;")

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
                    "GPU: not detected (nvidia-smi / rocm-smi not found)"
                )
        except Exception:
            self._gpu_info_label.setText("GPU: query failed")

    def _refresh_service_status(self) -> None:
        """Update the service status label."""
        enabled = _service_is_enabled()
        running = False
        if self._core:
            try:
                status = self._core.GetStatus()
                running = bool(status.get("running", False))
            except Exception:
                pass

        status_parts = []
        status_parts.append("enabled" if enabled else "disabled")
        status_parts.append("running" if running else "stopped")
        self._service_status_label.setText(
            f"mural-core.service: {' · '.join(status_parts)}"
        )
        colour = "#00C853" if running else "#FF5252"
        self._service_status_label.setStyleSheet(f"font-size: 11px; color: {colour};")

    def _restart_service(self) -> None:
        ok = _systemctl_user("restart", _SYSTEMD_UNIT)
        self._status_label.setText(
            "Core Service restarted." if ok else "Failed to restart Core Service."
        )
        self._refresh_service_status()

    def _stop_service(self) -> None:
        ok = _systemctl_user("stop", _SYSTEMD_UNIT)
        self._status_label.setText(
            "Core Service stopped." if ok else "Failed to stop Core Service."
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
        self._playlist_spin.setValue(s.get("playlist_interval_minutes", 0))
        pywal_source = s.get("pywal_source", "disabled")
        idx = self._pywal_source_combo.findData(pywal_source)
        self._pywal_source_combo.setCurrentIndex(max(idx, 0))
        self._show_now_playing_chk.setChecked(s.get("show_now_playing", True))
        self._mpris_to_wallpaper_chk.setChecked(s.get("mpris_to_wallpaper", False))
        self._openrgb_sync_chk.setChecked(s.get("openrgb_sync", False))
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

        self._refresh_battery_status()
        self._refresh_app_rule_status()
        self._refresh_schedule_status()

    def _collect_settings(self) -> dict[str, Any]:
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
            # Without a working engine there would be no wallpaper at all.
            "engine_path": (
                self._engine_path_edit.text().strip() if self._check_engine()
                else self._settings.get("engine_path", "")
            ),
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
            "playlist_interval_minutes": self._playlist_spin.value(),
            "monitor_assignments": self._collect_monitor_assignments(),
            "pywal_source": self._pywal_source_combo.currentData(),
            "show_now_playing": self._show_now_playing_chk.isChecked(),
            "mpris_to_wallpaper": self._mpris_to_wallpaper_chk.isChecked(),
            "openrgb_sync": self._openrgb_sync_chk.isChecked(),
            "openrgb_color_source": self._openrgb_color_source_combo.currentText(),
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
            "activity_wallpapers": {
                row["activity_id"]: row.get("path", "")
                for row in self._activity_rows
                if row.get("path")
            },
            "pause_app_list": pause_app_list,
            "time_schedule_enabled": self._sched_enabled_chk.isChecked(),
            "time_schedule": schedule,
        }

    def _save(self) -> None:
        """Write settings to disk and apply changes to the Core Service."""
        # Keep what has no control here, like the library folders.
        self._settings = {**_load_settings(), **self._collect_settings()}
        _save_settings(self._settings)

        errors: list[str] = []

        # Restart lwe with new playback flags via Core Service.
        if self._core:
            try:
                self._core.ApplySettings()
            except Exception as exc:
                errors.append(f"D-Bus: {exc}")

        # Apply autostart via systemctl.
        want_autostart = self._settings["autostart"]
        current_enabled = _service_is_enabled()
        if want_autostart and not current_enabled:
            if not _systemctl_user("enable", _SYSTEMD_UNIT):
                errors.append("Could not enable mural-core.service")
        elif not want_autostart and current_enabled:
            if not _systemctl_user("disable", _SYSTEMD_UNIT):
                errors.append("Could not disable mural-core.service")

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

    def _reset_to_defaults(self) -> None:
        """Reset all widgets to default values (does not save until Save is clicked)."""
        self._settings = dict(_DEFAULT_SETTINGS)
        self._populate_from_settings()
        self._status_label.setText("Defaults loaded — click Save to apply.")

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh_profiles()
        self._refresh_gpu_info()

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
        for row in (self._fade_transition_chk, self._fade_duration_row, self._transition_mode_combo):
            self._transition_form.setRowVisible(row, not transitions_too)
        self._transition_form.setRowVisible(self._transition_picker, transitions_too)
        self._transition_form.setRowVisible(self._gapless_note, gapless and not transitions_too)
        self._transition_form.setRowVisible(self._transition_note, not gapless and not transitions_too)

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
            self._settings["mute_audio"] = muted
            self._mute_chk.setChecked(muted)

    def refresh_monitors(self) -> None:
        """Show the monitors that are connected now."""
        self._refresh_monitors()

    def set_core_proxy(self, proxy: Any) -> None:
        """Update the Core Service proxy (called when service becomes available).

        Args:
            proxy: A dasbus proxy for ``com.mural.Core``.
        """
        self._core = proxy
        self._automation.set_core(proxy)
        self._refresh_monitors()
        self._refresh_service_status()
        self._refresh_playlist_status()
        self._refresh_battery_status()
        self._refresh_app_rule_status()
        self._refresh_schedule_status()
        self._refresh_activities()
        self._refresh_profiles()
