# mural/core/used.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""When each wallpaper was last put on a monitor, by whomever: you, a playlist or a rule."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from pathlib import Path

from mural.utils import saved
from mural.utils.workshop import wallpaper_key

logger = logging.getLogger(__name__)

USED_FILE = Path("~/.local/share/mural/used.json").expanduser()
VERSION = 1


def used() -> dict[str, float]:
    """Seconds since 1970, by :func:`~mural.utils.workshop.wallpaper_key`."""
    return {key: when for key, when in saved.read(USED_FILE, VERSION).items() if isinstance(when, int | float)}


def remember(wallpapers: Iterable[str]) -> None:
    """Note that *wallpapers* are used from now on."""
    items = used()
    items.update(dict.fromkeys(map(wallpaper_key, wallpapers), time.time()))
    try:
        saved.write(USED_FILE, VERSION, items)
    except OSError as exc:
        logger.warning("Can't note which wallpapers are used: %s", exc)
