# mural/backend/transitions.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""How one wallpaper goes away and the next one appears.

The engine draws them, this decides which one it is.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from typing import Any

# The names the engine knows, in the order of Wallpaper Engine's playlist settings.
EFFECTS = (
    "fade", "fade-to-black", "mosaic", "diffuse", "horizontal-slide", "vertical-slide",
    "horizontal-fade", "vertical-fade", "clouds", "burnt-paper", "circular", "zipper", "door",
    "lines", "zoom", "drip", "pixelate", "bricks", "paint", "twister", "black-hole", "crt",
    "radial-wipe", "glass-shatter", "bullets", "ice", "boilover",
)
NONE = "none"
RANDOM = "random"
# Of a playlist that doesn't have its own.
AS_IN_SETTINGS = ""

DEFAULT_MS = 1500
SHORTEST_MS, LONGEST_MS = 100, 3000


def label(effect: str) -> str:
    """The name of *effect* for people to read."""
    return "CRT" if effect == "crt" else effect.replace("-", " ").capitalize()


def is_known(effect: Any) -> bool:
    """Whether *effect* can be chosen, for a playlist too."""
    return effect in (AS_IN_SETTINGS, NONE, RANDOM, *EFFECTS)


def in_settings(settings: Mapping[str, Any]) -> tuple[str, int, list[str]]:
    """Effect, milliseconds and what random picks from, with defaults for what's missing."""
    # whoever turned the old fade off doesn't want this either
    usual = "fade" if settings.get("fade_transition", True) else NONE
    effect = settings.get("transition", usual)
    pool = settings.get("transition_pool", [])
    return (
        effect if effect and is_known(effect) else usual,
        limited(settings.get("transition_ms", DEFAULT_MS)),
        [name for name in pool if name in EFFECTS] if isinstance(pool, list) else [],
    )


def limited(milliseconds: Any) -> int:
    """*milliseconds* moved into the possible range."""
    try:
        return min(max(int(milliseconds), SHORTEST_MS), LONGEST_MS)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_MS


def pick(effect: str, milliseconds: int, pool: Sequence[str], able: Sequence[str]) -> dict[str, Any] | None:
    """What to ask the engine for.

    Args:
        effect: The chosen one, may be random or none.
        pool: What random picks from. Empty for everything.
        able: The effects the engine has.

    Returns:
        ``None`` if the new wallpaper is there at once.
    """
    if effect == RANDOM:
        possible = [name for name in able if name in (pool or EFFECTS)]
        effect = random.choice(possible) if possible else NONE
    return {"effect": effect, "duration": milliseconds} if effect in able else None
