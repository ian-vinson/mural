"""Transitions: which one is chosen, what the engine is asked for, and where they are set."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mural.backend import transitions  # noqa: E402
from mural.backend.runner import BackendRunner  # noqa: E402
from mural.core import service  # noqa: E402
from mural.core.playlist import Playlist  # noqa: E402
from mural.gui import settings_tab  # noqa: E402
from mural.gui.playlist_tab import PlaylistTab  # noqa: E402
from mural.gui.transition_picker import TransitionPicker  # noqa: E402
from tests.test_live_switching import Engine, _assign, _isolate  # noqa: E402

APP = QApplication.instance() or QApplication([])
ALL = transitions.EFFECTS
ABLE = {"switches_live": True, "engine": json.dumps({"options": ["--fps"], "transitions": list(ALL)})}
UNABLE = {"switches_live": True, "engine": json.dumps({"options": ["--fps"]})}


def test_settings_that_make_no_sense():
    assert transitions.in_settings({}) == ("fade", 1500, [])
    assert transitions.in_settings({"fade_transition": False})[0] == "none"
    assert transitions.in_settings({"fade_transition": False, "transition": "ice"})[0] == "ice"
    assert transitions.in_settings({"transition": "sparkle", "transition_ms": "x", "transition_pool": 3}) == (
        "fade", 1500, []
    )
    assert transitions.in_settings({"transition": "", "transition_ms": 9e99, "transition_pool": ["ice", 1]}) == (
        "fade", 3000, ["ice"]
    )


def test_what_the_engine_is_asked_for():
    assert transitions.pick("ice", 700, [], ALL) == {"effect": "ice", "duration": 700}
    assert transitions.pick("none", 700, [], ALL) is None
    assert transitions.pick("ice", 700, [], ["fade"]) is None
    assert {transitions.pick("random", 1, ["ice", "fade"], ALL)["effect"] for _ in range(80)} == {"ice", "fade"}
    assert transitions.pick("random", 1, ["ice"], ["fade"]) is None
    assert len({transitions.pick("random", 1, [], ALL)["effect"] for _ in range(2000)}) == len(ALL)


@pytest.mark.parametrize("able", [True, False])
def test_only_engines_that_can_are_asked(tmp_path, monkeypatch, able):
    _isolate(monkeypatch, tmp_path)
    described = {"name": "x", "version": "1", "options": ["--control-socket", "--screen-root", "--bg"],
                 "commands": ["set-wallpaper"], **({"transitions": ["fade", "ice"]} if able else {})}
    engine = Engine(tmp_path, "--control-socket <path>", json.dumps(described))
    asked = []

    def choose(monitor, path, effects):
        asked.append((monitor, path, list(effects)))
        return {"effect": "ice", "duration": 300}

    runner = BackendRunner(
        binary_path=engine.binary, on_running_changed=lambda _running: None, transition_for=choose,
    )
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        runner.start(_assign(tmp_path, "two"))
        engine.wait_for(lambda: engine.requests("set-wallpaper"))
        request = engine.requests("set-wallpaper")[0]
        if able:
            assert request["transition"] == {"effect": "ice", "duration": 300}
            assert asked == [("DP-3", str(tmp_path / "two"), ["fade", "ice"])]
        else:
            assert "transition" not in request and not asked
    finally:
        runner.stop()


def _core(tmp_path, monkeypatch, *playlists, rules=()):
    saved = []
    monkeypatch.setattr(service, "_cfg", {"transition": "clouds", "transition_ms": 900})
    core = SimpleNamespace(
        _playlists=SimpleNamespace(all=lambda: list(playlists), get=lambda i: {p.id: p for p in playlists}.get(i),
                                   save=lambda: saved.append(1)),
        _active_rules=list(rules), _playlist_went_on={"p": "/a"},
    )
    core.transition_for = lambda *args: service.MuralCoreService._transition_for(core, *args)
    core.set = lambda *args: service.MuralCoreService.SetPlaylistTransition(core, *args)
    return core


def test_a_playlist_can_have_its_own(tmp_path, monkeypatch):
    playlist = Playlist("p", "P", ["/a", "/b"], monitor_assignments=["DP-3"])
    core = _core(tmp_path, monkeypatch, playlist)
    assert core.transition_for("DP-3", "/a", ALL) == {"effect": "clouds", "duration": 900}
    assert core.set("p", "bricks", 50) and playlist.transition_ms == transitions.SHORTEST_MS
    assert core.transition_for("DP-3", "/a", ALL) == {"effect": "bricks", "duration": 100}
    # chosen by hand, or on another monitor: the one in the settings
    assert core.transition_for("DP-3", "/b", ALL)["effect"] == "clouds"
    assert core.transition_for("HDMI-A-1", "/a", ALL)["effect"] == "clouds"
    assert core.set("p", "none", 1500) and core.transition_for("DP-3", "/a", ALL) is None
    assert not core.set("p", "sparkle", 1500) and not core.set("q", "ice", 1500)

    core._active_rules = [SimpleNamespace(then="playlist", target="p")]
    core.set("p", "ice", 1500)
    assert core.transition_for("HDMI-A-1", "/a", ALL)["effect"] == "ice"


def test_playlists_keep_it():
    playlist = Playlist("p", "P", transition="ice", transition_ms=300)
    again = Playlist.from_dict(json.loads(json.dumps(playlist.to_dict())))
    assert (again.transition, again.transition_ms) == ("ice", 300)
    old = Playlist.from_dict({"id": "p", "name": "P"})
    assert (old.transition, old.transition_ms) == ("", 1500)
    assert Playlist.from_dict({"id": "p", "transition": ["x"], "transition_ms": None}).transition == ""


def test_picker_shows_what_matters():
    picker = TransitionPicker()
    changes = []
    picker.changed.connect(lambda: changes.append(picker.choice()))
    picker.show_choice("random", 700, ["ice", "fade"])
    assert not changes and set(picker.choice()[2]) == {"ice", "fade"}
    assert not picker.pool_button.isHidden() and picker.pool_button.text() == "From 2 of 27…"
    picker._tick_all(True)
    assert changes == [("random", 700, [])]
    picker._tick_all(False)
    assert picker.pool_button.text() == "From all of 27…" and picker.choice()[2] == []
    picker.effects.setCurrentIndex(picker.effects.findData("none"))
    assert picker.pool_button.isHidden() and picker.duration.isHidden()
    assert changes[-1][0] == "none"
    assert TransitionPicker(for_playlist=True).choice() == ("", 1500, [])


def test_settings_page(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", tmp_path / "settings.json")
    (tmp_path / "settings.json").write_text(json.dumps(
        {"transition": "random", "transition_ms": 800, "transition_pool": ["ice"]}))
    tab = settings_tab.SettingsTab()
    form = tab._transition_form
    tab.show_engine_abilities(ABLE)
    assert form.isRowVisible(tab._transition_picker) and not form.isRowVisible(tab._no_transitions_note)
    assert tab._older_box.isHidden()
    tab.show_engine_abilities(UNABLE)
    assert not form.isRowVisible(tab._transition_picker) and form.isRowVisible(tab._no_transitions_note)
    assert not tab._older_box.isHidden() and tab._older_form.isRowVisible(tab._gapless_note)

    tab._transition_picker.duration.setValue(1200)
    tab._save()
    saved = json.loads((tmp_path / "settings.json").read_text())
    assert (saved["transition"], saved["transition_ms"], saved["transition_pool"]) == ("random", 1200, ["ice"])


def test_playlist_page():
    calls = []
    playlist = Playlist("p", "P", transition="ice", transition_ms=300).to_dict()
    core = SimpleNamespace(
        GetPlaylists=lambda: json.dumps([playlist]), GetMonitors=lambda: [],
        SetPlaylistTransition=lambda *args: calls.append(args) or True,
    )
    tab = PlaylistTab(core_proxy=core)
    tab._playlists, tab._selected_id = [playlist], "p"
    tab._populate_editor(playlist)
    assert tab._transition_picker.choice()[:2] == ("ice", 300) and not calls
    tab._transition_picker.effects.setCurrentIndex(tab._transition_picker.effects.findData("bricks"))
    assert calls == [("p", "bricks", 300)] and playlist["transition"] == "bricks"
    tab.show_engine_abilities(UNABLE)
    assert not tab._transition_picker.isEnabled()
    tab.show_engine_abilities(ABLE)
    assert tab._transition_picker.isEnabled()
