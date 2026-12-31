# mural/backend/steam.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Where Steam keeps its games and Workshop wallpapers, on every drive."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

logger = logging.getLogger(__name__)

APP_ID = "431960"  # Wallpaper Engine

# Where Steam itself can be: from the distribution, as a Flatpak or as a Snap.
ROOTS: tuple[str, ...] = (
    "~/.steam/steam",
    "~/.local/share/Steam",
    "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
    "~/snap/steam/common/.local/share/Steam",
)

# "path" "/mnt/games", and in lists from before 2021 "1" "/mnt/games"
_FOLDER = re.compile(r'^\s*"(?:path|\d+)"\s+"(/(?:[^"\\]|\\.)*)"', re.MULTILINE)


def _others(root: Path) -> list[Path]:
    """The folders for games somebody added in Steam."""
    try:
        text = (root / "steamapps" / "libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning("Can't read which drives Steam uses: %s", exc)
        return []
    return [Path(re.sub(r"\\(.)", r"\1", path)) for path in _FOLDER.findall(text)]


def installations() -> list[Path]:
    """Where Steam is installed, each place once."""
    found: dict[str, Path] = {}
    for root in ROOTS:
        path = Path(root).expanduser()
        if path.is_dir():
            # ~/.steam/steam is usually a link to ~/.local/share/Steam.
            found.setdefault(os.path.realpath(path), path)
    return list(found.values())


def libraries() -> list[Path]:
    """The folders with Steam's games, each once. A drive that isn't connected is left out."""
    found: dict[str, Path] = {}
    for root in installations():
        for path in (root, *_others(root)):
            if path.is_dir():
                found.setdefault(os.path.realpath(path), path)
    return list(found.values())


def workshop_folders() -> list[Path]:
    """The folders with wallpapers from the Workshop."""
    folders = (library / "steamapps" / "workshop" / "content" / APP_ID for library in libraries())
    return [folder for folder in folders if folder.is_dir()]
