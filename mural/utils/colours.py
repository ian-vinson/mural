# mural/utils/colours.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What brightness, contrast, saturation and hue do to a picture.

The same rules as in Mural's engine (``CWallpaper.cpp`` and ``DisplaySettings.cpp``
there), so that a preview has the colours the monitor will have.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from PIL.Image import Image

KEYS = ("brightness", "contrast", "saturation", "hue")

_LIGHT = (0.2126, 0.7152, 0.0722)


def matrix(display: dict[str, Any]) -> tuple[float, ...]:
    """Three rows of four numbers: how much of red, green, blue and white goes into each colour."""
    brightness, contrast, saturation = (float(display.get(key, 100)) / 100 for key in KEYS[:3])
    turn = math.radians(float(display.get("hue", 0)))
    c, s = math.cos(turn), math.sin(turn)
    # hueRotate from the W3C's Filter Effects, https://www.w3.org/TR/filter-effects-1/#feColorMatrixElement
    hue = (
        (0.213 + c * 0.787 - s * 0.213, 0.715 - c * 0.715 - s * 0.715, 0.072 - c * 0.072 + s * 0.928),
        (0.213 - c * 0.213 + s * 0.143, 0.715 + c * 0.285 + s * 0.140, 0.072 - c * 0.072 - s * 0.283),
        (0.213 - c * 0.213 - s * 0.787, 0.715 - c * 0.715 + s * 0.715, 0.072 + c * 0.928 + s * 0.072),
    )
    light = [sum(_LIGHT[row] * hue[row][column] for row in range(3)) for column in range(3)]
    rows: list[float] = []
    for row in hue:
        rows += [
            (light[column] * (1 - saturation) + row[column] * saturation) * contrast * brightness
            for column in range(3)
        ]
        rows.append(0.5 * (1 - contrast) * brightness * 255)
    return tuple(rows)


def changed(image: Image, display: dict[str, Any]) -> Image:
    """*image* (in RGB) with the colours of these display settings."""
    if all(float(display.get(key, standard)) == standard for key, standard in zip(KEYS, (100, 100, 100, 0))):
        return image
    return image.convert("RGB", matrix(display))
