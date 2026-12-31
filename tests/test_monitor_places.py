# tests/test_monitor_places.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Where the monitors are, in words, and that this never gets into a monitor's name."""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mural.backend import steam  # noqa: E402
from mural.core import library  # noqa: E402
from mural.gui import monitors, settings_tab  # noqa: E402
from mural.gui.automation import RuleDialog, describe  # noqa: E402
from mural.gui.library_tab import LibraryTab  # noqa: E402
from mural.gui.mainwindow import MainWindow, _PreviewPanel  # noqa: E402
from mural.gui.monitors import MonitorBox, MonitorCombo, places  # noqa: E402
from mural.gui.monitors_dialog import MonitorsDialog  # noqa: E402
from mural.gui.platform_tab import PlatformTab  # noqa: E402
from mural.gui.playlist_tab import PlaylistTab  # noqa: E402
from mural.gui.settings_tab import SettingsTab  # noqa: E402
from mural.gui.wallpaper_card import WallpaperInfo  # noqa: E402

APP = QApplication.instance() or QApplication([])
STACKED = {"DP-3": QRect(0, 0, 3440, 1440), "HDMI-A-1": QRect(0, 1440, 3440, 1440)}
BESIDE = {"DP-3": QRect(1920, 0, 1920, 1080), "HDMI-A-1": QRect(0, 0, 1920, 1080)}


@pytest.fixture
def arrange(monkeypatch):
    """Arranges the monitors the way a test says, as if somebody did it in the system settings."""
    now = {}
    monkeypatch.setattr(monitors.Layout, "_rects", staticmethod(lambda: dict(now)))

    def _arrange(rects):
        now.clear()
        now.update(rects)
        monitors.layout().read()

    _arrange(STACKED)
    yield _arrange
    monkeypatch.undo()
    monitors.layout().read()


# --- the words ------------------------------------------------------------------


@pytest.mark.parametrize("rects, expected", [
    ([(0, 0, 1920, 1080)], [""]),
    ([(0, 0, 3440, 1440), (0, 1440, 3440, 1440)], ["Top", "Bottom"]),
    ([(0, 0, 1920, 1080), (1920, 0, 1920, 1080)], ["Left", "Right"]),
    # Beside each other, but not at the same height
    ([(0, 0, 2560, 1440), (2560, 500, 1920, 1080)], ["Left", "Right"]),
    # Smaller and in the middle above the other
    ([(760, 0, 1920, 1080), (0, 1080, 3440, 1440)], ["Top", "Bottom"]),
    ([(0, 0, 1920, 1080), (1920, 1080, 1920, 1080)], ["Top Left", "Bottom Right"]),
    ([(0, 0, 100, 100), (100, 0, 100, 100), (200, 0, 100, 100)], ["Left", "Middle", "Right"]),
    ([(0, 0, 100, 100), (100, 0, 100, 100), (0, 100, 100, 100), (100, 100, 100, 100)],
     ["Top Left", "Top Right", "Bottom Left", "Bottom Right"]),
    # One above two
    ([(500, 0, 1920, 1080), (0, 1080, 1920, 1080), (1920, 1080, 1920, 1080)], ["Top", "Bottom Left", "Bottom Right"]),
    # The same picture on both
    ([(0, 0, 1920, 1080), (0, 0, 1920, 1080)], ["", ""]),
    # A few pixels don't matter, nor does where the layout begins
    ([(-1920, 5, 1922, 1080), (0, 0, 1920, 1080)], ["Left", "Right"]),
])
def test_places(rects, expected):
    assert list(places({str(at): QRect(*rect) for at, rect in enumerate(rects)}).values()) == expected


def test_called(arrange):
    assert monitors.called("DP-3") == "DP-3 (Top)" and monitors.called("DP-9") == "DP-9"
    arrange(BESIDE)
    assert monitors.called("DP-3") == "DP-3 (Right)"
    arrange({"DP-3": STACKED["DP-3"]})
    assert monitors.called("DP-3") == "DP-3"


# --- the real name stays apart --------------------------------------------------


class Core:
    def __init__(self):
        self.calls, self.shown, self.names = [], {}, ["DP-3", "HDMI-A-1"]
        self.playlists = [{"id": "p", "name": "Calm", "monitor_assignments": ["HDMI-A-1"], "wallpaper_paths": []}]

    def GetMonitors(self):
        return list(self.names)

    def GetCurrentWallpaper(self, monitor):
        assert monitor in self.names
        return self.shown.get(monitor, "")

    def GetPictureSize(self, monitor):
        return []

    def GetStatus(self):
        return {"switches_live": True}

    def GetPlaylists(self):
        return json.dumps(self.playlists)

    def GetPlaylistStatus(self):
        return "{}"

    def __getattr__(self, name):
        def _call(*args):
            self.calls.append((name, *args))
            return "[]" if name.startswith("Get") else True

        return _call


def test_set_as_wallpaper(arrange, tmp_path):
    core = Core()
    panel = _PreviewPanel(core, None)
    panel.show_wallpaper(WallpaperInfo("w", str(tmp_path), "scene"))
    assert panel._monitor_combo.currentText() == "DP-3 (Top)" and panel.selected_monitor() == "DP-3"
    assert panel._monitor_res_label.text() == "3440×1440"
    panel._monitor_combo.setCurrentIndex(1)
    assert panel._options.target == ("HDMI-A-1", str(tmp_path))
    arrange(BESIDE)
    assert panel._monitor_combo.currentText() == "HDMI-A-1 (Left)" and panel.selected_monitor() == "HDMI-A-1"
    panel.refresh_monitors()
    assert panel.selected_monitor() == "HDMI-A-1"  # the choice stays
    core.calls.clear()
    panel._on_apply()
    assert ("SetWallpaper", "HDMI-A-1", str(tmp_path), "default") in core.calls
    core.shown = {"DP-3": str(tmp_path)}
    panel._fill_arrange_menu()
    actions = {a.text(): a for a in panel._arrange_menu.actions()}
    actions["Copy DP-3 (Right) to HDMI-A-1 (Left)"].trigger()
    assert core.calls[-1] == ("CopyMonitor", "DP-3", "HDMI-A-1")
    core.names = []
    panel.refresh_monitors()
    assert panel.selected_monitor() == "" and panel._monitor_combo.monitors() == []


def test_playlist_page(arrange):
    core = Core()
    page = PlaylistTab(core_proxy=core)
    box = page._mon_checkboxes["DP-3"]
    assert isinstance(box, MonitorBox) and box.text() == "DP-3" and box.accessibleName() == "DP-3 (Top)"
    page._selected_id = "p"
    box.setChecked(True)
    assert ("AssignPlaylistToMonitor", "p", "DP-3") in core.calls


def test_several_monitors(arrange):
    dialog = MonitorsDialog("w", {"DP-3": False, "HDMI-A-1": True}, "DP-3")
    assert dialog.shown["DP-3"].accessibleName() == "DP-3 (Top)"
    assert "options of DP-3 (Top)" in dialog.same_options.text()
    assert dialog.chosen() == {"DP-3": False, "HDMI-A-1": True}


def test_automation(arrange):
    dialog = RuleDialog(None, {"p": "Calm"}, set(), {}, ["DP-3", "HDMI-A-1"])
    dialog.app.setEditText("steam")
    dialog.then.setCurrentIndex(dialog.then.findData("playlist"))
    dialog.monitors["DP-3"].setChecked(False)
    rule = dialog.rule()
    assert rule.monitors == ("HDMI-A-1",)
    assert describe(rule, {"p": "Calm"}, {}).endswith("on HDMI-A-1 (Bottom)")


def test_settings(arrange, tmp_path, monkeypatch):
    monkeypatch.setattr(settings_tab, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", tmp_path / "settings.json")
    core = Core()
    page = SettingsTab(core_proxy=core)
    table = page._monitor_table
    assert [table.item(row, 0).text() for row in (0, 1)] == ["DP-3 (Top)", "HDMI-A-1 (Bottom)"]
    table.cellWidget(1, 2).findChild(settings_tab.QCheckBox).setChecked(False)
    arrange(BESIDE)  # doesn't lose what isn't saved yet
    assert table.item(0, 0).text() == "DP-3 (Right)"
    assert page._collect_monitor_assignments() == {"DP-3": {"enabled": True}, "HDMI-A-1": {"enabled": False}}
    page._on_monitor_playlist_changed("DP-3", table.cellWidget(0, 3))
    table.cellWidget(0, 3).setCurrentIndex(1)
    assert ("AssignPlaylistToMonitor", "p", "DP-3") in core.calls


def test_double_click_in_the_library(arrange, tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "library.json")
    monkeypatch.setattr(settings_tab, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", tmp_path / "settings.json")
    monkeypatch.setattr(steam, "ROOTS", ())
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)
    monkeypatch.setattr(PlatformTab, "_load_page", lambda self, **_: None)
    core = Core()
    window = MainWindow(core_proxy=core)
    window._preview.select_monitor("HDMI-A-1")
    window._library_tab.wallpaper_apply_requested.emit(WallpaperInfo("w", str(tmp_path), "scene"))
    assert ("SetWallpaper", "HDMI-A-1", str(tmp_path), "default") in core.calls
    assert window.statusBar().currentMessage() == "Applied 'w' to HDMI-A-1 (Bottom)"
    window._status_timer.stop()


# --- what they look like --------------------------------------------------------


def _ink(widget, left, right):
    image = widget.grab().toImage()
    background = image.pixelColor(right - 1, image.height() // 2)
    return sum(image.pixelColor(x, y) != background for x in range(left, right) for y in range(4, image.height() - 4))


def test_place_is_drawn_beside_the_name_and_can_be_clicked(arrange):
    box = MonitorBox("DP-3")
    box.resize(box.sizeHint())
    beside = box.width() - 24
    assert _ink(box, beside, box.width()) > 10
    QTest.mouseClick(box, Qt.MouseButton.LeftButton, pos=QPoint(beside + 5, box.height() // 2))
    assert box.isChecked()
    wide = box.sizeHint().width()
    arrange({"DP-3": STACKED["DP-3"]})
    assert box.sizeHint().width() < wide  # it's the only one now
    box.resize(wide, box.height())
    assert _ink(box, beside, box.width()) == 0


def test_combo_without_monitors(arrange):
    combo, said = MonitorCombo(), []
    combo.chosen.connect(said.append)
    combo.set_monitors([])
    assert combo.monitor() == "" and combo.currentText() == "(no monitors detected)"
    combo.set_monitors(["DP-3", "HDMI-A-1"])
    assert not said and combo.choose("HDMI-A-1") and said == ["HDMI-A-1"]
    assert not combo.choose("DP-9")
    combo.resize(combo.sizeHint())
    combo.grab()
