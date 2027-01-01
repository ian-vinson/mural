# tests/test_pausing.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Why the wallpapers stand still, and whether one can go on."""

from __future__ import annotations

import json
import time

import pytest

from mural import cli
from mural.adapters.plasma_windows import Windows
from mural.core import pausing, shortcuts
from mural.core.automation import Rule
from tests.test_monitors import _started, _wallpaper


def _status(**why):
    return {"running": True, "paused": bool(why), "pause": json.dumps(why), "stopped_by_user": "stopped" in why,
            "paused_by_user": "manual" in why}


@pytest.mark.parametrize(("why", "says", "resume"), [
    ({}, "", False),
    ({"manual": ""}, "Paused: you paused it", True),
    ({"battery": ""}, "Paused: on battery", False),
    ({"battery": "", "fullscreen": "steam_app_440", "manual": ""},
     "Paused: you paused it, fullscreen game, on battery", False),
    ({"fullscreen": "Firefox"}, "Paused: fullscreen app (Firefox)", False),
    ({"fullscreen": ""}, "Paused: fullscreen app", False),
    ({"app": "blender", "rule": "Kdenlive"}, "Paused: blender is running, your rule for Kdenlive", False),
    ({"stopped": "", "manual": ""}, "Stopped: you paused it, you stopped it", True),
    ({"vram": ""}, "Stopped: graphics memory is low", False),
    ({"something new": ""}, "Paused", False),
])
def test_words(why, says, resume):
    assert pausing.sentence(_status(**why)) == says
    assert pausing.can_resume(_status(**why)) is resume


def test_a_helper_from_before_the_update():
    assert pausing.sentence({"paused": True}) == "Paused" and not pausing.can_resume({"paused": True})
    assert pausing.sentence({}) == ""


def test_every_reason_of_the_helper_has_words():
    import re
    from pathlib import Path

    from mural.core import service
    code = Path(service.__file__).read_text(encoding="utf-8")
    used = set(re.findall(r'_set_pause\("(\w+)"', code)) | set(re.findall(r'_pause_reasons\.add\("(\w+)"', code))
    assert len(used) >= 9 and used <= set(pausing._WORDS)


@pytest.fixture
def core(tmp_path, monkeypatch):
    names = {"org.mozilla.firefox.desktop": "Firefox"}
    monkeypatch.setattr(shortcuts, "app_name", lambda name: names.get(name, ""))
    core, _engine = _started(tmp_path, _wallpaper(tmp_path, "one"), _wallpaper(tmp_path, "two"))
    core._windows, core._app_pause_name = Windows(), ""
    yield core
    core._runner.stop()


def test_what_is_paused_one_way_can_go_on_the_other_way(core):
    core.SetEnabled(False)  # mural-cli pause
    assert core._runner.paused and core._why_paused() == {"manual": ""}
    assert core.TogglePause() is False and not core._runner.paused  # the window
    assert core.TogglePause() is True and core._runner.paused
    core.SetEnabled(True)  # mural-cli resume
    assert not core._runner.paused and not core._pause_reasons


def test_every_reason_is_told_and_all_have_to_end(core):
    core._windows = Windows((("org.mozilla.firefox", True),), False, False)
    core._check_window_state_pause()
    core.SetEnabled(False)
    core._active_rules = [Rule("r", "app", "pause", app="kdenlive")]
    core._set_pause("rule", True, "pause")
    assert core._why_paused() == {"fullscreen": "Firefox", "manual": "", "rule": "kdenlive"}
    assert core.TogglePause() is True and core._runner.paused, "the others still hold them"
    core._set_pause("rule", False, "pause")
    assert core._runner.paused
    core._windows = Windows()
    core._check_window_state_pause()
    assert not core._runner.paused


@pytest.mark.parametrize("how", ["pause", "stop"])
def test_a_pause_counts_while_the_engine_is_about_to_start(tmp_path, monkeypatch, how):
    """A game that is fullscreen while the service starts, or right after a change"""
    core, engine = _started(tmp_path, _wallpaper(tmp_path, "one"), _wallpaper(tmp_path, "two"))
    try:
        core._runner.stop()
        before = len(engine.requests("set-playback"))
        core._apply_all()
        assert not core._runner.is_running(), "it waits for more changes first"
        core._set_pause("fullscreen", True, how)
        if how == "pause":
            engine.wait_for(lambda: [r["paused"] for r in engine.requests("set-playback")][before:] == [True])
            assert core._runner.is_running() and core._runner.paused
        else:
            time.sleep(1)
            assert not core._runner.is_running()
        core._set_pause("fullscreen", False, how)
        if how == "pause":
            engine.wait_for(lambda: [r["paused"] for r in engine.requests("set-playback")][-1:] == [False])
        engine.wait_for(core._runner.is_running)
    finally:
        core._runner.stop()


class _Core:
    def __init__(self, **why):
        self.why, self.toggled = why, 0

    def GetStatus(self):
        return {**_status(**self.why), "monitors": [], "engine": json.dumps({"path": "/bin/true"})}

    def TogglePause(self):
        self.toggled += 1

    def __getattr__(self, name):
        if not name[0].isupper():
            raise AttributeError(name)
        return lambda *_args: "{}" if name.endswith("Status") else "[]"


@pytest.mark.parametrize(("why", "button", "action", "checked"), [
    ({}, False, "Pause Wallpapers", False),
    ({"manual": ""}, True, "Resume Wallpapers", False),
    ({"battery": ""}, False, "Keep Wallpapers Paused", False),
    ({"battery": "", "manual": ""}, False, "Keep Wallpapers Paused", True),
])
def test_the_window_offers_what_works(window, why, button, action, checked):
    core = _Core(**why)
    here = window(core)
    assert here._resume_btn.isHidden() is not button
    assert here.pause_action.text().replace("&", "") == action and here.pause_action.isChecked() is checked
    here._resume_btn.click()
    assert core.toggled == 1
    core.why = {}
    here._update_status_bar()
    assert here._resume_btn.isHidden() and here.pause_action.text() == "&Pause Wallpapers"


def test_the_command_line_says_the_truth(monkeypatch, capsys):
    core = _Core(battery="")
    monkeypatch.setattr(cli, "_get_proxy", lambda: core)
    cli.cmd_resume(None)
    assert capsys.readouterr().out == "Paused: on battery\n"
    core.why = {"manual": ""}
    cli.cmd_status(None)
    said = capsys.readouterr().out
    assert "Paused: you paused it" in said and "Go on with: mural-cli resume" in said
    core.why = {}
    cli.cmd_toggle(None)
    assert capsys.readouterr().out == "Wallpaper rendering resumed.\n"
