# mural/core/options.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What somebody chose for a wallpaper, separately for every monitor.

``~/.config/mural/wallpaper_options.json``::

    {"version": 1,
     "wallpapers": {"/path/of/wallpaper": {
         "shared": {"display": {...}, "properties": {...}},
         "monitors": {"DP-3": {"display": {...}, "properties": {...}}}}}}

A monitor without an entry uses ``shared``. ``display`` has the names and units
of the engine's display settings (``docs/CONTROL_SOCKET.md`` there), and
``properties`` those of the wallpaper's author, as text. Only what differs from
the default is saved. ``shortcuts``, if there, is what clicks on its places for
shortcuts open.

The app writes the file and the service reads it, so it's replaced in one step.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

OPTIONS_FILE = Path("~/.config/mural/wallpaper_options.json").expanduser()
VERSION = 1

# Until version 0.2 there was one entry per wallpaper for all monitors.
_OLD_FILE = Path("~/.config/mural/wallpaper_properties.json").expanduser()
_MONITORS_FILE = Path("~/.config/mural/monitors.json").expanduser()


@dataclass
class WallpaperOptions:
    """Everything chosen for one wallpaper on one monitor."""

    display: dict[str, Any] = field(default_factory=dict)
    properties: dict[str, str] = field(default_factory=dict)
    # What its shortcuts open, see mural/core/shortcuts.py. The wallpaper never learns it.
    shortcuts: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_json(cls, data: Any) -> WallpaperOptions:
        """Read an entry, leaving out whatever makes no sense."""
        if not isinstance(data, dict):
            return cls()
        display, properties, shortcuts = map(data.get, ("display", "properties", "shortcuts"))
        return cls(
            dict(display) if isinstance(display, dict) else {},
            {str(k): str(v) for k, v in properties.items()} if isinstance(properties, dict) else {},
            {str(k): str(v) for k, v in shortcuts.items()} if isinstance(shortcuts, dict) else {},
        )

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"display": self.display, "properties": self.properties}
        return {**data, "shortcuts": self.shortcuts} if self.shortcuts else data


def _key(wallpaper: str) -> str:
    # The same folder can be reached through ~/.steam and ~/.local/share/Steam.
    return os.path.realpath(wallpaper)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.error("Can't read %s: %s", path, exc)
        return None


# State of the file, and what was in it.
_cache: tuple[tuple, Any] | None = None


def _read(for_writing: bool = False) -> dict[str, Any]:
    if not OPTIONS_FILE.exists():
        return _migrate()
    global _cache
    # The library asks for every wallpaper, and the file rarely changes.
    try:
        now = OPTIONS_FILE.stat()
    except OSError:
        return {}
    state = (str(OPTIONS_FILE), now.st_ino, now.st_mtime_ns, now.st_size)
    if _cache is None or _cache[0] != state:
        _cache = (state, _read_json(OPTIONS_FILE))
    data = copy.deepcopy(_cache[1]) if for_writing else _cache[1]
    wallpapers = data.get("wallpapers") if isinstance(data, dict) else None
    return wallpapers if isinstance(wallpapers, dict) else {}


def _write(wallpapers: dict[str, Any]) -> None:
    OPTIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    if OPTIONS_FILE.exists():
        data = _read_json(OPTIONS_FILE)
        if not isinstance(data, dict) or data.get("version") != VERSION:
            # Damaged, or from a newer Mural: writing would lose what's in it.
            kept = OPTIONS_FILE.with_suffix(".unreadable.json")
            shutil.copy2(OPTIONS_FILE, kept)
            logger.warning("Kept a copy of %s as %s", OPTIONS_FILE.name, kept.name)
    handle, name = tempfile.mkstemp(dir=OPTIONS_FILE.parent, prefix=OPTIONS_FILE.name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(
                {"version": VERSION, "wallpapers": wallpapers}, file, indent=2, ensure_ascii=False
            )
        os.replace(name, OPTIONS_FILE)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


def load(wallpaper: str, monitor: str = "") -> WallpaperOptions:
    """What was chosen for *wallpaper* on *monitor*."""
    entry = _read().get(_key(wallpaper))
    if not isinstance(entry, dict):
        return WallpaperOptions()
    monitors = entry.get("monitors")
    own = monitors.get(monitor) if isinstance(monitors, dict) else None
    return WallpaperOptions.from_json(own if own is not None else entry.get("shared"))


def save(wallpaper: str, monitor: str, options: WallpaperOptions) -> None:
    """Remember *options* for *wallpaper* on *monitor* only."""
    wallpapers = _read(for_writing=True)
    entry = wallpapers.get(_key(wallpaper))
    if not isinstance(entry, dict):
        entry = wallpapers[_key(wallpaper)] = {}
    if not isinstance(entry.get("monitors"), dict):
        entry["monitors"] = {}
    # An empty entry stays: it means "the defaults", not "the shared ones".
    entry["monitors"][monitor] = options.to_json()
    _write(wallpapers)


def scaling(wallpaper: str, monitor: str) -> str:
    """The scaling chosen for *wallpaper* on *monitor*."""
    return str(load(wallpaper, monitor).display.get("scaling", "default"))


def is_customised(wallpaper: str) -> bool:
    """Whether anything was chosen for *wallpaper* on any monitor."""
    entry = _read().get(_key(wallpaper))
    if not isinstance(entry, dict):
        return False
    monitors = entry.get("monitors")
    entries = [entry.get("shared"), *(monitors.values() if isinstance(monitors, dict) else ())]
    return any(item.display or item.properties or item.shortcuts for item in map(WallpaperOptions.from_json, entries))


def copy_to_monitor(wallpaper: str, source: str, target: str) -> None:
    """Use the options of *wallpaper* on monitor *source* on *target* too."""
    save(wallpaper, target, load(wallpaper, source))


# ---------------------------------------------------------------------------
# The user's own presets
# ---------------------------------------------------------------------------


def presets(wallpaper: str) -> dict[str, WallpaperOptions]:
    """The presets saved for *wallpaper*, sorted by name."""
    entry = _read().get(_key(wallpaper))
    saved = entry.get("presets") if isinstance(entry, dict) else None
    if not isinstance(saved, dict):
        return {}
    return {
        name: WallpaperOptions.from_json(saved[name])
        for name in sorted(saved, key=lambda n: (n.casefold(), n))
    }


def _change_presets(wallpaper: str, change: Callable[[dict[str, Any]], None]) -> None:
    wallpapers = _read(for_writing=True)
    entry = wallpapers.get(_key(wallpaper))
    if not isinstance(entry, dict):
        entry = wallpapers[_key(wallpaper)] = {}
    if not isinstance(entry.get("presets"), dict):
        entry["presets"] = {}
    change(entry["presets"])
    if not entry["presets"]:
        del entry["presets"]
    if not entry:
        del wallpapers[_key(wallpaper)]
    _write(wallpapers)


def save_preset(wallpaper: str, name: str, chosen: WallpaperOptions) -> None:
    """Save *chosen* as *name*, also if there is one with this name."""
    _change_presets(wallpaper, lambda saved: saved.update({name: chosen.to_json()}))


def delete_preset(wallpaper: str, name: str) -> None:
    _change_presets(wallpaper, lambda saved: saved.pop(name, None))


def rename_preset(wallpaper: str, old: str, new: str) -> None:
    """Give *old* the name *new*, in place of one that has it already."""

    def _rename(saved: dict[str, Any]) -> None:
        if old in saved:
            saved[new] = saved.pop(old)

    _change_presets(wallpaper, _rename)


# ---------------------------------------------------------------------------
# From the old file
# ---------------------------------------------------------------------------


def _migrate() -> dict[str, Any]:
    """Take over the old file, once. It stays where it is."""
    old = _read_json(_OLD_FILE)
    wallpapers: dict[str, Any] = {}
    for path, overrides in old.items() if isinstance(old, dict) else ():
        if isinstance(overrides, dict):
            options = _from_old(path, {str(k): str(v) for k, v in overrides.items()})
            wallpapers[_key(path)] = {"shared": options.to_json()}

    # Scaling could also be chosen for a monitor, and counted if the wallpaper had none.
    monitors = _read_json(_MONITORS_FILE)
    for name, assignment in monitors.items() if isinstance(monitors, dict) else ():
        if not isinstance(assignment, dict):
            continue
        scaling, path = assignment.get("scaling", "default"), assignment.get("wallpaper")
        if not path or scaling in ("", "default"):
            continue
        entry = wallpapers.setdefault(_key(path), {"shared": WallpaperOptions().to_json()})
        options = WallpaperOptions.from_json(entry["shared"])
        if "scaling" not in options.display:
            options.display["scaling"] = scaling
            entry.setdefault("monitors", {})[name] = options.to_json()

    if wallpapers:
        _write(wallpapers)
        logger.info("Took over the options of %d wallpapers", len(wallpapers))
    return wallpapers


def _from_old(path: str, overrides: dict[str, str]) -> WallpaperOptions:
    from mural.utils.properties import parse_properties  # noqa: PLC0415

    options = WallpaperOptions()
    scaling = overrides.pop("scaling", "default")
    if scaling not in ("", "default"):
        options.display["scaling"] = scaling
    if overrides.pop("loop_mode", "default") == "no_loop":
        options.display["repeat"] = False
    with contextlib.suppress(ValueError):
        speed = round(float(overrides.pop("speed", "1")) * 100)
        if speed != 100:
            options.display["speed"] = speed

    known = {option.key: option for option in parse_properties(path)}
    for key, value in overrides.items():
        option = known.get(key)
        if option is not None and option.type == "combo":
            # The place in the list was saved, but the engine needs the value.
            try:
                value = option.choices[int(value)][1]
            except (ValueError, IndexError):
                continue
        options.properties[key] = value
    return options
