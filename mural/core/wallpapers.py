# mural/core/wallpapers.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The installed wallpapers, for changing to the next or a random one."""

from __future__ import annotations

import os
import random
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from mural.utils import creation
from mural.utils.workshop import wallpaper_key

# Whether a wallpaper isn't shown, usually because of its age rating.
Hidden = Callable[[Path], bool]

_MEDIA = {".mp4", ".webm", ".mkv", ".avi", ".mov", ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}


def _is_wallpaper(path: Path) -> bool:
    if path.is_dir():
        if (path / "project.json").is_file() or (path / "index.html").is_file():
            return True
        return creation.find(path) is not None
    return path.suffix.lower() in _MEDIA


def _inside(folder: Path, deeper: int) -> list[Path]:
    try:
        entries = list(folder.iterdir())
    except OSError:  # missing, or a drive that isn't connected
        return []
    found = []
    for entry in entries:
        if _is_wallpaper(entry):
            found.append(entry)
        # The files of a broken creation are no wallpapers of their own.
        elif deeper and entry.is_dir() and not (entry / creation.FILE).exists():
            found += _inside(entry, deeper - 1)
    return found


def installed(folders: Iterable[Path]) -> list[Path]:
    """The wallpapers in *folders* and one level below, sorted by name, each once."""
    # The same folder can be reached through ~/.steam and ~/.local/share/Steam.
    unique: dict[str, Path] = {}
    for folder in folders:
        for path in _inside(folder, 1):
            unique.setdefault(os.path.realpath(path), path)
    return sorted(unique.values(), key=lambda p: (p.name.lower(), str(p)))


def _first_shown(candidates: Iterable[Path], hidden: Hidden) -> Path | None:
    return next((p for p in candidates if not hidden(p)), None)


def _split(wallpapers: Sequence[Path], current: str) -> tuple[Sequence[Path], Sequence[Path]]:
    """What comes after *current*, and everything up to and including it."""
    real = os.path.realpath(current) if current else ""
    for index, path in enumerate(wallpapers):
        if os.path.realpath(path) == real:
            return wallpapers[index + 1:], wallpapers[: index + 1]
    return wallpapers, []


def next_after(current: str, wallpapers: Sequence[Path], hidden: Hidden) -> Path | None:
    """The wallpaper after *current* that isn't *hidden*."""
    after, before = _split(wallpapers, current)
    return _first_shown([*after, *before], hidden)


def random_other(current: str, wallpapers: Sequence[Path], hidden: Hidden) -> Path | None:
    """Any wallpaper that isn't *hidden*, and *current* only if there's no other."""
    after, before = _split(wallpapers, current)
    others = [*after, *before[:-1]]
    random.shuffle(others)
    return _first_shown([*others, *before[-1:]], hidden)


def surprise(candidates: Sequence[str], recent: Sequence[str]) -> str:
    """Any of *candidates* that isn't among the *recent* ones, given as their keys with the newest first.

    If all of them are recent, one that was shown longer ago. Empty if there's nothing but the newest.
    """
    age = {key: at for at, key in reversed(list(enumerate(recent)))}
    others = [path for path in candidates if age.get(wallpaper_key(path)) != 0]
    fresh = [path for path in others if wallpaper_key(path) not in age]
    if not fresh:
        by_age = sorted(others, key=lambda path: -age[wallpaper_key(path)])
        fresh = by_age[:(len(by_age) + 1) // 2]
    return random.choice(fresh) if fresh else ""
