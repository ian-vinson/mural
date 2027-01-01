# tests/test_live_switching.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The engine's control socket, and the wallpaper behind Plasma's icons."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from unittest.mock import patch

import pytest

import mural.backend.runner as runner_mod
from mural.adapters import plasma_desktop
from mural.backend.control import EngineControl
from mural.backend.runner import BackendRunner, WallpaperAssignment
from mural.core import options
from mural.core.options import WallpaperOptions

# Speaks the same protocol as the engine (docs/CONTROL_SOCKET.md there).
FAKE_ENGINE = """\
#!{python}
import json, os, signal, socket, sys
if "--help" in sys.argv:
    print("{help}")
    sys.exit()
if "--capabilities" in sys.argv:
    print({capabilities!r})
    sys.exit()
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
log = open({log!r}, "a")
print("start", os.getpid(), file=log, flush=True)
if "--control-socket" not in sys.argv:
    signal.pause()
path = sys.argv[sys.argv.index("--control-socket") + 1]
server = socket.socket(socket.AF_UNIX)
server.bind(path)
server.listen()
names = [sys.argv[i + 1] for i, word in enumerate(sys.argv) if word == "--screen-root"]
screens = dict(zip(names, [sys.argv[i + 1] for i, word in enumerate(sys.argv) if word == "--bg"]))
while True:
    client = server.accept()[0]
    for line in client.makefile():
        request = json.loads(line)
        print(line.strip(), file=log, flush=True)
        reply = {{"ok": True, "ready": True, "protocol": 1, "screens": screens}}
        if "web" in request.get("path", ""):
            reply = {{"ok": False, "code": "restart-required", "error": "web"}}
        if "broken" in request.get("path", ""):
            reply = {{"ok": False, "code": "load-failed", "error": "broken"}}
        if "off" in request.get("path", ""):
            reply = {{"ok": False, "code": "screens-off", "error": "off"}}
        if request["cmd"] == "subscribe":
            for connected in ({{}}, {{"DP-3": {{"x": 0, "y": 0, "width": 9, "height": 9}}}}):
                client.sendall(json.dumps({{"ok": True, "connected": connected}}).encode() + b"\\n")
            break
        if request["cmd"] == "set-wallpaper" and reply["ok"]:
            screens[request["screen"]] = request["path"]
        if request["cmd"] != "pointer":
            client.sendall(json.dumps(reply).encode() + b"\\n")
"""


class Engine:
    def __init__(self, folder: Path, help_text: str, capabilities: str = "no idea") -> None:
        self.log = folder / "engine.log"
        self.binary = folder / "fake-engine"
        self.binary.write_text(FAKE_ENGINE.format(
            python=sys.executable, log=str(self.log), help=help_text, capabilities=capabilities,
        ))
        self.binary.chmod(0o755)

    def lines(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def starts(self) -> int:
        return sum(line.startswith("start") for line in self.lines())

    def requests(self, cmd: str) -> list[dict]:
        found = [json.loads(line) for line in self.lines() if line.startswith("{")]
        return [request for request in found if request["cmd"] == cmd]

    def wait_for(self, condition) -> None:
        deadline = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < deadline, self.lines()
            time.sleep(0.02)


def _isolate(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(runner_mod, "RUNTIME_DIR", tmp_path / "run")
    monkeypatch.setattr(runner_mod, "_PID_FILE", tmp_path / "run" / "lwe.pid")
    monkeypatch.setattr(runner_mod, "_PROPERTIES_FILE", tmp_path / "live_properties.json")
    monkeypatch.setattr(options, "OPTIONS_FILE", tmp_path / "options.json")
    monkeypatch.setattr(options, "_OLD_FILE", tmp_path / "old.json")
    monkeypatch.setattr(options, "_MONITORS_FILE", tmp_path / "monitors.json")


def _assign(tmp_path: Path, name: str) -> list[WallpaperAssignment]:
    folder = tmp_path / name
    folder.mkdir(exist_ok=True)
    return [WallpaperAssignment(monitor="DP-3", wallpaper=str(folder))]


def test_switches_without_restarting(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--control-socket <path>")
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        pid = runner.pid
        runner.start(_assign(tmp_path, "two"))
        engine.wait_for(lambda: engine.requests("set-wallpaper"))
        assert runner.switches_live
        assert runner.pid == pid
        assert engine.starts() == 1
        request = engine.requests("set-wallpaper")[0]
        assert request["screen"] == "DP-3"
        assert request["path"] == str(tmp_path / "two")
    finally:
        runner.stop()


def test_restarts_when_the_engine_asks_for_it(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--control-socket <path>")
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        old = runner.pid
        runner.start(_assign(tmp_path, "web"))
        engine.wait_for(lambda: engine.starts() == 2)
        assert runner.pid != old

        def _gone() -> bool:
            try:
                os.kill(old, 0)
            except ProcessLookupError:
                return True
            return False

        engine.wait_for(_gone)
        assert runner.is_running()
    finally:
        runner.stop()


def test_broken_wallpaper_keeps_the_engine(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--control-socket <path>")
    failed = []
    runner = BackendRunner(
        binary_path=engine.binary, on_running_changed=lambda _running: None,
        on_wallpaper_failed=lambda *what: failed.append(what),
    )
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        pid = runner.pid
        runner.start(_assign(tmp_path, "broken"))
        engine.wait_for(lambda: engine.requests("set-wallpaper"))
        engine.wait_for(lambda: failed)
        assert failed == [("DP-3", str(tmp_path / "broken"), str(tmp_path / "one"))]
        assert "The engine says: broken. The previous wallpaper stays." in runner.problem
        assert runner.pid == pid
        assert engine.starts() == 1
    finally:
        runner.stop()


def test_pointer_reaches_the_engine(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--control-socket <path>")
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))

        def _sent() -> bool:
            runner.send_pointer("DP-3", 0.25, 0.75, True, False)
            return bool(engine.requests("pointer"))

        engine.wait_for(_sent)
        request = engine.requests("pointer")[0]
        assert (request["screen"], request["x"], request["y"]) == ("DP-3", 0.25, 0.75)
        assert (request["left"], request["right"]) == (True, False)
    finally:
        runner.stop()


def test_engine_without_the_option_never_gets_it(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--bg <path>")
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        assert not runner.supports_control()
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.starts() == 1)
        assert not runner.switches_live
        # Must not raise
        runner.send_pointer("DP-3", 0.5, 0.5, False, False)
    finally:
        runner.stop()


def test_request_without_an_engine_fails(tmp_path):
    control = EngineControl(tmp_path / "nothing.sock")
    with pytest.raises(OSError):
        control.request("status", timeout=0.2)
    control.pointer("DP-3", 0, 0, False, False)
    control.close()


def test_helper_processes_belong_to_their_engine():
    leader = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent("""
            import subprocess, sys, time
            print(subprocess.Popen(["sleep", "30"]).pid, flush=True)
            time.sleep(30)
        """)],
        stdout=subprocess.PIPE, start_new_session=True,
    )
    try:
        helper = int(leader.stdout.readline())
        assert runner_mod._in_group(leader.pid, leader.pid)
        assert runner_mod._in_group(helper, leader.pid)
        assert not runner_mod._in_group(os.getpid(), leader.pid)
    finally:
        os.killpg(leader.pid, signal.SIGKILL)
        leader.wait()
        leader.stdout.close()


def test_helpers_with_a_group_of_their_own_belong_to_their_engine():
    """The browser's helpers are like this, so that stopping the engine doesn't take them first."""
    leader = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent("""
            import subprocess, sys, time
            code = "import subprocess, time; print(subprocess.Popen(['sleep', '30']).pid, flush=True); time.sleep(30)"
            print(subprocess.Popen([sys.executable, "-c", code], start_new_session=True).pid, flush=True)
            time.sleep(30)
        """)],
        stdout=subprocess.PIPE, start_new_session=True,
    )
    helpers = []
    try:
        helpers = [int(leader.stdout.readline()) for _ in range(2)]  # one of the helper, one of its own helper
        for helper in helpers:
            assert os.getpgid(helper) != leader.pid
            assert runner_mod._in_group(helper, leader.pid)
        assert not runner_mod._in_group(os.getpid(), leader.pid)
    finally:
        for pid in (leader.pid, *helpers):
            os.kill(pid, signal.SIGKILL)
        leader.wait()
        leader.stdout.close()


def _alive(engine: Engine) -> list[int]:
    pids = [int(line.split()[1]) for line in engine.lines() if line.startswith("start")]
    return [i for i, pid in enumerate(pids) if Path(f"/proc/{pid}").exists() and
            Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"]


def test_the_wallpaper_on_screen_stays_until_a_new_one_draws(tmp_path, monkeypatch):
    """Also if others are chosen in the meantime, which are never seen."""
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(runner_mod, "_FADE_SECONDS", 0.2)
    engine = Engine(tmp_path, "--control-socket <path>")
    # These are never ready before the file is there.
    engine.binary.write_text(engine.binary.read_text().replace(
        '"ready": True', f'"ready": "web" not in str(screens) or os.path.exists({str(tmp_path / "drawn")!r})'))
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        for number in (2, 3, 4):
            runner.start(_assign(tmp_path, f"web{number}"))
            engine.wait_for(lambda n=number: engine.starts() == n)
            engine.wait_for(lambda n=number: _alive(engine) == [0, n - 1])
        time.sleep(0.6)
        assert _alive(engine) == [0, 3]
        (tmp_path / "drawn").touch()
        time.sleep(0.12)
        assert _alive(engine) == [0, 3]  # the new window is still fading in
        engine.wait_for(lambda: _alive(engine) == [3])
        assert not runner._retiring
    finally:
        runner.stop()
    assert not _alive(engine)


def _page_engine(tmp_path: Path) -> Engine:
    """Like the real one, it reads the data of its pages when it starts, and writes it when it ends, which takes a moment."""
    engine = Engine(tmp_path, "--control-socket <path>")
    engine.binary.write_text(engine.binary.read_text().replace(
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))", textwrap.dedent(f"""\
            import time
            from pathlib import Path
            pages = [Path({str(tmp_path)!r}, Path(word).name + ".data") for word in sys.argv if "/web" in word]
            counts = {{page: int(page.read_text()) if page.exists() else 0 for page in pages}}
            def end(*_):
                time.sleep(0.3)
                for page, count in counts.items():
                    page.write_text(str(count + 10))
                sys.exit(0)
            signal.signal(signal.SIGTERM, end)""")).replace(
        'print("start", os.getpid(), file=log, flush=True)',
        'print("start", os.getpid(), *counts.values(), file=log, flush=True)'))
    return engine


def _show(tmp_path: Path, **names: str) -> list[WallpaperAssignment]:
    for name in names.values():
        (tmp_path / name).mkdir(exist_ok=True)
        kind, number = ("web", 9000 + int(name[3:])) if name.startswith("web") else ("video", 1)
        (tmp_path / name / "project.json").write_text(json.dumps({"type": kind, "workshopid": str(number)}))
    return [WallpaperAssignment(monitor=monitor, wallpaper=str(tmp_path / name)) for monitor, name in names.items()]


def _read(engine: Engine) -> list[list[int]]:
    """What each engine found in the data of its pages"""
    return [[int(word) for word in line.split()[2:]] for line in engine.lines() if line.startswith("start")]


def test_a_page_that_stays_keeps_its_data(tmp_path, monkeypatch):
    """The new engine may only read the data once the old one has written it."""
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(runner_mod, "_FADE_SECONDS", 0.1)
    engine = _page_engine(tmp_path)
    exits = []
    runner = BackendRunner(
        binary_path=engine.binary, on_running_changed=lambda _running: None, on_unexpected_exit=exits.append)
    try:
        runner.start(_show(tmp_path, A="web1", B="video"))
        engine.wait_for(lambda: engine.requests("status"))
        runner.start(_show(tmp_path, A="web1", B="web2"))
        engine.wait_for(lambda: engine.starts() == 2)
        assert _alive(engine) == [1]
        runner.restart()
        engine.wait_for(lambda: engine.starts() == 3)
        assert _read(engine) == [[0], [10, 0], [20, 10]]
        assert runner.is_running() and not exits
    finally:
        runner.stop()
    assert (tmp_path / "web1.data").read_text() == "30"
    assert not _alive(engine) and not runner._retiring


def test_a_page_that_leaves_is_seen_until_the_new_wallpaper_draws(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(runner_mod, "_FADE_SECONDS", 0.3)
    engine = _page_engine(tmp_path)
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_show(tmp_path, A="web1"))
        engine.wait_for(lambda: engine.requests("status"))
        runner.start(_show(tmp_path, A="web2"))
        engine.wait_for(lambda: engine.starts() == 2)
        assert _alive(engine) == [0, 1]
        # Back while the first engine is still there, or just writing the data.
        engine.wait_for(lambda: not runner._retiring)
        runner.start(_show(tmp_path, A="web1"))
        engine.wait_for(lambda: engine.starts() == 3)
        assert _read(engine) == [[0], [0], [10]]
    finally:
        runner.stop()


def test_stopping_while_changing_leaves_nothing_behind(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--control-socket <path>")
    engine.binary.write_text(engine.binary.read_text().replace('"ready": True', '"ready": "web" not in str(screens)'))
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    runner.start(_assign(tmp_path, "one"))
    engine.wait_for(lambda: engine.requests("status"))
    runner.start(_assign(tmp_path, "web2"))
    engine.wait_for(lambda: engine.starts() == 2)
    runner.stop()
    assert not _alive(engine) and not runner._retiring


def _install_plugin(data_home: Path, version: str) -> None:
    folder = data_home / "plasma/wallpapers" / plasma_desktop.PLUGIN_ID
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "metadata.json").write_text(json.dumps({"KPlugin": {"Version": version}}))


def test_only_a_transparent_plugin_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "system"))
    assert not plasma_desktop.plugin_installed()
    _install_plugin(tmp_path, "0.1.0")
    assert not plasma_desktop.plugin_installed()
    _install_plugin(tmp_path, "0.2.0")
    assert plasma_desktop.plugin_installed()
    _install_plugin(tmp_path, "nonsense")
    assert not plasma_desktop.plugin_installed()


def test_bundled_plugin_is_new_enough():
    metadata = Path(__file__).parent.parent / "plasma-plugin/metadata.json"
    version = json.loads(metadata.read_text())["KPlugin"]["Version"]
    assert tuple(map(int, version.split(".")[:2])) >= plasma_desktop._MIN_PLUGIN_VERSION


def test_plasma_script_lists_the_managed_monitors():
    assert "const managed = [[0, 0], [0, 1440]];" in plasma_desktop.plasma_script([(0, 0), (0, 1440)])
    assert "const managed = [];" in plasma_desktop.plasma_script([])


def test_reports_monitors_the_engine_sees(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--control-socket <path>")
    seen: list[dict] = []
    runner = BackendRunner(binary_path=engine.binary, on_screens_changed=seen.append)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: len(seen) == 2)
        assert seen[0] == {}
        assert seen[1]["DP-3"]["width"] == 9
    finally:
        runner.stop()


def test_wallpaper_changed_while_monitors_are_off_is_asked_again(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--control-socket <path>")
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        for count in (1, 2):
            runner.start(_assign(tmp_path, "off"))
            engine.wait_for(lambda count=count: len(engine.requests("set-wallpaper")) == count)
        assert engine.starts() == 1
    finally:
        runner.stop()


def test_says_what_went_wrong(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--control-socket <path>")
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        assert runner.problem == ""
        broken = _assign(tmp_path, "broken")
        (tmp_path / "broken/project.json").write_text('{"title": "My Cat"}')
        runner.start(broken)
        engine.wait_for(lambda: runner.problem)
        assert "My Cat" in runner.problem and "DP-3" in runner.problem
        runner.start(_assign(tmp_path, "two"))
        engine.wait_for(lambda: not runner.problem)
    finally:
        runner.stop()


@pytest.mark.parametrize("setting, option", [
    ("auto", None), ("disabled", "no"), ("nvdec", "nvdec-copy"), ("vaapi", "vaapi-copy"),
])
def test_video_decoder_is_an_engine_option(tmp_path, monkeypatch, setting, option):
    _isolate(monkeypatch, tmp_path)
    for name, choices in (
        ("new", "--clamp --hwdec auto, nvdec-copy, vaapi-copy, or no"), ("old", "--fps --clamp"),
    ):
        (tmp_path / name).mkdir()
        engine = Engine(tmp_path / name, choices)
        runner = BackendRunner(binary_path=engine.binary, video_hwaccel=setting, clamping="border")
        command = runner._build_command(_assign(tmp_path, "one"))
        assert not any("hwdec=" in part for part in command)
        assert command[command.index("--clamp") + 1] == "border"
        if name == "new" and option:
            assert command[command.index("--hwdec") + 1] == option
        else:
            assert "--hwdec" not in command


def test_kscreen_places_are_scaled_and_disabled_monitors_left_out(monkeypatch):
    from mural.core import monitor_manager

    def output(name: str, enabled: bool, y: int) -> dict:
        return {
            "name": name, "enabled": enabled, "connected": True, "scale": 1.25, "priority": 1,
            "pos": {"x": 0, "y": y}, "size": {"width": 3440, "height": 1440},
        }

    text = json.dumps({"outputs": [output("DP-3", True, 1152), output("HDMI-A-1", False, 0)]})
    monkeypatch.setattr(
        monitor_manager.subprocess, "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, stdout=text),
    )
    monitors = monitor_manager._detect_via_kscreen()
    assert [(m.name, m.x, m.y, m.width, m.height) for m in monitors] == [("DP-3", 0, 1152, 2752, 1152)]


def test_waiting_to_restart_leaves_a_newer_engine_alone(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--control-socket <path>")
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        os.kill(runner.pid, signal.SIGKILL)
        engine.wait_for(lambda: not runner.is_running())
        runner.start(_assign(tmp_path, "two"))  # before the restart, a second later
        engine.wait_for(lambda: engine.starts() == 2)
        pid = runner.pid
        time.sleep(1.5)
        assert runner.pid == pid
        assert engine.starts() == 2
        assert runner.switches_live
    finally:
        runner.stop()


@pytest.mark.parametrize("known, shown", [
    ({"A": "/one", "B": "/one"}, "/one"),
    ({"A": "/one", "B": "/two"}, None),
    ({"A": "/one"}, None),
    ({"A": "/one", "B": "/one", "NEW": ""}, None),
    ({"A": "", "B": ""}, None),
])
def test_new_monitor_gets_the_wallpaper_all_others_share(tmp_path, known, shown):
    from mural.core.monitor_manager import Monitor, MonitorManager

    path = tmp_path / "monitors.json"
    path.write_text(json.dumps({name: {"wallpaper": w} for name, w in known.items()}))
    manager = MonitorManager(config_path=path)
    manager.load_assignments()
    manager._monitors = [Monitor("A"), Monitor("NEW")]
    manager.adopt_new_monitors()
    active = {a.monitor_name: a.wallpaper for a in manager.active_assignments()}
    assert active.get("NEW") == shown
    assert json.loads(path.read_text()).get("NEW", {}).get("wallpaper") == (
        shown if "NEW" not in known else ""
    )


def _own_engine(folder: Path) -> Engine:
    """Stands in for Mural's own engine, which describes itself."""
    return Engine(folder, "", json.dumps({
        "name": "linux-wallpaperengine", "version": "9.8", "protocol": 1,
        "options": ["--control-socket", "--fps", "--volume", "--silent", "--clamp", "--set-property"],
        "commands": ["status", "set-wallpaper", "set-properties", "set-playback", "set-display", "subscribe"],
        "choices": {"--clamp": ["clamp", "border", "repeat"]},
    }))


def _playback(**changes) -> dict:
    settings = dict(fps_limit=30, mute_audio=False, fullscreen_pause=True, volume=100)
    return {**settings, **changes}


def test_pausing_keeps_the_engine(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = _own_engine(tmp_path)
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        pid = runner.pid
        runner.pause()
        assert runner.paused and runner.pid == pid
        engine.wait_for(lambda: [r["paused"] for r in engine.requests("set-playback")][-1:] == [True])
        runner.start(_assign(tmp_path, "two"))
        engine.wait_for(lambda: engine.requests("set-wallpaper"))
        runner.resume()
        engine.wait_for(lambda: [r["paused"] for r in engine.requests("set-playback")][-1:] == [False])
        assert not runner.paused and engine.starts() == 1
    finally:
        runner.stop()


def test_an_engine_started_while_paused_is_told(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = _own_engine(tmp_path)
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        runner.pause()
        engine.wait_for(lambda: engine.requests("set-playback"))
        assert engine.requests("set-playback")[0]["paused"] is True
        assert runner.is_running()
    finally:
        runner.stop()


def test_pausing_stops_an_engine_that_cannot_pause(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--control-socket <path>")
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        runner.pause()
        assert not runner.is_running() and not runner.paused
        assert not engine.requests("set-playback")
    finally:
        runner.stop()


def test_volume_and_fps_change_while_running(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = _own_engine(tmp_path)
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        runner.update_playback(**_playback(volume=20, mute_audio=True, fps_limit=0))
        request = engine.requests("set-playback")[-1]
        assert (request["volume"], request["muted"], request["fps"]) == (20, True, 0)
        assert engine.starts() == 1
        # Everything else is only read when it starts
        runner.update_playback(**_playback(volume=20, mute_audio=True, fps_limit=0, clamping="border"))
        engine.wait_for(lambda: engine.starts() == 2)
    finally:
        runner.stop()


def _choose(assignment, display=None, **properties):
    options.save(
        assignment.wallpaper, assignment.monitor, WallpaperOptions(display or {}, properties)
    )


def test_options_change_only_on_their_monitor(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = _own_engine(tmp_path)
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        left = _assign(tmp_path, "one")[0]
        right = WallpaperAssignment("HDMI-A-1", left.wallpaper)
        runner.start([left, right])
        engine.wait_for(lambda: engine.requests("status"))
        _choose(right, {"zoom": 150}, rain="1")
        runner.apply_options()
        engine.wait_for(lambda: engine.requests("set-properties"))
        assert engine.requests("set-properties") == [
            {"cmd": "set-properties", "screen": "HDMI-A-1", "properties": {"rain": "1"}}
        ]
        assert engine.requests("set-display") == [
            {"cmd": "set-display", "screen": "HDMI-A-1", "display": {"zoom": 150}}
        ]
        # The engine has them already, so this must not load the wallpaper again
        runner.start([left, right])
        time.sleep(0.6)
        assert not engine.requests("set-wallpaper") and engine.starts() == 1
    finally:
        runner.stop()


def test_going_back_to_the_default_sends_the_authors_value(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = _own_engine(tmp_path)
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        wallpaper = _assign(tmp_path, "one")[0]
        (Path(wallpaper.wallpaper) / "project.json").write_text(
            json.dumps({"general": {"properties": {"fog": {"type": "slider", "value": 0.7}}}})
        )
        _choose(wallpaper, fog="0.2")
        runner.start([wallpaper])
        engine.wait_for(lambda: engine.requests("status"))
        _choose(wallpaper)
        runner.apply_options()
        engine.wait_for(lambda: engine.requests("set-properties"))
        assert engine.requests("set-properties")[-1]["properties"] == {"fog": "0.7"}
    finally:
        runner.stop()


def test_a_deleted_wallpaper_does_not_take_the_other_monitor_with_it(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = _own_engine(tmp_path)
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        good = _assign(tmp_path, "one")[0]
        runner.start([good, WallpaperAssignment("HDMI-A-1", str(tmp_path / "gone"))])
        engine.wait_for(lambda: engine.requests("status"))
        assert "gone can't be shown on HDMI-A-1. It was deleted or moved." in runner.problem
        assert [a.monitor for a in runner._assignments] == ["DP-3"]
    finally:
        runner.stop()


def test_engine_that_would_be_killed_by_the_signal_never_gets_it(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = Engine(tmp_path, "--fps")
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        wallpaper = _assign(tmp_path, "one")
        runner.start(wallpaper)
        engine.wait_for(lambda: engine.starts() == 1)
        _choose(wallpaper[0], rain="1")
        with patch("os.kill") as kill:
            assert not runner._signal_properties(
                {"DP-3": runner._wallpaper_options(wallpaper[0])}
            )
            kill.assert_not_called()
        assert runner.is_running()
    finally:
        runner.stop()


def test_a_crashed_engine_comes_back_with_the_same_options(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    engine = _own_engine(tmp_path)
    runner = BackendRunner(
        binary_path=engine.binary, on_running_changed=lambda _running: None, max_restarts=1,
    )
    try:
        wallpaper = _assign(tmp_path, "one")[0]
        _choose(wallpaper, rain="1")
        runner.start([wallpaper])
        engine.wait_for(lambda: engine.requests("status"))
        first, command = runner.pid, runner._build_command([wallpaper])
        os.kill(first, signal.SIGKILL)
        engine.wait_for(lambda: engine.starts() == 2 and runner.is_running())
        assert runner.pid != first and "rain=1" in command
        assert runner._shown_options["DP-3"].properties == {"rain": "1"}

        # It isn't tried forever, and there's a message
        os.kill(runner.pid, signal.SIGKILL)
        engine.wait_for(lambda: runner.problem)
        assert runner.problem.startswith("The engine keeps stopping with one.")
        assert engine.starts() == 2 and not runner.is_running()
    finally:
        runner.stop()


def test_features(tmp_path):
    from mural.backend.features import EngineFeatures

    own = EngineFeatures.ask(_own_engine(tmp_path).binary)
    assert own.version == "9.8" and "set-playback" in own.commands
    assert own.allows("--clamp", "border") and not own.allows("--clamp", "other")
    assert not own.allows("--hwdec")
    assert own.filter(["engine", "--fps", "5", "--unknown", "a", "b", "--bg", "x"]) == [
        "engine", "--fps", "5", "--bg", "x",
    ]
    (tmp_path / "other").mkdir()
    other = EngineFeatures.ask(Engine(tmp_path / "other", "--fps --hwdec (auto, nvdec-copy, or no)").binary)
    assert other.options == {"--fps", "--hwdec"} and not other.commands
    assert other.allows("--hwdec", "no") and not other.allows("--hwdec", "vaapi-copy")
    nothing = EngineFeatures.ask(tmp_path / "missing")
    assert not nothing.options and nothing.filter(["--anything", "1"]) == ["--anything", "1"]
