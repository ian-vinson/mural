# tests/test_monitor_map.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The map of the monitors that is shown while no wallpaper is selected."""

from __future__ import annotations

import json
import os
import shutil
import time

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from mural.backend import steam  # noqa: E402
from mural.core import library, service  # noqa: E402
from mural.core.history import History  # noqa: E402
from mural.core.monitor_manager import Monitor, MonitorManager  # noqa: E402
from mural.core.playlist import Playlist  # noqa: E402
from mural.core.service import MuralCoreService  # noqa: E402
from mural.gui import mainwindow, monitors, settings_tab  # noqa: E402
from mural.gui.library_tab import LibraryTab  # noqa: E402
from mural.gui.mainwindow import MainWindow, _PreviewPanel  # noqa: E402
from mural.gui.monitor_map import MonitorMap, Showing  # noqa: E402
from mural.gui.platform_tab import PlatformTab  # noqa: E402
from mural.gui.wallpaper_card import WallpaperInfo  # noqa: E402
from mural.utils import real_picture, thumbnail_gen  # noqa: E402

APP = QApplication.instance() or QApplication([])
STACKED = {"DP-3": QRect(0, 0, 3440, 1440), "HDMI-A-1": QRect(760, 1440, 1920, 1080)}


@pytest.fixture(autouse=True)
def _world(tmp_path, monkeypatch):
    monkeypatch.setattr(monitors.Layout, "_rects", staticmethod(lambda: dict(STACKED)))
    monitors.layout().read()
    monkeypatch.setattr(thumbnail_gen, "_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "library.json")
    monkeypatch.setattr(settings_tab, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", tmp_path / "settings.json")
    monkeypatch.setattr(steam, "ROOTS", ())
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)
    monkeypatch.setattr(PlatformTab, "_load_page", lambda self, **_: None)
    monkeypatch.setattr(mainwindow, "_MAP_MS", 50)
    yield
    monkeypatch.undo()
    monitors.layout().read()


def _wallpaper(tmp_path, name, colour):
    folder = tmp_path / "own" / name
    folder.mkdir(parents=True)
    picture = QImage(160, 90, QImage.Format.Format_RGB32)
    picture.fill(colour)
    picture.save(str(folder / "preview.png"))
    (folder / "project.json").write_text(json.dumps({"title": name, "type": "video", "preview": "preview.png"}))
    with Image.open(folder / "preview.png") as image:
        real_picture._save(
            thumbnail_gen.Whole(image.convert("RGB"), image.size), real_picture.wanted(str(folder), (1920, 1080)))
    return str(folder)


class Core:
    def __init__(self, **shown):
        self.shown = {m: {"wallpaper": "", "playlist": "", "enabled": True} for m in STACKED}
        for monitor, now in shown.items():
            self.shown[monitor.replace("_", "-")].update(now)
        self.status, self.fails, self.calls, self.asked = {"running": True}, False, [], 0

    def GetStatus(self):
        self.asked += 1
        if self.fails:
            raise RuntimeError("gone")
        return {"shown": json.dumps(self.shown), "monitors": list(self.shown), "engine": "{}", **self.status}

    def GetMonitors(self):
        return list(self.shown)

    def GetCurrentWallpaper(self, monitor):
        return self.shown[monitor]["wallpaper"]

    def GetPictureSize(self, _monitor):
        return []

    def __getattr__(self, name):
        def _call(*args):
            self.calls.append((name, *args))
            if name in ("GetPlaylistStatus", "GetNowPlaying"):
                return "{}"
            return "[]" if name.startswith("Get") else True

        return _call


def _panel(core):
    panel = _PreviewPanel(core, None)
    panel.resize(400, 800)
    panel.show()
    QTest.qWait(30)
    return panel


def _said(panel):
    return {name: tile.accessibleName() for name, tile in panel._map.tiles.items()}


# --- what it shows --------------------------------------------------------------


def test_tiles_stand_like_the_monitors():
    shown = MonitorMap()
    shown.resize(344, 400)
    shown.tell({m: Showing() for m in STACKED})
    shown.show()
    QTest.qWait(20)
    top, bottom = (shown.tiles[m].geometry() for m in STACKED)
    assert shown.height() == 252
    assert top.bottom() < bottom.top() and top.width() > bottom.width()
    assert abs(top.center().x() - bottom.center().x()) <= 1
    assert abs(top.width() / top.height() - 3440 / 1440) < 0.1


def test_a_monitor_qt_does_not_know():
    shown = MonitorMap()
    shown.resize(400, 400)
    shown.tell({"DP-3": Showing(), "X-1": Showing()})
    assert shown.tiles["X-1"].geometry().left() > shown.tiles["DP-3"].geometry().right()
    alone = MonitorMap()
    alone.tell({})
    alone.resize(300, 100)
    alone.grab()


def test_picture_name_playlist_and_states(tmp_path):
    red = _wallpaper(tmp_path, "Red", Qt.GlobalColor.red)
    core = Core(DP_3={"wallpaper": red, "playlist": "Calm"})
    panel = _panel(core)
    assert _said(panel) == {
        "DP-3": "DP-3 (Top): Red, Playlist: Calm", "HDMI-A-1": "HDMI-A-1 (Bottom): No wallpaper"}

    def _middle():
        image = panel._map.tiles["DP-3"].grab().toImage()
        return image.pixelColor(image.width() - 30, image.height() // 2)

    bright = _middle()
    assert bright.red() > 150 and bright.green() < 40
    for status, state in (
        ({"paused": True, "running": True}, "Paused"),
        ({"paused": True, "stopped_by_user": True, "running": False}, "Stopped"),
        ({"running": False}, "Not running"),
    ):
        core.status = status
        panel.refresh_map()
        assert _said(panel)["DP-3"] == f"DP-3 (Top): Red, Playlist: Calm · {state}"
        assert _said(panel)["HDMI-A-1"].endswith("No wallpaper")
        assert _middle().red() < bright.red() - 40
    core.status, core.shown["DP-3"]["enabled"] = {"running": True}, False
    panel.refresh_map()
    assert _said(panel)["DP-3"].endswith("Turned off in Settings")


def test_it_follows_changes_by_itself(tmp_path):
    red, blue = (_wallpaper(tmp_path, n, c) for n, c in (("Red", Qt.GlobalColor.red), ("Blue", Qt.GlobalColor.blue)))
    core = Core(DP_3={"wallpaper": red})
    panel = _panel(core)
    core.shown["DP-3"]["wallpaper"] = blue  # a playlist
    QTest.qWait(150)
    assert "Blue" in _said(panel)["DP-3"]
    image = panel._map.tiles["DP-3"].grab().toImage()
    assert image.pixelColor(image.width() - 30, image.height() // 2).blue() > 150
    core.fails = True
    QTest.qWait(150)
    assert "helper isn't running" in panel._map_note.text() and "No wallpaper" in _said(panel)["DP-3"]
    core.fails = False
    del core.shown["HDMI-A-1"]
    QTest.qWait(150)
    assert list(panel._map.tiles) == ["DP-3"] and panel._monitor_combo.monitors() == ["DP-3"]


def test_nobody_is_asked_while_it_can_not_be_seen(tmp_path):
    core = Core()
    panel = _panel(core)
    panel.show_wallpaper(WallpaperInfo("w", _wallpaper(tmp_path, "w", Qt.GlobalColor.red)))
    asked = core.asked
    QTest.qWait(200)
    assert core.asked == asked
    panel.show_map()
    panel.hide()
    asked = core.asked
    QTest.qWait(200)
    assert core.asked == asked


def test_a_helper_from_before_an_update(tmp_path):
    core = Core(DP_3={"wallpaper": _wallpaper(tmp_path, "Red", Qt.GlobalColor.red)})
    old = core.GetStatus
    core.GetStatus = lambda: {k: v for k, v in old().items() if k != "shown"}
    assert _said(_panel(core))["DP-3"] == "DP-3 (Top): Red"


def test_without_a_helper():
    panel = _panel(None)
    assert list(panel._map.tiles) == ["DP-3", "HDMI-A-1"] and "helper" in panel._map_note.text()


# --- clicking, and the way back -------------------------------------------------


@pytest.fixture
def window(tmp_path):
    made = []

    def _make(core):
        window = MainWindow(core_proxy=core)
        made.append(window)
        window._library_tab._set_folders([tmp_path / "own"])
        window.show()
        for _ in range(300):
            APP.processEvents()
            if not window._library_tab._scanning:
                break
            time.sleep(0.01)
        return window

    yield _make
    for each in made:
        each._status_timer.stop()
        each.hide()


def test_a_click_opens_the_options_and_there_is_a_way_back(tmp_path, window):
    red, blue = (_wallpaper(tmp_path, n, c) for n, c in (("Red", Qt.GlobalColor.red), ("Blue", Qt.GlobalColor.blue)))
    core = Core(DP_3={"wallpaper": red}, HDMI_A_1={"wallpaper": blue})
    w = window(core)
    panel, cards = w._preview, w._library_tab._path_to_card
    assert panel._pages.currentIndex() == 0 and panel._map.tiles["DP-3"].chosen
    QTest.mouseClick(panel._map.tiles["HDMI-A-1"], Qt.MouseButton.LeftButton)
    assert panel._pages.currentIndex() == 1 and panel._name_label.text() == "Blue"
    assert panel.selected_monitor() == "HDMI-A-1" and panel._options.target == ("HDMI-A-1", blue)
    assert cards[blue]._selected and not cards[red]._selected
    assert "Unrated" in panel._rating_label.text() and not panel._rating_label.visibleRegion().isEmpty()
    panel._back_btn.click()
    assert panel._pages.currentIndex() == 0 and panel._current_info is None
    assert not cards[blue]._selected and not w._library_tab._marked
    assert panel._map.tiles["HDMI-A-1"].chosen
    cards[red].selected.emit(cards[red].info)  # from the library, as always
    assert panel._pages.currentIndex() == 1 and panel.selected_monitor() == "HDMI-A-1"
    w.activateWindow()
    QTest.qWaitForWindowActive(w)
    QTest.keyClick(w, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    QTest.qWait(200)  # as long as a button looks pressed
    assert panel._pages.currentIndex() == 0


def test_empty_and_deleted(tmp_path, window):
    red = _wallpaper(tmp_path, "Red", Qt.GlobalColor.red)
    core = Core(DP_3={"wallpaper": red})
    panel = window(core)._preview
    panel._map.tiles["HDMI-A-1"].click()
    assert panel._pages.currentIndex() == 0 and panel.selected_monitor() == "HDMI-A-1"
    assert panel._map_note.text().endswith("to show it on HDMI-A-1 (Bottom).")
    shutil.rmtree(red)
    panel._map.tiles["DP-3"].click()
    assert panel._pages.currentIndex() == 0 and "isn't installed any more" in panel._map_note.text()


def test_a_wallpaper_that_goes_leads_back_to_the_map(tmp_path, window):
    red = _wallpaper(tmp_path, "Red", Qt.GlobalColor.red)
    w = window(Core())
    card = w._library_tab._path_to_card[red]
    card.selected.emit(card.info)
    w._library_tab.wallpaper_gone.emit(red)
    assert w._preview._pages.currentIndex() == 0


def test_with_the_keyboard():
    core = Core()
    panel = _panel(core)
    tiles = panel._map.tiles
    assert all(tile.focusPolicy() & Qt.FocusPolicy.TabFocus for tile in tiles.values())
    QTest.keyClick(tiles["HDMI-A-1"], Qt.Key.Key_Space)
    assert panel.selected_monitor() == "HDMI-A-1"


def test_long_names_in_small_tiles(tmp_path):
    parent = QWidget()
    shown = MonitorMap(parent)
    shown.resize(60, 60)
    long = _wallpaper(tmp_path, "A very long name that doesn't fit anywhere", Qt.GlobalColor.green)
    shown.tell({"DP-3": Showing(long, "Playlist with a long name", "Paused"), "HDMI-A-1": Showing()}, "DP-3")
    shown.grab()
    assert shown.childAt(QPoint(5, 5)) is shown.tiles["DP-3"]


# --- the service's part ---------------------------------------------------------


def test_service_tells_what_is_on_each_monitor(tmp_path, monkeypatch):
    one, two = (_wallpaper(tmp_path, n, Qt.GlobalColor.red) for n in ("one", "two"))

    class Store:
        def find_monitor_owner(self, monitor):
            return Playlist(id="p", name="Calm", wallpaper_paths=[one]) if monitor == "A" else None

    core = MuralCoreService.__new__(MuralCoreService)
    core._monitor_manager = manager = MonitorManager(config_path=tmp_path / "assigned.json")
    manager._monitors = [Monitor("A", is_primary=True), Monitor("B"), Monitor("C")]
    manager.assign_wallpaper("A", one)
    manager.assign_wallpaper("B", two)
    core._playlists = Store()
    core._history = History()
    settings = {}
    monkeypatch.setattr(type(service._cfg), "get", lambda _self, key, default=None: settings.get(key, default))
    shown = core._on_each_monitor()
    assert shown["A"] == {"wallpaper": one, "playlist": "Calm", "enabled": True, "before": ""}
    assert shown["B"]["wallpaper"] == two and shown["C"] == {"wallpaper": "", "playlist": "", "enabled": True, "before": ""}
    manager.show_temporarily({"A": two})  # a rule
    assert core._on_each_monitor()["A"] == {"wallpaper": two, "playlist": "", "enabled": True, "before": ""}
    manager.show_temporarily({})
    settings["screen_span"] = True
    assert {now["wallpaper"] for now in core._on_each_monitor().values()} == {one}
