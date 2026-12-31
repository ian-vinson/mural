# mural/gui/icon.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Mural's icon, which comes with Mural, so it's also there if nothing was installed."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtGui import QIcon

_FOLDER = Path(__file__).parents[1] / "icons/hicolor"


def app_icon() -> QIcon:
    icon = QIcon()
    for file in sorted(_FOLDER.glob("*/apps/mural.png")):
        icon.addFile(str(file))
    return icon


def desktop_name() -> str:
    """The name of the .desktop file, by which the desktop finds the icon for the window."""
    return os.environ.get("FLATPAK_ID") or "mural"
