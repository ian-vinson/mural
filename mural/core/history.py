# mural/core/history.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What each monitor has shown, to go back to it."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from mural.utils import saved
from mural.utils.workshop import wallpaper_key

logger = logging.getLogger(__name__)

HISTORY_FILE = Path("~/.local/share/mural/history.json").expanduser()
VERSION = 1
LONGEST = 20  # besides the wallpaper shown now
# Changes this close together were one, for example "Next" on all monitors.
_TOGETHER = 2.0

Shown = tuple[str, float]


class History:
    """The last wallpapers of each monitor, the newest last.

    Args:
        hidden: Whether a wallpaper isn't shown, for example because of its age rating.
    """

    def __init__(self, hidden: Callable[[str], bool] = lambda _path: False) -> None:
        self.hidden = hidden
        self._shown: dict[str, list[Shown]] = {}
        for monitor, items in saved.read(HISTORY_FILE, VERSION).items():
            try:
                self._shown[monitor] = [(str(path), float(when)) for path, when in items][-LONGEST - 1:]
            except (TypeError, ValueError):
                logger.warning("The history of %s can't be read", monitor)

    def _save(self) -> None:
        try:
            saved.write(HISTORY_FILE, VERSION, self._shown)
        except OSError as exc:
            logger.warning("Can't note what was shown: %s", exc)

    def remember(self, now: dict[str, str]) -> None:
        """Note that the monitors show *now*."""
        changed = False
        for monitor, path in now.items():
            items = self._shown.setdefault(monitor, [])
            if path and not (items and wallpaper_key(items[-1][0]) == wallpaper_key(path)):
                items.append((path, time.time()))
                del items[:-LONGEST - 1]
                changed = True
        if changed:
            self._save()

    def forget(self, monitor: str, path: str) -> None:
        """*path* couldn't be shown after all."""
        items = self._shown.get(monitor, [])
        if items and items[-1][0] == path:
            items.pop()
            self._save()

    def _usable(self, path: str, current: str) -> bool:
        return wallpaper_key(path) != wallpaper_key(current) and Path(path).exists() and not self.hidden(path)

    def before(self, monitor: str, current: str) -> str:
        """What *monitor* showed before *current*, or an empty text. Deleted and hidden ones don't count."""
        items = self._shown.get(monitor, [])
        return next((path for path, _ in reversed(items) if self._usable(path, current)), "")

    def go_back(self, monitor: str, current: str) -> str:
        """Like :meth:`before`, and what came after it is forgotten."""
        path = self.before(monitor, current)
        if path:
            items = self._shown[monitor]
            while items[-1][0] != path:
                items.pop()
            self._save()
        return path

    def last_changed(self, monitors: dict[str, str]) -> list[str]:
        """Those of *monitors*, with what they show now, that changed most recently and can go back."""
        when = {
            monitor: self._shown[monitor][-1][1]
            for monitor, current in monitors.items() if self.before(monitor, current)
        }
        newest = max(when.values(), default=0.0)
        return [monitor for monitor, at in when.items() if newest - at <= _TOGETHER]


def recent(monitors: Iterable[str]) -> list[str]:
    """Keys of what *monitors* have shown, the newest first."""
    history = History()
    shown = sorted(
        (item for monitor in monitors for item in history._shown.get(monitor, [])), key=lambda item: -item[1])
    return list(dict.fromkeys(wallpaper_key(path) for path, _ in shown))
