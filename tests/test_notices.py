# tests/test_notices.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What the window says when the engine, Steam or wallpapers are missing."""

from __future__ import annotations

import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from mural.backend import steam  # noqa: E402
from mural.core import library  # noqa: E402
from mural.gui import notices, settings_tab  # noqa: E402
from mural.gui.library_tab import LibraryTab  # noqa: E402
from mural.gui.mainwindow import MainWindow  # noqa: E402
from mural.gui.platform_tab import PlatformTab  # noqa: E402
from mural.gui.wallpaper_card import WallpaperInfo  # noqa: E402

APP = QApplication.instance() or QApplication([])


class _Core:
    """A service that finds its engine at *path* when it's told to look."""

    def __init__(self, path="", found=""):
        self.path, self.found, self.works = path, found, False

    def GetStatus(self):
        return {"running": False, "monitors": ["DP-1"], "engine": json.dumps({"path": self.path} if self.path else {})}

    def GetMonitors(self):
        return ["DP-1"]

    def GetPlaylistStatus(self):
        return "{}"

    def SetWallpaper(self, *_):
        return self.works

    def ApplySettings(self):
        self.path = self.found

    def __getattr__(self, name):
        if not name[0].isupper():
            raise AttributeError(name)
        return lambda *_: "[]"


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "config" / "library.json")
    monkeypatch.setattr(settings_tab, "_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", tmp_path / "config" / "settings.json")
    monkeypatch.setattr(steam, "ROOTS", (str(tmp_path / "steam"),))
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)
    monkeypatch.setattr(PlatformTab, "_load_page", lambda self, **_: None)  # no network


@pytest.fixture
def boxes(monkeypatch):
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, title, text: said.append((title, text)))
    return said


def _program(tmp_path):
    program = tmp_path / "engine"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    return str(program)


def _loaded(tab):
    end = time.monotonic() + 5
    while tab._scanning and time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.01)
    assert not tab._scanning
    return tab


def _missing(window):
    return not window._engine_notice.isHidden()


# --- the engine ---------------------------------------------------------------


def test_bar_shows_only_while_the_engine_is_missing(tmp_path):
    program = _program(tmp_path)
    core = _Core()
    window = MainWindow(core_proxy=core)
    assert _missing(window)
    core.path = program
    window._update_status_bar()
    assert not _missing(window)
    os.unlink(program)  # removed while Mural runs
    window._update_status_bar()
    assert _missing(window)


def test_no_bar_without_the_service():
    # Then it isn't known, and something else is wrong.
    assert not _missing(MainWindow(core_proxy=None))


def test_checking_again(tmp_path):
    core = _Core()
    window = MainWindow(core_proxy=core)
    window.show()
    window._engine_notice.check_again.emit()
    assert _missing(window) and window._engine_notice._text.text().startswith("Still not found.")
    core.found = _program(tmp_path)
    window._engine_notice.check_again.emit()
    assert not _missing(window)


def test_choosing_the_engine_saves_nothing_else(tmp_path, monkeypatch, boxes):
    program = _program(tmp_path)
    saved = tmp_path / "config" / "settings.json"
    saved.parent.mkdir()
    saved.write_text(json.dumps({"volume": 33, "unknown": "kept"}))
    core = _Core(found=program)
    window = MainWindow(core_proxy=core)
    window._settings_tab._volume_slider.setValue(70)  # not saved yet
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (program, ""))

    monkeypatch.setattr(settings_tab, "engine_problem", lambda _path: "no engine")
    window._engine_notice.choose.emit()
    assert boxes == [("Not an Engine", "no engine")]
    assert json.loads(saved.read_text()) == {"volume": 33, "unknown": "kept"}

    monkeypatch.setattr(settings_tab, "engine_problem", lambda _path: "")
    window._engine_notice.choose.emit()
    now = json.loads(saved.read_text())
    assert (now["engine_path"], now["volume"], now["unknown"]) == (program, 33, "kept")
    assert not _missing(window)


def test_choosing_nothing(monkeypatch, boxes):
    window = MainWindow(core_proxy=_Core())
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: ("", ""))
    window._engine_notice.choose.emit()
    assert not boxes and not settings_tab._SETTINGS_JSON.exists()


def test_double_click_says_the_truth(tmp_path, boxes):
    core = _Core()
    window = MainWindow(core_proxy=core)
    info = WallpaperInfo("Cat", str(tmp_path), "scene")
    window._on_quick_apply(info)
    assert boxes.pop() == ("Apply Failed", notices.ENGINE_MISSING)
    assert "Applied" not in window.statusBar().currentMessage()
    core.path = _program(tmp_path)
    window._on_quick_apply(info)
    assert boxes.pop()[1] == "Mural couldn't show this wallpaper."
    window._on_quick_apply(WallpaperInfo("Gone", str(tmp_path / "gone"), "scene"))
    assert boxes.pop()[1] == "This wallpaper was deleted or moved."
    core.works = True
    window._on_quick_apply(info)
    assert not boxes and window.statusBar().currentMessage() == "Applied 'Cat' to DP-1"


# --- the library --------------------------------------------------------------


@pytest.mark.parametrize(("steam", "engine_files", "title", "button"), [
    (False, False, "Mural couldn't find Steam", "get_steam"),
    (True, False, "Mural couldn't find Wallpaper Engine", "get_wallpaper_engine"),
    (True, True, "No wallpapers yet", "workshop"),
])
def test_empty_library_says_what_is_missing(tmp_path, monkeypatch, steam, engine_files, title, button):
    if steam:
        (tmp_path / "steam").mkdir()
    monkeypatch.setattr(notices, "find_assets_path", lambda: tmp_path if engine_files else None)
    tab = _loaded(LibraryTab())
    assert tab._pages.currentWidget() is tab._empty
    assert tab._empty.title.text() == title
    shown = {b for b in ("get_steam", "get_wallpaper_engine", "workshop") if not getattr(tab._empty, b).isHidden()}
    assert shown == {button}


def test_page_changes_when_wallpapers_come_and_go(tmp_path):
    mine = tmp_path / "mine"
    mine.mkdir()
    tab = LibraryTab()
    tab._set_folders([mine])
    _loaded(tab)
    assert tab._pages.currentWidget() is tab._empty
    assert str(mine) in tab._empty.text.text()
    (mine / "cat.mp4").write_bytes(b"x")
    tab._empty.check_again.emit()
    _loaded(tab)
    assert tab._pages.currentIndex() == 0 and len(tab._visible_cards) == 1
    # A search that finds nothing isn't an empty library.
    tab._search.setText("dog")
    assert not tab._visible_cards and tab._pages.currentIndex() == 0
    (mine / "cat.mp4").unlink()
    tab.refresh()
    _loaded(tab)
    assert tab._pages.currentWidget() is tab._empty
