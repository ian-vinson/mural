# mural/core/playlist.py
#
# Mural — Animated Wallpaper Platform for Linux
# Copyright (C) 2024  Mural Contributors
# GPL v3 — see LICENSE

"""Playlist data model and persistence.

Playlists are persisted to ~/.config/mural/playlists.json as a JSON array.
Each playlist has explicit monitor_assignments so the rotation timer does not
depend on monitor auto-detection succeeding.
"""

from __future__ import annotations

import json
import logging
import random
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from mural.backend import transitions
from mural.utils.workshop import wallpaper_key

logger = logging.getLogger(__name__)

PLAYLISTS_FILE = Path("~/.config/mural/playlists.json").expanduser()

Hidden = Callable[[str], bool]


def _nothing(_path: str) -> bool:
    return False


@dataclass
class Smart:
    """What a smart playlist looks for, see :mod:`mural.core.smart`.

    Attributes:
        typed: What the user typed, for example "Car".
        joins: Whether new wallpapers that match join by themselves.
        added: Wallpapers the user put in although they don't match.
        removed: Wallpapers the user doesn't want in it.
    """

    typed: str
    joins: bool = True
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"typed": self.typed, "joins": self.joins, "added": self.added, "removed": self.removed}

    @classmethod
    def from_dict(cls, d: object) -> "Smart | None":
        if not isinstance(d, dict) or not isinstance(d.get("typed"), str) or not d["typed"].strip():
            return None
        added, removed = (
            [path for path in d.get(key) or [] if isinstance(path, str)] for key in ("added", "removed"))
        return cls(d["typed"], bool(d.get("joins", True)), added, removed)

    def remember(self, paths: Iterable[str], wanted: bool) -> None:
        """The user put *paths* in, or took them out."""
        keys = {wallpaper_key(path): path for path in paths}
        for listed in (self.added, self.removed):
            listed[:] = [path for path in listed if wallpaper_key(path) not in keys]
        (self.added if wanted else self.removed).extend(keys.values())


@dataclass
class Playlist:
    """A single named playlist.

    Attributes:
        id: UUID string; stable identifier used in D-Bus calls.
        name: Human-readable display name.
        wallpaper_paths: Ordered list of wallpaper directory paths.
        shuffle: When True, picks randomly instead of advancing in order.
        loop: When True, wraps around at the end (currently always True).
        interval_minutes: Rotation interval override; 0 = use global setting.
        monitor_assignments: Monitor output names this playlist controls.
        current_index: Index of the last-shown wallpaper (0-based).
        transition: How the wallpapers change, empty for the one in the settings.
        transition_ms: How long that takes, if it has its own.
        smart: What a smart playlist looks for. ``None`` for a normal one.
    """

    id: str
    name: str
    wallpaper_paths: list[str] = field(default_factory=list)
    item_durations: list[int] = field(default_factory=list)   # per-item minutes; 0=playlist default
    shuffle: bool = False
    loop: bool = True
    interval_minutes: int = 0
    monitor_assignments: list[str] = field(default_factory=list)
    current_index: int = 0
    transition: str = transitions.AS_IN_SETTINGS
    transition_ms: int = transitions.DEFAULT_MS
    smart: Smart | None = None

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(self) -> dict:
        self._sync_durations()
        return {
            "id": self.id,
            "name": self.name,
            "wallpaper_paths": self.wallpaper_paths,
            "item_durations": self.item_durations,
            "shuffle": self.shuffle,
            "loop": self.loop,
            "interval_minutes": self.interval_minutes,
            "monitor_assignments": self.monitor_assignments,
            "current_index": self.current_index,
            "transition": self.transition,
            "transition_ms": self.transition_ms,
            **({"smart": self.smart.to_dict()} if self.smart else {}),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Playlist":
        paths = d.get("wallpaper_paths", [])
        raw_durs = d.get("item_durations", [])
        # Ensure durations list matches paths length.
        durs = list(raw_durs[:len(paths)])
        durs.extend([0] * (len(paths) - len(durs)))
        return cls(
            id=d.get("id", str(uuid.uuid4())),
            name=d.get("name", "Untitled"),
            wallpaper_paths=paths,
            item_durations=durs,
            shuffle=bool(d.get("shuffle", False)),
            loop=bool(d.get("loop", True)),
            interval_minutes=int(d.get("interval_minutes", 0)),
            monitor_assignments=d.get("monitor_assignments", []),
            current_index=int(d.get("current_index", 0)),
            transition=d["transition"] if transitions.is_known(d.get("transition")) else transitions.AS_IN_SETTINGS,
            transition_ms=transitions.limited(d.get("transition_ms", transitions.DEFAULT_MS)),
            smart=Smart.from_dict(d.get("smart")),
        )

    # ------------------------------------------------------------------
    # Rotation
    # ------------------------------------------------------------------

    def _sync_durations(self) -> None:
        """Pad or trim item_durations so it matches wallpaper_paths length."""
        n = len(self.wallpaper_paths)
        if len(self.item_durations) < n:
            self.item_durations.extend([0] * (n - len(self.item_durations)))
        elif len(self.item_durations) > n:
            self.item_durations = self.item_durations[:n]

    def next_item(self, hidden: Hidden = _nothing) -> tuple[str | None, int]:
        """Advance and return ``(path, duration_minutes)``.

        ``duration_minutes`` is the per-item override (0 = use playlist/global default).
        Leaves out what no longer exists on disk, and what is *hidden*.
        """
        self._sync_durations()
        valid = [
            (p, self.item_durations[i])
            for i, p in enumerate(self.wallpaper_paths)
            if Path(p).exists() and not hidden(p)
        ]
        if not valid:
            return None, 0
        if self.shuffle:
            return random.choice(valid)
        self.current_index = (self.current_index + 1) % len(valid)
        return valid[self.current_index]

    def current_wallpaper(self, hidden: Hidden = _nothing) -> str | None:
        """The wallpaper shown last, or at first, without going on."""
        valid = [p for p in self.wallpaper_paths if Path(p).exists() and not hidden(p)]
        return valid[self.current_index % len(valid)] if valid else None

    def replace(self, paths: Iterable[str]) -> None:
        """Have these wallpapers instead. Those that stay keep their durations, and it goes on where it was."""
        self._sync_durations()
        durations = dict(zip(self.wallpaper_paths, self.item_durations, strict=True))
        at = self.wallpaper_paths[self.current_index] if self.current_index < len(self.wallpaper_paths) else ""
        self.wallpaper_paths = list(dict.fromkeys(paths))
        self.item_durations = [durations.get(path, 0) for path in self.wallpaper_paths]
        self.current_index = self.wallpaper_paths.index(at) if at in self.wallpaper_paths else 0

    def next_wallpaper(self) -> str | None:
        """Advance and return the next valid wallpaper path (ignores per-item duration)."""
        path, _ = self.next_item()
        return path

    def status_dict(self) -> dict:
        """Return a compact status dict for GetPlaylistStatus JSON output."""
        valid_count = sum(1 for p in self.wallpaper_paths if Path(p).exists())
        return {
            "id": self.id,
            "name": self.name,
            "monitors": list(self.monitor_assignments),
            "shuffle": self.shuffle,
            "interval_minutes": self.interval_minutes,
            "current_index": self.current_index,
            "total": valid_count,
        }


# ---------------------------------------------------------------------------
# PlaylistStore
# ---------------------------------------------------------------------------

class PlaylistStore:
    """Manages all playlists in memory and persists to ``playlists.json``."""

    def __init__(self) -> None:
        self._playlists: dict[str, Playlist] = {}

    def load(self) -> None:
        """Load playlists from disk; silently ignores missing file."""
        if not PLAYLISTS_FILE.exists():
            return
        try:
            raw = json.loads(PLAYLISTS_FILE.read_text(encoding="utf-8"))
            self._playlists = {p.id: p for p in (Playlist.from_dict(d) for d in raw)}
            logger.debug("Loaded %d playlist(s) from disk", len(self._playlists))
        except Exception as exc:
            logger.warning("Could not load playlists.json: %s", exc)

    def save(self) -> None:
        """Persist all playlists to disk."""
        PLAYLISTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        try:
            PLAYLISTS_FILE.write_text(
                json.dumps([p.to_dict() for p in self._playlists.values()],
                           indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.error("Could not save playlists.json: %s", exc)

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def create(self, name: str) -> Playlist:
        pl = Playlist(id=str(uuid.uuid4()), name=name)
        self._playlists[pl.id] = pl
        self.save()
        return pl

    def delete(self, playlist_id: str) -> bool:
        if playlist_id not in self._playlists:
            return False
        del self._playlists[playlist_id]
        self.save()
        return True

    def get(self, playlist_id: str) -> Playlist | None:
        return self._playlists.get(playlist_id)

    def all(self) -> list[Playlist]:
        return list(self._playlists.values())

    def find_monitor_owner(self, monitor: str) -> Playlist | None:
        """Return the playlist that currently owns *monitor*, or ``None``."""
        for pl in self._playlists.values():
            if monitor in pl.monitor_assignments:
                return pl
        return None
