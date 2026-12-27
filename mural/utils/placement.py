# mural/utils/placement.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Where a wallpaper ends up on its screen.

The same rules as in Mural's engine (``WallpaperState.cpp`` there), so that the
preview shows what the monitor will show.
"""

from __future__ import annotations

from typing import Any, NamedTuple


class Rect(NamedTuple):
    """The whole wallpaper, in pixels of the screen. Can reach beyond it."""

    x: float
    y: float
    width: float
    height: float


def place(
    picture: tuple[float, float], screen: tuple[float, float], display: dict[str, Any]
) -> Rect:
    """Where a wallpaper of the size *picture* is with these display settings."""
    width, height = _scaled(picture, screen, str(display.get("scaling", "default")))
    zoom = float(display.get("zoom", 100)) / 100
    width, height = width * zoom, height * zoom
    return Rect(
        (screen[0] - width) * float(display.get("x", 50)) / 100,
        (screen[1] - height) * float(display.get("y", 50)) / 100,
        width,
        height,
    )


def _scaled(
    picture: tuple[float, float], screen: tuple[float, float], scaling: str
) -> tuple[float, float]:
    if scaling == "stretch":
        return screen
    if scaling == "original":
        return picture
    across, down = screen[0] / picture[0], screen[1] / picture[1]
    if scaling == "fill":
        factor = max(across, down)
    elif scaling == "fit":
        factor = min(across, down)
    elif screen[0] == screen[1]:
        return screen
    else:
        same_shape = (screen[0] > screen[1]) == (picture[0] >= picture[1])
        factor = across if same_shape else down
    return picture[0] * factor, picture[1] * factor


def move(position: float, pixels: float, picture: float, screen: float) -> float:
    """The new position (0 to 100) after moving a wallpaper by *pixels*.

    Args:
        position: Where it is now, as in ``x`` and ``y``.
        pixels: How far to move it, to the right or down.
        picture: Its width or height on the screen.
        screen: The screen's width or height.
    """
    room = screen - picture
    if abs(room) < 1:  # exactly as large as the screen, it can't move
        return position
    return min(100.0, max(0.0, round(position + pixels / room * 100, 2)))
