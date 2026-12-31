# tests/test_wallpapers.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The next and a random wallpaper, and added folders."""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mural.core import library, service, wallpapers  # noqa: E402
from mural.core.library import LibraryState, extra_folders  # noqa: E402
from mural.core.service import MuralCoreService  # noqa: E402
from mural.gui import library_tab  # noqa: E402
from mural.gui.library_tab import LibraryTab  # noqa: E402

APP = QApplication.instance() or QApplication([])
NOTHING: frozenset[str] = frozenset()


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "config" / "library.json")
    monkeypatch.setattr(library_tab, "_detect_steam_workshop_paths", lambda: [])
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)


def _make(folder, *names, **project):
    for name in names:
        (folder / name).mkdir(parents=True)
        (folder / name / "project.json").write_text(json.dumps({"type": "video", **project}))


def _names(paths):
    return [p.name for p in paths]


def test_every_wallpaper_once(tmp_path):
    _make(tmp_path / "real", "b", "A", "c")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    assert _names(wallpapers.installed([tmp_path / "real", tmp_path / "link"])) == ["A", "b", "c"]


def test_what_counts_as_a_wallpaper(tmp_path):
    _make(tmp_path / "f" / "more", "deep")
    _make(tmp_path / "f" / "x" / "y", "too-deep")
    (tmp_path / "f" / "page").mkdir()
    (tmp_path / "f" / "page" / "index.html").write_text("")
    for name in ("clip.MP4", "notes.txt"):
        (tmp_path / "f" / name).write_text("")
    assert _names(wallpapers.installed([tmp_path / "f", tmp_path / "gone"])) == ["clip.MP4", "deep", "page"]


def test_next_goes_through_all_and_starts_over(tmp_path):
    _make(tmp_path, "a", "b", "c")
    (tmp_path / "link").symlink_to(tmp_path)
    found = wallpapers.installed([tmp_path])[:3]
    current, seen = str(tmp_path / "link" / "a"), []
    for _ in range(4):
        current = str(wallpapers.next_after(current, found, NOTHING))
        seen.append(current[-1])
    assert seen == ["b", "c", "a", "b"]
    assert wallpapers.next_after("", found, NOTHING) == found[0]
    assert wallpapers.next_after("/deleted", found, NOTHING) == found[0]


def test_hidden_ratings_are_skipped(tmp_path):
    _make(tmp_path, "a", "d", contentrating="Everyone")
    _make(tmp_path, "b", contentrating="Mature")
    _make(tmp_path, "c")
    found, hidden = wallpapers.installed([tmp_path]), frozenset({"Mature", "Unrated"})
    assert wallpapers.next_after(str(found[0]), found, hidden).name == "d"
    # Also when the current one is hidden itself.
    assert wallpapers.next_after(str(found[1]), found, hidden).name == "d"
    for _ in range(20):
        assert wallpapers.random_other(str(found[0]), found, hidden).name == "d"
        assert wallpapers.random_other("", found, hidden).name in "ad"
    everything = frozenset(library.RATINGS)
    assert wallpapers.next_after("", found, everything) is None
    assert wallpapers.random_other("", found, everything) is None
    assert wallpapers.random_other("", [], NOTHING) is None


def test_random_repeats_only_without_another(tmp_path):
    _make(tmp_path, "a", "b", "c")
    found = wallpapers.installed([tmp_path])
    seen = {wallpapers.random_other(str(found[1]), found, NOTHING).name for _ in range(60)}
    assert seen == {"a", "c"}
    assert wallpapers.random_other(str(found[0]), found[:1], NOTHING) == found[0]


def test_preset_has_the_rating_of_its_wallpaper(tmp_path):
    _make(tmp_path, "1", contentrating="Mature")
    _make(tmp_path, "2", dependency="1", preset={"a": 1})
    (tmp_path / "2" / "project.json").write_text(json.dumps({"dependency": "1", "preset": {"a": 1}}))
    assert wallpapers.rating_of(tmp_path / "2") == "Mature"


def test_service_uses_what_the_library_saved(tmp_path, monkeypatch):
    added = tmp_path / "added"
    _make(added, "a", "c", contentrating="Everyone")
    _make(added, "b", contentrating="Mature")
    monkeypatch.setattr(service, "DOWNLOAD_DIR", tmp_path / "none")
    shown = {"DP-1": str(added / "a"), "DP-2": ""}

    class Service(MuralCoreService):
        _STEAM_ROOTS = ()

        def __init__(self):
            pass

        def GetMonitors(self):
            return list(shown)

        def GetCurrentWallpaper(self, monitor):
            return shown[monitor]

        def SetWallpaper(self, monitor, path, scaling="default"):
            shown[monitor] = path
            return True

    core = Service()
    assert not core.NextWallpaper()  # no folder yet
    state = LibraryState()
    state.set_folders([added])
    state.set_hidden_ratings(["Mature"])
    assert core.NextWallpaper() and set(shown.values()) == {str(added / "c")}
    assert core.RandomWallpaper() and set(shown.values()) == {str(added / "a")}


# --- added folders -----------------------------------------------------------


def _scanned(tab):
    for _ in range(200):
        if not tab._scanning:
            break
        QTest.qWait(10)
    return sorted(card.info.name for card in tab._visible_cards)


def test_added_folders_are_kept_and_can_be_removed(tmp_path):
    _make(tmp_path / "one & two", "a")
    _make(tmp_path / "other", "b")
    tab = LibraryTab()
    tab._set_folders([tmp_path / "one & two"])
    tab._set_folders([*tab._state.folders, tmp_path / "other"])  # while still looking
    assert _scanned(tab) == ["a", "b"]

    again = LibraryTab()
    assert _scanned(again) == ["a", "b"]
    again._fill_folder_menu()
    actions = [a for a in again._folder_menu.actions() if a.text().startswith("Remove")]
    assert "one && two" in actions[0].text()
    actions[0].trigger()
    assert _scanned(again) == ["b"]
    again._set_folders([])
    assert _scanned(again) == [] and again._pages.currentWidget() is again._empty
    assert (tmp_path / "other" / "b").is_dir()


def test_folders_from_the_settings_count_too(tmp_path, monkeypatch):
    state = LibraryState()
    state.set_folders([tmp_path, tmp_path])
    monkeypatch.setattr(library.config, "_data", {"extra_library_dirs": ["/from/settings", str(tmp_path)]})
    monkeypatch.setattr(library.config, "_loaded", True)
    assert extra_folders() == [tmp_path, type(tmp_path)("/from/settings")]
