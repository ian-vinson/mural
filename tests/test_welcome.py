# tests/test_welcome.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The guide for new users."""

from __future__ import annotations

import dataclasses
import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from mural import main  # noqa: E402
from mural.backend import discovery, steam  # noqa: E402
from mural.core import library  # noqa: E402
from mural.gui import mainwindow, settings_tab, welcome  # noqa: E402
from mural.gui.library_tab import LibraryTab  # noqa: E402
from mural.gui.mainwindow import MainWindow  # noqa: E402
from mural.gui.platform_tab import PlatformTab  # noqa: E402
from mural.gui.welcome import Checks, WelcomeGuide  # noqa: E402

APP = QApplication.instance() or QApplication([])
LAST = 6


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    config = tmp_path / "config"
    monkeypatch.setattr(welcome, "SEEN_FILE", config / "welcome.json")
    monkeypatch.setattr(welcome, "SETTINGS_FILE", config / "settings.json")
    monkeypatch.setattr(welcome, "MONITORS_FILE", config / "monitors.json")
    monkeypatch.setattr(settings_tab, "_CONFIG_DIR", config)
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", config / "settings.json")
    monkeypatch.setattr(settings_tab, "_systemctl_user", lambda *_: False)
    monkeypatch.setattr(library, "LIBRARY_FILE", config / "library.json")
    monkeypatch.setattr(steam, "ROOTS", (str(tmp_path / "steam"),))
    monkeypatch.setattr(discovery, "find_lwe_binary", lambda: None)
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)
    monkeypatch.setattr(PlatformTab, "_load_page", lambda self, **_: None)
    monkeypatch.delenv("MURAL_ASSETS_PATH", raising=False)
    return config


class World:
    """What the guide finds, and what was clicked."""

    def __init__(self, **there):
        self.there = {"steam": True, "wallpaper_engine": True, "wallpapers": 3, "engine": True, "helper": True,
                      "at_login": True, **there}
        self.done: list[str] = []

    def checks(self):
        def action(name):
            return lambda: self.done.append(name)

        return Checks(**{
            field.name: (lambda n=field.name: self.there[n]) if field.name in self.there else action(field.name)
            for field in dataclasses.fields(Checks)
        })


def _guide(**there):
    world = World(**there)
    return WelcomeGuide(world.checks()), world


def _texts(guide):
    found = []
    for number in range(LAST + 1):
        guide.go(number)
        found.append((guide.title.text(), guide.text.text(), list(guide.buttons())))
    return found


def test_everything_there():
    guide, world = _guide()
    texts = _texts(guide)
    assert all(not buttons for _, _, buttons in texts)
    assert "found 3 wallpapers" in texts[2][1] and texts[LAST][0] == "You're ready"
    assert [text[0] for _, text, _ in texts[1:5]] == ["✓"] * 4
    assert not world.done  # looking does nothing


@pytest.mark.parametrize(("missing", "step", "buttons"), [
    ({"steam": False}, 1, ["Get Steam", "Add Folder…", "Check Again"]),
    ({"wallpaper_engine": False}, 2, ["Show in Steam's Store", "Check Again"]),
    ({"wallpapers": 0}, 2, ["Open Workshop", "Check Again"]),
    ({"engine": False}, 3, ["Choose File…", "How to Install", "Check Again"]),
    ({"helper": False}, 4, ["Start It"]),
    ({"at_login": False}, 4, ["Start at Every Login"]),
    ({"helper": False, "at_login": False}, 4, ["Start It", "Start at Every Login"]),
])
def test_something_missing(missing, step, buttons):
    guide, world = _guide(**missing)
    texts = _texts(guide)
    assert [number for number, (_, _, found) in enumerate(texts) if found] == [step]
    assert texts[step][2] == buttons
    still = "wallpapers" not in missing and "at_login" not in missing or "helper" in missing
    assert (texts[LAST][0] == "Almost ready") == still
    guide.go(step)
    for name in buttons:
        guide.buttons()[name].click()
    assert len(world.done) == len([b for b in buttons if b != "Check Again"]) + ("engine" in missing)


@pytest.mark.parametrize("there", [True, False])
def test_no_text_is_cut_off(there):
    guide, _world = _guide(**dict.fromkeys(("steam", "wallpaper_engine", "engine", "helper", "at_login"), there))
    guide.show()
    for number in range(LAST + 1):
        guide.go(number)
        APP.processEvents()
        assert guide.text.height() >= guide.text.heightForWidth(guide.text.width())


def test_looking_again_shows_what_changed():
    guide, world = _guide(steam=False)
    guide.go(1)
    world.there["steam"] = True
    guide.buttons()["Check Again"].click()
    assert guide.text.text().startswith("✓") and not guide.buttons()


def test_with_the_keyboard(_own_files):
    guide, world = _guide()
    guide.show()
    guide.activateWindow()
    QTest.qWait(20)
    for number in range(LAST):
        assert guide.count.text() == f"Step {number + 1} of 7"
        QTest.keyClick(guide, Qt.Key.Key_Return)
    assert guide.isVisible() and guide.skip.isHidden()
    QTest.keyClick(guide, Qt.Key.Key_Return)
    assert not guide.isVisible() and world.done == ["open_library"]
    assert not welcome.is_new_user()


@pytest.mark.parametrize("how", ["escape", "skip", "close"])
def test_skipping_is_remembered(how):
    guide, world = _guide()
    guide.show()
    assert welcome.is_new_user()  # not before it's closed
    if how == "escape":
        QTest.keyClick(guide, Qt.Key.Key_Escape)
    else:
        guide.skip.click() if how == "skip" else guide.close()
    assert not guide.isVisible() and not welcome.is_new_user() and not world.done


@pytest.mark.parametrize("name", ["settings.json", "monitors.json", "welcome.json"])
def test_opens_only_for_new_users(_own_files, name):
    window = MainWindow(core_proxy=None)
    _own_files.mkdir()
    (_own_files / name).write_text("{}")
    window.welcome_if_new()
    assert window._welcome is None
    (_own_files / name).unlink()
    window.welcome_if_new()
    assert window._welcome.isVisible()
    window._welcome.reject()
    assert window._welcome is None and welcome.SEEN_FILE.exists()


def test_opens_again_from_the_menu_and_the_settings():
    window = MainWindow(core_proxy=None)
    window.welcome_action.trigger()
    first = window._welcome
    window.welcome_action.trigger()
    assert window._welcome is first  # never two
    first.reject()
    window._settings_tab.welcome_requested.emit()
    assert window._welcome.isVisible() and window._welcome is not first
    window._welcome.reject()


class _Core:
    def __init__(self, path=""):
        self.path = path

    def GetStatus(self):
        return {"running": True, "monitors": ["DP-1"], "engine": json.dumps({"path": self.path} if self.path else {})}

    def GetMonitors(self):
        return ["DP-1"]

    def GetPlaylistStatus(self):
        return "{}"

    def __getattr__(self, name):
        if not name[0].isupper():
            raise AttributeError(name)
        return lambda *_: "{}" if "NowPlaying" in name or "Media" in name else "[]"


def test_window_answers_what_is_there(tmp_path, monkeypatch):
    engine = tmp_path / "engine"
    engine.write_text("#!/bin/sh\n")
    engine.chmod(0o755)
    window = MainWindow(core_proxy=None)
    window.show_welcome()
    guide = window._welcome
    assert "still missing: Steam, Wallpaper Engine, the program that draws wallpapers, Mural's helper" in (
        guide.go(LAST) or guide.text.text())

    # The helper starts, and the whole window uses it.
    monkeypatch.setattr(main, "_ensure_service_running", lambda _parent: _Core(str(engine)))
    guide.go(4)
    guide.buttons()["Start It"].click()
    assert guide.text.text().startswith("✓")
    assert window._preview.selected_monitor() == "DP-1" and window._settings_tab._monitor_table.rowCount() == 1

    (tmp_path / "steam/steamapps/common/wallpaper_engine/assets").mkdir(parents=True)
    wallpaper = tmp_path / "steam/steamapps/workshop/content/431960/1"
    wallpaper.mkdir(parents=True)
    (wallpaper / "project.json").write_text("{}")
    guide.go(2)
    assert "found 1 wallpaper." in guide.text.text()
    guide.go(LAST)
    assert guide.title.text() == "You're ready"
    window._switch_tab(mainwindow.SETTINGS)
    guide.next.click()
    assert window._stack.currentIndex() == 0 and window._welcome is None


def test_start_at_login_saves_only_that(_own_files, monkeypatch):
    _own_files.mkdir()
    saved = _own_files / "settings.json"
    saved.write_text(json.dumps({"autostart": False, "volume": 33}))
    window = MainWindow(core_proxy=None)
    window._settings_tab._volume_slider.setValue(70)  # not saved yet
    said, enabled = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, title, _t: said.append(title))
    window.show_welcome()
    window._welcome.go(4)
    window._welcome.buttons()["Start at Every Login"].click()
    assert said == ["Not Changed"] and json.loads(saved.read_text())["autostart"] is False

    monkeypatch.setattr(settings_tab, "_systemctl_user", lambda *words: enabled.append(words[0]) or True)
    window._welcome.buttons()["Start at Every Login"].click()
    now = json.loads(saved.read_text())
    assert "enable" in enabled and now["autostart"] is True and now["volume"] == 33
    assert "Start at Every Login" not in window._welcome.buttons()
    window._settings_tab._show_unsaved()
    assert window._settings_tab._changed_pages == {settings_tab.GENERAL}  # still the volume
    window._welcome.reject()


def test_folder_added_in_the_guide(tmp_path, monkeypatch):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "cat.mp4").write_bytes(b"x")
    parents = []
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda parent, *_: parents.append(parent) or str(tmp_path / "mine"))
    window = MainWindow(core_proxy=None)
    window.show_welcome()
    window._welcome.go(1)
    window._welcome.buttons()["Add Folder…"].click()
    assert parents == [window._welcome]
    end = time.monotonic() + 5
    while window._library_tab._scanning and time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.01)
    assert len(window._library_tab._visible_cards) == 1
    window._welcome.reject()
