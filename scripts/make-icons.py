#!/usr/bin/env python3
# scripts/make-icons.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Make Mural's icons in all sizes from the big picture: make-icons.py PICTURE [FOLDER]

The picture is only read. The smallest sizes are drawn, because the painting on
the monitor can't be made out in them.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

SIZES = (16, 22, 24, 32, 48, 64, 128, 256, 512)
DRAWN = (16, 22, 24)
FOLDER = Path(__file__).parents[1] / "mural/icons/hicolor"

# Between nothing and the monitor's shadow there's a haze nobody sees on one background and everybody on another.
_HAZE = 14
_SHADOW = (24, 25, 33)
_MARGIN = 0.03


def crop(picture: Image.Image) -> Image.Image:
    """A square around the monitor, without the haze."""
    picture = picture.convert("RGBA")
    alpha = picture.getchannel("A").point(lambda a: 0 if a <= _HAZE else round((a - _HAZE) * 255 / (255 - _HAZE)))
    solid = alpha.point(lambda a: 255 if a > 200 else 0)
    left, top, right, bottom = solid.getbbox()
    # What is almost transparent has colours of its own, like blue. It should only be a shadow.
    colours = Image.composite(picture.convert("RGB"), Image.new("RGB", picture.size, _SHADOW), solid)
    near = solid.filter(ImageFilter.MaxFilter(3))
    colours = Image.composite(picture.convert("RGB"), colours, near)
    # Specks further away than the shadow reaches
    reach = round((right - left) * _MARGIN)
    box = Image.new("L", picture.size, 0)
    ImageDraw.Draw(box).rectangle((left - reach, top - reach, right + reach, bottom + reach), fill=255)
    colours.putalpha(ImageChops.multiply(alpha, box))
    side = right - left + 2 * reach
    x, y = (left + right - side) // 2, (top + bottom - side) // 2
    return colours.crop((x, y, x + side, y + side))


def draw(size: int) -> Image.Image:
    """The same monitor with a mountain, a lake and a tree, for sizes where the edges have to meet the pixels."""
    k = 16
    image = Image.new("RGBA", (size * k, size * k))
    pen = ImageDraw.Draw(image)
    width, screen_height = size, round(size * 0.66)
    top = (size - screen_height - max(2, round(size * 0.16))) // 2
    bottom = top + screen_height

    def box(x0, y0, x1, y1, fill, radius=0):
        pen.rounded_rectangle((x0 * k, y0 * k, x1 * k - 1, y1 * k - 1), radius * k, fill=fill)

    foot = max(1, round(size * 0.07))
    box(size * 0.42, bottom - 1, size * 0.58, bottom + foot, (84, 87, 104))
    box(size * 0.27, bottom + foot, size * 0.73, bottom + 2 * foot, (124, 128, 148), foot * 0.4)
    # Light around dark, so that it can be seen on both
    box(0, top, width, bottom, (124, 128, 148), size * 0.11)
    box(1, top + 1, width - 1, bottom - 1, (52, 54, 67), size * 0.07)
    edge = 2
    x0, y0, x1, y1 = edge, top + edge, width - edge, bottom - edge
    w, h = x1 - x0, y1 - y0
    box(x0, y0, x1, y1, (92, 178, 245))
    box(x0, y0 + h * 0.38, x1, y1, (255, 232, 180))

    def shape(points, fill):
        pen.polygon([((x0 + x * w) * k, (y0 + y * h) * k) for x, y in points], fill=fill)

    lake = 0.72
    shape([(0.2, lake), (0.66, 0.1), (1.0, 0.56), (1.0, lake)], (74, 92, 190))
    shape([(0.5, 0.315), (0.66, 0.1), (0.84, 0.345), (0.72, 0.33), (0.64, 0.42), (0.58, 0.32)], (255, 255, 255))
    box(x0, y0 + h * lake, x1, y1, (54, 134, 214))
    shape([(0, 0.8), (0.3, 0.8), (0.5, 1), (0, 1)], (110, 122, 40))
    shape([(0.02, 0.86), (0.19, 0.14), (0.36, 0.86)], (22, 74, 52))
    return image.resize((size, size), Image.Resampling.BOX)


def main() -> None:
    big = crop(Image.open(sys.argv[1]))
    folder = Path(sys.argv[2]) if len(sys.argv) > 2 else FOLDER
    for size in SIZES:
        icon = draw(size) if size in DRAWN else big.resize((size, size), Image.Resampling.LANCZOS)
        # Traces of shrinking
        icon.putalpha(icon.getchannel("A").point(lambda a: a if a > 3 else 0))
        target = folder / f"{size}x{size}/apps/mural.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        icon.save(target, optimize=True)


if __name__ == "__main__":
    main()
