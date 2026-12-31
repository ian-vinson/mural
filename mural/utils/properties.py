# mural/utils/properties.py
#
# Mural — Animated Wallpaper Platform for Linux
# Copyright (C) 2024  Mural Contributors
# GPL v3 — see LICENSE

"""The options a wallpaper's author provides in ``project.json``.

Reads every documented type, for every type of wallpaper, and Workshop presets:
those have no wallpaper of their own, only values for the options of another.
What was chosen for them is in :mod:`mural.core.options`.
"""

from __future__ import annotations

import html
import json
import locale
import logging
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from mural.utils import creation

logger = logging.getLogger(__name__)

# The types in project.json, and what they are here. Everything else is text.
_TYPES = {
    "bool": "bool",
    "slider": "slider",
    "integer": "slider",
    "double": "slider",
    "color": "color",
    "combo": "combo",
    "textinput": "textinput",
    "scenetexture": "picture",
    "file": "file",
    "directory": "folder",
    "group": "group",
    "groupend": "groupend",
    "divider": "divider",
    "separator": "divider",
    "image": "image",
    "usershortcut": "shortcut",
}

# Types without a value.
DECORATIONS = frozenset({"text", "group", "groupend", "divider", "image"})


@dataclass
class WallpaperProperty:
    """One option, or a heading, line or picture between them.

    Attributes:
        key: Its name in ``project.json``.
        label: Its name for people. Can be empty for decorations.
        type: A value of ``_TYPES``, or ``"text"``.
        value: The author's value, the way the engine takes it.
        min_val: Smallest value of a slider.
        max_val: Largest value of a slider.
        step: Step of a slider.
        decimals: How many digits after the point make sense for a slider.
        choices: Label and value of everything a combo offers.
        condition: Only show this while the expression is true.
        file_type: ``"video"`` if a file option wants videos.
        image: The file to show, for type ``"image"``.
        numeric: The author wrote a combo's values as numbers.
    """

    key: str
    label: str
    type: str
    value: str = ""
    min_val: float = 0.0
    max_val: float = 1.0
    step: float = 0.1
    decimals: int = 2
    choices: list[tuple[str, str]] = field(default_factory=list)
    condition: str = ""
    file_type: str = ""
    image: str = ""
    numeric: bool = False

    @property
    def has_value(self) -> bool:
        return self.type not in DECORATIONS and self.type != "shortcut"

    def typed(self, value: str) -> Any:
        """*value* the way conditions see it."""
        if self.type == "bool":
            return value.lower() in ("1", "true")
        if self.type == "slider" or self.numeric:
            try:
                return float(value)
            except ValueError:
                return value
        return value


@dataclass
class Project:
    """What to load for a wallpaper, and what its preset changes.

    Attributes:
        path: What the engine loads. For a preset, the wallpaper it belongs to.
        properties: The values of the preset.
        display: Its display settings, in the engine's units.
        missing: Workshop ID of the wallpaper a preset needs, if it isn't installed.
    """

    path: str
    properties: dict[str, str] = field(default_factory=dict)
    display: dict[str, Any] = field(default_factory=dict)
    missing: str = ""


# ---------------------------------------------------------------------------
# Reading project.json
# ---------------------------------------------------------------------------


def read_project(path: str | Path) -> dict[str, Any]:
    """Read the ``project.json`` of a wallpaper folder. Empty if there is none.

    A wallpaper made with Mural says the same in its own format.
    """
    file = Path(path)
    if file.name != "project.json":
        file = file / "project.json"
    try:
        stat = file.stat()
        return _read_project(str(file), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return creation.as_project(file.parent)


@lru_cache(maxsize=64)
def _read_project(file: str, _changed: int, _size: int) -> dict[str, Any]:
    try:
        # Some have a byte order mark, and some have line breaks within text.
        data = json.loads(
            Path(file).read_text(encoding="utf-8-sig", errors="replace"), strict=False
        )
    except (OSError, ValueError) as exc:
        logger.debug("Can't read %s: %s", file, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _base_of(path: str | Path, project: dict[str, Any]) -> tuple[Path | None, str]:
    """The folder of the wallpaper a preset belongs to, and its Workshop ID."""
    needed = str(project.get("dependency") or "")
    if not isinstance(project.get("preset"), dict) or not needed.isdigit():
        return None, ""
    return Path(os.path.realpath(path)).parent / needed, needed


def resolve(path: str) -> Project:
    """Find out what the engine has to load for the wallpaper at *path*."""
    made = creation.find(path)
    if made is not None:
        return Project(str(Path(path) / made.file), display=creation.display_of(made.look))
    project = read_project(path)
    base, needed = _base_of(path, project)
    if base is None:
        return Project(path)
    if not (base / "project.json").is_file():
        return Project(path, missing=needed)

    display: dict[str, Any] = {}
    preset = project["preset"]
    # Only what has the same meaning without knowing how it's calculated.
    if preset.get("alignmentfliph") is True:
        display["flip-x"] = True
    rate = preset.get("rate")
    if isinstance(rate, (int, float)) and rate > 0 and rate != 100:
        display["speed"] = round(rate)

    types = {option.key: option for option in _parse(read_project(base), base)}
    properties = {
        key: _preset_value(value, types[key].type, Path(path))
        for key, value in preset.items()
        if key in types and types[key].has_value and value is not None
    }
    return Project(str(base), properties, display)


def _preset_value(value: Any, kind: str, folder: Path) -> str:
    text = _as_text(value)
    if kind in ("picture", "file", "folder") and text:
        # Presets bring their own files.
        own = (folder / text).resolve()
        if folder.resolve() in own.parents and own.exists():
            return str(own)
        return ""
    return text


def _as_text(value: Any) -> str:
    """A value the way the engine takes it."""
    if isinstance(value, bool):
        return "1" if value else "0"
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def parse_properties(path: str) -> list[WallpaperProperty]:
    """Read the options of the wallpaper at *path*, in the author's order.

    Their values are the author's defaults, or those of the preset. Returns an
    empty list if there are none.
    """
    folder = Path(path).parent if Path(path).name == "project.json" else Path(path)
    resolved = resolve(str(folder))
    options = _parse(read_project(resolved.path), Path(resolved.path))
    for option in options:
        option.value = resolved.properties.get(option.key, option.value)
    return options


def _parse(project: dict[str, Any], folder: Path) -> list[WallpaperProperty]:
    general = project.get("general")
    raw = general.get("properties") if isinstance(general, dict) else None
    if not isinstance(raw, dict):
        return []
    own_words = general.get("localization")
    words = _Words(own_words if isinstance(own_words, dict) else {})

    def _order(item: tuple[str, Any]) -> float:
        try:
            return float(item[1].get("order", 999))
        except (TypeError, ValueError):
            return 999

    items = [(key, item) for key, item in raw.items() if isinstance(item, dict)]
    return [_parse_one(key, item, words, folder) for key, item in sorted(items, key=_order)]


def _parse_one(key: str, item: dict[str, Any], words: _Words, folder: Path) -> WallpaperProperty:
    kind = _TYPES.get(str(item.get("type") or "").lower(), "text")
    label = words.readable(str(item.get("text") or ""))
    if not label and kind not in DECORATIONS:
        label = _from_key(key)
    option = WallpaperProperty(key, label, kind, condition=str(item.get("condition") or ""))
    value = item.get("value")

    if kind == "bool":
        option.value = "1" if str(value).lower() in ("true", "1") else "0"
    elif kind == "slider":
        option.min_val = _number(item.get("min"), 0.0)
        option.max_val = _number(item.get("max"), 1.0)
        if option.max_val < option.min_val:
            option.min_val, option.max_val = option.max_val, option.min_val
        _set_step(option, item)
        option.value = _as_text(_number(value, option.min_val))
    elif kind == "color":
        option.value = str(value or "0 0 0")
    elif kind == "combo":
        for choice in item.get("options") or []:
            if isinstance(choice, dict):
                chosen = _as_text(choice.get("value"))
                option.choices.append((words.readable(str(choice.get("label") or "")) or chosen, chosen))
            else:
                option.choices.append((str(choice), str(choice)))
        option.numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
        option.value = _as_text(value)
    elif kind == "image":
        # Never a file outside the wallpaper.
        file = (folder / str(item.get("image") or "")).resolve()
        if folder.resolve() in file.parents and file.is_file():
            option.image = str(file)
    elif option.has_value:
        option.value = _as_text(value)
        option.file_type = str(item.get("fileType") or "").lower()
    return option


def _number(value: Any, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _set_step(option: WallpaperProperty, item: dict[str, Any]) -> None:
    precision = item.get("precision")
    # "precision" counts from 1, which stands for whole numbers.
    digits = int(precision) - 1 if isinstance(precision, (int, float)) and precision >= 1 else None
    step = _number(item.get("step"), 0.0)
    if step <= 0:
        if digits is None:
            digits = 2 if item.get("fraction") else 0
        step = 10.0**-digits
    option.step = step
    text = f"{step:.6f}".rstrip("0")
    option.decimals = min(6, max(digits or 0, len(text.split(".")[1])))


def has_properties(wallpaper_path: str) -> bool:
    """Whether there is anything to choose for this wallpaper."""
    project = read_project(wallpaper_path)
    if isinstance(project.get("preset"), dict):
        return True
    general = project.get("general")
    options = general.get("properties") if isinstance(general, dict) else None
    return any(
        isinstance(item, dict) and _TYPES.get(str(item.get("type") or "").lower(), "text")
        not in DECORATIONS | {"shortcut"}
        for item in (options or {}).values()
    ) if isinstance(options, dict) else False


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------

_BREAK = re.compile(r"<\s*(?:br|/p|/div|/h\d|hr|/li)[^>]*>", re.IGNORECASE)
_TAG = re.compile(r"<[^<>]*>")
_PREFIX = re.compile(r"^ui_(?:browse|editor|settings|visualizer|workshop)?_?"
                     r"(?:properties|effect|scene_options|tags)?_?")


class _Words:
    """Turns the author's labels into plain text in the user's language."""

    def __init__(self, own: dict[str, Any]) -> None:
        self._own: dict[str, str] = {}
        for language in ("en-us", *_languages()):
            texts = own.get(language)
            if isinstance(texts, dict):
                self._own.update({str(k): str(v) for k, v in texts.items()})

    def readable(self, text: str) -> str:
        text = text.strip()
        known = self._own.get(text) or (_installed_words().get(text) if text[:3] == "ui_" else None)
        if known:
            text = known
        elif re.fullmatch(r"ui_\w+", text):
            text = _from_key(_PREFIX.sub("", text) or text)
        text = html.unescape(_TAG.sub("", _BREAK.sub("\n", text)))
        lines = (re.sub(r"[\s\u200b-\u200f\u2060\ufeff]+", " ", line).strip() for line in text.split("\n"))
        return "\n".join(line for line in lines if line)


def _from_key(key: str) -> str:
    """The best guess at a name: ``rain_speed`` becomes ``Rain speed``."""
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key).replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else key


def _languages() -> list[str]:
    """The user's language the way Wallpaper Engine writes it, like ``de-de``."""
    name = (locale.getlocale(locale.LC_MESSAGES)[0] or "").replace("_", "-").lower()
    if name.startswith("zh"):
        return ["zh-cht" if name[3:] in ("tw", "hk", "mo") else "zh-chs"]
    return [name] if name else []


@lru_cache(maxsize=1)
def _installed_words() -> dict[str, str]:
    """Texts that authors may use by name, from the user's own Wallpaper Engine."""
    from mural.backend.discovery import find_assets_path  # noqa: PLC0415

    assets = find_assets_path()
    words: dict[str, str] = {}
    for folder in (assets, assets.parent) if assets else ():
        for language in ("en-us", *_languages()):
            try:
                file = folder / "locale" / f"ui_{language}.json"
                texts = json.loads(file.read_text(encoding="utf-8-sig"))
                words.update({k: v for k, v in texts.items() if isinstance(v, str)})
            except (OSError, ValueError, AttributeError):
                continue
    return words
