# tests/test_smart.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Playlists that are made from a word."""

from __future__ import annotations

import json
import os
import time

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QDialog  # noqa: E402

from mural.core import library, playlist, smart  # noqa: E402
from mural.core.playlist import Playlist, PlaylistStore, Smart  # noqa: E402
from mural.core.service import MuralCoreService  # noqa: E402
from mural.core.smart import Described, Joiner  # noqa: E402
from mural.gui import playlist_tab  # noqa: E402
from mural.gui.playlist_tab import PlaylistTab  # noqa: E402
from mural.gui.smart_playlist import SmartDialog, WordsDialog  # noqa: E402


def _is_found(typed, title, tags=(), description=""):
    match = smart.search(typed).match(Described("/w", title, tuple(tags), description))
    return match is not None and match.is_sure


# --- words ------------------------------------------------------------------------


@pytest.mark.parametrize("title", [
    "My Car", "CARS at night", "Racecar", "race-car", "Porsche 911", "The Nissan Skyline", "BMW车", "夜晚的汽车",
    "Mercedes-Benz", "レーシングカー", "赤い車", "Mazda RX-7", "RX7", "AE86", "Citroën", "Ｈｏｎｄａ", "Dodge Viper",
])
def test_cars(title):
    assert _is_found("Car", title)


@pytest.mark.parametrize("title", [
    "Cartoon", "Carol", "Scar", "Cable Car", "火车旅行", "電車", "スカート", "Mustang", "Jaguar in the jungle",
    "Galaxy Drift", "Oozora Subaru", "YessirSupra 14", "Mini", "The Focus", "风车", "E361", "GTRX", "Autumn",
])
def test_no_cars(title):
    assert not _is_found("Car", title)


def test_unsure_words_count_together():
    assert not _is_found("Car", "Mustang") and not _is_found("Car", "Garage")
    assert _is_found("Car", "Mustang in a garage")
    assert _is_found("Car", "Mustang", tags=["Vehicle"])
    assert not _is_found("Car", "Something", description="A golf course with a garage")


def test_every_way_to_type_it():
    for typed in ("Car", "cars", " CAR ", "车", "自動車", "Supercar"):
        assert _is_found(typed, "Lamborghini Aventador"), typed
    # A word without a list is just that word, whole.
    assert _is_found("dragon", "Red Dragons") and not _is_found("dragon", "Dragonfly")
    assert _is_found("Car, Rain", "Rainy day") and _is_found("Car, Rain", "Honda")
    # Several words all have to be there, each with what is related.
    assert _is_found("rain city", "Rainy Tokyo") and not _is_found("rain city", "Tokyo")
    assert smart.search(" , ").matches([Described("/w", "Car")]) == []


def test_a_theme_has_those_inside():
    assert _is_found("Games", "Zelda") and _is_found("Zelda", "ゼルダ") and not _is_found("Zelda", "Diablo")
    assert _is_found("ゲーム", "原神") and _is_found("Anime", "初音ミク")


def test_reasons_name_the_word_and_the_place():
    def _reason(typed, *what):
        return smart.search(typed).match(Described("/w", *what)).reason

    assert _reason("Car", "Fast Porsche") == "“porsche” in the name (Cars)"
    assert _reason("Animals", "Cat", ("Animal",)) == "“cat” in the name (Cats)"  # better than the tag
    assert _reason("Nature", "Calm", ("Landscape",)) == "“landscape” as a tag (Nature)"
    assert _reason("dragon", "Red Dragon") == "“dragon” in the name"
    assert _reason("Car", "Ford", ("Vehicle",)) == "“ford” in the name and “vehicle” as a tag (Cars)"


def test_only_in_the_description_is_unsure_and_last():
    found = smart.search("Car").matches([
        Described("/a", "A", (), "Like my car wallpaper"), Described("/b", "B car"),
        Described("/c", "C", (), "[url=https://x.example/car]here[/url] https://cars.example")])
    assert [(match.path, match.is_sure) for match in found] == [("/b", True), ("/a", False)]


def test_hidden_ones_are_never_found():
    cars = [Described(f"/{name}", "Car") for name in "ab"]
    assert [m.path for m in smart.search("Car").matches(cars, lambda path: path == "/a")] == ["/b"]


# --- the lists ---------------------------------------------------------------------


def test_the_file_is_in_order():
    themes = smart.themes()
    names = [theme.name for theme in themes]
    assert len(set(names)) == len(names) > 50
    for theme in themes:
        assert theme.words and set(theme.inside) <= set(names), theme.name
        assert not set(theme.words) & set(theme.unsure), theme.name
        for word in (*theme.words, *theme.unsure):
            assert smart._pattern(word), word
        # What a list looks for must not be what it leaves out.
        for word in theme.words:
            assert theme.in_text(smart.plain(word))[0], (theme.name, word)


def test_mistakes_in_a_list_have_a_line():
    assert smart.parse("# x\n[A]\nwords: b,\n  c\nin: D\n")[0].words == ("b", "c")
    for text in ("words: a", "[A]\nwrods: a", "[A]\n  a"):
        with pytest.raises(ValueError, match="line"):
            smart.parse(text)


def test_own_words():
    smart.save_words("Cars", ["Trabant", "Käfer"], ["porsche"])
    assert _is_found("Car", "trabant") and _is_found("Car", "KÄFER") and not _is_found("Car", "Porsche")
    smart.save_words("Dragon", ["wyvern"], [])  # a new theme
    assert _is_found("dragon", "Wyvern") and _is_found("Dragons", "A dragon")
    smart.save_words("Cars", [], [])
    assert _is_found("Car", "Porsche") and not _is_found("Car", "Trabant")


# --- suggestions -------------------------------------------------------------------


def _many(**titles):
    return [Described(f"/{word}{at}", f"{word} {at}") for word, number in titles.items() for at in range(number)]


def test_suggestions():
    everything = _many(cat=5, car=7, rain=4, christmas=6, nothing=40)
    found = smart.suggestions(everything, lambda _path: False)
    # Cats are Animals as well, and four are too few.
    assert [(one.name, len(one.matches)) for one in found] == [("Cars", 7), ("Christmas", 6), ("Animals", 5)]
    cars = [f"/car{at}" for at in range(6)]
    assert "Cars" not in [one.name for one in smart.suggestions(everything, lambda _path: False, [cars])]
    assert "Cars" not in [one.name for one in smart.suggestions(everything, lambda path: path in cars)]


def test_at_most_eight_and_none_with_almost_everything():
    words = dict.fromkeys(("car", "rain", "christmas", "halloween", "zelda", "diablo", "naruto", "bleach bankai",
                           "minecraft", "fallout", "planet"), 5)
    assert len(smart.suggestions(_many(**words), lambda _path: False)) == 8
    assert smart.suggestions(_many(car=30, nothing=9), lambda _path: False) == []


# --- new wallpapers ----------------------------------------------------------------


def _wallpaper(folder, title, rating="Everyone", number=""):
    path = folder / (number or title)
    path.mkdir(parents=True)
    (path / "project.json").write_text(json.dumps({
        "title": title, "type": "video", "contentrating": rating, "preview": "preview.png"}))
    Image.new("RGB", (160, 90), "navy").save(path / "preview.png")
    return str(path)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(playlist, "PLAYLISTS_FILE", tmp_path / "playlists.json")
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "library.json")
    return tmp_path / "own"


@pytest.fixture
def core(world, monkeypatch):
    """The helper's playlists, without everything else."""
    service = MuralCoreService.__new__(MuralCoreService)
    service._playlists, service._joiner = PlaylistStore(), Joiner()
    service._update_tick_timer = lambda: None
    service._library_folders = lambda _library: [world]
    service._playlist_last_tick = {}
    service.GetMonitors = lambda: []
    monkeypatch.setattr("mural.backend.steam.is_complete", lambda path, quiet=None: "half" not in str(path))
    return service


def _in(core, playlist_id):
    return [os.path.basename(path) for path in core._playlists.get(playlist_id).wallpaper_paths]


def _smart(core, *paths, **more):
    made = core.CreatePlaylist("Cars")
    assert core.UpdateSmartPlaylist(made, json.dumps({"typed": "Car", **more}), list(paths))
    return made


def test_new_ones_join_by_themselves(core, world):
    one, unwanted = _wallpaper(world, "Honda"), _wallpaper(world, "Toyota")
    made = _smart(core, one, removed=[unwanted])
    assert core.JoinNewWallpapers() == 0
    _wallpaper(world, "Porsche")
    _wallpaper(world, "Cartoon")
    _wallpaper(world, "half a Mazda")
    _wallpaper(world, "Red Car", rating="Mature")
    state = library.LibraryState()
    state.set_hidden_ratings({"Mature"})
    assert core.JoinNewWallpapers() == 1 and _in(core, made) == ["Honda", "Porsche"]
    again = PlaylistStore()
    again.load()
    assert again.get(made).to_dict() == core._playlists.get(made).to_dict()


def test_what_the_user_does_is_remembered(core, world):
    paths = [_wallpaper(world, title) for title in ("Honda", "Mazda", "Something")]
    made = _smart(core, *paths[:2])
    core.RemoveFromPlaylist(made, 0)
    core.AddToPlaylist(made, paths[2])
    assert core.JoinNewWallpapers() == 0 and _in(core, made) == ["Mazda", "Something"]
    core.AddToPlaylist(made, paths[0])  # changed their mind
    assert core._playlists.get(made).smart.removed == []


def test_switching_it_off_and_making_it_normal(core, world):
    made = _smart(core, _wallpaper(world, "Honda"))
    assert core.SetPlaylistJoins(made, False)
    _wallpaper(world, "Mazda")
    assert core.JoinNewWallpapers() == 0
    assert core.SetPlaylistJoins(made, True) and _in(core, made) == ["Honda", "Mazda"]
    assert core.UpdateSmartPlaylist(made, "", core._playlists.get(made).wallpaper_paths)
    _wallpaper(world, "Toyota")
    assert core.JoinNewWallpapers() == 0 and "smart" not in json.loads(core.GetPlaylists())[0]
    assert not core.SetPlaylistJoins(made, True)
    assert not core.UpdateSmartPlaylist(made, "{", []) and not core.UpdateSmartPlaylist(made, '{"typed": 1}', [])


def test_what_is_hidden_later_leaves_and_comes_back(core, world):
    made = _smart(core, _wallpaper(world, "Honda", rating="Questionable"), _wallpaper(world, "Mazda"))
    state = library.LibraryState()
    state.set_hidden_ratings({"Questionable"})
    core.JoinNewWallpapers()
    assert _in(core, made) == ["Mazda"]
    library.LibraryState().set_hidden_ratings(set())
    assert core.JoinNewWallpapers() == 1 and sorted(_in(core, made)) == ["Honda", "Mazda"]


def test_replacing_keeps_durations_and_place():
    one = Playlist("1", "x", ["/a", "/b", "/c"], [1, 2, 3], current_index=2)
    one.replace(["/c", "/d", "/a"])
    assert (one.item_durations, one.current_index) == ([3, 0, 1], 0)


def test_damaged_smart_parts_make_a_normal_one():
    for wrong in (None, 1, {}, {"typed": " "}, {"typed": 5}):
        assert Playlist.from_dict({"id": "1", "smart": wrong}).smart is None
    assert Smart.from_dict({"typed": "x", "added": [1, "/a"]}).added == ["/a"]


# --- the window --------------------------------------------------------------------


def _until(what, seconds=5):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        QTest.qWait(10)
    return what()


def _rows(dialog):
    return {item.text().split("\n")[0]: item.checkState() == Qt.CheckState.Checked for item in dialog._items()}


@pytest.fixture
def cars(world):
    unsure = _wallpaper(world, "Cat")
    (world / "Cat" / "project.json").write_text(json.dumps({"title": "Cat", "description": "not a car"}))
    return [_wallpaper(world, title) for title in ("Honda", "Mazda", "Cartoon")] + [unsure]


def test_the_dialog(cars):
    dialog = SmartDialog(cars)
    assert not dialog.create.isEnabled()
    dialog.typed.setText("Car")
    assert dialog.name.text() == "Car"
    assert _until(lambda: dialog.results.count()) and _rows(dialog) == {"Honda": True, "Mazda": True, "Cat": False}
    assert "“honda” in the name" in dialog._items()[0].text() and "Also looks for" in dialog.related.text()
    assert _until(lambda: not dialog._without_picture) and not dialog._items()[0].icon().isNull()
    dialog._items()[0].setCheckState(Qt.CheckState.Unchecked)
    dialog._items()[2].setCheckState(Qt.CheckState.Checked)
    assert dialog.counted.text() == "2 of 3 wallpapers chosen"
    dialog.typed.setText("Cars")  # what was chosen stays
    assert _until(lambda: dialog.create.isEnabled()) and _rows(dialog) == {"Honda": False, "Mazda": True, "Cat": True}
    made = dialog.smart()
    assert made == Smart("Cars", True, [cars[3]], [cars[0]]) and dialog.chosen() == [cars[1], cars[3]]
    dialog.reject()


def test_words_can_be_added_and_removed(cars):
    dialog = WordsDialog("car")
    dialog.new.setText("cartoon, trabant")
    dialog.add.click()
    dialog.list.findItems("honda", Qt.MatchFlag.MatchExactly)[0].setSelected(True)
    dialog.remove.click()
    dialog.accept()
    assert _is_found("Car", "Cartoon") and not _is_found("Car", "Honda")
    again = WordsDialog("Cars")
    assert again.list.findItems("trabant", Qt.MatchFlag.MatchExactly)[0].font().bold()
    again.reset.click()
    again.accept()
    assert _is_found("Car", "Honda") and not smart.themes()[0].added


@pytest.fixture
def tab(core, cars, monkeypatch):
    here = PlaylistTab(core)
    here.installed = lambda: list(cars)
    here.resize(900, 700)
    yield here
    here.hide()


def test_making_and_changing_one(tab, core, monkeypatch, cars, world):
    def _say_yes(dialog):
        dialog.look_again()
        assert _until(lambda: dialog._job is None)
        change(dialog)
        dialog.accept()
        return QDialog.DialogCode.Accepted

    def change(_dialog):
        pass

    monkeypatch.setattr(playlist_tab.SmartDialog, "exec", _say_yes)
    tab._create_smart("Car")
    made = json.loads(core.GetPlaylists())[0]
    assert made["name"] == "Car" and made["wallpaper_paths"] == cars[:2] and made["smart"]["typed"] == "Car"
    assert not tab._smart_box.isHidden() and "✦" in tab._pl_list.item(0).text()
    core.AddToPlaylist(made["id"], cars[2])
    tab._reload()

    def change(dialog):  # noqa: F811
        assert _rows(dialog)["Cartoon"] and "doesn't match" in dialog._items()[0].text()
        dialog.name.setText("Best")
        next(i for i in dialog._items() if i.text().startswith("Honda")).setCheckState(Qt.CheckState.Unchecked)

    tab._change_smart()
    made = json.loads(core.GetPlaylists())[0]
    assert made["name"] == "Best" and sorted(made["wallpaper_paths"]) == sorted([cars[1], cars[2]])
    assert made["smart"]["removed"] == [cars[0]] and made["smart"]["added"] == [cars[2]]
    tab._joins_chk.click()
    assert not json.loads(core.GetPlaylists())[0]["smart"]["joins"]
    tab._make_normal()
    assert "smart" not in json.loads(core.GetPlaylists())[0] and tab._smart_box.isHidden()


def test_a_new_download_shows_up(tab, core, cars, world):
    _smart(core, *cars[:2])
    tab._reload()
    _wallpaper(world, "Porsche")
    tab.on_library_changed()
    assert "(3)" in tab._pl_list.item(0).text()


def test_suggestions_make_nothing_by_themselves(tab, core, world, monkeypatch):
    paths = [_wallpaper(world, f"Honda {at}") for at in range(6)] + [_wallpaper(world, f"x{at}") for at in range(20)]
    tab.installed = lambda: paths
    tab.show()
    offers = tab._suggestions
    assert _until(lambda: offers.offers) and [one.offer.name for one in offers.offers] == ["Cars"]
    assert core.GetPlaylists() == "[]"
    asked = []
    monkeypatch.setattr(playlist_tab.SmartDialog, "exec", lambda dialog: asked.append(dialog.typed.text()))
    offers.offers[0].button.click()
    assert asked == ["Cars"] and core.GetPlaylists() == "[]"
    _smart(core, *paths[:6])
    tab._reload()
    assert _until(lambda: not offers.offers)
