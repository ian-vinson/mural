# mural/adapters/kwin.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Small scripts that run inside KWin, over its documented scripting interface."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_TIMEOUT_MS = 5000


def call(
    bus: Any, name: str, path: str, interface: str, method: str, signature: str = "", args: tuple = ()
) -> tuple:
    """Call a D-Bus method and wait for the answer."""
    from gi.repository import Gio, GLib  # noqa: PLC0415

    reply = bus.call_sync(
        name, path, interface, method,
        GLib.Variant(signature, args) if signature else None,
        None, Gio.DBusCallFlags.NO_AUTO_START, _TIMEOUT_MS, None,
    )
    return reply.unpack()


class KWinScript:
    """One script in KWin. Running another source replaces it."""

    def __init__(self, bus: Any, folder: Path, name: str) -> None:
        self._bus = bus
        self._name = name
        self._file = folder / f"{name}.js"

    def run(self, source: str) -> bool:
        """Run *source* instead of what's loaded now."""
        try:
            self._file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._file.write_text(source, encoding="utf-8")
            self.unload()
            script = self._scripting("loadScript", "(ss)", (str(self._file), self._name))[0]
            call(self._bus, "org.kde.KWin", f"/Scripting/Script{script}", "org.kde.kwin.Script", "run")
            return True
        except Exception as exc:
            logger.warning("[plasma] Could not run the KWin script %s: %s", self._name, exc)
            return False

    def unload(self) -> None:
        """Remove the script, also one that an earlier Mural left behind."""
        try:
            self._scripting("unloadScript", "(s)", (self._name,))
        except Exception as exc:
            logger.debug("[plasma] Could not unload the KWin script %s: %s", self._name, exc)

    def _scripting(self, method: str, signature: str, args: tuple) -> tuple:
        return call(
            self._bus, "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", method, signature, args
        )
