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
