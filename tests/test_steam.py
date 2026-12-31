# tests/test_steam.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Finding Steam's games and wallpapers, also on other drives."""

from __future__ import annotations

import pytest

from mural.backend import discovery, steam

NEW = '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"%s"\n\t\t"apps"\n\t\t{\n\t\t\t"550"\t\t"15100029889"\n\t\t}\n\t}\n' \
      '\t"1"\n\t{\n\t\t"path"\t\t"%s"\n\t\t"label"\t\t""\n\t}\n}\n'
OLD = '"LibraryFolders"\n{\n\t"TimeNextStatsReport"\t\t"1"\n\t"ContentStatsID"\t\t"-5"\n\t"1"\t\t"%s"\n}\n'


@pytest.fixture
def root(tmp_path, monkeypatch):
    root = tmp_path / "home" / "Steam"
    (root / "steamapps").mkdir(parents=True)
    (tmp_path / "home" / "link").symlink_to(root)
    monkeypatch.setattr(steam, "ROOTS", (str(tmp_path / "home/link"), str(root), str(tmp_path / "no")))
    monkeypatch.delenv("MURAL_ASSETS_PATH", raising=False)
    return root


def _list(root, text):
    (root / "steamapps" / "libraryfolders.vdf").write_text(text, encoding="utf-8")


def _wallpapers(library):
    folder = library / "steamapps" / "workshop" / "content" / "431960"
    folder.mkdir(parents=True)
    return folder


def test_steam_reached_twice_counts_once(root):
    assert len(steam.installations()) == len(steam.libraries()) == 1


@pytest.mark.parametrize("name", ["games", "My Games é", 'a "b" \\c'])
@pytest.mark.parametrize("new", [True, False])
def test_other_drives(root, tmp_path, name, new):
    drive = tmp_path / name
    drive.mkdir()
    written = str(drive).replace("\\", "\\\\").replace('"', '\\"')
    _list(root, NEW % (root, written) if new else OLD % written)
    assert [p.resolve() for p in steam.libraries()] == [root, drive]
    assert steam.workshop_folders() == [] and discovery.find_assets_path() is None

    mine = _wallpapers(drive)
    assets = drive / "steamapps/common/wallpaper_engine/assets"
    assets.mkdir(parents=True)
    assert steam.workshop_folders() == [mine]
    assert discovery.find_assets_path() == assets


def test_a_drive_that_is_not_connected(root, tmp_path):
    here = _wallpapers(root)
    _list(root, NEW % (root, tmp_path / "unplugged"))
    assert [p.resolve() for p in steam.workshop_folders()] == [here]


@pytest.mark.parametrize("text", ["", "nonsense", '"path" "', '"path" "relative"', "\0\0"])
def test_a_damaged_list(root, text):
    _list(root, text)
    assert len(steam.libraries()) == 1


def test_no_steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam, "ROOTS", (str(tmp_path / "no"),))
    assert steam.installations() == steam.libraries() == steam.workshop_folders() == []
