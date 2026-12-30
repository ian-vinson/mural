# mural/backend/quality.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""How good scenes look, with the settings and levels of Wallpaper Engine."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# What a setting is called in the settings file, and by the engine.
OPTIONS = {
    "antialiasing": "--msaa",
    "texture_resolution": "--texture-resolution",
    "post_processing": "--post-processing",
    "reflections": "--reflections",
}

# The same as the ones of Wallpaper Engine, which also change the frame rate there.
PROFILES = {
    "Low": {
        "antialiasing": "none", "texture_resolution": "full", "post_processing": "disabled", "reflections": "off",
    },
    "Medium": {
        "antialiasing": "none", "texture_resolution": "full", "post_processing": "enabled", "reflections": "on",
    },
    "High": {
        "antialiasing": "x2", "texture_resolution": "full", "post_processing": "enabled", "reflections": "on",
    },
    "Ultra": {
        "antialiasing": "x2", "texture_resolution": "full", "post_processing": "ultra", "reflections": "on",
    },
}

DEFAULTS = PROFILES["Ultra"]


def chosen(settings: Mapping[str, Any]) -> dict[str, str]:
    """The quality settings in *settings*, with the defaults for missing ones."""
    return {name: str(settings.get(name, default)) for name, default in DEFAULTS.items()}


def profile_of(quality: Mapping[str, str]) -> str:
    """The profile with exactly these settings, or an empty text."""
    return next((name for name, values in PROFILES.items() if values == dict(quality)), "")
