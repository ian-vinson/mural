# mural/core/pausing.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Why the wallpapers stand still, in words."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from typing import Any

# What only the user can end, and always can
BY_USER = {"manual", "stopped"}
# The engine is closed and not only paused
_STOPPING = {"stopped", "sleep", "vram"}

# In this order; {} is the name of an app
_WORDS = {
    "manual": ("you paused it", ""),
    "stopped": ("you stopped it", ""),
    "fullscreen": ("fullscreen app", "fullscreen app ({})"),
    "maximize": ("a window is maximized", ""),
    "focus": ("another window is in use", ""),
    "app": ("an app from your list is running", "{} is running"),
    "rule": ("one of your rules", "your rule for {}"),
    "battery": ("on battery", ""),
    "vram": ("graphics memory is low", ""),
    "sleep": ("the PC is asleep", ""),
}


def reasons_in(status: Mapping[str, Any]) -> list[str]:
    """The reasons in the *status* of Mural's helper, in words. Empty if nothing is paused."""
    if not status.get("paused"):
        return []
    known: dict[str, str] = json.loads(status.get("pause", "{}"))
    said = []
    for reason, (plain, with_app) in _WORDS.items():
        if reason in known:
            app = known[reason]
            if reason == "fullscreen" and is_game(app):
                said.append("fullscreen game")
            else:
                said.append(with_app.format(app) if app and with_app else plain)
    return said


def is_game(app: str) -> bool:
    return app.lower().startswith("steam_app_") or app.lower() == "gamescope"


def sentence(status: Mapping[str, Any]) -> str:
    """For example "Paused: fullscreen game, on battery", or an empty text if nothing is paused."""
    if not status.get("paused"):
        return ""
    # A helper from before an update doesn't tell the reasons.
    stopped = status.get("stopped_by_user") or _STOPPING & set(json.loads(status.get("pause", "{}")))
    return ": ".join(filter(None, ("Stopped" if stopped else "Paused", ", ".join(reasons_in(status)))))


def user_can_resume(reasons: Collection[str]) -> bool:
    """Whether they move again if the user wants it, because nothing else holds them."""
    return bool(reasons) and set(reasons) <= BY_USER


def can_resume(status: Mapping[str, Any]) -> bool:
    return bool(status.get("paused")) and user_can_resume(json.loads(status.get("pause", "{}")))
