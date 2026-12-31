# tests/test_window_size.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The size of the window: six cards in a row, never larger than the screen, and the last one again."""

from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, QSize, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from mural.backend import steam  # noqa: E402
from mural.core import library  # noqa: E402
from mural.gui import settings_tab, window_size  # noqa: E402
from mural.gui.library_tab import LibraryTab  # noqa: E402
from mural.gui.mainwindow import MainWindow  # noqa: E402
from mural.gui.platform_tab import PlatformTab  # noqa: E402
from mural.gui.window_size import WindowSize  # noqa: E402

APP = QApplication.instance() or QApplication([])
SMALLEST = QSize(1100, 680)


@pytest.fixture
def screen(monkeypatch):
    """A screen as large as the test says."""
    size = [QSize(3440, 1440)]
    monkeypatch.setattr(
        QWidget, "screen", lambda self: SimpleNamespace(availableGeometry=lambda: QRect(0, 0, *size[0].toTuple())))
    return size


def _window():
    window = QWidget()
    WindowSize(window, SMALLEST)
    return window


def _saved():
    return json.loads(window_size.WINDOW_FILE.read_text())["items"]


@pytest.mark.parametrize("large, expected", [
    ((3440, 1440), (1940, 1080)), ((1920, 1080), (1920, 1040)), ((1366, 768), (1366, 728)),
    ((1024, 600), (1024, 560)), ((1080, 1920), (1080, 1080)),
])
def test_never_larger_than_the_screen(screen, large, expected):
    screen[0] = QSize(*large)
    window = _window()
    window.show()
    assert window.size().toTuple() == expected


def test_the_last_size(screen):
    window = _window()
    window.show()
    window.resize(1500, 900)
    window.hide()  # into the tray, or the end
    assert _saved() == {"width": 1500, "height": 900, "maximized": False}
    assert _window().size().toTuple() == (1500, 900)
    screen[0] = QSize(1280, 800)  # another monitor is connected
    assert _window().size().toTuple() == (1280, 760)


def test_maximized_goes_back_to_the_size_before(screen):
    window = _window()
    window.show()
    window.resize(1500, 900)
    window.showMaximized()
    window.hide()
    assert _saved() == {"width": 1500, "height": 900, "maximized": True}
    again = _window()
    assert again.windowState() & Qt.WindowState.WindowMaximized
    again.show()
    again.hide()
    assert _saved()["width"] == 1500


def test_opened_on_a_smaller_monitor(screen):
    window = _window()
    window.show()
    screen[0] = QSize(1280, 1024)
    QTest.qWait(300)
    assert window.size().toTuple() == (1280, 984)


@pytest.mark.parametrize("notes", ["{", '{"version": 1, "items": {"width": "a", "height": -4, "maximized": 1}}'])
def test_damaged_notes(screen, notes):
    window_size.WINDOW_FILE.write_text(notes)
    window = _window()
    assert window.size() == window_size.USUAL and not window.isMaximized()


def test_six_cards_in_a_row(screen, tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "library.json")
    monkeypatch.setattr(settings_tab, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", tmp_path / "settings.json")
    root = tmp_path / "Steam"
    monkeypatch.setattr(steam, "ROOTS", (str(root),))
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)
    monkeypatch.setattr(PlatformTab, "_load_page", lambda self, **_: None)
    for number in range(40):
        folder = root / "steamapps/workshop/content/431960" / str(number)
        folder.mkdir(parents=True)
        (folder / "project.json").write_text('{"type": "video"}')
    window = MainWindow(core_proxy=None)
    window.show()
    end = time.monotonic() + 5
    while len(window._library_tab._visible_cards) < 40 and time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.01)  # QTest.qWait doesn't let threads run Python
    QTest.qWait(200)
    assert window.size().toTuple() == (1940, 1080)
    assert window._library_tab._grid._current_cols == 6
    last = window._library_tab._visible_cards[5]
    viewport = window._library_tab._pages.widget(0).viewport()
    assert last.mapTo(viewport, last.rect().bottomRight()).x() <= viewport.width()
    window._status_timer.stop()
    window.hide()
