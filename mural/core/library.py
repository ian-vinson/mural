# mural/core/library.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What Mural remembers about the library: favourites, folders, and age ratings.

``~/.config/mural/library.json``::

    {"version": 1, "favourites": ["/real/path", ...], "hidden_ratings": ["Mature"],
     "folders": ["/chosen/path", ...], "ratings": {"/real/path": "Mature", ...}}

``ratings`` are those somebody chose. All others come from :mod:`mural.core.ratings`.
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

from mural.config import config
from mural.core import creations

logger = logging.getLogger(__name__)

LIBRARY_FILE = Path("~/.config/mural/library.json").expanduser()
VERSION = 1

UNRATED = "Unrated"
# How the library can be sorted
SORTS = {"newest": "Newest first", "name": "Name", "used": "Recently used"}
RATINGS = ("Everyone", "Questionable", "Mature", UNRATED)


def rating_name(value: Any) -> str:
    """The rating for ``contentrating`` in a ``project.json``.

    Anything unknown is unrated, so it's never taken for harmless.
    """
    text = value.strip().capitalize() if isinstance(value, str) else ""
    return text if text in RATINGS else UNRATED


class LibraryState:
    """Favourites, hidden ratings and added folders. Every change is saved at once."""

    def __init__(self) -> None:
        self._favourites: set[str] = set()
        self._hidden: set[str] = set()
        self._folders: list[str] = []
        self._ratings: dict[str, str] = {}
        self._sort = "newest"
        self._rest: dict[str, Any] = {}
        self._readable = True
        self._load()

    def reload(self) -> None:
        """Read the file again, because something else has replaced it."""
        self.__init__()  # type: ignore[misc]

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
        self._folders = [f for f in _list(data.get("folders")) if isinstance(f, str) and f]
        ratings = data.get("ratings")
        self._ratings = {p: r for p, r in ratings.items() if r in RATINGS} if isinstance(ratings, dict) else {}
        self._sort = data["sort"] if data.get("sort") in SORTS else "newest"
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
            "folders": self._folders,
            "ratings": dict(sorted(self._ratings.items())),
            "sort": self._sort,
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
        self.set_favourites([wallpaper], favourite)

    def set_favourites(self, wallpapers: Iterable[str], favourite: bool) -> None:
        """Do that for all *wallpapers* at once."""
        before = set(self._favourites)
        keys = set(map(_key, wallpapers))
        self._favourites = self._favourites | keys if favourite else self._favourites - keys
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

    @property
    def sort(self) -> str:
        """One of :data:`SORTS`."""
        return self._sort

    def set_sort(self, sort: str) -> None:
        """Remember how the library is sorted."""
        before, self._sort = self._sort, sort
        try:
            self._save()
        except OSError:
            self._sort = before
            raise

    def rating(self, wallpaper: str) -> str:
        """The age rating somebody chose for *wallpaper*, or an empty text."""
        return self._ratings.get(_key(wallpaper), "") if self._ratings else ""

    def set_ratings(self, wallpapers: Iterable[str], rating: str) -> None:
        """Choose *rating* for all *wallpapers*; an empty text takes the choice back."""
        before = dict(self._ratings)
        for key in map(_key, wallpapers):
            if rating:
                self._ratings[key] = rating
            else:
                self._ratings.pop(key, None)
        try:
            self._save()
        except OSError:
            self._ratings = before
            raise

    @property
    def folders(self) -> tuple[Path, ...]:
        """The folders added in the library."""
        return tuple(map(Path, self._folders))

    def set_folders(self, folders: Iterable[Path]) -> None:
        """Remember which folders to look in, besides those of Steam."""
        before = self._folders
        self._folders = list(dict.fromkeys(map(str, folders)))
        try:
            self._save()
        except OSError:
            self._folders = before
            raise


def extra_folders(state: LibraryState | None = None) -> list[Path]:
    """Every folder besides Steam's: the user's own creations, those added in the library, and
    ``extra_library_dirs`` in the settings."""
    made = [creations.FOLDER] if creations.FOLDER.is_dir() else []
    from_settings = [Path(f).expanduser() for f in _list(config.extra_library_dirs) if f]
    return list(dict.fromkeys([*made, *(state or LibraryState()).folders, *from_settings]))


def _key(wallpaper: str) -> str:
    # The same folder can be reached through ~/.steam and ~/.local/share/Steam.
    return os.path.realpath(wallpaper)


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []
