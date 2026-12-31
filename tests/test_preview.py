# tests/test_preview.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The button that shows a wallpaper in a window, and stops it again."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mural.backend import discovery  # noqa: E402
from mural.gui import mainwindow  # noqa: E402
from mural.gui.mainwindow import _PreviewPanel  # noqa: E402
from mural.gui.wallpaper_card import WallpaperInfo  # noqa: E402

APP = QApplication.instance() or QApplication([])
START, STOP = "▶ Preview", "■ Stop"


def _until(done, seconds=5.0):
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.01)
    return done()


def _alive(pid):
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
            return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def _engine(tmp_path, then="exec sleep 60"):
    engine = tmp_path / "engine"
    engine.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {tmp_path}/args\necho $$ > {tmp_path}/pid\n{then}\n')
    engine.chmod(0o755)
    return engine


def _pid(tmp_path):
    file = tmp_path / "pid"
    assert _until(lambda: file.exists() and file.read_text().strip())
    return int(file.read_text())


def _panel(tmp_path, monkeypatch):
    monkeypatch.setattr(discovery, "find_lwe_binary", lambda: tmp_path / "engine")
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "project.json").write_text('{"type": "scene", "file": "scene.json"}')
    panel = _PreviewPanel(None, None)
    panel.show_wallpaper(WallpaperInfo("-My: cat", str(tmp_path / "w"), "scene"))
    return panel


def test_button_stops_the_preview_and_starts_it_again(tmp_path, monkeypatch):
    panel = _panel(tmp_path, monkeypatch)
    _engine(tmp_path)
    assert panel._preview_btn.text() == START
    for _ in range(2):
        panel._preview_btn.click()
        assert panel._preview_btn.text() == STOP
        pid = _pid(tmp_path)
        panel._preview_btn.click()
        assert panel._preview_btn.text() == START
        assert _until(lambda pid=pid: not _alive(pid))
        (tmp_path / "pid").unlink()


@pytest.mark.parametrize("end", ["exit 0", "exit 3", "kill -SEGV $$", "sleep 60 & exit 0"])
def test_button_changes_back_when_the_preview_ends(tmp_path, monkeypatch, end):
    # The last one leaves a helper behind that keeps the engine's output open.
    panel = _panel(tmp_path, monkeypatch)
    _engine(tmp_path, end)
    panel._preview_btn.click()
    assert panel._preview_btn.text() == STOP
    assert _until(lambda: panel._preview_btn.text() == START)


def test_end_of_the_last_preview_leaves_the_next_alone(tmp_path, monkeypatch):
    panel = _panel(tmp_path, monkeypatch)
    _engine(tmp_path)
    panel._preview_btn.click()
    panel._preview_btn.click()
    panel._preview_btn.click()
    _until(lambda: False, 0.4)
    assert panel._preview_btn.text() == STOP
    panel.stop_preview()


def test_engine_that_cannot_start(tmp_path, monkeypatch):
    panel = _panel(tmp_path, monkeypatch)
    engine = _engine(tmp_path)
    engine.write_text("not a program")
    monkeypatch.setattr(mainwindow.QMessageBox, "critical", lambda *a: None)
    panel._preview_btn.click()
    assert _until(lambda: panel._preview_btn.text() == START)


def test_name_is_only_given_to_engines_that_take_it(tmp_path, monkeypatch):
    panel = _panel(tmp_path, monkeypatch)
    _engine(tmp_path)
    panel._preview_btn.click()
    _pid(tmp_path)
    assert "title" not in (tmp_path / "args").read_text()
    panel.stop_preview()
    (tmp_path / "pid").unlink()
    panel.set_engine({"options": ["--window", "--window-title"]})
    panel._preview_btn.click()
    _pid(tmp_path)
    assert (tmp_path / "args").read_text().splitlines()[:3] == [
        "--window", "0x0x1280x720", "--window-title=-My: cat",
    ]
    panel.stop_preview()


@pytest.mark.parametrize("how", ["quit", "close", "killed"])
def test_closing_mural_stops_the_preview(tmp_path, how):
    engine = _engine(tmp_path)
    program = textwrap.dedent(f"""
        import os, signal, sys, time
        # last, because our platform/ folder has the name of a module of Python
        sys.path.append({os.path.dirname(os.path.dirname(os.path.abspath(__file__)))!r})
        from pathlib import Path
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        from mural.gui.mainwindow import MainWindow
        from mural.gui.preview_run import PreviewRun
        app = QApplication([])
        window = MainWindow(core_proxy=None)
        window._preview._preview_run = PreviewRun([{str(engine)!r}])
        while not Path({str(tmp_path / 'pid')!r}).exists():
            time.sleep(.01)
        def end():
            if {how!r} == "killed":
                os.kill(os.getpid(), signal.SIGKILL)
            window.close() if {how!r} == "close" else app.quit()
        QTimer.singleShot(100, end)
        QTimer.singleShot(1500, lambda: os._exit(9))
        app.exec()
        time.sleep(.3)
        os._exit(0)
    """)
    done = subprocess.run([sys.executable, "-P", "-c", program], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode in ((-signal.SIGKILL,) if how == "killed" else (0, 9)), done.stderr
    assert _until(lambda: not _alive(_pid(tmp_path)))
