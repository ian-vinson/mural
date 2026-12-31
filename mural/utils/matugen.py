# mural/utils/matugen.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Matugen: Material You colours for the programs in its own settings."""

from __future__ import annotations

import os
from pathlib import Path

from mural.utils.palette import still
from mural.utils.tools import ToolError, find, run

NO_TEMPLATES = "matugen has no templates yet, so nothing changed. Add some in ~/.config/matugen/config.toml."


def has_config() -> bool:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return (base / "matugen" / "config.toml").exists()


def apply_matugen(picture: Path) -> str:
    """Make a colour scheme from a picture. Returns what happened."""
    matugen = find("matugen")
    if matugen is None:
        raise ToolError("matugen isn't installed.")
    if not has_config():
        raise ToolError(NO_TEMPLATES)
    command = [matugen, "image", str(still(picture))]
    try:
        # Since version 4 it asks which colour to use, but there is nobody to answer.
        run([*command, "--source-color-index", "0"], timeout=15)
    except ToolError as exc:
        if "--source-color-index" not in str(exc):
            raise
        run(command, timeout=15)  # before version 4
    return "matugen wrote its templates."
