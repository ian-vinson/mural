# mural/gui/arrivals.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""When each wallpaper arrived on this PC, and which ones nobody has selected yet.

Steam doesn't say it: its lists only have the day of the author's last change. A
folder's own date is lost when a library is copied to another drive, but its files
keep the time Steam wrote them. So the earliest of these counts. It's noted, because
an update writes the files again.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFileInfo

from mural.utils import saved
from mural.utils.workshop import wallpaper_key, workshop_id

logger = logging.getLogger(__name__)

ARRIVALS_FILE = Path("~/.local/share/mural/arrivals.json").expanduser()
VERSION = 1


def arrival_of(wallpaper: str) -> float:
    """When *wallpaper* arrived, as well as its files can tell."""
    born = QFileInfo(wallpaper).birthTime()
    dates = [born.toMSecsSinceEpoch() / 1000] if born.isValid() else []
    path = Path(wallpaper)
    try:
        # Files of your own can be older than their way to this PC.
        if workshop_id(wallpaper):
            dates += [file.stat().st_mtime for file in path.iterdir()]
        elif not dates:
            dates.append(path.stat().st_mtime)
    except OSError:
        pass
    return min((date for date in dates if date > 0), default=time.time())


class Arrivals:
    """The noted dates. Changes are written by :meth:`save`."""

    def __init__(self) -> None:
        # Without a file, Mural hasn't looked before: then nothing is new.
        self.first_time = not ARRIVALS_FILE.exists()
        self._items: dict[str, dict[str, Any]] = {
            key: item for key, item in saved.read(ARRIVALS_FILE, VERSION).items()
            if isinstance(item, dict) and isinstance(item.get("arrived"), int | float)
        }
        self._changed = self.first_time

    def date(self, wallpaper: str) -> float | None:
        item = self._items.get(wallpaper_key(wallpaper))
        return item["arrived"] if item else None

    def add(self, wallpaper: str, arrived: float, new: bool) -> None:
        """Note *wallpaper*, unless it's known."""
        key = wallpaper_key(wallpaper)
        if key not in self._items:
            self._items[key] = {"arrived": arrived, "new": new, "in": str(Path(wallpaper).parent)}
            self._changed = True

    def is_new(self, wallpaper: str) -> bool:
        return bool(self._items.get(wallpaper_key(wallpaper), {}).get("new"))

    def is_told(self, wallpaper: str) -> bool:
        """Whether somebody has read that it's new but hidden."""
        return bool(self._items.get(wallpaper_key(wallpaper), {}).get("told"))

    def set_told(self, wallpapers: Iterable[str]) -> None:
        for wallpaper in wallpapers:
            self._change(wallpaper, "told", True)
        self.save()

    def set_seen(self, wallpaper: str) -> None:
        """Somebody has selected *wallpaper*, so it isn't new any more."""
        self._change(wallpaper, "new", False)
        self.save()

    def _change(self, wallpaper: str, name: str, value: bool) -> None:
        item = self._items.get(wallpaper_key(wallpaper))
        if item and bool(item.get(name)) != value:
            item[name] = value
            self._changed = True

    def forget_others(self, wallpapers: Iterable[str], folders: Iterable[Path]) -> None:
        """Forget everything that was in *folders* but isn't in *wallpapers*. A drive can just be missing."""
        there, looked = set(map(wallpaper_key, wallpapers)), set(map(str, folders))
        for key in [k for k, item in self._items.items() if k not in there and item.get("in") in looked]:
            del self._items[key]
            self._changed = True

    def save(self) -> None:
        if not self._changed:
            return
        try:
            saved.write(ARRIVALS_FILE, VERSION, self._items)
            self._changed = self.first_time = False
        except OSError as exc:
            logger.warning("Can't note when wallpapers arrived: %s", exc)
