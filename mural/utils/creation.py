# mural/utils/creation.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The format of wallpapers made with Mural: a folder with a ``mural.json``, a picture or video and a thumbnail.

Described for people in ``docs/CREATIONS.md``. Nothing in a wallpaper is ever run,
and all text in it is only text.
"""

from __future__ import annotations

import difflib
import json
import math
import re
import stat
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

FILE = "mural.json"
VERSION = 1
RATINGS = ("Everyone", "Questionable", "Mature")
PICTURE, VIDEO = "picture", "video"

PICTURES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP", ".gif": "GIF", ".bmp": "BMP"}
VIDEOS = {".mp4": "MP4", ".m4v": "MP4", ".mov": "MP4", ".webm": "Matroska", ".mkv": "Matroska", ".avi": "AVI"}

MAX_JSON_BYTES = 256 * 1024
MAX_PIXELS = 16384  # on each side, what graphics cards can load
MAX_TEXT = 200
MAX_TAGS = 30
MAX_TAG = 50

# How each number may be, and the same names as in mural/core/options.py.
_NUMBERS = {
    "x": (0, 100), "y": (0, 100), "zoom": (10, 1000), "speed": (5, 1000), "volume": (0, 100),
    "brightness": (0, 400), "contrast": (0, 400), "saturation": (0, 400), "hue": (-180, 180),
}
_SWITCHES = ("flip-x", "flip-y", "muted", "repeat")
SIZES = ("automatic", "fill", "fit", "stretch", "original")
LOOK = ("size", *_NUMBERS, *_SWITCHES, "border")
FIELDS = (
    "mural-format", "id", "name", "creator", "tags", "age-rating", "type", "file", "thumbnail", "look", "needs",
)
_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")


class CreationError(Exception):
    """Why a wallpaper can't be used, for people to read. One line for each mistake."""

    def __init__(self, *mistakes: str) -> None:
        super().__init__("\n".join(mistakes))
        self.mistakes = list(mistakes)


@dataclass
class Creation:
    """What a ``mural.json`` says."""

    id: str
    name: str
    age_rating: str
    type: str
    file: str
    creator: str = ""
    tags: list[str] = field(default_factory=list)
    thumbnail: str = ""
    look: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "mural-format": VERSION, "id": self.id, "name": self.name, "creator": self.creator, "tags": self.tags,
            "age-rating": self.age_rating, "type": self.type, "file": self.file, "thumbnail": self.thumbnail,
            "look": self.look, "needs": [],
        }

    @property
    def files(self) -> list[str]:
        """What belongs to it, besides ``mural.json``."""
        return list(dict.fromkeys(filter(None, (self.file, self.thumbnail))))


def display_of(look: dict[str, Any]) -> dict[str, Any]:
    """A look as display settings, the way the engine takes them."""
    display = {key: value for key, value in look.items() if key != "size"}
    if look.get("size", "automatic") != "automatic":
        display["scaling"] = look["size"]
    return display


def look_of(display: dict[str, Any]) -> dict[str, Any]:
    """Display settings as a look."""
    look = {"size": display["scaling"]} if display.get("scaling", "default") != "default" else {}
    # 112 instead of 112.0
    return {**look, **{
        key: int(display[key]) if isinstance(display[key], float) and display[key].is_integer() else display[key]
        for key in LOOK if key in display
    }}


# --- checking -------------------------------------------------------------------


def parse(text: bytes) -> tuple[Creation, list[str]]:
    """Read a ``mural.json``. Raises :class:`CreationError` if it can't be used.

    The second value has mistakes that don't stop it, like names nobody knows.
    """
    if len(text) > MAX_JSON_BYTES:
        raise CreationError(f"{FILE} is larger than {MAX_JSON_BYTES // 1024} KB.")
    try:
        data = json.loads(text.decode("utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise CreationError(
            f"{FILE} isn't correct JSON: line {exc.lineno}, column {exc.colno}. "
            "Often a comma or a quotation mark is missing or too much."
        ) from exc
    except (UnicodeDecodeError, RecursionError, ValueError) as exc:
        raise CreationError(f"{FILE} isn't a text file in the JSON format.") from exc
    if not isinstance(data, dict):
        raise CreationError(f"{FILE} has to start with {{ and end with }}.")
    _check_version(data)

    wrong: list[str] = []
    identity = data.get("id")
    if not (isinstance(identity, str) and _ID.fullmatch(identity)):
        wrong.append('"id" has to be a random UUID in small letters, for example from the command uuidgen.')
    name = _text(data, "name", wrong)
    if not name:
        wrong += [] if any(line.startswith('"name"') for line in wrong) else ['"name" is missing.']
    creator = _text(data, "creator", wrong)
    tags = _tags(data.get("tags", []), wrong)
    if data.get("age-rating") not in RATINGS:
        wrong.append(f'"age-rating" has to be {_one_of(RATINGS)}.')
    kind = data.get("type")
    if kind not in (PICTURE, VIDEO):
        wrong.append(f'"type" has to be {_one_of((PICTURE, VIDEO))}.')
    allowed = PICTURES if kind == PICTURE else VIDEOS if kind == VIDEO else {**PICTURES, **VIDEOS}
    _check_name(data, "file", allowed, wrong)
    if data.get("thumbnail"):
        _check_name(data, "thumbnail", PICTURES, wrong)
    look = _look(data.get("look", {}), wrong)
    if wrong:
        raise CreationError(*wrong)
    odd = [_unknown(key, FIELDS) for key in data if key not in FIELDS]
    odd += [_unknown(key, LOOK, "look: ") for key in data.get("look", {}) if key not in LOOK]
    return Creation(
        identity, name, data["age-rating"], kind, data["file"], creator, tags, data.get("thumbnail") or "", look
    ), odd


def _check_version(data: dict[str, Any]) -> None:
    version = data.get("mural-format")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise CreationError(f'"mural-format" is missing or wrong. It has to be {VERSION}.')
    if version > VERSION:
        raise CreationError("It was made with a newer version of Mural. Update Mural to use it.")
    needs = data.get("needs", [])
    if not isinstance(needs, list) or not all(isinstance(need, str) for need in needs):
        raise CreationError('"needs" has to be a list, like [].')
    if needs:
        raise CreationError(
            f"It needs something this version of Mural doesn't have: {', '.join(map(short, needs[:5]))}. "
            "Update Mural to use it."
        )


def _one_of(values: tuple[str, ...]) -> str:
    return ", ".join(f'"{value}"' for value in values[:-1]) + f' or "{values[-1]}"'


def short(value: object) -> str:
    text = "".join(c for c in str(value) if c.isprintable())
    return text if len(text) <= 60 else text[:59] + "…"


def bad_text(text: str) -> bool:
    """Whether *text* has line breaks, or invisible characters that could make it look different."""
    return any(unicodedata.category(c) in ("Cc", "Cs") or c in "\u2028\u2029\u202a\u202b\u202c\u202d\u202e"
               "\u2066\u2067\u2068\u2069" for c in text)


def _text(data: dict[str, Any], key: str, wrong: list[str]) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        wrong.append(f'"{key}" has to be text in quotation marks.')
    elif len(value) > MAX_TEXT:
        wrong.append(f'"{key}" is longer than {MAX_TEXT} letters.')
    elif bad_text(value):
        wrong.append(f'"{key}" has a line break or invisible control characters.')
    else:
        return value.strip()
    return ""


def _tags(value: Any, wrong: list[str]) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(tag, str) for tag in value):
        wrong.append('"tags" has to be a list of texts, like ["Nature", "Calm"].')
    elif len(value) > MAX_TAGS:
        wrong.append(f'"tags" has more than {MAX_TAGS} tags.')
    elif any(len(tag) > MAX_TAG or bad_text(tag) for tag in value):
        wrong.append(f'"tags": each tag can have {MAX_TAG} letters at most, and no line breaks or control characters.')
    else:
        return list(dict.fromkeys(tag.strip() for tag in value if tag.strip()))
    return []


def _check_name(data: dict[str, Any], key: str, allowed: dict[str, str], wrong: list[str]) -> None:
    name = data.get(key)
    if not isinstance(name, str) or not name:
        wrong.append(f'"{key}" has to be the name of a file beside {FILE}.')
    elif not is_plain_name(name):
        wrong.append(f'"{key}" has to be only the name of a file beside {FILE}, without folders: {short(name)}')
    elif Path(name).suffix.lower() not in allowed:
        wrong.append(f'"{key}" can\'t be this kind of file: {short(name)}. Possible are {", ".join(allowed)}.')


def is_plain_name(name: str) -> bool:
    """Whether *name* can only be a visible file in the same folder."""
    return (
        0 < len(name.encode("utf-8", "replace")) <= 255 and not name.startswith((".", "-"))
        and not bad_text(name) and not set(name) & set('/\\:')
    )


def _look(value: Any, wrong: list[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        wrong.append('"look" has to be an object, like {"zoom": 120}.')
        return {}
    look = {}
    for key, chosen in value.items():
        if key in _NUMBERS:
            low, high = _NUMBERS[key]
            fine = isinstance(chosen, (int, float)) and not isinstance(chosen, bool)
            fine = fine and math.isfinite(chosen) and low <= chosen <= high
            rule = f"a number from {low} to {high}"
        elif key in _SWITCHES:
            fine, rule = isinstance(chosen, bool), "true or false, without quotation marks"
        elif key == "size":
            fine, rule = chosen in SIZES, _one_of(SIZES)
        elif key == "border":
            fine = isinstance(chosen, str) and bool(_COLOUR.fullmatch(chosen))
            rule = 'a colour like "#203040"'
        else:
            continue
        if fine:
            look[key] = chosen
        else:
            wrong.append(f'look: "{key}" has to be {rule}.')
    return look


def _unknown(key: str, known: tuple[str, ...], where: str = "") -> str:
    similar = difflib.get_close_matches(key, known, 1)
    hint = f' Did you mean "{similar[0]}"?' if similar else ""
    return f'{where}Mural doesn\'t know "{short(key)}", so it does nothing.{hint}'


# --- the files ------------------------------------------------------------------


def kind_of(file: Path) -> tuple[str, str]:
    """What *file* really is: picture or video, and its format. Raises :class:`CreationError`.

    The ending says nothing. A playlist called ``.mp4``, for example, could make
    the player open addresses in the internet.
    """
    try:
        with open(file, "rb") as opened:
            start = opened.read(16)
    except OSError as exc:
        raise CreationError(f"{file.name} can't be read: {exc.strerror or exc}.") from exc
    if start[4:8] == b"ftyp":
        if start[8:12] in (b"avif", b"avis", b"heic", b"heix", b"mif1"):
            raise CreationError(f"{file.name} is an AVIF or HEIC picture. Save it as PNG or JPG first.")
        return VIDEO, "MP4"
    if start[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip"):  # older QuickTime
        return VIDEO, "MP4"
    if start[:4] == b"\x1a\x45\xdf\xa3":
        return VIDEO, "Matroska"
    if start[:4] == b"RIFF" and start[8:12] == b"AVI ":
        return VIDEO, "AVI"
    return PICTURE, _picture_format(file)


def _picture_format(file: Path) -> str:
    import warnings

    from PIL import Image

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(file, formats=sorted(set(PICTURES.values()))) as image:
                shape, size = image.format or "", image.size
    except Image.DecompressionBombError as exc:
        raise CreationError(f"{file.name} is too large.") from exc
    except Exception as exc:  # Pillow raises all kinds of errors for damaged files
        raise CreationError(f"{file.name} isn't a picture or video that Mural can show, or it's damaged.") from exc
    if max(size) > MAX_PIXELS:
        raise CreationError(f"{file.name} is too large: {size[0]}×{size[1]}. The most is {MAX_PIXELS} on each side.")
    return shape


def suffix_for(file: Path, kind: str, shape: str) -> str:
    """The ending that fits what *file* is; its own if that's right."""
    table = PICTURES if kind == PICTURE else VIDEOS
    own = file.suffix.lower()
    return own if table.get(own) == shape else next(ending for ending, what in table.items() if what == shape)


def check_file(folder: Path, name: str, wanted: str) -> None:
    """Raise :class:`CreationError` unless *name* in *folder* is really a picture or video."""
    file = folder / name
    try:
        about = file.lstat()
    except OSError as exc:
        raise CreationError(f"{name} is missing.") from exc
    if stat.S_ISLNK(about.st_mode):
        raise CreationError(f"{name} is a link to another file. Put the file itself into the folder.")
    if not stat.S_ISREG(about.st_mode):
        raise CreationError(f"{name} isn't a file.")
    kind, shape = kind_of(file)
    if kind != wanted:
        raise CreationError(f"{name} is a {kind}, but it has to be a {wanted}.")
    if {**PICTURES, **VIDEOS}[Path(name).suffix.lower()] != shape:
        raise CreationError(f"{name} has the wrong ending: what's in it is {shape}.")


# --- reading --------------------------------------------------------------------


def check(folder: Path) -> tuple[Creation | None, list[str], list[str]]:
    """Everything about a wallpaper folder: what it says, mistakes that stop it, and mistakes that don't."""
    try:
        file = folder / FILE
        if file.is_symlink():
            raise CreationError(f"{FILE} is a link to another file. Put the file itself into the folder.")
        with open(file, "rb") as opened:
            made, odd = parse(opened.read(MAX_JSON_BYTES + 1))
    except CreationError as exc:
        return None, exc.mistakes, []
    except FileNotFoundError:
        return None, [f"There is no {FILE} in this folder." if folder.is_dir() else "There is no such folder."], []
    except OSError as exc:
        return None, [f"{FILE} can't be read: {exc.strerror or exc}."], []
    wrong = []
    for name in made.files:
        try:
            check_file(folder, name, made.type if name == made.file else PICTURE)
        except CreationError as exc:
            wrong += exc.mistakes
    if not made.thumbnail:
        odd.append("It has no thumbnail. Mural makes one when you save it in the Create tab.")
    return made, wrong, odd


def read(folder: str | Path) -> Creation:
    """The wallpaper in *folder*. Raises :class:`CreationError` if it can't be used."""
    folder = Path(folder)
    state = []
    for name in (FILE, ""):  # the folder itself changes when files come and go
        try:
            about = (folder / name).stat()
            state.append((about.st_mtime_ns, about.st_size, about.st_ino))
        except OSError:
            state.append(None)
    made, wrong = _checked(str(folder), tuple(state))
    if made is None or wrong:
        raise CreationError(*wrong)
    return made


@lru_cache(maxsize=256)
def _checked(folder: str, _state: tuple[Any, ...]) -> tuple[Creation | None, tuple[str, ...]]:
    made, wrong, _odd = check(Path(folder))
    return made, tuple(wrong)


def find(folder: str | Path) -> Creation | None:
    """Like :func:`read`, but ``None`` if it's another kind of wallpaper or can't be used."""
    folder = Path(folder)
    if not (folder / FILE).is_file() or (folder / "project.json").exists():
        return None
    try:
        return read(folder)
    except CreationError:
        return None


def as_project(folder: Path) -> dict[str, Any]:
    """The wallpaper in *folder* with the names of a ``project.json``, or nothing."""
    made = find(folder)
    if made is None:
        return {}
    return {
        "title": made.name, "type": "video", "file": made.file, "preview": made.thumbnail,
        "contentrating": made.age_rating, "tags": list(made.tags), "author": made.creator,
    }
