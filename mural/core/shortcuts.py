# mural/core/shortcuts.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What a click on a wallpaper's shortcut opens.

Some wallpapers have empty places for shortcuts. The wallpaper only says which
place was clicked. What it opens is only ever what the user chose for it, as
one of these texts:

* ``app:org.kde.dolphin.desktop``, an installed app,
* ``open:/path`` or ``open:https://…``, with the default app for it,
* ``media:PlayPause``, ``media:Next`` or ``media:Previous``.

There is no way to run a command, and nothing from the wallpaper is used.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess

from mural.utils import mpris

logger = logging.getLogger(__name__)

MEDIA = {"PlayPause": "Play or pause music", "Next": "Next song", "Previous": "Previous song"}
_LINK = re.compile(r"[a-z][a-z0-9+.-]+:\S+", re.IGNORECASE)


def link(text: str) -> str:
    """*text* as an address that can be opened, or an empty text."""
    text = text.strip()
    if _LINK.fullmatch(text) and not re.match(r"[^/]*:\d+(/|$)", text):
        return text
    if re.fullmatch(r"[^\s/:]+\.[^\s/:]+(:\d+)?(/\S*)?", text):
        return f"https://{text}"
    return ""


def apps() -> dict[str, str]:
    """Names of all apps in the menu, by their desktop file."""
    from gi.repository import Gio  # noqa: PLC0415

    found = {app.get_id(): app.get_display_name() for app in Gio.AppInfo.get_all() if app.should_show()}
    return dict(sorted(found.items(), key=lambda entry: entry[1].casefold()))


def app_name(desktop_file: str) -> str:
    """The name of an app, or an empty text if it isn't installed."""
    app = _app(desktop_file)
    return app.get_display_name() if app else ""


def _app(desktop_file: str):
    import gi  # noqa: PLC0415

    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix  # noqa: PLC0415

    try:
        return GioUnix.DesktopAppInfo.new(desktop_file)
    except TypeError:
        return None  # not installed


def describe(target: str) -> str:
    """A target in words."""
    kind, _, what = target.partition(":")
    if kind == "app":
        return app_name(what) or f"{what} (not installed)"
    if kind == "media":
        return MEDIA.get(what, "")
    return (os.path.basename(what.rstrip("/")) or what) if what.startswith("/") else what


def command(target: str) -> list[str]:
    """What to start for *target*. Empty if it makes no sense."""
    kind, _, what = target.partition(":")
    if kind == "app":
        app = _app(what) if what.endswith(".desktop") and "/" not in what else None
        return ["gio", "launch", app.get_filename()] if app else []
    if kind == "open" and (os.path.exists(what) if what.startswith("/") else link(what) == what != ""):
        return ["xdg-open", what]
    return []


def run(target: str) -> bool:
    """Open *target*. Returns before it's open."""
    kind, _, what = target.partition(":")
    if kind == "media":
        return what in MEDIA and mpris.control(what)
    start = command(target)
    if not start:
        logger.warning("This shortcut can't be opened: %s", kind)
        return False
    if shutil.which("systemd-run"):
        # On its own, or it would be closed whenever the service restarts.
        start = ["systemd-run", "--user", "--scope", "--collect", "--quiet", "--slice=app.slice", "--", *start]
    try:
        subprocess.Popen(
            start, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, cwd=os.path.expanduser("~"),
        )
    except OSError as exc:
        logger.error("Could not open the shortcut: %s", exc)
        return False
    return True
