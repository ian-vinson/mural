# tests/conftest.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What holds for all tests."""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402
from shiboken6 import isValid  # noqa: E402

from mural.core import creations, history, ratings, smart, used  # noqa: E402
from mural.gui import arrivals, options_panel, window_size  # noqa: E402
from mural.utils import real_picture  # noqa: E402

APP = QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _own_notes(monkeypatch, tmp_path_factory):
    """Tests start without notes about earlier wallpapers."""
    folder = tmp_path_factory.mktemp("notes")
    monkeypatch.setattr(arrivals, "ARRIVALS_FILE", folder / "arrivals.json")
    monkeypatch.setattr(history, "HISTORY_FILE", folder / "history.json")
    monkeypatch.setattr(real_picture, "FOLDER", folder / "pictures")
    monkeypatch.setattr(creations, "FOLDER", folder / "creations")
    monkeypatch.setattr(smart, "WORDS_FILE", folder / "theme-words.json")
    monkeypatch.setattr(used, "USED_FILE", folder / "used.json")
    monkeypatch.setattr(options_panel, "PANEL_FILE", folder / "panel.json")
    monkeypatch.setattr(window_size, "WINDOW_FILE", folder / "window.json")


@pytest.fixture(autouse=True)
def _no_questions_to_steam(monkeypatch, tmp_path_factory):
    """Tests never reach the internet, and start without earlier answers."""
    def _offline(_numbers):
        raise OSError("no internet in tests")

    monkeypatch.setattr(ratings, "ask_steam", _offline)
    monkeypatch.setattr(ratings, "STEAM_FILE", tmp_path_factory.mktemp("steam") / "steam-ratings.json")


@pytest.fixture(autouse=True)
def _no_scans_in_later_tests(monkeypatch):
    """A library that somebody still holds would look into the folders of the next test, and write its notes."""
    from mural.gui.library_tab import LibraryTab

    made, init = [], LibraryTab.__init__

    def _init(self, *args, **kwargs):
        init(self, *args, **kwargs)
        made.append(self)

    monkeypatch.setattr(LibraryTab, "__init__", _init)
    yield
    for tab in made:
        if isValid(tab):
            tab._watch.blockSignals(True)
            end = time.monotonic() + 5
            while tab._scanning and time.monotonic() < end:
                APP.processEvents()
                time.sleep(0.005)


@pytest.fixture
def window(tmp_path, monkeypatch):
    """Makes main windows that touch no real settings and no network, and end their threads."""
    from PySide6.QtTest import QTest

    from mural.backend import steam
    from mural.core import library
    from mural.gui import settings_tab
    from mural.gui.library_tab import LibraryTab
    from mural.gui.mainwindow import MainWindow
    from mural.gui.platform_tab import PlatformTab

    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "library.json")
    monkeypatch.setattr(settings_tab, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", tmp_path / "settings.json")
    monkeypatch.setattr(steam, "ROOTS", (str(tmp_path / "steam"),))
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)
    monkeypatch.setattr(PlatformTab, "_load_page", lambda self, **_: None)  # no network
    made = []

    def make(core):
        made.append(MainWindow(core_proxy=core))
        return made[-1]

    yield make
    for each in made:
        end = time.monotonic() + 5
        while each._library_tab._scanning and time.monotonic() < end:
            QTest.qWait(10)
        each._status_timer.stop()
        each.hide()
