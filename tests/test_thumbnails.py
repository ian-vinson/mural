# tests/test_thumbnails.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Clear pictures of wallpapers: from previews, and from the engine."""

from __future__ import annotations

import gc
import json
import os
import time
from pathlib import Path

import pytest
import shiboken6
from PIL import Image, ImageDraw

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMenu, QWidget  # noqa: E402

from mural.backend import steam  # noqa: E402
from mural.core import library  # noqa: E402
from mural.gui import library_tab, thumbnails, workers  # noqa: E402
from mural.gui.library_tab import LibraryTab, _classify_directory  # noqa: E402
from mural.gui.thumbnails import Thumbnails  # noqa: E402
from mural.utils import palette, thumbnail_gen  # noqa: E402

APP = QApplication.instance() or QApplication([])
SIZE = (192, 108)
BLACK = Image.new("RGB", SIZE)


def _clear(colour=(230, 180, 40)):
    image = Image.new("RGB", SIZE, (30, 60, 120))
    ImageDraw.Draw(image).rectangle((60, 30, 130, 80), fill=colour)
    return image


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(thumbnail_gen, "_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "config" / "library.json")
    monkeypatch.setattr(steam, "ROOTS", ())
    monkeypatch.setattr(thumbnails, "_LOOK_MS", 50)
    monkeypatch.setattr(thumbnails, "find_lwe_binary", lambda: None)


def _make(tmp_path, name, *images, preview="preview.gif", **project):
    folder = tmp_path / "431960" / str(name)
    folder.mkdir(parents=True)
    if images:
        more = {"save_all": True, "append_images": images[1:], "duration": 50} if len(images) > 1 else {}
        images[0].save(folder / preview, **more)
    (folder / "project.json").write_text(
        json.dumps({"title": f"w{name}", "type": "scene", "preview": preview, **project}))
    return str(folder)


def _brightest(file):
    with Image.open(file) as image:
        return max(image.convert("L").tobytes())


# --- from the preview -----------------------------------------------------------


@pytest.mark.parametrize("dark_ones", [1, 5, 40])
def test_animations_that_begin_black(tmp_path, dark_ones):
    path = _make(tmp_path, 1, *[BLACK] * dark_ones, _clear(), _clear((200, 20, 20)), BLACK)
    assert thumbnail_gen.is_dark(Image.open(thumbnail_gen.preview_of(path)))
    made = thumbnail_gen.make_from_preview(path)
    assert made and _brightest(made) > 120
    assert thumbnail_gen.picture_of(path) == made
    assert palette.palette_of(path)[0] != "#000000"  # colours follow the same picture


def test_long_animations_are_looked_at_until_the_end(tmp_path):
    fading = [Image.eval(_clear(), lambda v, at=at: v * at // 199) for at in range(200)]
    made = thumbnail_gen.make_from_preview(_make(tmp_path, 1, *fading))
    assert _brightest(made) > 150


def test_pictures_that_are_really_dark_are_left_to_the_engine(tmp_path):
    assert thumbnail_gen.make_from_preview(_make(tmp_path, 1, BLACK, preview="preview.png")) is None
    assert thumbnail_gen.make_from_preview(_make(tmp_path, 2, BLACK, BLACK)) is None
    assert thumbnail_gen.make_from_preview(_make(tmp_path, 3)) is None
    broken = _make(tmp_path, 4)
    Path(broken, "preview.gif").write_bytes(b"GIF89a nonsense")
    assert thumbnail_gen.make_from_preview(broken) is None
    assert thumbnail_gen.cached(broken) is None


def test_a_damaged_animation_gives_what_can_be_read(tmp_path):
    path = _make(tmp_path, 1, BLACK, _clear(), *[_clear((9 * n, 50, 90)) for n in range(20)])
    file = Path(path, "preview.gif")
    file.write_bytes(file.read_bytes()[:-400])
    assert _brightest(thumbnail_gen.make_from_preview(path)) > 80


def test_the_extension_does_not_matter(tmp_path):
    path = _make(tmp_path, 1, preview="preview.jpg")
    BLACK.save(Path(path, "preview.jpg"), "GIF", save_all=True, append_images=[_clear()])
    assert _brightest(thumbnail_gen.make_from_preview(path)) > 120


def test_a_new_picture_when_the_wallpaper_is_updated(tmp_path):
    path = _make(tmp_path, 1, BLACK, _clear())
    before = thumbnail_gen.make_from_preview(path)
    assert thumbnail_gen.cached(path) == before
    _clear((10, 250, 10)).save(Path(path, "preview.gif"))
    assert thumbnail_gen.cached(path) is None
    after = thumbnail_gen.make_from_preview(path)
    assert after != before and list(after.parent.iterdir()) == [after]
    Path(path, "scene.pkg").write_bytes(b"other content")  # the preview is the same, the wallpaper isn't
    assert thumbnail_gen.cached(path) is None


def test_pictures_of_removed_wallpapers_go_after_a_month(tmp_path):
    old, new, here = (thumbnail_gen.make_from_preview(_make(tmp_path, n, _clear())) for n in (1, 2, 3))
    month = time.time() - 31 * 24 * 3600
    os.utime(old, (month, month))
    os.utime(here, (month, month))
    thumbnail_gen.forget_old([])  # nothing is connected: that says nothing
    assert old.exists()
    thumbnail_gen.forget_old([str(tmp_path / "431960" / "3")])
    assert not old.exists() and new.exists() and here.exists()


# --- from the engine ------------------------------------------------------------


def _engine(tmp_path, pictures, options="--window-hidden --screenshot-every", every=0.15):
    """A pretend engine that saves one of *pictures* after the other, and never ends by itself."""
    folder = tmp_path / "engine"
    folder.mkdir()
    for at, image in enumerate(pictures):
        image.save(folder / f"{at}.png")
    file = folder / "linux-wallpaperengine"
    file.write_text(f"""#!/bin/sh
if [ "$1" = --capabilities ]; then
  echo '{{"name": "pretend", "version": "1", "options": {json.dumps(options.split())}, "commands": []}}'; exit; fi
echo "$$" >> {folder}/pids; echo "$HOME $XDG_DATA_HOME" >> {folder}/homes; echo "$@" >> {folder}/said
while [ "$1" != --screenshot ]; do shift; done
for picture in $(ls {folder}/*.png | sort -V); do cp $picture "$2.part"; mv "$2.part" "$2"; sleep {every}; done
exec sleep 60
""")
    file.chmod(0o755)
    return str(file)


def _ended(tmp_path):
    return all(not Path("/proc", pid).exists() for pid in (tmp_path / "engine/pids").read_text().split())


def test_the_engine_is_given_time_until_something_can_be_seen(tmp_path):
    path = _make(tmp_path, 1)
    white = Image.new("RGB", SIZE, "white")
    made = thumbnail_gen.make_with_engine(_engine(tmp_path, [BLACK, BLACK, white, _clear()]), path)
    with Image.open(made) as image:
        assert image.getpixel((95, 55))[0] > 200 and image.getpixel((5, 5))[2] > 90
    assert _ended(tmp_path)


def test_without_a_window_a_sound_or_ones_own_data(tmp_path):
    path = _make(tmp_path, 1)
    thumbnail_gen.make_with_engine(_engine(tmp_path, [_clear(), _clear()]), path)
    said = (tmp_path / "engine/said").read_text()
    assert "--window-hidden" in said and "--silent" in said and "--no-audio-processing" in said
    home, data = (tmp_path / "engine/homes").read_text().split()
    assert home != os.environ["HOME"] and data.startswith(home) and not Path(home).exists()


def test_an_older_engine_is_not_even_started(tmp_path):
    engine = _engine(tmp_path, [_clear()], options="--window --screenshot")
    assert thumbnail_gen.make_with_engine(engine, _make(tmp_path, 1)) is None
    assert not (tmp_path / "engine/said").exists()


def test_the_authors_preview_stays_if_the_engine_only_shows_black(tmp_path, monkeypatch):
    monkeypatch.setattr(thumbnail_gen.take_picture, "__defaults__", (None, None, 5.0, 0.6, lambda: False))
    dim = Image.eval(_clear(), lambda v: v // 8)
    path = _make(tmp_path, 1, dim, preview="preview.png")
    assert thumbnail_gen.make_from_preview(path) is None
    made = thumbnail_gen.make_with_engine(_engine(tmp_path, [BLACK]), path)
    assert made and 20 < _brightest(made) < 40
    assert _ended(tmp_path)


def test_stopping_is_quick(tmp_path):
    started = time.monotonic()
    assert thumbnail_gen.make_with_engine(
        _engine(tmp_path, [BLACK]), _make(tmp_path, 1), lambda: time.monotonic() - started > 0.5) is None
    assert time.monotonic() - started < 3 and _ended(tmp_path)


# --- in the library -------------------------------------------------------------


def _wait(seconds):
    """Let the window and the threads work. ``QTest.qWait`` doesn't let threads run Python."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.01)


def _until(what, seconds=8):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        _wait(0.02)
    assert what()


def _tab(*paths):
    tab = LibraryTab()
    for path in paths:
        tab._on_wallpaper_found(_classify_directory(Path(path)))
    return tab


def test_clear_pictures_appear_by_themselves(tmp_path):
    path = _make(tmp_path, 1, BLACK, _clear())
    tab = _tab(path)
    changed = []
    tab.thumbnail_changed.connect(changed.append)
    before = tab._visible_cards[0].thumbnail.toImage()
    tab._start_thumbnail_generation()
    _until(lambda: changed)
    assert changed[0] is tab._all_infos[0] and changed[0].thumbnail_path == str(thumbnail_gen.cached(path))
    after = tab._visible_cards[0].thumbnail.toImage()
    middle = after.rect().center()
    assert before.pixelColor(middle).lightness() < 10 and after.pixelColor(middle).lightness() > 100
    # The next time it's there at once, also after filtering.
    assert _tab(path)._all_infos[0].thumbnail_path == changed[0].thumbnail_path
    assert tab.make_missing_thumbnails() == 0


def test_dark_ones_go_to_the_engine_and_only_once(tmp_path, monkeypatch):
    engine = _engine(tmp_path, [BLACK, _clear(), _clear()])
    monkeypatch.setattr(thumbnails, "find_lwe_binary", lambda: Path(engine))
    dark, fine = _make(tmp_path, 1, BLACK, preview="preview.png"), _make(tmp_path, 2, _clear())
    work, made, steps = Thumbnails(lambda: False), [], []
    work.made.connect(lambda path, picture: made.append((path, _brightest(picture) > 120)))
    work.progress.connect(lambda done, total: steps.append((done, total)))
    assert work.make_missing([dark, fine]) == 2
    _until(lambda: steps and steps[-1] == (2, 2) and work._maker is None)
    assert made == [(fine, True), (dark, True)]
    assert work.make_missing([dark, fine]) == 0


def test_waiting_while_something_is_fullscreen(tmp_path, monkeypatch):
    engine = _engine(tmp_path, [BLACK] * 40 + [_clear()] * 9, every=0.05)
    monkeypatch.setattr(thumbnails, "find_lwe_binary", lambda: Path(engine))
    game = [True]
    work, made = Thumbnails(lambda: game[0]), []
    work.made.connect(lambda path, _picture: made.append(path))
    path = _make(tmp_path, 1)
    assert work.make_new(path) == ""
    _wait(0.4)
    assert not (tmp_path / "engine/said").exists()
    game[0] = False
    _until((tmp_path / "engine/pids").exists)
    game[0] = True  # in the middle of it
    _until(lambda: _ended(tmp_path))
    assert not made
    game[0] = False
    _until(lambda: made)
    assert len((tmp_path / "engine/pids").read_text().split()) == 2


def test_a_new_thumbnail_from_the_menu(tmp_path, monkeypatch):
    path = _make(tmp_path, 1, _clear())
    tab, said = _tab(path), []
    monkeypatch.setattr(library_tab.QMessageBox, "information", lambda *args: said.append(args[-1]))

    def _click():
        menu = QMenu()
        tab._visible_cards[0]._fill_menu(menu)
        next(a for a in menu.actions() if a.text() == "Make New Thumbnail").trigger()

    _click()
    assert said == [thumbnails.NO_ENGINE]
    engine = _engine(tmp_path, [_clear((250, 0, 0))] * 3)
    monkeypatch.setattr(thumbnails, "find_lwe_binary", lambda: Path(engine))
    _click()
    assert "Making a new thumbnail of “w1”" in tab._status_label.text()
    _until(lambda: thumbnail_gen.cached(path))
    _until(lambda: tab._visible_cards[0].thumbnail.toImage().pixelColor(100, 58).green() < 50)
    assert tab._status_label.text() == "1 wallpaper" and len(said) == 1


def test_leaving_ends_the_engine(tmp_path, monkeypatch):
    engine = _engine(tmp_path, [BLACK])
    monkeypatch.setattr(thumbnails, "find_lwe_binary", lambda: Path(engine))
    work = Thumbnails(lambda: False)
    work.make_new(_make(tmp_path, 1))
    _until((tmp_path / "engine/pids").exists)
    monkeypatch.setattr(workers.os, "_exit", lambda code: pytest.fail("a thread was still busy"))
    assert workers.leave(0) == 0
    _wait(0.3)
    assert work.left() == 1 and work._maker is None  # and it doesn't begin again
    assert _ended(tmp_path)


def test_an_engine_that_would_open_a_window_is_not_used(monkeypatch):
    monkeypatch.setattr(thumbnails, "find_lwe_binary", lambda: Path("/bin/true"))
    assert Thumbnails(lambda: False).make_new("/w") == thumbnails.OLD_ENGINE


def test_the_thread_outlives_its_owner(tmp_path, monkeypatch):
    """Closing the window in the middle of it crashed."""
    engine = _engine(tmp_path, [BLACK])
    monkeypatch.setattr(thumbnails, "find_lwe_binary", lambda: Path(engine))
    owner = QWidget()
    work = Thumbnails(lambda: False, owner)
    work.make_new(_make(tmp_path, 1))
    maker, ended = work._maker, []
    maker.finished.connect(lambda: ended.append(True))
    _until((tmp_path / "engine/pids").exists)
    shiboken6.delete(owner)
    assert shiboken6.isValid(maker)
    _until(lambda: ended and _ended(tmp_path))


def test_leaving_after_qt_has_deleted_a_thread():
    """Its Python half is still held, and closing Mural ended with an error."""
    class Quick(workers.Worker):
        def run(self):
            pass

    held = Quick()
    held.finished.connect(held.deleteLater)
    held.start()
    _until(lambda: not shiboken6.isValid(held))
    assert workers.leave(0) == 0


def test_a_thread_nobody_holds_is_not_thrown_away():
    """Clicking from one wallpaper to the next replaced a busy one, and Mural crashed."""
    class Slow(workers.Worker):
        def run(self):
            time.sleep(0.2)
            done.append(True)

    done = []
    for _ in range(3):
        Slow().start()
    gc.collect()
    _until(lambda: len(done) == 3)
    _until(lambda: not workers._running)
