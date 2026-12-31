# tests/test_creations.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Tests for the format of wallpapers made with Mural, and what is done with them."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import struct
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from mural.backend import runner
from mural.cli import main as cli
from mural.core import creations, library, ratings, wallpapers
from mural.utils import colours, creation, thumbnail_gen
from mural.utils.creation import Creation, CreationError
from mural.utils.properties import read_project, resolve

THUMB = b""
MP4 = b"\0\0\0\x20ftypisom" + b"\0" * 200


@pytest.fixture(autouse=True)
def _thumb(tmp_path):
    global THUMB
    Image.new("RGB", (64, 36), "teal").save(tmp_path / "t.jpg", "JPEG")
    THUMB = (tmp_path / "t.jpg").read_bytes()


@pytest.fixture
def picture(tmp_path):
    file = tmp_path / "Hills at dusk.png"
    Image.new("RGB", (320, 180), (200, 60, 40)).save(file)
    return file


def draft(**changes):
    return Creation(**{
        "id": "", "name": "Evening Hills", "age_rating": "Everyone", "type": "picture", "file": "",
        "creator": "Mira", "tags": ["Nature", "Calm"], "look": {"zoom": 120, "size": "fill"}, **changes})


def make(picture, **changes):
    return creations.save_new(draft(**changes), picture, THUMB)


def digest(file):
    return hashlib.sha256(Path(file).read_bytes()).hexdigest()


# --- saving ---------------------------------------------------------------------


def test_saving_copies_the_original_and_leaves_it_alone(picture):
    before = digest(picture), picture.stat().st_mtime_ns
    folder = make(picture)
    assert (digest(picture), picture.stat().st_mtime_ns) == before
    assert sorted(f.name for f in folder.iterdir()) == ["Hills at dusk.png", "mural.json", "thumbnail.jpg"]
    assert digest(folder / "Hills at dusk.png") == before[0]
    made = creation.read(folder)
    assert folder.name == made.id and made.name == "Evening Hills" and made.look == {"zoom": 120, "size": "fill"}
    assert [f.name for f in creations.FOLDER.parent.iterdir()] == ["creations"]  # nothing unfinished


def test_changing_keeps_the_picture_and_the_id(picture):
    folder = make(picture)
    old = creation.read(folder)
    creations.save(folder, draft(name="Later", look={"hue": 90}), THUMB)
    now = creation.read(folder)
    assert (now.id, now.file, now.name, now.look) == (old.id, old.file, "Later", {"hue": 90})


def test_nothing_is_saved_without_an_age_rating(picture):
    with pytest.raises(CreationError, match="age-rating"):
        make(picture, age_rating="")
    assert not creations.FOLDER.exists()


def test_giving_up_and_a_full_disk_leave_nothing(picture, monkeypatch):
    with pytest.raises(creations.Stopped):
        creations.save_new(draft(), picture, THUMB, stop=lambda: True)

    def _full(*_args, **_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(creations, "_copy", _full)
    with pytest.raises(CreationError, match="No space left"):
        make(picture)
    assert list(creations.FOLDER.parent.iterdir()) == []


def test_the_ending_follows_what_the_file_is(tmp_path):
    odd = tmp_path / "photo.png"
    Image.new("RGB", (20, 20)).save(odd, "JPEG")
    assert creations.media_name(odd) == "photo.jpg"
    for name in ("thumbnail.jpg", "Thumbnail.JPG"):
        file = tmp_path / name
        Image.new("RGB", (20, 20)).save(file, "JPEG")
        assert creations.media_name(file) == "picture.jpg"
    long = tmp_path / ("ü" * 120 + ".jpg")
    odd.rename(long)
    assert creation.is_plain_name(creations.media_name(long))


def test_duplicates_are_on_their_own(picture):
    first = make(picture)
    second, third = creations.duplicate(first), creations.duplicate(first)
    assert [creation.read(f).name for f in (second, third)] == ["Evening Hills (copy)", "Evening Hills (copy 2)"]
    creations.save(second, draft(name="Other"), THUMB)
    assert creation.read(first).name == "Evening Hills"
    assert len({creation.read(f).id for f in (first, second, third)}) == 3


# --- like any other wallpaper ---------------------------------------------------


def test_the_rest_of_mural_knows_it(picture):
    folder = make(picture, age_rating="Questionable")
    assert resolve(str(folder)).path == str(folder / "Hills at dusk.png")
    assert resolve(str(folder)).display == {"zoom": 120, "scaling": "fill"}
    assert read_project(folder)["title"] == "Evening Hills"
    assert str(ratings.Ratings().of(folder)) == "Questionable (from the wallpaper)"
    assert folder in wallpapers.installed(library.extra_folders())
    assert thumbnail_gen.preview_of(folder) == folder / "thumbnail.jpg"
    assert runner._title(str(folder)) == "Evening Hills" and runner._why_not(str(folder)) == ""


def test_a_broken_one_is_explained_and_not_offered(picture):
    folder = make(picture)
    (folder / "Hills at dusk.png").unlink()
    assert runner._why_not(str(folder)) == "Hills at dusk.png is missing."
    assert wallpapers.installed([creations.FOLDER]) == []
    (found,) = creations.all_made()
    assert found.made is None and found.mistakes == ["Hills at dusk.png is missing."]


def test_the_look_goes_there_and_back():
    display = {"scaling": "fit", "zoom": 112.0, "x": 12.25, "flip-x": True, "border": "#102030", "audio-response": False}
    look = creation.look_of(display)
    assert look == {"size": "fit", "zoom": 112, "x": 12.25, "flip-x": True, "border": "#102030"}
    assert creation.display_of(look) == {k: v for k, v in display.items() if k != "audio-response"}


# --- mistakes in plain words ----------------------------------------------------


GOOD = {
    "mural-format": 1, "id": "5b0c2f0e-6a53-4c0e-9a57-2f6f1c1f7e11", "name": "Hills", "age-rating": "Everyone",
    "type": "picture", "file": "a.png",
}


@pytest.mark.parametrize(("change", "words"), [
    ({"mural-format": 2}, "newer version"),
    ({"mural-format": True}, "mural-format"),
    ({"needs": ["layers"]}, "doesn't have: layers"),
    ({"needs": "x"}, "needs"),
    ({"id": "../../etc"}, "UUID"),
    ({"name": ""}, '"name" is missing'),
    ({"name": 5}, "quotation marks"),
    ({"name": "a\nb"}, "line break"),
    ({"name": "abc\u202egnp.exe"}, "invisible"),
    ({"name": "x" * 201}, "longer than 200"),
    ({"age-rating": "everyone"}, '"Everyone", "Questionable" or "Mature"'),
    ({"type": "scene"}, '"picture" or "video"'),
    ({"file": "../a.png"}, "without folders"),
    ({"file": "/etc/passwd"}, "without folders"),
    ({"file": "C:\\a.png"}, "without folders"),
    ({"file": ".a.png"}, "without folders"),
    ({"file": "a.sh"}, "kind of file"),
    ({"file": "a.svg"}, "kind of file"),
    ({"file": "a.mp4"}, "kind of file"),
    ({"thumbnail": "x/a.png"}, "without folders"),
    ({"tags": "Nature"}, "list of texts"),
    ({"tags": ["a"] * 31}, "more than 30"),
    ({"look": {"zoom": 5000}}, "from 10 to 1000"),
    ({"look": {"zoom": "120"}}, "a number"),
    ({"look": {"zoom": True}}, "a number"),
    ({"look": {"flip-x": 1}}, "true or false"),
    ({"look": {"size": "big"}}, '"automatic"'),
    ({"look": {"border": "red"}}, "#203040"),
    ({"look": []}, "object"),
])
def test_mistakes_are_explained(change, words):
    with pytest.raises(CreationError) as caught:
        creation.parse(json.dumps({**GOOD, **change}).encode())
    assert words in str(caught.value)


def test_several_mistakes_come_at_once_and_broken_json_has_a_place():
    with pytest.raises(CreationError) as caught:
        creation.parse(json.dumps({**GOOD, "name": "", "type": "x", "look": {"hue": 999}}).encode())
    assert len(caught.value.mistakes) == 3
    with pytest.raises(CreationError, match="line 2, column"):
        creation.parse(b'{"mural-format": 1,\n "name" "x"}')
    for text in (b"\xff\xfe\x00", b"[" * 100_000, b"[]", b'{"look": NaN'):
        with pytest.raises(CreationError):
            creation.parse(text)
    with pytest.raises(CreationError, match="a number"):
        creation.parse(json.dumps({**GOOD, "look": {"zoom": float("nan")}}).encode())


def test_unknown_names_are_only_noted():
    made, odd = creation.parse(json.dumps({**GOOD, "nmae": 1, "look": {"zom": 3}}).encode())
    assert made.look == {} and len(odd) == 2
    assert 'Did you mean "name"?' in odd[0] and 'Did you mean "zoom"?' in odd[1]


def test_the_command_explains(picture, capsys, tmp_path):
    folder = make(picture)
    with pytest.raises(SystemExit) as code:
        cli(["create", "check", str(folder)])
    assert code.value.code == 0 and "is fine: “Evening Hills”" in capsys.readouterr().out
    (folder / "mural.json").write_text(json.dumps({**GOOD, "age-rating": "x"}))
    with pytest.raises(SystemExit) as code:
        cli(["create", "check", str(folder)])
    assert code.value.code == 1 and "Mistake: \"age-rating\"" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli(["create", "check", str(tmp_path / "nowhere")])
    assert "no such folder" in capsys.readouterr().out


def test_the_example_in_the_guide_is_right():
    guide = (Path(__file__).parent.parent / "docs/CREATIONS.md").read_text(encoding="utf-8")
    text = guide.split("```json\n")[1].split("```")[0]
    made, odd = creation.parse(text.encode())
    assert made.name and odd == []
    for name in (*creation.FIELDS, *creation.LOOK):
        assert f"`{name}`" in guide, name


# --- what a file really is ------------------------------------------------------


def test_a_playlist_is_not_a_video(tmp_path):
    for number, text in enumerate((b"#EXTM3U\nhttp://example.org/a.ts\n", b"# mpv EDL v0\n/etc/passwd\n", b"")):
        file = tmp_path / f"{number}.mp4"
        file.write_bytes(text)
        with pytest.raises(CreationError):
            creation.kind_of(file)


def test_links_and_wrong_endings_are_refused(picture):
    folder = make(picture)
    media = folder / "Hills at dusk.png"
    media.unlink()
    media.symlink_to(picture)
    assert "is a link" in creation.check(folder)[1][0]
    media.unlink()
    Image.new("RGB", (5, 5)).save(media, "JPEG")
    assert "wrong ending" in creation.check(folder)[1][0]


def test_huge_pictures_are_refused(tmp_path):
    file = tmp_path / "bomb.png"
    Image.new("1", (1, 1)).save(file)
    data = bytearray(file.read_bytes())
    data[16:24] = struct.pack(">II", 60_000, 60_000)
    import zlib
    data[29:33] = struct.pack(">I", zlib.crc32(bytes(data[12:29])))
    file.write_bytes(data)
    with pytest.raises(CreationError, match="too large"):
        creation.kind_of(file)


# --- one file for others --------------------------------------------------------


def test_exporting_and_importing_gives_the_same(picture, tmp_path, monkeypatch):
    folder = make(picture)
    (folder / "private notes.txt").write_text("secret")
    target = tmp_path / "Hills.mural"
    creations.export(folder, target)
    assert sorted(zipfile.ZipFile(target).namelist()) == ["Hills at dusk.png", "mural.json", "thumbnail.jpg"]

    monkeypatch.setattr(creations, "FOLDER", tmp_path / "other pc" / "creations")
    package = creations.inspect(target)
    assert not package.is_here and not creations.FOLDER.exists()  # only looked
    added = creations.add(package)
    assert added.name == folder.name and creation.read(added) == creation.read(folder)
    assert digest(added / "Hills at dusk.png") == digest(picture)

    again = creations.inspect(target)
    assert again.is_here
    second = creations.add(again)
    assert second != added and creation.read(second).name == "Evening Hills (copy)"


def packed(tmp_path, entries, main=None):
    file = tmp_path / "bad.mural"
    with zipfile.ZipFile(file, "w") as z:
        z.writestr("mural.json", json.dumps({**GOOD, **(main or {})}))
        for name, data in entries:
            z.writestr(name, data)
    return file


def png():
    import io
    data = io.BytesIO()
    Image.new("RGB", (8, 8)).save(data, "PNG")
    return data.getvalue()


def _link(name):
    info = zipfile.ZipInfo(name)
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    return info


@pytest.mark.parametrize(("extra", "words"), [
    (("../../evil.png", b"x"), "outside its own folder"),
    (("/etc/evil.png", b"x"), "outside its own folder"),
    (("folder/evil.png", b"x"), "folders"),
    (("..\\evil.png", b"x"), "outside its own folder"),
    ((".bashrc", b"x"), "folders, or a path"),
    (("run.sh", b"#!/bin/sh"), "only pictures and videos"),
    (("page.html", b"<script>"), "only pictures and videos"),
    (("library.so", b"\x7fELF"), "only pictures and videos"),
    (("A.PNG", b"x"), "same name"),
    ((_link("link.png"), b"/etc/passwd"), "a link"),
])
def test_dangerous_files_are_refused(tmp_path, extra, words):
    file = packed(tmp_path, [("a.png", png()), extra])
    with pytest.raises(CreationError, match=words):
        creations.inspect(file)
    assert not creations.FOLDER.exists()


def test_limits_and_damage(tmp_path, monkeypatch):
    with pytest.raises(CreationError, match="20 are allowed"):
        creations.inspect(packed(tmp_path, [(f"{n}.png", b"x") for n in range(20)]))
    monkeypatch.setattr(creations, "MAX_BYTES", 1000)
    with pytest.raises(CreationError, match="larger than"):
        creations.inspect(packed(tmp_path, [("a.png", b"x" * 2000)]))
    monkeypatch.undo()
    with pytest.raises(CreationError, match="a.png is missing"):
        creations.inspect(packed(tmp_path, []))
    for text in (b"", b"PK\x03\x04 nonsense", b"hello" * 100):
        (tmp_path / "x.mural").write_bytes(text)
        with pytest.raises(CreationError, match="damaged"):
            creations.inspect(tmp_path / "x.mural")
    with pytest.raises(CreationError, match="can't be read"):
        creations.inspect(tmp_path / "nowhere.mural")


def test_a_file_that_lies_about_its_size_is_not_added(tmp_path, monkeypatch):
    monkeypatch.setattr(creations, "FOLDER", tmp_path / "in" / "creations")
    file = packed(tmp_path, [("a.png", png())])
    package = creations.inspect(file)
    package.files = [(name, 10) for name, _size in package.files]
    with pytest.raises(CreationError, match="larger than it says"):
        creations.add(package)
    data = bytearray(file.read_bytes())
    data[data.index(b"\x89PNG") + 30] ^= 0xFF  # no longer what its checksum says
    file.write_bytes(data)
    with pytest.raises(CreationError, match="damaged"):
        creations.add(creations.inspect(file))
    assert list((tmp_path / "in").iterdir()) == []


def test_a_disguised_file_is_not_added(tmp_path, monkeypatch):
    monkeypatch.setattr(creations, "FOLDER", tmp_path / "in" / "creations")
    file = packed(tmp_path, [("a.mp4", b"#EXTM3U\nhttp://example.org/\n")], {"type": "video", "file": "a.mp4"})
    with pytest.raises(CreationError):
        creations.add(creations.inspect(file))
    assert list((tmp_path / "in").iterdir()) == []


def test_only_known_names_get_in_and_strangers_stay_out(tmp_path):
    file = packed(tmp_path, [("a.png", png()), ("other.png", png())], {"script": "rm -rf ~"})
    package = creations.inspect(file)
    assert package.left_out == ["other.png"]
    folder = creations.add(package)
    assert sorted(os.listdir(folder)) == ["a.png", "mural.json"]
    assert "script" not in (folder / "mural.json").read_text()


def test_a_video_works_the_same(tmp_path):
    file = tmp_path / "waves.mp4"
    file.write_bytes(MP4)
    folder = make(file, type="video")
    assert resolve(str(folder)).path.endswith("/waves.mp4")
    target = tmp_path / "w.mural"
    creations.export(folder, target)
    assert creations.inspect(target).made.type == "video"


# --- colours --------------------------------------------------------------------


def _by_the_shader(colour, brightness=1.0, contrast=1.0, saturation=1.0):
    light = sum(a * b for a, b in zip(colour, (0.2126, 0.7152, 0.0722)))
    mixed = [light + (part - light) * saturation for part in colour]
    return [min(255, max(0, ((part / 255 - 0.5) * contrast + 0.5) * brightness * 255)) for part in mixed]


def test_colours_follow_the_engine():
    image = Image.new("RGB", (4, 4), (200, 60, 40))
    assert colours.changed(image, {}) is image
    got = colours.changed(image, {"brightness": 80, "contrast": 130, "saturation": 60}).getpixel((0, 0))
    assert got == pytest.approx(_by_the_shader((200, 60, 40), 0.8, 1.3, 0.6), abs=1)
    grey = colours.changed(image, {"saturation": 0}).getpixel((0, 0))
    assert max(grey) - min(grey) <= 1
    assert colours.changed(image, {"hue": 180, "contrast": 100}).getpixel((0, 0)) != (200, 60, 40)
