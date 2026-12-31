# tests/test_real_pictures.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The sharp pictures of whole wallpapers in the details and on the map."""

from __future__ import annotations

import json
import os
import time

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, QSize  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from mural.core import options  # noqa: E402
from mural.gui import monitors, placed, thumbnails  # noqa: E402
from mural.gui.monitor_map import MonitorMap, Showing  # noqa: E402
from mural.gui.options_panel import DEFAULTS, PositionPreview  # noqa: E402
from mural.gui.thumbnails import Thumbnails  # noqa: E402
from mural.utils import real_picture, thumbnail_gen  # noqa: E402

SCREEN = (1920, 1080)


@pytest.fixture(autouse=True)
def _own_options(tmp_path, monkeypatch):
    monkeypatch.setattr(options, "OPTIONS_FILE", tmp_path / "options.json")


def _wallpaper(tmp_path, name="w", kind="scene", preview=(100, 100)):
    folder = tmp_path / name
    folder.mkdir()
    (folder / "project.json").write_text(json.dumps({"title": name, "type": kind, "preview": "preview.png"}))
    Image.new("RGB", preview, "red").save(folder / "preview.png")
    return folder


def _quarters(size):
    """Red, green, blue and white, so that every part can be told from the others."""
    image = Image.new("RGB", size, "white")
    half = size[0] // 2, size[1] // 2
    for colour, at in (("red", (0, 0)), ("lime", (half[0], 0)), ("blue", (0, half[1]))):
        image.paste(colour, (*at, at[0] + half[0], at[1] + half[1]))
    return image


@pytest.fixture
def engine(monkeypatch):
    """Draws wallpapers of the size ``engine.size``."""
    class Engine:
        size, calls, wait = (3440, 1440), [], 0.0

    said = Engine()
    said.calls = []

    def _draw(_engine, wallpaper, stop=lambda: False, *, screen, has_size=True, properties=None, enough=2):
        said.calls.append((wallpaper, screen, properties))
        end = time.monotonic() + said.wait
        while time.monotonic() < end:
            if stop():
                return None
            time.sleep(0.01)
        size = said.size if has_size else screen
        own = size != "window"
        size = size if own else screen
        return None if size is None else thumbnail_gen.Whole(_quarters(size), size, own and has_size)

    monkeypatch.setattr(thumbnail_gen, "whole_picture", _draw)
    monkeypatch.setattr(thumbnail_gen, "can_hide", lambda _engine: True)
    monkeypatch.setattr(thumbnails, "find_lwe_binary", lambda: "engine")
    return said


def _until(what, seconds=5):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        QTest.qWait(10)
    return what()


# --- keeping them ---------------------------------------------------------------


def test_the_picture_keeps_its_shape_and_real_size(tmp_path, engine):
    what = real_picture.wanted(str(_wallpaper(tmp_path)), SCREEN)
    assert real_picture.find(what) is None
    made = real_picture.make(what, "engine")
    assert real_picture.find(what) == made and made.size == (3440, 1440)
    with Image.open(made.file) as image:
        assert image.size == (1920, 804)


def test_an_update_replaces_it(tmp_path, engine):
    folder = _wallpaper(tmp_path)
    old = real_picture.make(real_picture.wanted(str(folder), SCREEN), "engine")
    (folder / "scene.pkg").write_text("new")
    what = real_picture.wanted(str(folder), SCREEN)
    assert real_picture.find(what, similar=True) is None
    new = real_picture.make(what, "engine")
    assert list(real_picture.FOLDER.iterdir()) == [new.file] and new != old


def test_other_options_have_another_picture(tmp_path, engine):
    folder = str(_wallpaper(tmp_path))
    first = real_picture.make(real_picture.wanted(folder, SCREEN), "engine")
    what = real_picture.wanted(folder, SCREEN, {"tint": "1 0 0"})
    # Until it's there, the other one is nearer to the truth than the creator's preview.
    assert real_picture.find(what) is None and real_picture.find(what, similar=True) == first
    real_picture.make(what, "engine")
    assert engine.calls[-1][2] == {"tint": "1 0 0"}
    for number in range(9):
        real_picture.make(real_picture.wanted(folder, SCREEN, {"tint": str(number)}), "engine")
    assert len(list(real_picture.FOLDER.iterdir())) == 4


def test_only_a_page_has_the_shape_of_its_monitor(tmp_path, engine):
    page, scene = str(_wallpaper(tmp_path, "p", "web")), str(_wallpaper(tmp_path, "s"))
    wide = (3440, 1440)
    three_d = str(_wallpaper(tmp_path, "d"))
    real_picture.make(real_picture.wanted(scene, SCREEN), "engine")
    assert real_picture.find(real_picture.wanted(scene, wide)).size == (3440, 1440)
    engine.size = "window"  # a scene without a size of its own
    for path in (page, three_d):
        assert real_picture.make(real_picture.wanted(path, SCREEN), "engine").size == SCREEN
        assert real_picture.find(real_picture.wanted(path, wide), similar=True) is None
        assert real_picture.make(real_picture.wanted(path, wide), "engine").size == wide
        assert real_picture.find(real_picture.wanted(path, SCREEN)).size == SCREEN


def test_a_picture_is_used_itself(tmp_path, engine):
    file = tmp_path / "photo.png"
    _quarters((600, 900)).save(file)
    assert real_picture.make(real_picture.wanted(str(file), SCREEN), "").size == (600, 900)
    assert engine.calls == []


def test_nothing_is_kept_without_an_engine(tmp_path, engine):
    assert real_picture.make(real_picture.wanted(str(_wallpaper(tmp_path)), SCREEN), "") is None
    engine.size = None
    assert real_picture.make(real_picture.wanted(str(_wallpaper(tmp_path, "b")), SCREEN), "engine") is None
    assert not real_picture.FOLDER.exists()


def test_those_of_wallpapers_long_gone_are_deleted(tmp_path, engine):
    kept, gone, recent = (str(_wallpaper(tmp_path, name)) for name in "abc")
    files = [real_picture.make(real_picture.wanted(path, SCREEN), "engine").file for path in (kept, gone, recent)]
    for file in files[:2]:
        os.utime(file, (1, 1))
    real_picture.forget_others([])  # a drive that isn't there
    assert all(file.exists() for file in files)
    real_picture.forget_others([kept])
    assert [file.exists() for file in files] == [True, False, True]


# --- making them ----------------------------------------------------------------


def test_what_can_be_seen_comes_first(tmp_path, engine):
    made = []
    maker = Thumbnails(lambda: False)
    maker.real_made.connect(lambda what: made.append(what.wallpaper))
    engine.wait = 0.3
    old, new = (real_picture.wanted(str(_wallpaper(tmp_path, name)), SCREEN) for name in "ab")
    maker.want_real("details", [old])
    assert _until(lambda: engine.calls)
    maker.want_real("details", [new])  # somebody chose another one
    assert _until(lambda: made) and made == [new.wallpaper]
    assert real_picture.find(old) is None
    assert _until(lambda: maker._maker is None)


def test_it_waits_while_a_game_is_fullscreen(tmp_path, engine, monkeypatch):
    monkeypatch.setattr(thumbnails, "_LOOK_MS", 20)
    playing = [True]
    maker = Thumbnails(lambda: playing[0])
    what = real_picture.wanted(str(_wallpaper(tmp_path)), SCREEN)
    maker.want_real("map", [what])
    QTest.qWait(300)
    assert engine.calls == []
    playing[0] = False
    assert _until(lambda: real_picture.find(what))
    assert _until(lambda: maker._maker is None)


def test_what_cannot_be_made_is_tried_once(tmp_path, engine):
    engine.size = None
    maker = Thumbnails(lambda: False)
    what = real_picture.wanted(str(_wallpaper(tmp_path)), SCREEN)
    for _ in range(3):
        maker.want_real("map", [what])
        assert _until(lambda: maker._maker is None)
    assert len(engine.calls) == 1


# --- showing them ---------------------------------------------------------------


def _colour_at(widget, x, y):
    return widget.grab().toImage().pixelColor(int(x), int(y)).getRgb()[:3]


def _preview(size, screen=SCREEN, **display):
    preview = PositionPreview()
    preview.resize(424, 200)
    preview.set_sizes(QSize(*size), QSize(*screen))
    preview.set_display({**DEFAULTS, **display})
    image = _quarters(size).tobytes()
    preview.show_image(QImage(image, *size, 3 * size[0], QImage.Format.Format_RGB888).copy())
    return preview


@pytest.mark.parametrize("size", [(3440, 1440), (1920, 1080), (1000, 1000), (1080, 1920)])
def test_nothing_is_cut_out_of_the_real_picture(size):
    preview = _preview(size, scaling="fit")
    area = preview.picture_rect()
    assert abs(area.width() / area.height() - size[0] / size[1]) < 0.01
    corners = [_colour_at(preview, area.x() + area.width() * x, area.y() + area.height() * y)
               for x, y in ((0.03, 0.05), (0.96, 0.05), (0.03, 0.94), (0.96, 0.94))]
    assert corners == [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)]


def test_automatic_means_fill_for_a_scene(tmp_path):
    # As in CScene.cpp of the engine. Videos and pages follow the rule in placement.py.
    scene, video = str(_wallpaper(tmp_path, "s")), str(_wallpaper(tmp_path, "v", "video"))
    for path, scaling in ((scene, "fill"), (video, "default")):
        assert placed.as_shown({"x": 1}, placed.fills_the_screen(path)).get("scaling", "default") == scaling
    assert placed.as_shown({"scaling": "fit"}, True) == {"scaling": "fit"}


def test_it_is_turned_around_and_has_its_colours():
    preview = _preview((1920, 1080), **{"flip-x": True, "brightness": 50})
    area = preview.picture_rect()
    assert _colour_at(preview, area.x() + 9, area.y() + 9) in ((0, 127, 0), (0, 128, 0))


def test_a_creators_preview_is_whole_and_marked(tmp_path):
    file = tmp_path / "square.png"
    _quarters((400, 400)).save(file)
    preview = PositionPreview()
    preview.resize(424, 200)
    preview.set_sizes(QSize(3440, 1440), QSize(*SCREEN))
    preview.set_display({**DEFAULTS, "zoom": 300})
    preview.show_preview(file)
    screen = preview._screen_rect()
    left, right = screen.center().x() - screen.height() / 2, screen.center().x() + screen.height() / 2
    assert _colour_at(preview, left + 4, screen.y() + 5) == (255, 0, 0)
    assert _colour_at(preview, right - 4, screen.bottom() - 5) == (255, 255, 255)
    assert _colour_at(preview, left - 9, screen.y() + 9) == (0, 0, 0)
    assert preview.accessibleDescription() == placed.CREATORS
    preview.show_image(QImage(20, 20, QImage.Format.Format_RGB32))
    assert preview.accessibleDescription() == ""


@pytest.fixture
def one_monitor(monkeypatch):
    monkeypatch.setattr(monitors.Layout, "_rects", staticmethod(lambda: {"DP-1": QRect(0, 0, *SCREEN)}))
    monitors.layout().read()
    yield
    monkeypatch.undo()
    monitors.layout().read()


def test_the_map_shows_it_where_it_is(tmp_path, engine, one_monitor):
    folder = str(_wallpaper(tmp_path))
    shown = MonitorMap()
    shown.resize(480, 270)
    shown.tell({"DP-1": Showing(folder)})
    tile = shown.tiles["DP-1"]
    assert placed.CREATORS in tile.accessibleName()
    engine.size = (1080, 1920)
    real_picture.make(shown.wanted()[0], "engine")
    options.save(folder, "DP-1", options.WallpaperOptions({"scaling": "fit", "x": 0}))
    shown.tell({"DP-1": Showing(folder)})
    assert placed.CREATORS not in tile.accessibleName()
    middle = tile.height() * 0.45
    assert _colour_at(tile, 9, middle)[0] > 200 and _colour_at(tile, tile.width() - 30, middle) == (0, 0, 0)


def test_the_map_spreads_one_across_all(tmp_path, engine, monkeypatch):
    pair = {"DP-1": QRect(0, 0, *SCREEN), "DP-2": QRect(1920, 0, *SCREEN)}
    monkeypatch.setattr(monitors.Layout, "_rects", staticmethod(lambda: pair))
    monitors.layout().read()
    folder = str(_wallpaper(tmp_path))
    engine.size = (3840, 1080)
    now = Showing(folder, across=QSize(3840, 1080), options_of="DP-1")
    shown = MonitorMap()
    shown.resize(800, 225)
    shown.tell(dict.fromkeys(pair, now))
    real_picture.make(shown.wanted()[0], "engine")
    shown.tell(dict.fromkeys(pair, now))
    colours = [_colour_at(shown.tiles[name], shown.tiles[name].width() / 2, 90) for name in pair]
    monkeypatch.undo()
    monitors.layout().read()
    assert colours[0][0] > 200 and colours[0][1] < 60
    assert colours[1][1] > 200 and colours[1][0] < 60
