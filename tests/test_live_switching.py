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

import pytest

import mural.backend.runner as runner_mod
from mural.adapters import plasma_desktop
from mural.backend.control import EngineControl
from mural.backend.runner import BackendRunner, WallpaperAssignment

# Speaks the same protocol as the engine (docs/CONTROL_SOCKET.md there).
FAKE_ENGINE = """\
#!{python}
import json, os, signal, socket, sys
if "--help" in sys.argv:
    print("{help}")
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
screens = {{"DP-3": sys.argv[sys.argv.index("--bg") + 1]}}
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
    def __init__(self, folder: Path, help_text: str) -> None:
        self.log = folder / "engine.log"
        self.binary = folder / "fake-engine"
        self.binary.write_text(FAKE_ENGINE.format(python=sys.executable, log=str(self.log), help=help_text))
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
    runner = BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
    try:
        runner.start(_assign(tmp_path, "one"))
        engine.wait_for(lambda: engine.requests("status"))
        pid = runner.pid
        runner.start(_assign(tmp_path, "broken"))
        engine.wait_for(lambda: engine.requests("set-wallpaper"))
        time.sleep(0.3)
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
    for name, choices in (("new", "--hwdec auto, nvdec-copy, vaapi-copy, or no"), ("old", "--fps")):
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
