# mural/core/ratings.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The age rating of every wallpaper, the same for all of Mural.

An author writes one into ``project.json`` and gives another to the Steam
Workshop, and the two don't always agree: the stricter one counts. What somebody
chose in Mural counts more than both. Nothing is ever guessed.

Steam is asked for Workshop numbers only, without an account or a key, through
https://partner.steamgames.com/doc/webapi/ISteamRemoteStorage#GetPublishedFileDetails.
Its answers are kept in ``~/.local/share/mural/steam-ratings.json``::

    {"version": 1, "items": {"123": {"rating": "Everyone", "asked": 1767139200}}}
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from mural.core import library
from mural.core.library import RATINGS, UNRATED, LibraryState, rating_name
from mural.utils.properties import read_project, resolve
from mural.utils.workshop import workshop_id

logger = logging.getLogger(__name__)

STEAM_FILE = Path("~/.local/share/mural/steam-ratings.json").expanduser()
STEAM_URL = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
VERSION = 1

# Authors rarely change a rating.
ASK_AGAIN_SECONDS = 7 * 24 * 3600
_AT_ONCE = 50
_PAUSE_SECONDS = 0.5
_TIMEOUT_SECONDS = 20

# Harmless first. UNRATED isn't one of them: it says nothing.
_STRICTNESS = {name: at for at, name in enumerate(r for r in RATINGS if r != UNRATED)}

_asking = threading.Lock()


class Rating(NamedTuple):
    """An age rating, and in words where it comes from."""

    name: str
    source: str = ""

    def __str__(self) -> str:
        return f"{self.name} ({self.source})" if self.source else self.name


def _stricter(first: Rating, second: Rating) -> Rating:
    """The stricter one, and *first* if they are the same."""
    return second if _STRICTNESS.get(second.name, -1) > _STRICTNESS.get(first.name, -1) else first


class Ratings:
    """What is known about the ratings: the user's choice, and Steam's answers."""

    def __init__(self, state: LibraryState | None = None) -> None:
        self.library = state or LibraryState()
        self._steam = _saved_answers()

    def reload(self) -> None:
        """Read Steam's answers again."""
        self._steam = _saved_answers()

    def of(self, wallpaper: str | Path) -> Rating:
        """The rating that counts for *wallpaper*."""
        chosen = self._chosen(str(wallpaper))
        if chosen:
            return chosen
        rating = self._given(str(wallpaper))
        # A preset shows another wallpaper with other values.
        base = resolve(str(wallpaper)).path
        if os.path.realpath(base) != os.path.realpath(wallpaper):
            below = self._chosen(base) or self._given(base)
            if _stricter(rating, below) is below:
                return Rating(below.name, "from the wallpaper this preset belongs to")
        return rating

    def _chosen(self, wallpaper: str) -> Rating | None:
        name = self.library.rating(wallpaper)
        return Rating(name, "chosen by you") if name else None

    def _given(self, wallpaper: str) -> Rating:
        """What the author says in ``project.json`` and on Steam."""
        own = rating_name(read_project(wallpaper).get("contentrating")) if Path(wallpaper).is_dir() else UNRATED
        steam = rating_name(self._steam.get(workshop_id(wallpaper), {}).get("rating"))
        if own == steam:
            return Rating(own, "" if own == UNRATED else "the wallpaper and Steam agree")
        if UNRATED in (own, steam):
            return Rating(own, "from the wallpaper") if steam == UNRATED else Rating(steam, "from Steam")
        if _STRICTNESS[steam] > _STRICTNESS[own]:
            return Rating(steam, f"from Steam, the wallpaper itself says {own}")
        return Rating(own, f"from the wallpaper, Steam says {steam}")

    def hides(self, wallpaper: str | Path) -> bool:
        """Whether *wallpaper* isn't shown because of its rating."""
        hidden = self.library.hidden_ratings
        return bool(hidden) and self.of(wallpaper).name in hidden


_current: tuple[tuple[Any, ...], Ratings] | None = None


def current() -> Ratings:
    """The ratings as they are saved now. Only reads the files again if they changed."""
    global _current
    stamp = tuple(_stamp(file) for file in (library.LIBRARY_FILE, STEAM_FILE))
    if _current is None or _current[0] != stamp:
        _current = (stamp, Ratings())
    return _current[1]


def _stamp(file: Path) -> tuple[Any, ...]:
    try:
        stat = file.stat()
    except OSError:
        return (str(file),)
    return (str(file), stat.st_mtime_ns, stat.st_size, stat.st_ino)


# --- Steam ----------------------------------------------------------------------


def _saved_answers() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(STEAM_FILE.read_text(encoding="utf-8"))
        items = data["items"] if data["version"] == VERSION else {}
        return {str(k): v for k, v in items.items() if isinstance(v, dict)}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("Can't read %s: %s", STEAM_FILE, exc)
        return {}


def _save_answers(items: Mapping[str, dict[str, Any]]) -> None:
    STEAM_FILE.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=STEAM_FILE.parent, prefix=STEAM_FILE.name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump({"version": VERSION, "items": items}, file)
        os.replace(name, STEAM_FILE)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


def ask_steam(numbers: list[str]) -> dict[str, str | None]:
    """The rating of each Workshop number: empty if it has none, ``None`` if Steam doesn't know the wallpaper."""
    form = {"itemcount": len(numbers)}
    form.update({f"publishedfileids[{at}]": number for at, number in enumerate(numbers)})
    request = urllib.request.Request(
        STEAM_URL, urllib.parse.urlencode(form).encode(), {"User-Agent": "Mural"}
    )
    with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as answer:
        found = json.load(answer)["response"]["publishedfiledetails"]
    ratings: dict[str, str | None] = {}
    for item in found:
        names = [tag.get("tag") for tag in item.get("tags") or [] if tag.get("tag") in _STRICTNESS]
        known = item.get("result") == 1
        ratings[str(item["publishedfileid"])] = max(names, key=_STRICTNESS.get, default="") if known else None
    return ratings


def refresh(wallpapers: Iterable[str | Path]) -> bool:
    """Ask Steam about the *wallpapers* it wasn't asked about lately. Returns whether a rating changed.

    Takes a few seconds for a large library. Without the internet, everything stays as it is.
    """
    with _asking:
        saved, now = _saved_answers(), time.time()
        numbers = dict.fromkeys(filter(None, (workshop_id(str(path)) for path in wallpapers)))
        due = [n for n in numbers if not 0 <= now - _asked(saved.get(n)) < ASK_AGAIN_SECONDS]
        changed = False
        for start in range(0, len(due), _AT_ONCE):
            if start:
                time.sleep(_PAUSE_SECONDS)
            batch = due[start:start + _AT_ONCE]
            try:
                answers = ask_steam(batch)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                logger.info("Steam didn't tell the age ratings: %s", exc)
                break
            # The app and the service both do this.
            saved = _saved_answers()
            for number in batch:
                before = str(saved.get(number, {}).get("rating") or "")
                rating = answers.get(number)
                # Steam forgets wallpapers that were taken down, but they are still installed.
                saved[number] = {"rating": before if rating is None else rating, "asked": int(now)}
                changed |= saved[number]["rating"] != before
            try:
                _save_answers(saved)
            except OSError as exc:
                logger.error("Can't save Steam's age ratings: %s", exc)
                break
        return changed


def _asked(answer: Mapping[str, Any] | None) -> float:
    asked = (answer or {}).get("asked")
    return asked if isinstance(asked, (int, float)) else 0
