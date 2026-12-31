# mural/utils/workshop.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Links to the Steam Workshop.

Mural only opens pages. Subscribing and unsubscribing happen in Steam, so
Mural never needs anybody's account.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

APP_ID = "431960"  # Wallpaper Engine


def workshop_id(wallpaper: str) -> str:
    """The Workshop number of *wallpaper*, or an empty text if it isn't from there.

    Steam names the folder after it. ``workshopid`` in ``project.json`` can be
    the number of another wallpaper, if the author started from a copy.
    """
    path = Path(wallpaper)
    own = path.name.isascii() and path.name.isdigit()
    return path.name if own and path.parent.name == APP_ID else ""


def wallpaper_key(wallpaper: str) -> str:
    """What stays the same for *wallpaper*, also if its folder is moved to another drive."""
    # The same folder can be reached through ~/.steam and ~/.local/share/Steam.
    return workshop_id(wallpaper) or os.path.realpath(wallpaper)


def page_urls(item: str = "") -> tuple[str, str]:
    """Where *item* is in Steam and on the web; without one, the whole Workshop."""
    if item:
        return (
            f"steam://url/CommunityFilePage/{item}",
            f"https://steamcommunity.com/sharedfiles/filedetails/?id={item}",
        )
    return (
        f"steam://url/SteamWorkshopPage/{APP_ID}",
        f"https://steamcommunity.com/app/{APP_ID}/workshop/",
    )


def _opens_steam_links() -> bool:
    try:
        found = subprocess.run(
            ["xdg-mime", "query", "default", "x-scheme-handler/steam"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(found.stdout.strip())


def open_page(item: str = "") -> bool:
    """Show the page in Steam, or in the browser if Steam isn't installed."""
    in_steam, on_web = page_urls(item)
    url = in_steam if _opens_steam_links() else on_web
    try:
        subprocess.Popen(["xdg-open", url], start_new_session=True)
    except OSError as exc:
        logger.error("Can't open %s: %s", url, exc)
        return False
    return True
