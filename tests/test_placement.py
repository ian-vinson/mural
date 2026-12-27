# tests/test_placement.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Position and zoom: what the preview shows has to be what the engine does."""

from __future__ import annotations

import pytest

from mural.utils.placement import Rect, move, place

SCREEN = (3440, 1440)
PICTURE = (1920, 1080)


@pytest.mark.parametrize(
    ("scaling", "expected"),
    [
        ("stretch", (0, 0, 3440, 1440)),
        ("fill", (0, -247.5, 3440, 1935)),
        ("fit", (440, 0, 2560, 1440)),
        ("original", (760, 180, 1920, 1080)),
        ("default", (0, -247.5, 3440, 1935)),
    ],
)
def test_scaling(scaling, expected):
    assert tuple(place(PICTURE, SCREEN, {"scaling": scaling})) == expected


def test_automatic_fits_the_height_if_the_shapes_differ():
    # An upright picture on a wide screen, and the other way round
    assert place((1080, 1920), SCREEN, {}).height == 1440
    assert place(PICTURE, (1080, 1920), {}).height == 1920


@pytest.mark.parametrize("zoom", [100, 101, 137, 400])
def test_moving_never_leaves_a_gap_when_filled(zoom):
    for position in range(0, 101, 5):
        at = place(PICTURE, SCREEN, {"scaling": "fill", "zoom": zoom, "x": position, "y": position})
        assert at.x <= 0 and at.y <= 0
        assert at.x + at.width >= SCREEN[0] - 1e-6 and at.y + at.height >= SCREEN[1] - 1e-6


def test_positions_put_edges_together():
    small = {"scaling": "fit", "zoom": 50}
    assert place(PICTURE, SCREEN, {**small, "x": 0, "y": 0}) == Rect(0, 0, 1280, 720)
    assert place(PICTURE, SCREEN, {**small, "x": 100, "y": 100}) == Rect(2160, 720, 1280, 720)


@pytest.mark.parametrize("zoom", [50, 100, 250])
def test_dragging_moves_the_picture_as_far_as_the_mouse(zoom):
    display = {"scaling": "fill", "zoom": zoom}
    before = place(PICTURE, SCREEN, display)
    y = move(50, 30, before.height, SCREEN[1])
    after = place(PICTURE, SCREEN, {**display, "y": y})
    assert abs(after.y - before.y - 30) < 0.2


def test_dragging_stops_at_the_edge():
    assert move(50, -99999, 5000, 3440) == 100
    assert move(50, 99999, 5000, 3440) == 0
    assert move(50, 99999, 1000, 3440) == 100
    assert move(50, 40, 3440, 3440) == 50
