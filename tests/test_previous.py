# tests/test_previous.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Going back to earlier wallpapers."""

from __future__ import annotations

import json
import shutil
from types import SimpleNamespace

import pytest

from mural.core import history
from mural.core.history import History
from tests.test_monitors import _started, _wallpaper


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(history, "time", SimpleNamespace(time=lambda: now[0]))
    return now


def _show(notes, clock, monitor, *paths):
    for path in paths:
        clock[0] += 60
        notes.remember({monitor: path})


def test_twenty_are_remembered_for_each_monitor(tmp_path, clock):
    paths = [_wallpaper(tmp_path, f"w{n}") for n in range(30)]
    notes = History()
    _show(notes, clock, "A", *paths)
    _show(notes, clock, "B", *paths[:2])
    now, back = paths[-1], []
    notes = History()  # as after a restart
    while now := notes.go_back("A", now):
        back.append(now)
    assert back == paths[9:29][::-1]
    assert notes.go_back("B", paths[1]) == paths[0]


def test_deleted_and_hidden_ones_are_skipped(tmp_path, clock):
    paths = [_wallpaper(tmp_path, f"w{n}") for n in range(4)]
    notes = History(hidden=lambda path: path == paths[1])
    _show(notes, clock, "A", *paths)
    shutil.rmtree(paths[2])
    assert notes.go_back("A", paths[3]) == paths[0]
    assert notes.go_back("A", paths[0]) == ""


def test_the_same_one_again_is_no_step(tmp_path, clock):
    one, two = _wallpaper(tmp_path, "one"), _wallpaper(tmp_path, "two")
    notes = History()
    _show(notes, clock, "A", one, two, two, two)
    assert notes.go_back("A", two) == one


def test_a_damaged_file_is_an_empty_history(tmp_path):
    for text in ("{", '{"version": 1, "items": {"A": 3, "B": [["/x"]]}}', '{"version": 9, "items": {}}'):
        history.HISTORY_FILE.write_text(text)
        assert History().before("A", "") == ""


def test_the_last_change_is_undone_wherever_it_was(tmp_path, clock):
    one, two, three = (_wallpaper(tmp_path, name) for name in ("one", "two", "three"))
    core, _engine = _started(tmp_path, one, two)
    core.GetMonitors = lambda: ["A", "B"]
    try:
        clock[0] += 60
        assert core.SetWallpaperOn(["A", "B"], three)
        clock[0] += 60
        assert core.SetWallpaperOn(["B"], one)
        assert core.PreviousWallpaper("") and core.shown() == {"A": three, "B": three}
        assert core.PreviousWallpaper("") and core.shown() == {"A": one, "B": two}
        assert not core.PreviousWallpaper("") and core.shown() == {"A": one, "B": two}
    finally:
        core._runner.stop()


def test_one_monitor_goes_back_alone(tmp_path, clock):
    one, two, three = (_wallpaper(tmp_path, name) for name in ("one", "two", "three"))
    core, _engine = _started(tmp_path, one, two)
    core.GetMonitors = lambda: ["A", "B"]
    try:
        clock[0] += 60
        core.SetWallpaperOn(["A", "B"], three)
        assert core._on_each_monitor()["B"]["before"] == two
        assert core.PreviousWallpaper("B") and core.shown() == {"A": three, "B": two}
        assert not core.PreviousWallpaper("C")
        # What couldn't be shown is not something to go back to.
        core._history.remember({"A": "/broken"})
        core._history.forget("A", "/broken")
        assert core._history.before("A", three) == one
    finally:
        core._runner.stop()


class _Core:
    def __init__(self, before):
        self.before, self.asked = before, []

    def GetStatus(self):
        shown = {m: {"wallpaper": "/now", "playlist": "", "enabled": True, "before": b} for m, b in self.before.items()}
        return {"running": True, "monitors": list(self.before), "engine": json.dumps({"path": "/bin/true"}),
                "shown": json.dumps(shown)}

    def GetMonitors(self):
        return list(self.before)

    def PreviousWallpaper(self, monitor):
        self.asked.append(monitor)
        return False

    def __getattr__(self, name):
        if not name[0].isupper():
            raise AttributeError(name)
        return lambda *_args: "{}" if name.endswith("Status") else "[]"


def test_the_window_goes_back_on_the_chosen_monitor(tmp_path, window):
    core = _Core({"A": "", "B": _wallpaper(tmp_path, "Quiet Hills")})
    here = window(core)
    combo, buttons = here._preview._monitor_combo, here._preview._previous_btns
    combo.choose("A")
    assert len(buttons) == 2 and not any(button.isEnabled() for button in buttons)
    assert "nothing else yet" in buttons[0].toolTip() and here.previous_action.isEnabled()
    combo.choose("B")
    assert all(button.isEnabled() and "Quiet Hills" in button.toolTip() for button in buttons)
    buttons[0].click()
    here.previous_action.trigger()
    assert core.asked == ["B", ""]
    assert here.statusBar().currentMessage() == "There is no earlier wallpaper"
    core.before["B"] = ""
    here._update_status_bar()
    assert not buttons[0].isEnabled() and not here.previous_action.isEnabled()
