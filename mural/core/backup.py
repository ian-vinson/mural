# mural/core/backup.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Everything one has set up in Mural, in one file, and back again.

A backup has the contents of the files in :func:`_places`, but no wallpapers, and none of the passwords and keys that
were typed into the options of wallpapers. Restoring changes all of these files or none.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from mural import __version__, config
from mural.backend import steam
from mural.core import automation, library, monitor_manager, options, playlist, profiles, smart
from mural.core.creations import FOLDER as creations_folder
from mural.utils.properties import parse_properties, read_project
from mural.utils.workshop import APP_ID

logger = logging.getLogger(__name__)

ENDING = ".mural-backup"
FORMAT = "mural-backup"
VERSION = 1
BEFORE_FOLDER = Path("~/.local/share/mural/backups").expanduser()
CREATIONS_FOLDER = creations_folder
_LARGEST = 50_000_000

_SECRET = re.compile(r"api.?key|token|passw|secret|credential|\bkey\b|appid", re.IGNORECASE)
_SECRET_IN_LINK = re.compile(r"[?&](?:api_?key|key|token|access_token|appid|password)=|://[^/\s]+:[^/\s]+@", re.IGNORECASE)
_WORKSHOP = re.compile(rf"/workshop/content/{APP_ID}/(\d+)(/.*)?$")


class BackupError(Exception):
    """Why something couldn't be saved or restored, in words for the user."""


@dataclass
class Backup:
    """What is in a backup."""

    files: dict[str, Any]
    created: str = ""
    creations: list[str] = field(default_factory=list)
    # Passwords and keys that were left out: the wallpaper and the option
    left_out: list[tuple[str, str]] = field(default_factory=list)


# --- the files -------------------------------------------------------------------


def _is_playlists(data: Any) -> bool:
    return _all(data, lambda one: isinstance(one.get("id"), str) and isinstance(one.get("name"), str)
                and _all_text(one.get("wallpaper_paths", [])) and _all_text(one.get("monitor_assignments", []))
                and isinstance(one.get("item_durations", []), list) and playlist.Playlist.from_dict(one) is not None)


def _is_words(data: Any) -> bool:
    return isinstance(data, dict) and data.get("version") == smart.VERSION and isinstance(data.get("items"), dict) and all(
        isinstance(one, dict) and _all_text(one.get("added", [])) and _all_text(one.get("removed", []))
        for one in data["items"].values())


def _is_profiles(data: Any) -> bool:
    return _all(data, lambda one: isinstance(one.get("id"), str) and isinstance(one.get("name"), str)
                and _is_text_to_text(one.get("assignments", {})) and _is_text_to_text(one.get("scaling", {})))


def _is_monitors(data: Any) -> bool:
    return isinstance(data, dict) and _all(list(data.values()), lambda one: isinstance(one.get("wallpaper", ""), str))


def _is_settings(data: Any) -> bool:
    usual = config._DEFAULTS
    return isinstance(data, dict) and all(
        key not in usual or type(value) is type(usual[key]) or (isinstance(usual[key], float) and type(value) is int)
        for key, value in data.items()
    )


def _is_library(data: Any) -> bool:
    return (_has_version(data, library.VERSION) and _is_text_to_text(data.get("ratings", {}))
            and all(_all_text(data.get(key, [])) for key in ("favourites", "hidden_ratings", "folders")))


def _is_options(data: Any) -> bool:
    return (_has_version(data, options.VERSION) and isinstance(data.get("wallpapers"), dict)
            and all(isinstance(entry, dict) for entry in data["wallpapers"].values()))


def _is_automation(data: Any) -> bool:
    return (_has_version(data, automation.VERSION) and isinstance(data.get("rules"), list)
            and len(automation._rules(data["rules"])) == len(data["rules"]))


def _all(data: Any, good: Callable[[dict], bool]) -> bool:
    return isinstance(data, list) and all(isinstance(one, dict) and good(one) for one in data)


def _all_text(data: Any) -> bool:
    return isinstance(data, list) and all(isinstance(one, str) for one in data)


def _is_text_to_text(data: Any) -> bool:
    return isinstance(data, dict) and all(isinstance(value, str) for value in data.values())


def _has_version(data: Any, version: int) -> bool:
    return isinstance(data, dict) and data.get("version") == version


@dataclass(frozen=True)
class _Part:
    title: str
    file: Path
    is_good: Callable[[Any], bool]
    empty: Any


def _parts() -> dict[str, _Part]:
    return {
        "settings": _Part("Settings", config.SETTINGS_FILE, _is_settings, {}),
        "monitors": _Part("Monitors", monitor_manager._MONITORS_JSON, _is_monitors, {}),
        "playlists": _Part("Playlists", playlist.PLAYLISTS_FILE, _is_playlists, []),
        "library": _Part("Favourites, age ratings and folders", library.LIBRARY_FILE, _is_library,
                         {"version": library.VERSION}),
        "options": _Part("Wallpaper options and presets", options.OPTIONS_FILE, _is_options,
                         {"version": options.VERSION, "wallpapers": {}}),
        "profiles": _Part("Profiles", profiles.PROFILES_FILE, _is_profiles, []),
        "automation": _Part("Automation", automation.AUTOMATION_FILE, _is_automation,
                            {"version": automation.VERSION, "rules": [], "done": {}}),
        "words": _Part("Words for smart playlists", smart.WORDS_FILE, _is_words, {"version": smart.VERSION, "items": {}}),
    }


# --- making one ------------------------------------------------------------------


def current(keep_damaged: bool = False) -> Backup:
    """Everything as it is now.

    Args:
        keep_damaged: Put a damaged file aside and go on without it, instead of raising :class:`BackupError`.
    """
    options.is_customised("")  # brings the options of an old Mural into today's file
    files: dict[str, Any] = {}
    for name, part in _parts().items():
        try:
            data = json.loads(part.file.read_text(encoding="utf-8"))
            if not part.is_good(data):
                raise ValueError("it has something else in it than expected")
        except FileNotFoundError:
            data = part.empty
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            if not keep_damaged:
                raise BackupError(f"{part.file} can't be read, so nothing was saved: {exc}") from exc
            _put_aside(part.file)
            data = part.empty
        files[name] = data
    left_out = _take_out_secrets(files["options"])
    return Backup(files, datetime.now().isoformat(timespec="seconds"), creations(), left_out)


def _put_aside(file: Path) -> None:
    try:
        BEFORE_FOLDER.mkdir(parents=True, exist_ok=True)
        (BEFORE_FOLDER / f"{file.stem}-{_stamp()}.damaged").write_bytes(file.read_bytes())
    except OSError as exc:
        raise BackupError(f"{file} is damaged, and it couldn't be copied: {exc}") from exc


def _stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d-%H%M%S-%f")


def creations() -> list[str]:
    """The names of the wallpapers that were made with Mural. They aren't in a backup."""
    found = []
    for file in CREATIONS_FOLDER.glob("*/mural.json"):
        try:
            found.append(str(json.loads(file.read_text(encoding="utf-8")).get("name") or file.parent.name))
        except (OSError, ValueError, AttributeError):
            found.append(file.parent.name)
    return sorted(found, key=str.casefold)


def write(target: Path, backup: Backup) -> None:
    """Save *backup* as *target*."""
    contents = {"files": backup.files, "creations": backup.creations, "left_out": backup.left_out,
                "home": str(Path.home())}
    data = {"format": FORMAT, "version": VERSION, "mural": __version__, "created": backup.created,
            "check": _check(contents), **contents}
    try:
        _write_all({target: data})
    except OSError as exc:
        raise BackupError(f"The backup couldn't be saved: {exc}") from exc


def _check(contents: dict[str, Any]) -> str:
    text = json.dumps(contents, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _write_all(files: dict[Path, Any]) -> None:
    """Write all *files* or none. Only their owner can read them."""
    ready: dict[Path, str] = {}
    before: dict[Path, bytes | None] = {}
    try:
        for file, data in files.items():
            file.parent.mkdir(parents=True, exist_ok=True)
            handle, ready[file] = tempfile.mkstemp(dir=file.parent, prefix=file.name)
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(data, out, indent=2, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
        for file, name in ready.items():
            old = file.read_bytes() if file.exists() else None
            os.replace(name, file)
            before[file] = old
    except BaseException:
        for file, old in before.items():
            with contextlib.suppress(OSError):
                file.unlink() if old is None else file.write_bytes(old)
        raise
    finally:
        for name in ready.values():
            with contextlib.suppress(OSError):
                os.unlink(name)


# --- passwords and keys ------------------------------------------------------------


def _chosen_properties(data: Any) -> Iterator[tuple[str, tuple[str, ...], dict[str, str]]]:
    """Each wallpaper in *data*, a monitor or preset of it, and what was chosen there for its author's options."""
    for wallpaper, entry in data["wallpapers"].items():
        for kind in ("monitors", "presets"):
            for name, chosen in (entry.get(kind) or {}).items():
                if isinstance(chosen, dict) and isinstance(chosen.get("properties"), dict):
                    yield wallpaper, (kind, name), chosen["properties"]
        shared = entry.get("shared")
        if isinstance(shared, dict) and isinstance(shared.get("properties"), dict):
            yield wallpaper, ("shared",), shared["properties"]


def _secrets(wallpaper: str, properties: dict[str, str]) -> list[str]:
    try:
        typed = {option.key: option.label for option in parse_properties(wallpaper) if option.type == "textinput"}
    except Exception:  # whatever is in there, it must not stop a backup
        logger.exception("Can't read the options of %s", wallpaper)
        typed = {}
    return [key for key, value in properties.items() if value and (
        _SECRET.search(key.replace("_", " ")) or _SECRET.search(typed.get(key, "")) or _SECRET_IN_LINK.search(str(value))
    )]


def _take_out_secrets(data: Any) -> list[tuple[str, str]]:
    left_out = {}
    for wallpaper, _where, properties in _chosen_properties(data):
        for key in _secrets(wallpaper, properties):
            del properties[key]
            left_out[(title_of(wallpaper), key)] = None
    return list(left_out)


def _keep_secrets(new: Any, now: Any) -> None:
    """A backup doesn't have them, but that's no reason to lose those that are here."""
    here = {(wallpaper, where): properties for wallpaper, where, properties in _chosen_properties(now)}
    for wallpaper, where, properties in _chosen_properties(new):
        mine = here.get((wallpaper, where), {})
        properties.update({key: mine[key] for key in _secrets(wallpaper, mine) if key not in properties})


# --- reading one -------------------------------------------------------------------


def read(source: Path) -> Backup:
    """The backup in *source*, with its paths changed to those on this PC. Raises :class:`BackupError`."""
    try:
        if source.stat().st_size > _LARGEST:
            raise BackupError("This file is too large for a backup of Mural.")
        data = json.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise BackupError(f"This file can't be read: {exc}") from exc
    except (ValueError, RecursionError) as exc:
        raise BackupError("This file is damaged, or no backup of Mural.") from exc
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise BackupError("This file is no backup of Mural.")
    if data.get("version") != VERSION:
        raise BackupError("This backup is from a newer Mural. Update Mural to restore it.")
    contents = {key: data.get(key) for key in ("files", "creations", "left_out", "home")}
    files, parts = contents["files"], _parts()
    if data.get("check") != _check(contents) or not isinstance(files, dict) or set(files) | {"words"} != set(parts):
        raise BackupError("This backup is damaged. Something in it was changed or is missing.")
    files.setdefault("words", parts["words"].empty)  # older ones don't have it
    move = _mover(str(contents["home"] or ""))
    moved = {name: _moved(files[name], move) for name in parts}
    for name, part in parts.items():
        try:
            good = part.is_good(moved[name])
        except (TypeError, ValueError, KeyError, AttributeError):
            good = False
        if not good:
            raise BackupError(f"This backup is damaged. This can't be used: {part.title}.")
    # Another PC has its engine elsewhere, and a file mustn't choose a program to run.
    moved["settings"].pop("engine_path", None)
    names = [name for name in contents["creations"] or [] if isinstance(name, str)]
    left_out = [(str(one[0]), str(one[1])) for one in contents["left_out"] or [] if isinstance(one, list) and len(one) == 2]
    return Backup(moved, str(data.get("created") or ""), names, left_out)


def _mover(old_home: str) -> Callable[[str], str]:
    """Finds out where a file of another PC is here."""
    home, workshops = str(Path.home()), steam.workshop_folders()

    def move(path: str) -> str:
        if old_home.startswith("/") and old_home != "/" and path.startswith(f"{old_home}/"):
            path = home + path[len(old_home):]
        found = _WORKSHOP.search(path)
        if found and not os.path.exists(path):
            for folder in workshops:
                if (folder / found[1]).exists():
                    return f"{folder / found[1]}{found[2] or ''}"
        return path

    return move


def _moved(data: Any, move: Callable[[str], str]) -> Any:
    if isinstance(data, dict):
        return {_moved(key, move): _moved(value, move) for key, value in data.items()}
    if isinstance(data, list):
        return [_moved(value, move) for value in data]
    if isinstance(data, str):
        if data.startswith("/"):
            return move(data)
        if data.startswith("open:/"):
            return f"open:{move(data[5:])}"
    return data


# --- restoring ---------------------------------------------------------------------


def restore(backup: Backup) -> Path:
    """Use what is in *backup* from now on. Returns the file with everything as it was before."""
    before = current(keep_damaged=True)
    saved = BEFORE_FOLDER / f"before-restoring-{_stamp()}{ENDING}"
    write(saved, before)
    files, parts = dict(backup.files), _parts()
    now = _now_with_secrets()
    _keep_secrets(files["options"], now)
    files["settings"] = {**files["settings"], "engine_path": before.files["settings"].get("engine_path", "")}
    try:
        _write_all({part.file: files[name] for name, part in parts.items()})
    except OSError as exc:
        raise BackupError(f"Nothing was changed, because this failed: {exc}") from exc
    return saved


def _now_with_secrets() -> Any:
    part = _parts()["options"]
    try:
        data = json.loads(part.file.read_text(encoding="utf-8"))
        return data if part.is_good(data) else part.empty
    except (OSError, ValueError):
        return part.empty


# --- what would change -------------------------------------------------------------


@dataclass
class Change:
    """What restoring changes in one part."""

    title: str
    lines: list[str]


def title_of(path: str) -> str:
    return str(read_project(path).get("title") or Path(path).stem) if path else "nothing"


def compare(backup: Backup) -> list[Change]:
    """What restoring *backup* would change. Empty if it's all the same."""
    now = current(keep_damaged=True).files
    changes = []
    for name, part in _parts().items():
        lines = _LINES[name](now[name], backup.files[name])
        if lines:
            changes.append(Change(part.title, lines))
    return changes


def missing(backup: Backup) -> list[str]:
    """The wallpapers in *backup* that aren't on this PC."""
    files = backup.files
    paths = [path for one in files["playlists"] for path in one.get("wallpaper_paths", [])]
    paths += [path for one in files["profiles"] for path in one.get("assignments", {}).values()]
    paths += [one.get("wallpaper", "") for one in files["monitors"].values()]
    paths += files["library"].get("favourites", [])
    paths += [rule.get("target", "") for rule in files["automation"]["rules"] if rule.get("then") == "wallpaper"]
    return [path for path in dict.fromkeys(paths) if path and not os.path.exists(path)]


def _count(number: int, one: str) -> str:
    return f"{number} {one}{'' if number == 1 else 's'}"


def _differing(now: dict, new: dict) -> list[str]:
    return [key for key in {**now, **new} if now.get(key) != new.get(key)]


def _said(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    text = str(value)
    return (text if len(text) <= 40 else f"{text[:40]}…") if isinstance(value, (int, float, str)) and text else "…"


def _of_settings(now: Any, new: Any) -> list[str]:
    now, new = ({**config._DEFAULTS, **each} for each in (now, new))
    return [f"{key.replace('_', ' ').capitalize()}: {_said(now.get(key))} → {_said(new.get(key))}"
            for key in sorted(_differing(now, new)) if key != "engine_path"]


def _of_monitors(now: Any, new: Any) -> list[str]:
    def shown(data: Any, monitor: str) -> str:
        entry = data.get(monitor, {})
        return title_of(entry.get("wallpaper", "")) + ("" if entry.get("enabled", True) else " (turned off)")

    return [f"{monitor}: {shown(now, monitor)} → {shown(new, monitor)}" for monitor in sorted(_differing(now, new))]


def _of_named(now: Any, new: Any) -> list[str]:
    old, other = ({one["id"]: one for one in each} for each in (now, new))
    ignored = {"current_index"}
    lines = []
    for key in {**old, **other}:
        if key not in other:
            lines.append(f"“{old[key]['name']}” is removed")
        elif key not in old:
            lines.append(f"“{other[key]['name']}” is added")
        elif set(_differing(old[key], other[key])) - ignored:
            lines.append(f"“{old[key]['name']}” changes")
    return lines


def _of_library(now: Any, new: Any) -> list[str]:
    lines = []
    for key, title in (("favourites", "Favourites"), ("folders", "Folders")):
        old, other = (set(each.get(key, [])) for each in (now, new))
        if old != other:
            lines.append(f"{title}: {len(other - old)} added, {len(old - other)} removed")
    changed = len(_differing(now.get("ratings", {}), new.get("ratings", {})))
    if changed:
        lines.append(f"Your age rating of {_count(changed, 'wallpaper')} changes")
    old, other = (sorted(each.get("hidden_ratings", [])) for each in (now, new))
    if old != other:
        lines.append(f"Hidden age ratings: {', '.join(old) or 'none'} → {', '.join(other) or 'none'}")
    if now.get("sort", "newest") != new.get("sort", "newest"):
        lines.append("The order of the library changes")
    return lines


def _of_options(now: Any, new: Any) -> list[str]:
    names = [title_of(path) for path in _differing(now["wallpapers"], new["wallpapers"])]
    if not names:
        return []
    some = ", ".join(sorted(names, key=str.casefold)[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
    return [f"The options of {_count(len(names), 'wallpaper')} change: {some}"]


def _of_automation(now: Any, new: Any) -> list[str]:
    old, other = ({rule.get("id"): rule for rule in each["rules"]} for each in (now, new))
    if old == other:
        return []
    return [f"{_count(len(old), 'rule')} → {_count(len(other), 'rule')}"]


def _of_words(now: Any, new: Any) -> list[str]:
    names = _differing(now["items"], new["items"])
    return [f"The words of {_count(len(names), 'theme')} change: {', '.join(sorted(names))}"] if names else []


_LINES: dict[str, Callable[[Any, Any], list[str]]] = {
    "settings": _of_settings, "monitors": _of_monitors, "playlists": _of_named, "library": _of_library,
    "options": _of_options, "profiles": _of_named, "automation": _of_automation, "words": _of_words,
}
