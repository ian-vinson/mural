# tests/test_ratings.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Age ratings: the author's, Steam's and one's own."""

from __future__ import annotations

import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu  # noqa: E402

from mural.backend import steam  # noqa: E402
from mural.config import config  # noqa: E402
from mural.core import library, ratings  # noqa: E402
from mural.core.library import LibraryState  # noqa: E402
from mural.core.ratings import Ratings, ask_steam  # noqa: E402  the real one
from mural.gui import library_tab, mainwindow  # noqa: E402
from mural.gui.library_tab import LibraryTab, _classify_directory  # noqa: E402
from mural.gui.wallpaper_card import WallpaperInfo  # noqa: E402

APP = QApplication.instance() or QApplication([])
WEEK = 7 * 24 * 3600


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "config" / "library.json")
    monkeypatch.setattr(ratings, "_PAUSE_SECONDS", 0)
    monkeypatch.setattr(steam, "ROOTS", ())
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)


def _make(tmp_path, number, own=None, **project):
    folder = tmp_path / "431960" / str(number)
    folder.mkdir(parents=True)
    if own:
        project["contentrating"] = own
    (folder / "project.json").write_text(json.dumps({"title": f"w{number}", "type": "video", **project}))
    return str(folder)


def _steam_says(monkeypatch, answers, asked=None):
    def _answer(numbers):
        if asked is not None:
            asked.append(list(numbers))
        return {n: answers[n] for n in numbers if n in answers}
    monkeypatch.setattr(ratings, "ask_steam", _answer)


# --- which one counts -----------------------------------------------------------


@pytest.mark.parametrize(("own", "on_steam", "name", "source"), [
    ("Everyone", "Everyone", "Everyone", "the wallpaper and Steam agree"),
    ("Everyone", "Questionable", "Questionable", "from Steam, the wallpaper itself says Everyone"),
    ("Questionable", "Mature", "Mature", "from Steam, the wallpaper itself says Questionable"),
    ("Mature", "Everyone", "Mature", "from the wallpaper, Steam says Everyone"),
    ("Mature", None, "Mature", "from the wallpaper"),
    (None, "Questionable", "Questionable", "from Steam"),
    (None, None, "Unrated", ""),
    ("nonsense", "nonsense", "Unrated", ""),
])
def test_the_stricter_one_counts(tmp_path, monkeypatch, own, on_steam, name, source):
    path = _make(tmp_path, 1, own)
    _steam_says(monkeypatch, {"1": on_steam})
    ratings.refresh([path])
    assert Ratings().of(path) == (name, source)


@pytest.mark.parametrize("chosen", ["Everyone", "Questionable", "Mature"])
def test_ones_own_choice_counts_most(tmp_path, monkeypatch, chosen):
    path = _make(tmp_path, 1, "Questionable")
    _steam_says(monkeypatch, {"1": "Mature"})
    ratings.refresh([path])
    LibraryState().set_ratings([path], chosen)
    assert Ratings().of(path) == (chosen, "chosen by you")
    LibraryState().set_ratings([path], "")
    assert Ratings().of(path).name == "Mature"


def test_presets_are_at_least_as_strict_as_their_wallpaper(tmp_path, monkeypatch):
    base = _make(tmp_path, 1, "Everyone")
    preset = _make(tmp_path, 2, "Everyone", dependency="1", preset={"a": 1})
    _steam_says(monkeypatch, {"1": "Mature", "2": "Everyone"})
    ratings.refresh([base, preset])
    assert Ratings().of(preset) == ("Mature", "from the wallpaper this preset belongs to")
    LibraryState().set_ratings([base], "Questionable")
    assert Ratings().of(preset).name == "Questionable"
    LibraryState().set_ratings([preset], "Everyone")
    assert Ratings().of(preset).name == "Everyone"


def test_files_and_own_folders_can_be_rated(tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_text("")
    assert Ratings().of(video).name == "Unrated"
    LibraryState().set_ratings([str(video)], "Mature")
    LibraryState().set_hidden_ratings(["Mature"])
    assert ratings.current().hides(video)
    LibraryState().set_hidden_ratings([])
    assert not ratings.current().hides(video)  # noticed although nobody said so


def test_choices_survive_and_nothing_else_is_lost(tmp_path):
    library.LIBRARY_FILE.parent.mkdir()
    library.LIBRARY_FILE.write_text(json.dumps(
        {"version": 1, "favourites": ["/w"], "ratings": {"/a": "Mature", "/b": "PG", "/c": ["x"]}, "more": 5}))
    LibraryState().set_ratings(["/d"], "Everyone")
    saved = json.loads(library.LIBRARY_FILE.read_text())
    assert saved["ratings"] == {"/a": "Mature", "/d": "Everyone"}
    assert saved["favourites"] == ["/w"] and saved["more"] == 5


def test_a_choice_that_cannot_be_saved(monkeypatch):
    def _full(*_args, **_kwargs):
        raise OSError("disk full")
    state = LibraryState()
    monkeypatch.setattr(library.os, "replace", _full)
    with pytest.raises(OSError):
        state.set_ratings(["/w"], "Mature")
    assert state.rating("/w") == ""


# --- asking Steam ---------------------------------------------------------------


def test_only_workshop_numbers_are_sent(monkeypatch):
    got = {}

    class Steam(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            got["body"] = self.rfile.read(int(self.headers["Content-Length"])).decode()
            got["headers"] = dict(self.headers)
            details = [
                {"publishedfileid": "11", "result": 1, "tags": [{"tag": "Scene"}, {"tag": "Everyone"}]},
                {"publishedfileid": "12", "result": 1, "tags": [{"tag": "Everyone"}, {"tag": "Mature"}]},
                {"publishedfileid": "13", "result": 1, "tags": []},
                {"publishedfileid": "14", "result": 9},
            ]
            answer = json.dumps({"response": {"publishedfiledetails": details}}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Steam)
    threading.Thread(target=server.handle_request, daemon=True).start()
    monkeypatch.setattr(ratings, "STEAM_URL", f"http://127.0.0.1:{server.server_port}/")
    assert ask_steam(["11", "12", "13", "14"]) == {"11": "Everyone", "12": "Mature", "13": "", "14": None}
    server.server_close()
    assert urllib.parse.parse_qs(got["body"]) == {
        "itemcount": ["4"], "publishedfileids[0]": ["11"], "publishedfileids[1]": ["12"],
        "publishedfileids[2]": ["13"], "publishedfileids[3]": ["14"],
    }
    assert got["headers"]["User-Agent"] == "Mural"
    assert set(got["headers"]) <= {"User-Agent", "Host", "Connection", "Content-Type", "Content-Length",
                                   "Accept-Encoding"}


def test_small_batches_and_not_again_for_a_week(tmp_path, monkeypatch):
    paths = [str(tmp_path / "431960" / str(n)) for n in range(1, 121)]
    asked, now = [], [1_000_000_000]
    monkeypatch.setattr(ratings.time, "time", lambda: now[0])
    _steam_says(monkeypatch, {str(n): "Everyone" for n in range(1, 121)}, asked)
    assert ratings.refresh([*paths, str(tmp_path / "own"), paths[0]])
    assert [len(batch) for batch in asked] == [50, 50, 20]
    now[0] += WEEK - 10
    assert not ratings.refresh([*paths, str(tmp_path / "431960" / "999")])
    assert asked[3:] == [["999"]]
    now[0] += 20
    assert not ratings.refresh(paths)  # asked, but nothing new
    assert len(asked) == 7


def test_offline_and_taken_down_keep_the_old_answer(tmp_path, monkeypatch):
    path = _make(tmp_path, 1, "Everyone")
    _steam_says(monkeypatch, {"1": "Mature"})
    ratings.refresh([path])
    now = ratings.time.time() + 2 * WEEK
    monkeypatch.setattr(ratings.time, "time", lambda: now)

    def _offline(_numbers):
        raise OSError("no route")
    monkeypatch.setattr(ratings, "ask_steam", _offline)
    assert not ratings.refresh([path]) and Ratings().of(path).name == "Mature"
    _steam_says(monkeypatch, {"1": None})
    assert not ratings.refresh([path]) and Ratings().of(path).name == "Mature"


@pytest.mark.parametrize("content", ["{broken", "[]", '{"version": 2, "items": {}}', '{"version": 1, "items": {"1": 5}}'])
def test_damaged_answers_are_asked_again(tmp_path, monkeypatch, content):
    path = _make(tmp_path, 1)
    ratings.STEAM_FILE.write_text(content)
    assert Ratings().of(path).name == "Unrated"
    _steam_says(monkeypatch, {"1": "Mature"})
    assert ratings.refresh([path]) and Ratings().of(path).name == "Mature"


# --- in the library -------------------------------------------------------------


def _tab(tmp_path, *own):
    tab = LibraryTab()
    for number, rating in enumerate(own, 1):
        tab._on_wallpaper_found(_classify_directory(library_tab.Path(_make(tmp_path, number, rating))))
    return tab


def _shown(tab):
    return [card.info.name for card in tab._visible_cards]


def _choose(tab, at, entry):
    """Open the menu of the card number *at*, and choose *entry* below the ratings. Returns that menu's name."""
    menu = QMenu()
    tab._visible_cards[at]._fill_menu(menu)
    below = next(a.menu() for a in menu.actions() if a.menu())
    next(a for a in below.actions() if a.text() == entry).trigger()
    APP.processEvents()
    return below.title()


def test_rating_one_from_its_menu(tmp_path):
    tab = _tab(tmp_path, "Everyone", "Everyone")
    changed = []
    tab.ratings_changed.connect(lambda: changed.append(1))
    tab._rating_boxes["Mature"].click()
    assert _choose(tab, 0, "Mature") == "Set Age Rating"
    assert _shown(tab) == ["w2"] and changed
    assert "1 hidden by age rating" in tab._status_label.text()
    assert tab._all_infos[0].rating_source == "chosen by you"
    tab._rating_boxes["Mature"].click()
    _choose(tab, 0, "As Given by the Author")
    assert tab._all_infos[0].rating == "Everyone" and tab._all_infos[0].rating_source == "from the wallpaper"


def test_rating_several_at_once(tmp_path):
    tab = _tab(tmp_path, *["Everyone"] * 5)
    tab.resize(700, 500)
    tab.show()
    QTest.qWaitForWindowActive(tab)
    QTest.qWait(80)
    cards = tab._visible_cards
    left, none = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    QTest.mouseClick(cards[1], left, none)
    QTest.mouseClick(cards[3], left, Qt.KeyboardModifier.ShiftModifier)
    QTest.mouseClick(cards[2], left, Qt.KeyboardModifier.ControlModifier)
    assert [card._selected for card in cards] == [False, True, False, True, False]
    assert tab._status_label.text().startswith("2 wallpapers selected")
    assert _choose(tab, 3, "Questionable") == "Set Age Rating of 2 Wallpapers"
    assert [info.rating for info in tab._all_infos] == [
        "Everyone", "Questionable", "Everyone", "Questionable", "Everyone"]
    # One that isn't selected is rated alone.
    assert _choose(tab, 0, "Mature") == "Set Age Rating"
    assert [info.rating for info in tab._all_infos][:2] == ["Mature", "Questionable"]
    cards = tab._visible_cards
    cards[4].setFocus()
    QTest.keyClick(cards[4], Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert _choose(tab, 4, "Everyone") == "Set Age Rating of 5 Wallpapers"
    assert {info.rating for info in tab._all_infos} == {"Everyone"}


def test_hidden_wallpapers_are_not_selected_any_more(tmp_path):
    tab = _tab(tmp_path, "Everyone", "Mature", "Everyone")
    tab._marked = {card.info.path for card in tab._visible_cards}
    tab._rating_boxes["Mature"].click()
    assert _choose(tab, 0, "Questionable") == "Set Age Rating of 2 Wallpapers"
    assert [info.rating for info in tab._all_infos] == ["Questionable", "Mature", "Questionable"]


def test_steams_answer_appears_by_itself(tmp_path, monkeypatch):
    tab = _tab(tmp_path, "Everyone", "Everyone")
    tab._rating_boxes["Mature"].click()
    _steam_says(monkeypatch, {"1": "Mature", "2": "Everyone"})
    tab.ask_steam_for_ratings()
    assert tab._ratings_worker.wait(3000)
    APP.processEvents()
    assert _shown(tab) == ["w2"]


def test_nothing_is_sent_if_it_is_off(tmp_path, monkeypatch):
    asked = []
    _steam_says(monkeypatch, {"1": "Mature"}, asked)
    monkeypatch.setattr(type(config), "load", lambda self: self)
    monkeypatch.setitem(config._data, "steam_ratings", False)
    tab = _tab(tmp_path, "Everyone")
    tab.ask_steam_for_ratings()
    assert tab._ratings_worker is None and not asked


def test_the_details_say_where_a_rating_comes_from():
    info = WallpaperInfo("a", "/a", rating="Mature", rating_source="chosen by you")
    assert mainwindow._rating_text(info) == "Mature (chosen by you)"
    assert mainwindow._rating_text(WallpaperInfo("a", "/a")) == "Unrated"
