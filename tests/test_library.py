# tests/test_library.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Favourites, age ratings and Workshop links in the library."""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QPixmap, QTextDocument  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QMessageBox  # noqa: E402

from mural.backend import steam  # noqa: E402
from mural.core import library  # noqa: E402
from mural.core.library import LibraryState, rating_name  # noqa: E402
from mural.gui import library_tab, mainwindow  # noqa: E402
from mural.gui.library_tab import LibraryTab, _classify_directory  # noqa: E402
from mural.gui.wallpaper_card import _STAR, WallpaperCard, WallpaperInfo  # noqa: E402
from mural.utils import workshop  # noqa: E402

APP = QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "config" / "library.json")
    # No scan of installed wallpapers, no engine for missing thumbnails.
    monkeypatch.setattr(steam, "ROOTS", ())
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)


def _wallpaper(tmp_path, number, **project):
    folder = tmp_path / "431960" / str(number)
    folder.mkdir(parents=True)
    (folder / "project.json").write_text(json.dumps({"title": f"w{number}", "type": "video", **project}))
    return folder


def _tab(tmp_path, *ratings):
    tab = LibraryTab()
    for number, rating in enumerate(ratings, 1):
        more = {} if rating is None else {"contentrating": rating}
        tab._on_wallpaper_found(_classify_directory(_wallpaper(tmp_path, number, **more)))
    return tab


def _shown(tab):
    return [card.info.name for card in tab._visible_cards]


def _saved():
    return json.loads(library.LIBRARY_FILE.read_text())


# --- what is remembered ------------------------------------------------------


def test_nothing_saved_yet():
    state = LibraryState()
    assert not state.is_favourite("/w") and not state.hidden_ratings
    assert not library.LIBRARY_FILE.exists()


def test_favourites_and_ratings_are_kept(tmp_path):
    state = LibraryState()
    state.set_favourite(str(tmp_path / "a"), True)
    state.set_favourite(str(tmp_path / "b"), True)
    state.set_favourite(str(tmp_path / "b"), False)
    state.set_hidden_ratings(["Mature", "nonsense"])
    again = LibraryState()
    assert again.is_favourite(str(tmp_path / "a")) and not again.is_favourite(str(tmp_path / "b"))
    assert again.hidden_ratings == {"Mature"}


def test_same_folder_through_a_link(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    state = LibraryState()
    state.set_favourite(str(tmp_path / "link"), True)
    assert state.is_favourite(str(tmp_path / "real"))


@pytest.mark.parametrize("content", ["{broken", "[]", '{"version": 2, "favourites": ["/w"]}'])
def test_file_that_makes_no_sense_is_kept(content):
    library.LIBRARY_FILE.parent.mkdir()
    library.LIBRARY_FILE.write_text(content)
    LibraryState().set_favourite("/new", True)
    assert library.LIBRARY_FILE.with_suffix(".unreadable.json").read_text() == content
    assert "/new" in _saved()["favourites"]


def test_wrong_values_inside_are_left_out():
    library.LIBRARY_FILE.parent.mkdir()
    library.LIBRARY_FILE.write_text('{"version": 1, "favourites": [1, "/w"], "hidden_ratings": "x", "more": 5}')
    state = LibraryState()
    assert state.is_favourite("/w") and not state.hidden_ratings
    state.set_favourite("/v", True)
    assert _saved()["more"] == 5


def test_not_saved_means_not_changed(monkeypatch):
    state = LibraryState()

    def _full(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(library.os, "replace", _full)
    for change in (lambda: state.set_favourite("/w", True), lambda: state.set_hidden_ratings(["Mature"])):
        with pytest.raises(OSError):
            change()
    assert not state.is_favourite("/w") and not state.hidden_ratings
    assert list(library.LIBRARY_FILE.parent.iterdir()) == []


@pytest.mark.parametrize(
    ("value", "name"),
    [("Everyone", "Everyone"), ("mature", "Mature"), (" Questionable ", "Questionable"),
     (None, "Unrated"), ("", "Unrated"), ("PG-13", "Unrated"), (3, "Unrated")],
)
def test_rating_names(value, name):
    assert rating_name(value) == name


# --- the library -------------------------------------------------------------


def test_hiding_ratings(tmp_path):
    tab = _tab(tmp_path, "Everyone", "Questionable", "Mature", None)
    assert _shown(tab) == ["w1", "w2", "w3", "w4"] and tab._btn_rating.text() == "Ratings: all"
    tab._rating_boxes["Mature"].click()
    tab._rating_boxes["Unrated"].click()
    assert _shown(tab) == ["w1", "w2"] and tab._btn_rating.text() == "Ratings: 2 of 4"
    assert "2 hidden by age rating" in tab._status_label.text()
    tab._count_ratings()
    assert tab._rating_boxes["Mature"].text() == "Mature (1)"
    # The next window starts the same way, and clearing filters doesn't bring them back.
    tab._clear_filters()
    assert _shown(tab) == ["w1", "w2"]
    again = LibraryTab()
    assert not again._rating_boxes["Mature"].isChecked() and again._rating_boxes["Everyone"].isChecked()


def test_ratings_that_cannot_be_saved(tmp_path, monkeypatch):
    tab = _tab(tmp_path, "Everyone", "Mature")
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: said.append(args[-1]))

    def _full(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(library.os, "replace", _full)
    tab._rating_boxes["Mature"].click()
    assert said and tab._rating_boxes["Mature"].isChecked() and _shown(tab) == ["w1", "w2"]


def test_star_and_only_favourites(tmp_path):
    tab = _tab(tmp_path, "Everyone", "Everyone", "Everyone")
    selected, applied = [], []
    tab.wallpaper_selected.connect(selected.append)
    tab.wallpaper_apply_requested.connect(applied.append)
    card = tab._visible_cards[1]
    QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=_STAR.center())
    assert card.favourite and not selected and LibraryState().is_favourite(card.info.path)

    tab._btn_favourites.click()
    assert _shown(tab) == ["w2"] and tab._visible_cards[0].favourite
    tab._clear_filters()
    assert _shown(tab) == ["w1", "w2", "w3"] and not tab._btn_favourites.isChecked()

    # Taking the last one out while only favourites are shown.
    tab._btn_favourites.click()
    QTest.mouseClick(tab._visible_cards[0], Qt.MouseButton.LeftButton, pos=_STAR.center())
    QTest.qWait(20)
    assert _shown(tab) == [] and "click the star" in tab._status_label.text()
    assert not applied


def test_two_quick_clicks_on_the_star_change_no_wallpaper(tmp_path):
    tab = _tab(tmp_path, "Everyone")
    applied = []
    tab.wallpaper_apply_requested.connect(applied.append)
    card = tab._visible_cards[0]
    QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=_STAR.center())
    QTest.mouseDClick(card, Qt.MouseButton.LeftButton, pos=_STAR.center())
    assert not applied
    QTest.mouseDClick(card, Qt.MouseButton.LeftButton, pos=QPoint(20, 60))
    assert len(applied) == 1


def test_options_changed_for_a_wallpaper_that_is_filtered_out(tmp_path):
    tab = _tab(tmp_path, "Everyone", "Mature")
    path = tab._visible_cards[1].info.path
    tab._rating_boxes["Mature"].click()
    QTest.qWait(20)  # the old cards are deleted now
    tab.refresh_card_indicators(path)


def test_filtering_does_not_load_pictures_again(tmp_path, monkeypatch):
    folder = _wallpaper(tmp_path, 1, preview="preview.png")
    picture = QPixmap(40, 30)
    picture.fill(Qt.GlobalColor.red)
    assert picture.save(str(folder / "preview.png"))
    tab = LibraryTab()
    tab._on_wallpaper_found(_classify_directory(folder))
    before = tab._visible_cards[0].thumbnail

    def _again(_card):
        raise AssertionError("loaded again")

    monkeypatch.setattr(WallpaperCard, "_load_thumbnail", _again)
    tab._set_type_filter("scene")
    assert _shown(tab) == []
    tab._set_type_filter("all")
    assert before is not None and tab._visible_cards[0].thumbnail is before


# --- the menu and the Workshop -----------------------------------------------


def _menu(card):
    menu = QMenu()
    card._fill_menu(menu)
    return {action.text(): action for action in menu.actions()}, menu


def test_menu(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(workshop, "open_page", lambda item="": opened.append(item) or True)
    tab = _tab(tmp_path, "Everyone")
    entries, _menu_kept = _menu(tab._visible_cards[0])
    entries["Add to Favourites"].trigger()
    entries["Show in Steam Workshop"].trigger()
    assert opened == ["1"]
    assert "Remove from Favourites" in _menu(tab._visible_cards[0])[0]


def test_cards_elsewhere_have_no_star():
    card = WallpaperCard(WallpaperInfo("w", "/x/431960/5"))
    assert list(_menu(card)[0]) == ["Add to Playlist"]
    seen = []
    card.selected.connect(seen.append)
    QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=_STAR.center())
    assert len(seen) == 1


@pytest.mark.parametrize(
    ("path", "number"),
    [("/s/content/431960/123", "123"), ("/s/content/431960/123/", "123"), ("/s/content/431960/mine", ""),
     ("/home/me/123", ""), ("/s/content/431960/123/video.mp4", "")],
)
def test_workshop_number(path, number):
    assert workshop.workshop_id(path) == number


@pytest.mark.parametrize(
    ("handler", "item", "url"),
    [("steam.desktop\n", "5", "steam://url/CommunityFilePage/5"),
     ("steam.desktop\n", "", "steam://url/SteamWorkshopPage/431960"),
     ("", "5", "https://steamcommunity.com/sharedfiles/filedetails/?id=5")],
)
def test_opening_pages(monkeypatch, handler, item, url):
    started = []

    class _Answer:
        stdout = handler

    monkeypatch.setattr(workshop.subprocess, "run", lambda *a, **k: _Answer())
    monkeypatch.setattr(workshop.subprocess, "Popen", lambda command, **k: started.append(command))
    assert workshop.open_page(item) and started == [["xdg-open", url]]


def test_opening_pages_without_xdg_utils(monkeypatch):
    def _missing(*_args, **_kwargs):
        raise FileNotFoundError("xdg-open")

    monkeypatch.setattr(workshop.subprocess, "run", _missing)
    monkeypatch.setattr(workshop.subprocess, "Popen", _missing)
    assert not workshop.open_page("5")


def _grid_heights(tab):
    """The least height of the grid, what its rows take with the space between them, and what is left below them."""
    APP.processEvents()
    grid = tab._grid
    grid._relayout()
    APP.processEvents()
    grid._layout.activate()
    rows = [grid._layout.itemAt(i).widget() for i in range(grid._layout.count())]
    rows = [row for row in rows if row is not None]
    count = len(rows)
    needed = count * library_tab.card_height() + (count - 1) * library_tab._CARD_SPACING
    steps = {below.y() - above.y() for above, below in zip(rows, rows[1:])}
    assert steps <= {library_tab.card_height() + library_tab._CARD_SPACING}
    return count, grid.minimumHeight(), needed, grid.minimumHeight() - (rows[-1].y() + rows[-1].height())


@pytest.mark.parametrize("rows", [1, 2, 100])
def test_grid_is_as_high_as_its_rows(tmp_path, rows):
    tab = LibraryTab()
    # so low that the grid scrolls and nothing stretches it
    tab.resize(700, 120)
    tab.show()
    APP.processEvents()
    tab._grid._relayout()
    cols = tab._grid._current_cols
    folder = _wallpaper(tmp_path, 1)
    for number in range(rows * cols):
        info = _classify_directory(folder)
        info.name = f"{'even' if number % 2 else 'odd'} {number}"
        tab._grid.add_card(WallpaperCard(info))

    count, height, needed, below = _grid_heights(tab)
    assert (count, height, below) == (rows, needed, 0)
    tab.close()


def test_grid_is_as_high_as_its_rows_after_filtering(tmp_path):
    tab = _tab(tmp_path, *["Everyone"] * 30, *["Mature"] * 30)
    tab.resize(700, 120)
    tab.show()
    before, height, needed, below = _grid_heights(tab)
    assert (height, below) == (needed, 0)

    tab._rating_boxes["Mature"].click()
    after, height, needed, below = _grid_heights(tab)
    assert after < before
    assert (height, below) == (needed, 0)

    # with nothing left there is nothing to scroll through either
    tab._rating_boxes["Everyone"].click()
    QTest.qWait(80)
    assert _shown(tab) == [] and tab._grid.minimumHeight() == 0
    tab.close()


# --- searching ----------------------------------------------------------------


@pytest.mark.parametrize(("query", "found"), [
    ("", True), ("  ", True), ("quiet", True), ("HILLS quiet", True), ("cafe", True), ("café", True), ("nature", True),
    ("quiet nature", True), ("quiet city", False), ("mira", True), ("8100", True), ("81002003", True), ("81002004", False),
    ("2003", False), ("81", False), ("https://steamcommunity.com/sharedfiles/filedetails/?id=81002003", True),
    ("https://steamcommunity.com/sharedfiles/filedetails/?id=8100200", False), ("81002003 nature", True),
])
def test_search(query, found):
    info = library_tab.WallpaperInfo(
        name="Quiet Hills Café", path="/s/431960/81002003", type="video", tags=["Nature", "Relaxing"], author="Mira Example")
    assert library_tab.finds(query, info) is found


def test_a_file_has_no_number():
    assert not library_tab.finds("81002003", library_tab.WallpaperInfo(name="a", path="/w/81002003.mp4", type="video"))


def test_a_number_is_no_creator(tmp_path):
    file = tmp_path / "project.json"
    for project, author in (({"workshopid": "123"}, ""), ({"author": "Mira"}, "Mira"), ({"creator": "Tom"}, "Tom")):
        file.write_text(json.dumps(project))
        assert library_tab._parse_project_json(file)["author"] == author


def test_text_of_a_wallpaper_is_only_text():
    label = QLabel()
    mainwindow._set_meta(label, "Description:", '<img src="x"><a href="https://x.example">a & b</a>')
    document = QTextDocument()
    document.setHtml(label.text())
    assert document.toPlainText() == 'Description: <img src="x"><a href="https://x.example">a & b</a>'
