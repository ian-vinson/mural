# tests/test_commands.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Commands to stop, mute and hide icons, and their shortcuts."""

from __future__ import annotations

import configparser
import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QAction  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mural import cli, config  # noqa: E402
from mural.adapters import plasma_desktop  # noqa: E402
from mural.adapters.plasma_desktop import HIDDEN_ICONS_BUS_NAME, PlasmaDesktop  # noqa: E402
from mural.core import service  # noqa: E402
from mural.gui.mainwindow import MainWindow  # noqa: E402
from mural.gui.settings_tab import SettingsTab  # noqa: E402
from tests import test_automation  # noqa: E402
from tests.test_live_switching import _install_plugin, _isolate, _own_engine  # noqa: E402

APP = QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "settings")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings" / "settings.json")
    monkeypatch.setattr(service, "_cfg", config.MuralConfig())
    monkeypatch.setattr(test_automation.automation, "AUTOMATION_FILE", tmp_path / "automation.json")
    monkeypatch.setattr(test_automation.playlist, "PLAYLISTS_FILE", tmp_path / "playlists.json")
    monkeypatch.setattr(test_automation.profiles, "PROFILES_FILE", tmp_path / "profiles.json")


# --- stop, mute, icons -------------------------------------------------------


def test_stopping_until_somebody_wants_a_wallpaper(tmp_path):
    engine = _own_engine(tmp_path)
    core = test_automation._service(tmp_path, engine)
    try:
        core._apply_all()
        engine.wait_for(lambda: engine.starts() == 1)
        core.SetStopped(True)
        assert not core._runner.is_running()
        core._set_pause("app", True, "pause")
        core._set_pause("app", False, "pause")
        assert not core._runner.is_running()  # other reasons don't bring it back
        core.SetStopped(False)
        engine.wait_for(lambda: engine.starts() == 2)
        for want in (lambda: core.TogglePause(), lambda: core.SetEnabled(True),
                     lambda: core.SetWallpaper("A", str(tmp_path / "4"))):
            core.SetStopped(True)
            assert not core._runner.is_running()
            want()
            engine.wait_for(core._runner.is_running)
            assert not core._pause_reasons
    finally:
        core._runner.stop()


def test_muting_is_remembered_and_changes_nothing_else(tmp_path):
    core = test_automation._service(tmp_path)
    config.SETTINGS_FILE.parent.mkdir()
    config.SETTINGS_FILE.write_text('{"fps_limit": 44, "own": [1]}')
    applied = []
    core.ApplySettings = lambda: applied.append(1)
    core.SetMuted(True)
    assert json.loads(config.SETTINGS_FILE.read_text()) == {"fps_limit": 44, "own": [1], "mute_audio": True}
    assert applied == [1]


def test_damaged_settings_are_left_alone():
    config.SETTINGS_FILE.parent.mkdir()
    config.SETTINGS_FILE.write_text("{broken")
    assert not config.MuralConfig().change(mute_audio=True)
    assert config.SETTINGS_FILE.read_text() == "{broken"
    assert [p.name for p in config.SETTINGS_FILE.parent.iterdir()] == ["settings.json"]


def test_hiding_icons_needs_a_plugin_that_can(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "none"))
    core = test_automation._service(tmp_path)
    assert not core.SetIconsHidden(True)
    asked = []
    core._plasma_desktop = PlasmaDesktop(None, tmp_path)
    core._plasma_desktop._call = lambda *request: asked.append((request[3], request[-1][0])) or ("",)
    core._plasma_desktop._script.run = lambda _script: True
    _install_plugin(tmp_path, "0.2.0")
    assert not core.SetIconsHidden(True)
    _install_plugin(tmp_path, "0.3.0")
    assert core.SetIconsHidden(True) and core.SetIconsHidden(True)
    assert core.SetIconsHidden(False)
    assert [a for a in asked if a[1] == HIDDEN_ICONS_BUS_NAME] == [
        ("RequestName", HIDDEN_ICONS_BUS_NAME), ("ReleaseName", HIDDEN_ICONS_BUS_NAME),
    ]
    plugin = plasma_desktop.Path(__file__).parent.parent / "plasma-plugin"
    assert HIDDEN_ICONS_BUS_NAME in (plugin / "contents/ui/main.qml").read_text()


def test_commands(monkeypatch):
    calls = []

    class Core:
        def GetStatus(self):
            return {"stopped_by_user": True, "muted": False, "icons_hidden": True}

        def __getattr__(self, name):
            return lambda value: calls.append((name, value)) or name != "SetIconsHidden" or value is False

    monkeypatch.setattr(cli, "_get_proxy", Core)
    for words, call, code in (
        ("stop", ("SetStopped", True), 0), ("stop toggle", ("SetStopped", False), 0), ("start", ("SetStopped", False), 0),
        ("mute", ("SetMuted", True), 0), ("mute off", ("SetMuted", False), 0),
        ("icons", ("SetIconsHidden", False), 0), ("icons hide", ("SetIconsHidden", True), 1),
    ):
        with pytest.raises(SystemExit) as end:
            cli.main(words.split())
        assert calls.pop() == call and end.value.code == code, words


def test_file_for_kde_lists_every_action(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    from mural.gui import settings_tab

    monkeypatch.setattr(settings_tab.shutil, "which", lambda name, **_: "/x/mural-cli" if name == "mural-cli" else None)
    SettingsTab()._on_install_hotkeys()
    file = configparser.ConfigParser(interpolation=None)
    file.optionxform = str
    file.read(tmp_path / "kglobalaccel" / "mural-hotkeys.desktop")
    entry = file["Desktop Entry"]
    assert "NoDisplay" not in entry and entry["X-KDE-GlobalShortcutType"] == "Service"
    actions = entry["Actions"].strip(";").split(";")
    assert {f"Desktop Action {name}" for name in actions} == set(file.sections()[1:])
    parser = cli.build_parser()
    for name in actions:
        command = file[f"Desktop Action {name}"]["Exec"].split()
        assert command[0] == "/x/mural-cli"
        parser.parse_args(command[1:])


def test_mute_from_elsewhere_keeps_other_changes():
    tab = SettingsTab()
    tab._disable_mouse_chk.setChecked(True)
    before = tab._mute_chk.isChecked()
    tab.show_muted(not before)
    assert tab._mute_chk.isChecked() != before and tab._disable_mouse_chk.isChecked()


def test_menu_entries_show_and_change_what_the_service_says():
    calls, status = [], {"stopped_by_user": False, "muted": True, "can_hide_icons": False}

    class Window:
        _switch, _show_status = MainWindow._switch, MainWindow._show_status

        def __init__(self):
            self.stop_action, self.mute_action, self.icons_action = (QAction(checkable=True) for _ in range(3))
            self.previous_action = QAction()
            self._preview = SimpleNamespace(show_earlier=lambda _earlier: None)
            self._settings_tab = SettingsTab()
            self._playlist_tab = SimpleNamespace(show_engine_abilities=lambda _status: None)
            self._known_monitors, self._shown_problem = [], ""
            self._core = type("Core", (), {"SetMuted": lambda _self, on: calls.append(on)})()

        def _update_status_bar(self):
            self._show_status(status)

    window = Window()
    window._update_status_bar()
    assert window.mute_action.isChecked() and window._settings_tab._mute_chk.isChecked()
    assert window.stop_action.isEnabled() and not window.icons_action.isEnabled()
    window._switch("SetMuted", False)
    assert calls == [False]
    status.clear()  # a service from before the update
    window._update_status_bar()
    assert not window.stop_action.isEnabled() and not window.mute_action.isEnabled()
