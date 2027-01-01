# tests/test_starting.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What changes while an engine is starting must not get lost.

It starts in three steps: Mural waits a moment for more changes, then the
engine loads and doesn't answer yet, and then it can be told something.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from pathlib import Path

import pytest

import mural.backend.runner as runner_mod
from mural.backend.runner import BackendRunner, WallpaperAssignment
from mural.core import options
from mural.core.options import WallpaperOptions
from tests.test_live_switching import Engine, _isolate, _own_engine, _playback


def _slow(engine: Engine, folder: Path, seconds: float) -> Engine:
    """It loads for so long before it answers."""
    delay = folder / "delay"
    delay.write_text(str(seconds))
    engine.binary.write_text(engine.binary.read_text().replace(
        "server = socket.socket", f"import time; time.sleep(float(open({str(delay)!r}).read()))\nserver = socket.socket"
    ))
    return engine


@pytest.fixture
def engine(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    # loading takes longer than Mural waits for the first picture
    monkeypatch.setattr(runner_mod, "_READY_TIMEOUT", 0.3)
    return _slow(_own_engine(tmp_path), tmp_path, 1.2)


@pytest.fixture
def make(engine):
    runners = []

    def _make(binary=engine.binary, **more) -> BackendRunner:
        runners.append(BackendRunner(
            binary_path=binary, **{"on_running_changed": lambda _running: None, **_playback(), **more}))
        return runners[-1]

    yield _make
    for runner in runners:
        runner.stop()


def _assign(folder: Path, name: str, scaling: str = "default") -> list[WallpaperAssignment]:
    (folder / name).mkdir(exist_ok=True)
    return [WallpaperAssignment(monitor="DP-3", wallpaper=str(folder / name), scaling=scaling)]


def _told(engine: Engine, name: str) -> list:
    return [request[name] for request in engine.requests("set-playback") if name in request]


def test_a_pause_reaches_an_engine_that_loads_for_long(tmp_path, engine, make):
    runner = make()
    runner.start(_assign(tmp_path, "one"))
    engine.wait_for(engine.starts)
    runner.pause()
    assert runner.paused
    engine.wait_for(lambda: _told(engine, "paused") == [True])
    runner.resume()
    engine.wait_for(lambda: _told(engine, "paused") == [True, False])
    assert engine.starts() == 1


def test_going_on_while_it_loads_changes_nothing(tmp_path, engine, make):
    runner = make()
    runner.start(_assign(tmp_path, "one"))
    engine.wait_for(engine.starts)
    runner.pause()
    runner.resume()
    runner.start(_assign(tmp_path, "one"))  # the service does this, too
    engine.wait_for(lambda: engine.requests("status"))
    time.sleep(0.4)
    assert _told(engine, "paused")[-1:] in ([], [False])
    assert engine.starts() == 1, "it would have to load everything again"


def test_sound_and_speed_are_told_once_it_has_loaded(tmp_path, engine, make):
    runner = make()
    runner.start(_assign(tmp_path, "one"))
    engine.wait_for(engine.starts)
    for volume in (90, 70, 50):
        runner.update_playback(**_playback(volume=volume))
    runner.update_playback(**_playback(volume=50, mute_audio=True, fps_limit=24))
    engine.wait_for(lambda: _told(engine, "volume"))
    assert (_told(engine, "volume"), _told(engine, "muted"), _told(engine, "fps")) == ([50], [True], [24])
    assert engine.starts() == 1, "it would have to load everything again"


def test_options_are_told_once_it_has_loaded(tmp_path, engine, make):
    runner = make()
    assignments = _assign(tmp_path, "one")
    runner.start(assignments)
    engine.wait_for(engine.starts)
    options.save(assignments[0].wallpaper, "DP-3", WallpaperOptions({"zoom": 150}, {"color": "1 0 0"}))
    runner.apply_options()
    engine.wait_for(lambda: engine.requests("set-properties"))
    assert engine.requests("set-properties")[0]["properties"] == {"color": "1 0 0"}
    assert engine.requests("set-display")[0]["display"] == {"zoom": 150}
    assert engine.starts() == 1


def test_a_wallpaper_chosen_while_it_loads_is_shown(tmp_path, engine, make):
    runner = make()
    runner.start(_assign(tmp_path, "one"))
    engine.wait_for(engine.starts)
    runner.pause()
    runner.start(_assign(tmp_path, "two"))
    engine.wait_for(lambda: engine.starts() == 2)
    engine.wait_for(lambda: _told(engine, "paused")[-1:] == [True])
    assert runner._control.request("status")["screens"] == {"DP-3": str(tmp_path / "two")}


def test_monitors_are_heard_of_after_a_long_start(tmp_path, engine, make):
    seen = []
    runner = make(on_screens_changed=seen.append)
    runner.start(_assign(tmp_path, "one"))
    engine.wait_for(lambda: seen and seen[-1])
    assert list(seen[-1]) == ["DP-3"]


@pytest.mark.parametrize("change", ["setting", "engine"])
def test_a_restart_keeps_the_wallpaper_that_was_just_chosen(tmp_path, engine, make, change):
    (tmp_path / "delay").write_text("0")
    runner = make()
    runner.start(_assign(tmp_path, "one"))
    engine.wait_for(lambda: engine.requests("status"))
    runner.start(_assign(tmp_path, "two"))
    if change == "setting":
        runner.update_playback(**_playback(clamping="border"))
    else:
        other = tmp_path / "other-engine"
        other.write_text(engine.binary.read_text())
        other.chmod(0o755)
        runner.use_engine(other)
    engine.wait_for(lambda: engine.starts() == 2)
    time.sleep(0.5)
    engine.wait_for(lambda: runner._control.path.exists())
    assert runner._control.request("status")["screens"] == {"DP-3": str(tmp_path / "two")}
    assert engine.starts() == 2


def test_a_scaling_that_is_reset_before_the_start(tmp_path, engine, make):
    (tmp_path / "delay").write_text("0")
    runner = make()
    runner.start(_assign(tmp_path, "one", scaling="fit"))
    runner.set_scaling("DP-3", "default")
    engine.wait_for(engine.starts)
    assert runner._shown_options["DP-3"].display == {}


def test_changed_options_do_not_bring_the_old_wallpaper_back(tmp_path, engine, make, monkeypatch):
    (tmp_path / "delay").write_text("0")
    runner = make()
    one = _assign(tmp_path, "one")
    runner.start(one)
    engine.wait_for(lambda: engine.requests("status"))
    chooser = threading.Thread(target=runner.start, args=(_assign(tmp_path, "two"),))

    def _has_to_load_again(*_args):
        if not chooser.ident:
            chooser.start()
            time.sleep(0.1)  # now it waits for the end of this change
        return False

    time.sleep(0.3)
    monkeypatch.setattr(runner, "_change_options", _has_to_load_again)
    options.save(one[0].wallpaper, "DP-3", WallpaperOptions({}, {"color": "1 0 0"}))
    runner.apply_options()
    engine.wait_for(lambda: engine.requests("set-wallpaper"))
    time.sleep(0.5)
    assert engine.requests("set-wallpaper")[-1]["path"] == str(tmp_path / "two")


def test_a_pause_while_it_waits_after_a_crash(tmp_path, engine, make):
    (tmp_path / "delay").write_text("0")
    runner = make()
    runner.start(_assign(tmp_path, "one"))
    engine.wait_for(lambda: engine.requests("status"))
    os.kill(runner.pid, signal.SIGKILL)
    time.sleep(0.2)
    runner.pause()
    assert runner.paused
    engine.wait_for(lambda: engine.starts() == 2 and _told(engine, "paused") == [True])
    os.kill(runner.pid, signal.SIGKILL)
    time.sleep(0.2)
    runner.stop()
    time.sleep(2.2)
    assert engine.starts() == 2, "stopping counts as well"


def test_stopping_between_two_engines_without_a_socket(tmp_path, engine, make):
    plain = tmp_path / "plain"
    plain.mkdir()
    engine = Engine(plain, "")
    runner = make(engine.binary, transition_mode="sequential", fade_transition=False)
    runner.start(_assign(tmp_path, "one"))
    engine.wait_for(engine.starts)
    time.sleep(0.2)
    runner.start(_assign(tmp_path, "two"))
    engine.wait_for(lambda: runner.pid is None)
    runner.stop()
    time.sleep(0.8)
    assert engine.starts() == 1 and not runner.is_running()


def test_options_saved_in_the_moment_of_the_start(tmp_path, engine, make, monkeypatch):
    (tmp_path / "delay").write_text("0")
    runner = make()
    one = _assign(tmp_path, "one")
    build = runner._build_command

    def _build_and_save(*args):
        command = build(*args)
        options.save(one[0].wallpaper, "DP-3", WallpaperOptions({}, {"color": "1 0 0"}))
        return command

    monkeypatch.setattr(runner, "_build_command", _build_and_save)
    runner.start(one)
    engine.wait_for(engine.starts)
    runner.apply_options()
    engine.wait_for(lambda: engine.requests("set-properties"))
    assert engine.requests("set-properties")[0]["properties"] == {"color": "1 0 0"}


def test_an_engine_that_does_not_go_on_is_replaced(tmp_path, engine, make, monkeypatch):
    (tmp_path / "delay").write_text("0")
    runner = make()
    runner.start(_assign(tmp_path, "one"))
    engine.wait_for(lambda: engine.requests("status"))
    time.sleep(0.5)
    runner.pause()
    with monkeypatch.context() as broken:
        broken.setattr(runner, "_ask", lambda *_args, **_kw: False)
        runner.resume()
    engine.wait_for(lambda: engine.starts() == 2)
    assert not runner.paused and runner.is_running()
