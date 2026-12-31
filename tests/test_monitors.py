# tests/test_monitors.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Copying, swapping and sharing between monitors."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mural.backend.runner import BackendRunner  # noqa: E402
from mural.core import options, playlist  # noqa: E402
from mural.core.monitor_manager import MonitorManager  # noqa: E402
from mural.core.options import WallpaperOptions  # noqa: E402
from mural.core.playlist import PlaylistStore  # noqa: E402
from mural.core.history import History
from mural.core.service import MuralCoreService  # noqa: E402
from mural.gui.mainwindow import _PreviewPanel  # noqa: E402
from mural.gui.monitors_dialog import MonitorsDialog  # noqa: E402
from mural.gui.wallpaper_card import WallpaperInfo  # noqa: E402
from tests.test_live_switching import _isolate, _own_engine  # noqa: E402

APP = QApplication.instance() or QApplication([])
RED = WallpaperOptions({"zoom": 150}, {"colour": "1 0 0"})
BLUE = WallpaperOptions({"flip-x": True}, {"colour": "0 0 1"})


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(playlist, "PLAYLISTS_FILE", tmp_path / "playlists.json")


def _wallpaper(tmp_path, name, **properties):
    folder = tmp_path / name
    folder.mkdir()
    (folder / "project.json").write_text(json.dumps(
        {"title": name, "type": "scene", "general": {"properties": properties}}
    ))
    return str(folder)


# --- the service, with an engine ---------------------------------------------


class Service(MuralCoreService):
    """Only what assigns wallpapers, without D-Bus and the desktop."""

    def __init__(self, tmp_path, engine):
        self._monitor_manager = MonitorManager(config_path=tmp_path / "assigned.json")
        self._monitor_manager._monitors = []
        self._playlists = PlaylistStore()
        self._runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
        self._init_automation()
        self._enabled, self._pause_reasons, self._plasma_desktop = True, set(), None
        self._matched, self._theming = None, SimpleNamespace(changed=lambda *_args, **_kw: None)
        self._history = History()

    def shown(self):
        return {a.monitor_name: a.wallpaper for a in self._monitor_manager.active_assignments()}


def _started(tmp_path, first, second):
    engine = _own_engine(tmp_path)
    core = Service(tmp_path, engine)
    core._monitor_manager.assign_wallpaper("A", first)
    core._monitor_manager.assign_wallpaper("B", second)
    core._apply_all()
    engine.wait_for(lambda: engine.requests("status"))
    return core, engine


def test_swapping_takes_options_and_playlists_along(tmp_path):
    one, two = _wallpaper(tmp_path, "one"), _wallpaper(tmp_path, "two")
    options.save(one, "A", RED)
    options.save(two, "B", BLUE)
    core, engine = _started(tmp_path, one, two)
    try:
        playing = core._playlists.create("p")
        playing.monitor_assignments = ["A"]
        assert core.SwapMonitors("A", "B")
        engine.wait_for(lambda: len(engine.requests("set-wallpaper")) == 2)
        asked = {r["screen"]: r for r in engine.requests("set-wallpaper")}
        assert (asked["A"]["path"], asked["B"]["path"]) == (two, one)
        assert asked["A"]["display"]["flip-x"] is True and asked["B"]["display"]["zoom"] == 150
        assert core.shown() == {"A": two, "B": one} and engine.starts() == 1
        assert options.load(one, "B") == RED and options.load(two, "A") == BLUE
        assert playing.monitor_assignments == ["B"]
    finally:
        core._runner.stop()


def test_swapping_the_same_wallpaper_only_swaps_options(tmp_path):
    one = _wallpaper(tmp_path, "one")
    options.save(one, "A", RED)
    options.save(one, "B", BLUE)
    core, engine = _started(tmp_path, one, one)
    try:
        assert core.SwapMonitors("A", "B")
        engine.wait_for(lambda: len(engine.requests("set-display")) == 2)
        assert options.load(one, "A") == BLUE and options.load(one, "B") == RED
        assert not engine.requests("set-wallpaper")
    finally:
        core._runner.stop()


def test_copying(tmp_path):
    one, two = _wallpaper(tmp_path, "one"), _wallpaper(tmp_path, "two")
    options.save(one, "A", RED)
    core, engine = _started(tmp_path, one, two)
    try:
        assert core.CopyMonitor("A", "B")
        engine.wait_for(lambda: engine.requests("set-wallpaper"))
        request, = engine.requests("set-wallpaper")
        assert (request["screen"], request["path"], request["display"]["zoom"]) == ("B", one, 150)
        assert options.load(one, "B") == RED == options.load(one, "A")
        assert not core.CopyMonitor("A", "A") and not core.CopyMonitor("nothing", "A")
        assert not core.SwapMonitors("A", "A") and not core.SwapMonitors("x", "y")
        assert core.shown() == {"A": one, "B": one}
    finally:
        core._runner.stop()


def test_swapping_with_an_empty_monitor(tmp_path):
    one = _wallpaper(tmp_path, "one")
    options.save(one, "A", RED)
    core, engine = _started(tmp_path, one, "")
    try:
        assert core.SwapMonitors("A", "B")
        engine.wait_for(lambda: engine.starts() == 2)
        assert core.shown() == {"B": one} and options.load(one, "B") == RED
    finally:
        core._runner.stop()


def test_several_monitors_at_once(tmp_path):
    one, two = _wallpaper(tmp_path, "one"), _wallpaper(tmp_path, "two")
    options.save(two, "B", BLUE)
    core, engine = _started(tmp_path, one, one)
    try:
        assert core.SetWallpaperOn(["A", "B"], two)
        engine.wait_for(lambda: len(engine.requests("set-wallpaper")) == 2)
        flipped = {r["screen"]: r["display"].get("flip-x", False) for r in engine.requests("set-wallpaper")}
        assert flipped == {"A": False, "B": True}
        assert not core.SetWallpaperOn([], two) and not core.SetWallpaperOn(["A"], "/gone")
        assert not core.SetWallpaperOn(["A"], "") and core.shown() == {"A": two, "B": two}
    finally:
        core._runner.stop()


# --- the window --------------------------------------------------------------


class Core:
    def __init__(self, shown):
        self.shown, self.calls = shown, []

    def GetMonitors(self):
        return list(self.shown)

    def GetCurrentWallpaper(self, monitor):
        return self.shown[monitor]

    def GetPictureSize(self, _monitor):
        return []

    def GetStatus(self):
        return {"switches_live": True}

    def __getattr__(self, name):
        def _call(*args):
            self.calls.append((name, *args))
            return True

        return _call


def _window(path, **shown):
    core = Core(shown)
    panel = _PreviewPanel(core, None)
    panel.show_wallpaper(WallpaperInfo("w", path, "scene"))
    core.calls.clear()
    return panel, core


def _arrange(panel):
    panel._fill_arrange_menu()
    return {a.text(): a for a in panel._arrange_menu.actions() if a.text()}


def test_arrange_menu(tmp_path):
    path = _wallpaper(tmp_path, "w")
    panel, core = _window(path, A=path, B="", C="/x")
    assert not panel._arrange_btn.isHidden()
    actions = _arrange(panel)
    assert actions["Copy A to B"].isEnabled() and not actions["Copy B to A"].isEnabled()
    assert "Copy B to C" not in actions
    actions["Swap A and C"].trigger()
    actions["Copy C to A"].trigger()
    assert core.calls == [("SwapMonitors", "A", "C"), ("CopyMonitor", "C", "A")]


def test_one_monitor_has_nothing_to_arrange(tmp_path):
    panel, _core = _window(_wallpaper(tmp_path, "w"), A="")
    assert panel._arrange_btn.isHidden()


def test_options_shown_after_a_copy_are_the_new_ones(tmp_path):
    path = _wallpaper(tmp_path, "w")
    options.save(path, "B", RED)
    panel, core = _window(path, A=path, B=path)
    core.CopyMonitor = lambda source, target: options.copy_to_monitor(path, source, target) or True
    _arrange(panel)["Copy B to A"].trigger()
    assert panel._options.numbers["zoom"].value() == 150
    panel._options.flush()
    assert options.load(path, "A") == RED


@pytest.mark.parametrize("same", [False, True])
def test_showing_on_several_monitors(tmp_path, monkeypatch, same):
    path = _wallpaper(tmp_path, "w")
    options.save(path, "A", RED)
    options.save(path, "B", BLUE)
    panel, core = _window(path, A=path, B="/x", C="/y")

    def _exec(dialog):
        assert [box.isChecked() for box in dialog.flip.values()] == [False, True, False]
        dialog.flip["A"].setChecked(True)
        dialog.shown["C"].setChecked(False)
        dialog.same_options.setChecked(same)
        return MonitorsDialog.DialogCode.Accepted

    monkeypatch.setattr(MonitorsDialog, "exec", _exec)
    _arrange(panel)["Show This Wallpaper on Several Monitors…"].trigger()
    assert ("SetWallpaperOn", ["A", "B"], path) in core.calls
    mirrored_red = WallpaperOptions({"zoom": 150, "flip-x": True}, RED.properties)
    assert options.load(path, "A") == mirrored_red
    assert options.load(path, "B") == (mirrored_red if same else BLUE)
    assert options.load(path, "C") == WallpaperOptions()


def test_dialog_needs_a_monitor():
    dialog = MonitorsDialog("w", {"A": False}, "A")
    ok = dialog.buttons.button(dialog.buttons.StandardButton.Ok)
    dialog.shown["A"].setChecked(False)
    assert not ok.isEnabled() and not dialog.flip["A"].isEnabled()
    dialog.shown["A"].setChecked(True)
    assert ok.isEnabled() and dialog.chosen() == {"A": False}
