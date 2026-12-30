# mural/core/wallpapers.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The installed wallpapers, for changing to the next or a random one."""

from __future__ import annotations

import os
import random
from collections.abc import Iterable, Sequence
from pathlib import Path

from mural.core.library import UNRATED, rating_name
from mural.utils.properties import read_project, resolve

_MEDIA = {".mp4", ".webm", ".mkv", ".avi", ".mov", ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}


def _is_wallpaper(path: Path) -> bool:
    if path.is_dir():
        return (path / "project.json").is_file() or (path / "index.html").is_file()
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
        elif deeper and entry.is_dir():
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


def rating_of(path: Path) -> str:
    """The age rating of a wallpaper; a preset without one has that of its wallpaper."""
    if not path.is_dir():
        return UNRATED
    rating = rating_name(read_project(path).get("contentrating"))
    if rating == UNRATED:
        base = resolve(str(path)).path
        if base != str(path):
            rating = rating_name(read_project(base).get("contentrating"))
    return rating


def _first_shown(candidates: Iterable[Path], hidden: frozenset[str]) -> Path | None:
    return next((p for p in candidates if not hidden or rating_of(p) not in hidden), None)


def _split(wallpapers: Sequence[Path], current: str) -> tuple[Sequence[Path], Sequence[Path]]:
    """What comes after *current*, and everything up to and including it."""
    real = os.path.realpath(current) if current else ""
    for index, path in enumerate(wallpapers):
        if os.path.realpath(path) == real:
            return wallpapers[index + 1:], wallpapers[: index + 1]
    return wallpapers, []


def next_after(current: str, wallpapers: Sequence[Path], hidden: frozenset[str]) -> Path | None:
    """The wallpaper after *current* whose rating isn't *hidden*."""
    after, before = _split(wallpapers, current)
    return _first_shown([*after, *before], hidden)


def random_other(current: str, wallpapers: Sequence[Path], hidden: frozenset[str]) -> Path | None:
    """Any wallpaper whose rating isn't *hidden*, and *current* only if there's no other."""
    after, before = _split(wallpapers, current)
    others = [*after, *before[:-1]]
    random.shuffle(others)
    return _first_shown([*others, *before[-1:]], hidden)
