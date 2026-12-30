# mural/core/library.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What Mural remembers about the library: favourites, and age ratings not to show.

``~/.config/mural/library.json``::

    {"version": 1, "favourites": ["/real/path", ...], "hidden_ratings": ["Mature"]}
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LIBRARY_FILE = Path("~/.config/mural/library.json").expanduser()
VERSION = 1

UNRATED = "Unrated"
RATINGS = ("Everyone", "Questionable", "Mature", UNRATED)


def rating_name(value: Any) -> str:
    """The rating for ``contentrating`` in a ``project.json``.

    Anything unknown is unrated, so it's never taken for harmless.
    """
    text = value.strip().capitalize() if isinstance(value, str) else ""
    return text if text in RATINGS else UNRATED


class LibraryState:
    """Favourites and hidden ratings. Every change is saved at once."""

    def __init__(self) -> None:
        self._favourites: set[str] = set()
        self._hidden: set[str] = set()
        self._rest: dict[str, Any] = {}
        self._readable = True
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(LIBRARY_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            logger.error("Can't read %s: %s", LIBRARY_FILE, exc)
            self._readable = False
            return
        if not isinstance(data, dict) or data.get("version") != VERSION:
            self._readable = False
            data = data if isinstance(data, dict) else {}
        self._favourites = {p for p in _list(data.get("favourites")) if isinstance(p, str)}
        self._hidden = {r for r in _list(data.get("hidden_ratings")) if r in RATINGS}
        self._rest = data

    def _save(self) -> None:
        LIBRARY_FILE.parent.mkdir(parents=True, exist_ok=True)
        if not self._readable:
            # Damaged, or from a newer Mural: writing would lose what's in it.
            with contextlib.suppress(FileNotFoundError):
                shutil.copy2(LIBRARY_FILE, LIBRARY_FILE.with_suffix(".unreadable.json"))
            self._readable = True
        data = {
            **self._rest,
            "version": VERSION,
            "favourites": sorted(self._favourites),
            "hidden_ratings": [r for r in RATINGS if r in self._hidden],
        }
        handle, name = tempfile.mkstemp(dir=LIBRARY_FILE.parent, prefix=LIBRARY_FILE.name)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                json.dump(data, file, indent=2, ensure_ascii=False)
            os.replace(name, LIBRARY_FILE)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(name)
            raise

    def is_favourite(self, wallpaper: str) -> bool:
        return bool(self._favourites) and _key(wallpaper) in self._favourites

    def set_favourite(self, wallpaper: str, favourite: bool) -> None:
        """Add *wallpaper* to the favourites, or take it out."""
        before = set(self._favourites)
        (self._favourites.add if favourite else self._favourites.discard)(_key(wallpaper))
        try:
            self._save()
        except OSError:
            self._favourites = before
            raise

    @property
    def hidden_ratings(self) -> frozenset[str]:
        return frozenset(self._hidden)

    def set_hidden_ratings(self, ratings: Iterable[str]) -> None:
        """Remember which ratings the library doesn't show."""
        before = self._hidden
        self._hidden = {r for r in ratings if r in RATINGS}
        try:
            self._save()
        except OSError:
            self._hidden = before
            raise


def _key(wallpaper: str) -> str:
    # The same folder can be reached through ~/.steam and ~/.local/share/Steam.
    return os.path.realpath(wallpaper)


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []
