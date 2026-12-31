# tests/test_library_changes.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Sorting the library, and wallpapers that come, change and go while Mural is open."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication, QScrollArea  # noqa: E402

from mural.backend import steam  # noqa: E402
from mural.core import library, used  # noqa: E402
from mural.core.library import LibraryState  # noqa: E402
from mural.gui import arrivals, library_watch  # noqa: E402
from mural.gui.arrivals import Arrivals, arrival_of  # noqa: E402
from mural.gui.library_tab import LibraryTab, _in_order  # noqa: E402
from mural.gui.wallpaper_card import WallpaperInfo  # noqa: E402

APP = QApplication.instance() or QApplication([])
DAY = 24 * 3600


@pytest.fixture(autouse=True)
def steam_folder(tmp_path, monkeypatch):
    root = tmp_path / "Steam"
    (root / "steamapps/workshop/content/431960").mkdir(parents=True)
    monkeypatch.setattr(steam, "ROOTS", (str(root),))
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "config" / "library.json")
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)
    monkeypatch.setattr(library_watch, "_SOON_MS", 50)
    monkeypatch.setattr(library_watch, "_BETWEEN_SECONDS", 0)
    monkeypatch.setattr(library_watch, "_LOOK_AGAIN_MS", 50)
    return root / "steamapps/workshop"


def _install(workshop, number, days_ago=0.0, listed=True, **project):
    """What Steam does: the folder comes, and then it's in the list."""
    folder = workshop / "content/431960" / str(number)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "project.json").write_text(json.dumps(
        {"title": f"w{number}", "type": "video", "contentrating": "Everyone", **project}))
    when = time.time() - days_ago * DAY
    os.utime(folder / "project.json", (when, when))
    if listed:
        _list(workshop)
    return folder


def _list(workshop, *without):
    numbers = [p.name for p in (workshop / "content/431960").iterdir() if p.name not in without]
    items = "".join(f'\t\t"{n}"\n\t\t{{\n\t\t\t"size"\t\t"5"\n\t\t}}\n' for n in numbers)
    text = ('"AppWorkshop"\n{\n\t"appid"\t\t"431960"\n\t"WorkshopItemsInstalled"\n\t{\n' + items
            + '\t}\n\t"WorkshopItemDetails"\n\t{\n\t\t"999"\n\t\t{\n\t\t}\n\t}\n}\n')
    file = workshop / "appworkshop_431960.acf"
    file.with_suffix(".tmp").write_text(text)
    os.replace(file.with_suffix(".tmp"), file)


def _wait(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.005)


def _until(what, seconds=5):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        _wait(0.02)
    assert what()


def _tab():
    tab = LibraryTab()
    _until(lambda: not tab._scanning)
    return tab


def _shown(tab):
    names = [card.info.name for card in tab._visible_cards]
    assert names == [card.info.name for card in tab._grid._cards]
    return names


# --- the order ------------------------------------------------------------------


def test_newest_first_unless_somebody_chose_otherwise(steam_folder):
    for number, days in ((1, 5), (2, 1), (10, 3)):
        _install(steam_folder, number, days)
    tab = _tab()
    assert _shown(tab) == ["w2", "w10", "w1"] and tab._btn_sort.text() == "Sort: Newest first"
    tab._sort_actions.actions()[1].trigger()
    assert _shown(tab) == ["w1", "w2", "w10"]  # not 1, 10, 2
    used.remember([str(steam_folder / "content/431960/10")])
    _until(lambda: time.time() > max(used.used().values()) + 0.01)
    used.remember([str(steam_folder / "content/431960/1")])
    tab.refresh()
    _until(lambda: not tab._scanning)
    tab._sort_actions.actions()[2].trigger()
    assert _shown(tab) == ["w1", "w10", "w2"]
    again = _tab()
    assert _shown(again) == ["w1", "w10", "w2"] and again._btn_sort.text() == "Sort: Recently used"


def test_names_that_are_only_numbers_or_empty():
    names = ["10", "9", "a", "", "a1", "B", "2 b"]
    infos = [WallpaperInfo(name=name, path=f"/{at}") for at, name in enumerate(names)]
    assert [i.name for i in sorted(infos, key=lambda i: _in_order(i, "name", {}))] == [
        "", "2 b", "9", "10", "a", "a1", "B"]


def test_an_unknown_order_in_the_file(tmp_path):
    library.LIBRARY_FILE.parent.mkdir()
    library.LIBRARY_FILE.write_text(json.dumps({"version": 1, "sort": "size"}))
    assert LibraryState().sort == "newest"


def test_when_a_wallpaper_arrived(steam_folder, tmp_path):
    old = _install(steam_folder, 1, days_ago=60)  # copied from another drive: the folder is from today
    assert abs(arrival_of(str(old)) - (time.time() - 60 * DAY)) < 60
    own = tmp_path / "holiday.mp4"
    own.write_bytes(b"x")
    os.utime(own, (1e9, 1e9))  # filmed long ago, copied here today
    assert abs(arrival_of(str(own)) - time.time()) < 60
    assert arrival_of("/gone") > 0


def test_an_update_does_not_make_it_newer(steam_folder):
    _install(steam_folder, 1, days_ago=9)
    _install(steam_folder, 2, days_ago=5)
    assert _shown(_tab()) == ["w2", "w1"]
    _install(steam_folder, 1, days_ago=0, title="w1 better")
    tab = _tab()
    assert _shown(tab) == ["w2", "w1 better"] and not any(info.is_new for info in tab._all_infos)


# --- while Mural is open --------------------------------------------------------


def test_downloads_appear_by_themselves_when_they_are_complete(steam_folder):
    _install(steam_folder, 1, 3)
    tab = _tab()
    assert not tab._all_infos[0].is_new  # Mural had never looked before
    loading = steam_folder / "downloads/431960/2"
    loading.mkdir(parents=True)
    _install(steam_folder, 2, listed=False)
    _wait(0.4)
    assert _shown(tab) == ["w1"]
    shutil.rmtree(loading)
    _wait(0.3)
    assert _shown(tab) == ["w1"]  # no longer loading, but not in Steam's list either
    _list(steam_folder)
    _until(lambda: _shown(tab) == ["w2", "w1"])
    assert tab._all_infos[-1].is_new and tab._status_label.text() == "2 wallpapers, 1 new (1 new)"


def test_without_steams_list_the_files_have_to_be_quiet(tmp_path, monkeypatch):
    own = tmp_path / "own"
    own.mkdir()
    (own / "a.mp4").write_bytes(b"x")
    LibraryState().set_folders([own])
    monkeypatch.setattr(steam, "QUIET_SECONDS", 0.6)
    tab = _tab()
    started = time.monotonic()
    with (own / "b.mp4").open("wb") as file:
        while time.monotonic() - started < 0.9:
            file.write(b"x" * 100)
            file.flush()
            _wait(0.1)
            assert _shown(tab) == ["a"]
    _until(lambda: _shown(tab) == ["b", "a"])


def test_the_first_download_ever(steam_folder):
    shutil.rmtree(steam_folder / "content")
    tab = _tab()
    assert tab._pages.currentIndex() == 1
    _install(steam_folder, 7)
    _until(lambda: _shown(tab) == ["w7"])
    assert tab._pages.currentIndex() == 0


def test_removed_ones_go_and_an_update_is_shown(steam_folder):
    for number in (1, 2, 3):
        _install(steam_folder, number, days_ago=number)
    tab = _tab()
    gone, changed = [], []
    tab.wallpaper_gone.connect(gone.append)
    tab.thumbnail_changed.connect(lambda info: changed.append(info.name))
    kept = tab._visible_cards[0]
    folder = steam_folder / "content/431960"
    shutil.rmtree(folder / "2")
    picture = QImage(20, 20, QImage.Format.Format_RGB32)
    picture.fill(Qt.GlobalColor.red)
    picture.save(str(folder / "3/preview.png"))
    _install(steam_folder, 3, title="w3 better", preview="preview.png")
    _until(lambda: gone)
    _until(lambda: not tab._scanning and tab._visible_cards[-1].info.name == "w3 better")
    assert _shown(tab) == ["w1", "w3 better"] and gone == [str(folder / "2")] and changed == ["w3 better"]
    assert tab._visible_cards[0] is kept  # the others aren't touched
    assert tab._visible_cards[-1].thumbnail is not None
    # Subscribed to again, it's new again.
    _install(steam_folder, 2)
    _until(lambda: "w2" in _shown(tab))
    assert tab._known[str(folder / "2")].is_new


def test_other_games_downloads_are_none_of_our_business(steam_folder):
    _install(steam_folder, 1)
    tab, scans = _tab(), []
    tab._watch.changed.connect(lambda: scans.append(1))
    (steam_folder / "appworkshop_4000.acf").write_text("x")
    _wait(0.3)
    assert not scans


def test_place_selection_and_keyboard_stay(steam_folder):
    for number in range(60):
        _install(steam_folder, number + 100, days_ago=number + 1, listed=False)
    _list(steam_folder)
    tab = _tab()
    tab.resize(900, 500)
    tab.show()
    area = tab._pages.widget(0)
    assert isinstance(area, QScrollArea)
    _until(lambda: area.verticalScrollBar().maximum() > 1000)
    _wait(0.2)
    area.verticalScrollBar().setValue(1034)
    card = next(c for c in tab._visible_cards if c.mapTo(area.viewport(), c.rect().topLeft()).y() > 20)
    card.selected.emit(card.info)
    card.setFocus()
    before = card.mapTo(area.viewport(), card.rect().topLeft()).y()

    def _still_there():
        _wait(0.2)
        assert abs(card.mapTo(area.viewport(), card.rect().topLeft()).y() - before) <= 200  # at most in the next row
        assert tab._marked == {card.info.path} and card._selected and card.hasFocus()
        return card.mapTo(area.viewport(), card.rect().topLeft()).y()

    columns = tab._grid._current_cols
    for number in range(columns):  # exactly one more row above
        _install(steam_folder, number + 1, listed=False)
    _list(steam_folder)
    _until(lambda: len(tab._visible_cards) == 60 + columns)
    assert _still_there() == before
    for number in range(columns):
        shutil.rmtree(steam_folder / f"content/431960/{number + 1}")
    _list(steam_folder)
    _until(lambda: len(tab._visible_cards) == 60)
    assert _still_there() == before
    # Changing the order is a wish to see its beginning.
    tab._sort_by("name")
    _wait(0.2)
    assert area.verticalScrollBar().value() == 0


def test_at_the_top_new_ones_can_be_seen(steam_folder):
    for number in range(40):
        _install(steam_folder, number + 100, days_ago=number + 1, listed=False)
    _list(steam_folder)
    tab = _tab()
    tab.resize(700, 400)
    tab.show()
    _wait(0.2)
    _install(steam_folder, 5)
    _until(lambda: _shown(tab)[0] == "w5")
    _wait(0.2)
    assert tab._pages.widget(0).verticalScrollBar().value() == 0


# --- "New" ----------------------------------------------------------------------


def test_new_until_selected_also_after_a_restart(steam_folder):
    _install(steam_folder, 1, 2)
    _tab()
    _install(steam_folder, 2)
    _install(steam_folder, 3)
    tab = _tab()  # they came while Mural was closed
    assert sorted(i.name for i in tab._all_infos if i.is_new) == ["w2", "w3"]
    card = tab._path_to_card[str(steam_folder / "content/431960/2")]
    assert card.accessibleName() == "w2, video, new"
    card.selected.emit(card.info)
    assert card.accessibleName() == "w2, video" and tab._status_label.text() == "3 wallpapers, 1 new"
    assert [i.name for i in _tab()._all_infos if i.is_new] == ["w3"]


def test_an_added_folder_is_not_news(steam_folder, tmp_path):
    _install(steam_folder, 1, 2)
    tab = _tab()
    (tmp_path / "own").mkdir()
    (tmp_path / "own/a.mp4").write_bytes(b"x")
    tab._set_folders([tmp_path / "own"])
    _until(lambda: "a" in _shown(tab))
    assert not any(info.is_new for info in tab._all_infos)


def test_a_drive_that_is_not_connected_forgets_nothing(steam_folder, monkeypatch):
    _install(steam_folder, 1, 2)
    _tab()
    roots = steam.ROOTS
    monkeypatch.setattr(steam, "ROOTS", ())
    assert not _tab()._all_infos
    monkeypatch.setattr(steam, "ROOTS", roots)
    assert not _tab()._all_infos[0].is_new


def test_hidden_news_are_told(steam_folder):
    _install(steam_folder, 1, 2)
    LibraryState().set_hidden_ratings(["Mature"])
    tab = _tab()
    tab.show()
    assert not tab._news.isVisible()
    tab._search.setText("w1")
    _install(steam_folder, 2, contentrating="Mature")
    _until(lambda: tab._news.isVisible())
    assert tab._news.text.text() == (
        "1 new wallpaper is hidden by age rating (Mature). The Ratings button can show them.")
    assert not tab._news.show_button.isVisible()
    _install(steam_folder, 3)
    _until(lambda: "search" in tab._news.text.text())
    assert tab._news.text.text().endswith("1 new wallpaper is hidden by the search or a filter.")
    tab._news.show_button.click()
    assert _shown(tab) == ["w3", "w1"] and "search" not in tab._news.text.text()
    tab._news.dismissed.emit()
    assert not tab._news.isVisible()
    assert _tab()._news.isHidden()  # said once is enough
    tab._rating_boxes["Mature"].setChecked(True)
    assert tab._known[str(steam_folder / "content/431960/2")].is_new  # but it's still new


# --- the Refresh button, and what is saved --------------------------------------


def test_refresh_says_what_it_found(steam_folder):
    _install(steam_folder, 1, 2)
    tab = _tab()
    tab.refresh()
    _until(lambda: not tab._scanning)
    assert tab._status_label.text() == "1 wallpaper (nothing has changed)"
    tab._update_status()
    assert tab._status_label.text() == "1 wallpaper"


def test_damaged_notes(steam_folder):
    arrivals.ARRIVALS_FILE.write_text("{")
    used.USED_FILE.write_text('{"version": 1, "items": {"1": "yesterday", "2": 5}}')
    _install(steam_folder, 1, 2)
    assert used.used() == {"2": 5} and Arrivals().date(str(steam_folder / "content/431960/1")) is None
    assert _shown(_tab()) == ["w1"]


def test_moved_to_another_drive_it_is_the_same_wallpaper(steam_folder, tmp_path, monkeypatch):
    _install(steam_folder, 1, 2)
    _tab()
    shutil.copytree(steam_folder.parent.parent, tmp_path / "Other")
    monkeypatch.setattr(steam, "ROOTS", (str(tmp_path / "Other"),))
    assert not _tab()._all_infos[0].is_new
    assert Path(_tab()._all_infos[0].path).is_relative_to(tmp_path / "Other")
