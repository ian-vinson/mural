# mural/core/theming.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Matches other programs to the wallpaper: Waybar, lights, borders, terminals.

Each of them runs in one thread, so a slow one never holds up the wallpaper,
and the last change always wins.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mural.config import CACHE_DIR
from mural.utils import hyprland, matugen, openrgb, palette
from mural.utils.tools import ToolError

logger = logging.getLogger(__name__)

PALETTE_FILE = CACHE_DIR / "current_palette.json"

# What each tool depends on in the settings
SETTINGS: dict[str, tuple[str, ...]] = {
    "palette": (),
    "hyprland": ("hyprland_sync",),
    "openrgb": ("openrgb_sync", "openrgb_color_source"),
    "matugen": ("matugen_sync",),
    "pywal": ("pywal_source",),
}
# These forget their colours when the session ends.
_AT_START = ("palette", "hyprland")


def write_palette(wallpaper: str) -> None:
    """For Waybar and scripts."""
    content = json.dumps({
        "colors": palette.palette_of(wallpaper), "wallpaper": wallpaper, "name": palette.title_of(wallpaper),
    }, indent=2)
    PALETTE_FILE.parent.mkdir(parents=True, exist_ok=True)
    new = PALETTE_FILE.with_suffix(".new")
    new.write_text(content, encoding="utf-8")
    os.replace(new, PALETTE_FILE)


def _picture(wallpaper: str) -> Path:
    found = palette.picture_of(wallpaper)
    if found is None:
        raise ToolError("This wallpaper has no picture to take colours from.")
    return found


class Theming:
    """Runs the tools that are on."""

    def __init__(self, setting: Callable[[str, Any], Any]) -> None:
        self._setting = setting
        self._results: dict[str, dict[str, Any]] = {}
        self._waiting: dict[str, str] = {}
        self._busy = False
        self._lock = threading.Lock()
        self._known = self._settings()

    def _settings(self) -> dict[str, tuple[Any, ...]]:
        return {tool: tuple(self._setting(key, None) for key in keys) for tool, keys in SETTINGS.items()}

    def wants(self, tool: str, main_monitor: bool) -> bool:
        """Whether a tool follows a change, on the main monitor or another one."""
        if tool == "pywal":
            source = self._setting("pywal_source", "disabled")
            return source == "last" or (source == "primary" and main_monitor)
        if tool == "openrgb":
            return bool(self._setting("openrgb_sync", False))
        return main_monitor and (tool == "palette" or bool(self._setting(f"{tool}_sync", False)))

    def changed(self, wallpaper: str, main_monitor: bool, starting: bool = False) -> None:
        """Another wallpaper is shown."""
        self._run({
            tool: wallpaper for tool in SETTINGS
            if self.wants(tool, main_monitor) and (not starting or tool in _AT_START)
        })

    def settings_changed(self, wallpaper: str) -> None:
        """Show at once what a new setting does, with the main monitor's wallpaper."""
        before, self._known = self._known, self._settings()
        different = [tool for tool in SETTINGS if self._known[tool] != before[tool]]
        for tool in different:
            self._results.pop(tool, None)
        if wallpaper:
            self._run({tool: wallpaper for tool in different if self.wants(tool, main_monitor=True)})

    def status(self) -> dict[str, dict[str, Any]]:
        """What each tool said the last time: ``{tool: {"ok": bool, "text": str}}``."""
        with self._lock:
            return dict(self._results)

    def _run(self, tools: dict[str, str]) -> None:
        with self._lock:
            self._waiting.update(tools)
            if self._busy or not self._waiting:
                return
            self._busy = True
        threading.Thread(target=self._work, daemon=True, name="theming").start()

    def _work(self) -> None:
        while True:
            with self._lock:
                if not self._waiting:
                    self._busy = False
                    return
                tool = next(name for name in SETTINGS if name in self._waiting)
                wallpaper = self._waiting.pop(tool)
            try:
                result = {"ok": True, "text": getattr(self, f"_{tool}")(wallpaper)}
                logger.info("%s: %s", tool, result["text"])
            except ToolError as exc:
                result = {"ok": False, "text": str(exc)}
                logger.warning("%s: %s", tool, exc)
            except Exception as exc:
                result = {"ok": False, "text": f"It failed: {exc}"}
                logger.exception("%s failed", tool)
            with self._lock:
                self._results[tool] = result

    # --- the tools ----------------------------------------------------------------

    def _palette(self, wallpaper: str) -> str:
        write_palette(wallpaper)
        return "The colours are saved."

    def _hyprland(self, wallpaper: str) -> str:
        colours = palette.palette_of(wallpaper)
        hyprland.set_borders(colours[0], palette.pick(colours, "secondary"))
        return f"The borders match the wallpaper ({colours[0]})."

    def _openrgb(self, wallpaper: str) -> str:
        colour = palette.pick(
            palette.palette_of(wallpaper), str(self._setting("openrgb_color_source", "dominant"))
        )
        count = openrgb.set_color_from_hex(colour)
        return f"{count} {'device has' if count == 1 else 'devices have'} the colour {colour}."

    def _matugen(self, wallpaper: str) -> str:
        return matugen.apply_matugen(_picture(wallpaper))

    def _pywal(self, wallpaper: str) -> str:
        palette.apply_pywal(_picture(wallpaper))
        return "The terminals match the wallpaper."
