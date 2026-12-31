# tests/test_selecting.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Selecting several wallpapers in the library, and what can be done with them."""

from __future__ import annotations

import json
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from mural.core import playlist
from mural.core.playlist import PlaylistStore
from mural.core.service import MuralCoreService
from mural.gui.playlist_tab import PlaylistTab

CTRL, SHIFT = Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier
LEFT, KEY = Qt.MouseButton.LeftButton, Qt.Key


class _Core:
    """A helper whose playlists are the real ones."""

    def __init__(self):
        self._real = MuralCoreService.__new__(MuralCoreService)
        self._real._playlists = PlaylistStore()
        self._real._update_tick_timer = lambda: None

    def GetStatus(self):
        return {"running": True, "monitors": [], "engine": json.dumps({"path": "/bin/true"})}

    def GetMonitors(self):
        return []

    def __getattr__(self, name):
        if not name[0].isupper():
            raise AttributeError(name)
        if name.endswith("Playlist") or name == "GetPlaylists":
            return getattr(self._real, name)
        return lambda *_args: "{}" if name.endswith("Status") else "[]"


@pytest.fixture(autouse=True)
def _own_playlists(tmp_path, monkeypatch):
    monkeypatch.setattr(playlist, "PLAYLISTS_FILE", tmp_path / "playlists.json")


@pytest.fixture
def here(window, tmp_path):
    for number in range(1, 7):
        folder = tmp_path / f"steam/steamapps/workshop/content/431960/{number}"
        folder.mkdir(parents=True)
        (folder / "project.json").write_text(json.dumps(
            {"title": f"w{number}", "type": "video", "file": "x", "contentrating": "Everyone"}))
    (tmp_path / "library.json").write_text(json.dumps({"version": 1, "sort": "name"}))
    here = window(_Core())
    end = time.monotonic() + 5
    while here._library_tab._scanning and time.monotonic() < end:
        QTest.qWait(10)
    here.show()
    here.activateWindow()
    QTest.qWait(50)
    return here


def _cards(here):
    return here._library_tab._visible_cards


def _selected(here):
    return [info.name for info in here._library_tab.selected()]


def test_mouse(here):
    cards = _cards(here)
    QTest.mouseClick(cards[1], LEFT)
    QTest.mouseClick(cards[3], LEFT, CTRL)
    assert _selected(here) == ["w2", "w4"]
    QTest.mouseClick(cards[5], LEFT, SHIFT)
    assert _selected(here) == ["w4", "w5", "w6"]
    QTest.mouseClick(cards[4], LEFT, CTRL)
    assert _selected(here) == ["w4", "w6"]
    QTest.mouseClick(cards[0], LEFT)
    assert _selected(here) == ["w1"] and here._library_tab._selection.isHidden()


def test_keyboard(here):
    cards = _cards(here)
    cards[0].setFocus()
    QTest.keyClick(cards[0], KEY.Key_Space)
    QTest.keyClick(cards[0], KEY.Key_Right, SHIFT)
    QTest.keyClick(cards[1], KEY.Key_Right, SHIFT)
    assert _selected(here) == ["w1", "w2", "w3"]
    QTest.keyClick(cards[2], KEY.Key_Left, SHIFT)
    assert _selected(here) == ["w1", "w2"]
    # Ctrl leads past some, and Ctrl+Space adds one.
    QTest.keyClick(cards[1], KEY.Key_Right, CTRL)
    QTest.keyClick(cards[2], KEY.Key_Right, CTRL)
    assert cards[3].hasFocus()
    QTest.qWait(200)
    assert _selected(here) == ["w1", "w2"]
    QTest.keyClick(cards[3], KEY.Key_Space, CTRL)
    assert _selected(here) == ["w1", "w2", "w4"]
    QTest.keyClick(cards[3], KEY.Key_A, CTRL)
    assert len(_selected(here)) == 6
    QTest.keyClick(cards[3], KEY.Key_Escape)
    assert _selected(here) == []
    # Without a key, an arrow selects just one, as before.
    QTest.keyClick(cards[3], KEY.Key_Right)
    QTest.qWait(200)
    assert _selected(here) == ["w5"]


def _select(here, *numbers):
    for number in numbers:
        QTest.mouseClick(_cards(here)[number - 1], LEFT, CTRL)


def test_favourites(here):
    library = here._library_tab
    _select(here, 1, 2, 3)
    bar = library._selection
    assert not bar.isHidden() and bar.star.text() == "Add to Favourites"
    bar.star.click()
    assert [card.favourite for card in _cards(here)] == [True] * 3 + [False] * 3
    _select(here, 4)
    assert bar.star.text() == "Add to Favourites", "one of them isn't"
    _select(here, 4)
    assert bar.star.text() == "Remove from Favourites"
    bar.star.click()
    assert not any(card.favourite for card in _cards(here))


def _in_menu(card, text):
    menu = QMenu()
    card._fill_menu(menu)
    next(a for a in menu.actions() if a.text() == text).trigger()


def test_the_menu_is_for_all_of_them_and_the_star_for_one(here):
    _select(here, 2, 5)
    _in_menu(_cards(here)[4], "Add 2 Wallpapers to Favourites")
    assert [card.favourite for card in _cards(here)] == [False, True, False, False, True, False]
    _cards(here)[1]._toggle_favourite()
    assert [card.favourite for card in _cards(here)] == [False, False, False, False, True, False]
    _in_menu(_cards(here)[0], "Add to Favourites")  # not one of them
    assert [card.favourite for card in _cards(here)] == [True, False, False, False, True, False]


def test_playlist(here):
    created = here._core.CreatePlaylist("Calm")
    _select(here, 1, 2)
    here._library_tab._selection.add.click()
    assert here.statusBar().currentMessage() == "Added 2 wallpapers to 'Calm'"
    _select(here, 3)
    _in_menu(_cards(here)[0], "Add 3 Wallpapers to Playlist")
    assert here.statusBar().currentMessage() == "Added 1 wallpapers to 'Calm', 2 were already in it"
    saved = json.loads(here._core.GetPlaylists())[0]
    assert [path.rsplit("/", 1)[1] for path in saved["wallpaper_paths"]] == ["1", "2", "3"]
    assert saved["item_durations"] == [0, 0, 0] and saved["id"] == created
    _in_menu(_cards(here)[5], "Add to Playlist")
    assert here.statusBar().currentMessage() == "Added 'w6' to 'Calm'"


def test_age_rating(here):
    _select(here, 1, 6)
    menu = here._library_tab._selection.rate.menu()
    next(a for a in menu.actions() if a.text() == "Mature").trigger()
    QTest.qWait(20)
    ratings = {info.name: info.rating for info in here._library_tab._all_infos}
    assert [name for name, rating in ratings.items() if rating == "Mature"] == ["w1", "w6"]
    assert _selected(here) == ["w1", "w6"], "still selected, for the next thing"


def test_a_playlist_shows_nothing_twice(tmp_path):
    core = _Core()
    core.CreatePlaylist("Calm")
    tab = PlaylistTab(core_proxy=core)
    tab._pl_list.setCurrentRow(0)
    (tmp_path / "a.png").write_bytes(b"")
    (tmp_path / "a.txt").write_bytes(b"")
    tab._on_items_dropped([str(tmp_path / "a.png"), str(tmp_path / "a.txt"), str(tmp_path / "gone.png")])
    tab._on_items_dropped([str(tmp_path / "a.png")])
    assert tab._wp_list.count() == 1
    assert core.AddAllToPlaylist("no such playlist", ["/w"]) == -1


def test_a_playlist_shows_names(tmp_path):
    core = _Core()
    created = core.CreatePlaylist("Calm")
    (tmp_path / "123").mkdir()
    (tmp_path / "123/project.json").write_text('{"title": "Quiet Hills"}')
    (tmp_path / "a picture.png").write_bytes(b"")
    core.AddAllToPlaylist(created, [str(tmp_path / name) for name in ("123", "a picture.png", "456")])
    tab = PlaylistTab(core_proxy=core)
    tab._pl_list.setCurrentRow(0)
    assert [tab._wp_list.item(row).text() for row in range(3)] == ["Quiet Hills", "a picture", "456  (not found)"]
    assert tab._wp_list.item(0).toolTip().endswith("/123")
