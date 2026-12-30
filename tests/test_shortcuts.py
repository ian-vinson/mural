# tests/test_shortcuts.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Shortcuts in wallpapers."""

from __future__ import annotations

import json
import os
import socket
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox  # noqa: E402

from mural.backend.control import EngineControl  # noqa: E402
from mural.core import options, service, shortcuts  # noqa: E402
from mural.core.options import WallpaperOptions  # noqa: E402
from mural.gui.shortcut_button import ShortcutButton  # noqa: E402
from tests import test_automation, test_options_panel  # noqa: E402
from tests.test_live_switching import _isolate  # noqa: E402

APP = QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(test_automation.automation, "AUTOMATION_FILE", tmp_path / "automation.json")
    monkeypatch.setattr(test_automation.playlist, "PLAYLISTS_FILE", tmp_path / "playlists.json")
    monkeypatch.setattr(test_automation.profiles, "PROFILES_FILE", tmp_path / "profiles.json")


# --- what can be opened ------------------------------------------------------


@pytest.mark.parametrize("text,address", [
    ("https://example.com/a?b", "https://example.com/a?b"), (" example.com ", "https://example.com"),
    ("example.com:80/a", "https://example.com:80/a"), ("steam://run/1", "steam://run/1"),
    ("two words", ""), ("--help", ""), ("", ""), ("http://a b", ""), ("rm -rf", ""),
])
def test_addresses(text, address):
    assert shortcuts.link(text) == address


def test_only_files_addresses_and_apps_are_opened(tmp_path):
    assert shortcuts.command(f"open:{tmp_path}") == ["xdg-open", str(tmp_path)]
    assert shortcuts.command("open:https://example.com") == ["xdg-open", "https://example.com"]
    for wrong in ("open:/gone/file", "open:--help", "open:", "app:no-such.desktop", "app:/tmp/x.desktop",
                  "app:../x.desktop", "run:reboot", "sh -c reboot", "", "media:Quit"):
        assert shortcuts.command(wrong) == [], wrong
    assert not shortcuts.run("run:reboot") and not shortcuts.run("media:Quit")


def test_apps_outlive_the_service(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(shortcuts.subprocess, "Popen", lambda command, **_: started.append(command))
    monkeypatch.setattr(shortcuts.shutil, "which", lambda _name: "/usr/bin/systemd-run")
    assert shortcuts.run(f"open:{tmp_path}")
    assert started[0][:3] == ["systemd-run", "--user", "--scope"]
    assert started[0][-3:] == ["--", "xdg-open", str(tmp_path)]


def test_the_wallpaper_never_learns_what_was_chosen():
    chosen = WallpaperOptions({}, {"a": "1"}, {"go": "open:/home/me/secret"})
    options.save("/w", "A", chosen)
    assert options.load("/w", "A") == chosen and options.is_customised("/w")
    assert "secret" not in str(options.load("/w", "A").properties)
    assert "shortcuts" not in WallpaperOptions({}, {"a": "1"}).to_json()


# --- from the engine to the app ----------------------------------------------


def test_engine_reports_clicks(tmp_path):
    path = tmp_path / "socket"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()

    def _engine():
        client, _ = server.accept()
        client.recv(100)
        for message in ({"ok": True, "connected": {"A": {}}}, {"event": "later"},
                        {"event": "shortcut", "screen": "A", "name": "go"}, {"event": "connected", "connected": {}}):
            client.sendall(json.dumps(message).encode() + b"\n")
        client.close()

    threading.Thread(target=_engine, daemon=True).start()
    screens, clicks = [], []
    EngineControl(path).listen(screens.append, lambda *click: clicks.append(click))
    server.close()
    assert screens == [{"A": {}}, {}] and clicks == [("A", "go")]


def test_a_click_opens_what_was_chosen_for_that_monitor(tmp_path, monkeypatch):
    core, opened = test_automation._service(tmp_path), []
    monkeypatch.setattr(service.GLib, "idle_add", lambda call: call())
    monkeypatch.setattr(shortcuts, "run", opened.append)
    wallpaper = core.GetCurrentWallpaper("A")
    (tmp_path / "1" / "project.json").write_text(json.dumps({"type": "scene", "general": {"properties": {
        "go": {"type": "usershortcut", "value": "app:evil.desktop"}}}}))
    core._on_shortcut("A", "go")
    assert opened == []  # never what the wallpaper says
    options.save(wallpaper, "A", WallpaperOptions(shortcuts={"go": "media:Next"}))
    for click in (("A", "go"), ("A", "other"), ("B", "go"), ("GONE", "go")):
        core._on_shortcut(*click)
    assert opened == ["media:Next"]


# --- choosing ----------------------------------------------------------------


def test_options_of_a_wallpaper_with_shortcuts(tmp_path):
    panel, _, path = test_options_panel._panel(tmp_path, {"go": {"type": "usershortcut", "text": "#1", "value": "x"}})
    row = test_options_panel._row(panel, "go")
    assert row.isHidden()
    panel.set_engine({"commands": ["set-display"], "events": ["shortcut"]})
    assert not row.isHidden() and not panel._options_box.isHidden()
    button = row.findChild(ShortcutButton)
    assert "Choose" in button.text()
    button._set("media:Next")
    panel.flush()
    assert options.load(path, "DP-3").shortcuts == {"go": "media:Next"} and button.text() == "Next song"
    assert options.load(path, "DP-3").properties == {} and panel.options_reset.isEnabled()
    panel.reset_properties()
    panel.flush()
    assert options.load(path, "DP-3").shortcuts == {}


def test_choosing_a_website(monkeypatch):
    chosen, said = [], []
    button = ShortcutButton()
    button.changed.connect(chosen.append)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a))
    for text in ("example.com", "not one", "https://"):
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, answer=text, **k: (answer, True))
        button._choose_link()
    assert chosen == ["open:https://example.com"] and len(said) == 2
