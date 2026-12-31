# mural/core/creations.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The wallpapers somebody made with Mural: saving, copying, exporting and importing them.

What is in such a folder is in :mod:`mural.utils.creation`. Everything is first
made beside the folder of creations and then moved into it in one step, so a full
disk or a crash never leaves half a wallpaper.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import stat
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, Any

from mural.utils import creation
from mural.utils.creation import Creation, CreationError

logger = logging.getLogger(__name__)

FOLDER = Path("~/.local/share/mural/creations").expanduser()
ENDING = ".mural"
THUMBNAIL = "thumbnail.jpg"

MAX_FILES = 20
MAX_BYTES = 2 * 1024**3
_PIECE = 1024 * 1024
_UNFINISHED = "unfinished-creation-"
_FORGET_SECONDS = 24 * 3600

# Asked again and again during long work: whether to give up.
Stop = Callable[[], bool]


class Stopped(Exception):
    """Somebody gave up. Nothing was changed."""


def _never() -> bool:
    return False


@dataclass
class Found:
    """A folder in the list of creations.

    Attributes:
        made: What it says, or ``None`` if it can't be used.
        mistakes: Why not.
    """

    folder: Path
    made: Creation | None
    mistakes: list[str] = field(default_factory=list)
    changed: float = 0.0

    @property
    def name(self) -> str:
        return self.made.name if self.made else self.folder.name


def all_made() -> list[Found]:
    """Every creation, the last changed first."""
    found = []
    for file in FOLDER.glob(f"*/{creation.FILE}"):
        with contextlib.suppress(OSError):
            changed = file.stat().st_mtime
            try:
                found.append(Found(file.parent, creation.read(file.parent), changed=changed))
            except CreationError as exc:
                found.append(Found(file.parent, None, exc.mistakes, changed))
    return sorted(found, key=lambda one: (-one.changed, one.name.casefold()))


# --- saving ---------------------------------------------------------------------


@contextmanager
def _unfinished() -> Iterator[Path]:
    """A folder to work in. What is still in it afterwards is deleted."""
    beside = FOLDER.parent
    beside.mkdir(parents=True, exist_ok=True)
    for old in beside.glob(f"{_UNFINISHED}*"):  # after a crash
        with contextlib.suppress(OSError):
            if time.time() - old.stat().st_mtime > _FORGET_SECONDS:
                shutil.rmtree(old, ignore_errors=True)
    work = Path(tempfile.mkdtemp(prefix=_UNFINISHED, dir=beside))
    try:
        yield work
    except OSError as exc:
        raise CreationError(f"It couldn't be saved: {exc.strerror or exc}.") from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _copy(source: IO[bytes], target: Path, stop: Stop, limit: int | None = None) -> int:
    """Copy piece by piece. Returns how much there was. Raises :class:`CreationError` beyond *limit*."""
    size = 0
    with open(target, "xb") as file:
        while piece := source.read(_PIECE):
            if stop():
                raise Stopped
            size += len(piece)
            if limit is not None and size > limit:
                raise CreationError("It's larger than it says, so it wasn't unpacked.")
            file.write(piece)
    return size


def _write_json(folder: Path, made: Creation) -> None:
    text = json.dumps(made.to_json(), indent=2, ensure_ascii=False) + "\n"
    (folder / creation.FILE).write_text(text, encoding="utf-8")


def _move_in(work: Path, identity: str) -> Path:
    FOLDER.mkdir(parents=True, exist_ok=True)
    target = FOLDER / identity
    os.chmod(work, 0o755)  # temporary folders are only for the owner
    os.rename(work, target)
    return target


def _checked(made: Creation) -> Creation:
    """*made* if it can be read again. Raises :class:`CreationError`."""
    return creation.parse(json.dumps(made.to_json()).encode())[0]


def media_name(source: Path) -> str:
    """The name for a copy of *source*, with the ending that fits what it is."""
    kind, shape = creation.kind_of(source)
    ending = creation.suffix_for(source, kind, shape)
    stem = "".join(c for c in source.stem if c.isprintable() and c not in '/\\:').lstrip(".- ")[:80].rstrip()
    name = f"{stem or kind}{ending}"
    return name if creation.is_plain_name(name) and name.casefold() != THUMBNAIL else f"{kind}{ending}"


def save_new(made: Creation, source: Path, thumbnail: bytes, stop: Stop = _never) -> Path:
    """Add a wallpaper made of a copy of *source*. Its ``id`` and file names are set here."""
    made = _checked(replace(made, id=str(uuid.uuid4()), file=media_name(source), thumbnail=THUMBNAIL))
    with _unfinished() as work:
        inside = work / made.id
        inside.mkdir()
        with open(source, "rb") as file:
            _copy(file, inside / made.file, stop)
        (inside / THUMBNAIL).write_bytes(thumbnail)
        _write_json(inside, made)
        _sure(inside)
        return _move_in(inside, made.id)


def save(folder: Path, made: Creation, thumbnail: bytes) -> Path:
    """Change what a wallpaper says. Its picture or video stays."""
    before = creation.read(folder)
    made = _checked(replace(made, id=before.id, file=before.file, type=before.type, thumbnail=THUMBNAIL))
    with _unfinished() as work:
        (work / THUMBNAIL).write_bytes(thumbnail)
        _write_json(work, made)
        os.replace(work / THUMBNAIL, folder / THUMBNAIL)
        os.replace(work / creation.FILE, folder / creation.FILE)
    return folder


def _sure(folder: Path) -> None:
    """Raise :class:`CreationError` unless the finished wallpaper is fine."""
    _made, wrong, _odd = creation.check(folder)
    if wrong:
        raise CreationError(*wrong)


def _copy_name(name: str) -> str:
    taken = {one.name.casefold() for one in all_made()}
    for number in range(1, 10_000):
        ending = " (copy)" if number == 1 else f" (copy {number})"
        new = name[: creation.MAX_TEXT - len(ending)] + ending
        if new.casefold() not in taken:
            return new
    return name


def duplicate(folder: Path, stop: Stop = _never) -> Path:
    """Make a second one that can be changed on its own."""
    before = creation.read(folder)
    made = replace(before, id=str(uuid.uuid4()), name=_copy_name(before.name))
    with _unfinished() as work:
        inside = work / made.id
        inside.mkdir()
        for name in before.files:
            with open(folder / name, "rb") as file:
                _copy(file, inside / name, stop)
        _write_json(inside, made)
        return _move_in(inside, made.id)


# --- one file for others --------------------------------------------------------


def export(folder: Path, target: Path, stop: Stop = _never) -> None:
    """Save the wallpaper in *folder* as one file. Only what belongs to it is in there."""
    made = creation.read(folder)
    size = sum((folder / name).stat().st_size for name in made.files)
    if size > MAX_BYTES - creation.MAX_JSON_BYTES:
        raise CreationError(
            f"It's too large to export: {size / 1024**3:.1f} GB. Files can have {MAX_BYTES // 1024**3} GB at most.")
    handle, name = -1, ""
    try:
        handle, name = tempfile.mkstemp(dir=target.parent, prefix=".mural-")
        with os.fdopen(handle, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_STORED) as packed:
            packed.writestr(creation.FILE, json.dumps(made.to_json(), indent=2, ensure_ascii=False) + "\n")
            for each in made.files:
                about = zipfile.ZipInfo(each, (1980, 1, 1, 0, 0, 0))  # when it was made is nobody's business
                about.external_attr = (stat.S_IFREG | 0o644) << 16
                with open(folder / each, "rb") as file, packed.open(about, "w", force_zip64=True) as inside:
                    while piece := file.read(_PIECE):
                        if stop():
                            raise Stopped
                        inside.write(piece)
        os.chmod(name, 0o644)
        os.replace(name, target)
        name = ""
    except OSError as exc:
        raise CreationError(f"It couldn't be exported: {exc.strerror or exc}.") from exc
    finally:
        if name:
            with contextlib.suppress(OSError):
                os.unlink(name)


@dataclass
class Package:
    """What is in a ``.mural`` file. Nothing of it was unpacked yet.

    Attributes:
        files: Name and size of everything that will be added.
        left_out: Names of files that don't belong to the wallpaper.
        is_here: Whether this wallpaper is already among the creations.
    """

    path: Path
    made: Creation
    files: list[tuple[str, int]]
    left_out: list[str]
    is_here: bool
    state: Any = None


_PACKED = "This file can't be added: "


def _state(path: Path) -> Any:
    about = path.stat()
    return about.st_ino, about.st_size, about.st_mtime_ns


def inspect(path: Path) -> Package:
    """Look into a ``.mural`` file. Raises :class:`CreationError` if anything about it is wrong."""
    try:
        state = _state(path)
        with zipfile.ZipFile(path) as packed:
            entries = packed.infolist()
            _check_entries(entries)
            main = next((one for one in entries if one.filename == creation.FILE), None)
            if main is None:
                raise CreationError(f"{_PACKED}it has no {creation.FILE}, so it isn't a wallpaper made with Mural.")
            if main.file_size > creation.MAX_JSON_BYTES:
                raise CreationError(f"{_PACKED}its {creation.FILE} is too large.")
            with packed.open(main) as file:
                made, _odd = creation.parse(file.read(creation.MAX_JSON_BYTES + 1))
    except OSError as exc:
        raise CreationError(f"{path.name} can't be read: {exc.strerror or exc}.") from exc
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, EOFError, ValueError) as exc:
        raise CreationError(f"{path.name} is damaged, or it isn't a wallpaper made with Mural.") from exc
    sizes = {one.filename: one.file_size for one in entries}
    for name in made.files:
        if name not in sizes:
            raise CreationError(f"{_PACKED}{name} is missing in it.")
    return Package(
        path, made, [(name, sizes[name]) for name in (creation.FILE, *made.files)],
        [name for name in sizes if name not in (creation.FILE, *made.files)],
        (FOLDER / made.id).exists(), state,
    )


def _check_entries(entries: list[zipfile.ZipInfo]) -> None:
    if len(entries) > MAX_FILES:
        raise CreationError(f"{_PACKED}it has {len(entries)} files. {MAX_FILES} are allowed.")
    if sum(one.file_size for one in entries) > MAX_BYTES:
        raise CreationError(f"{_PACKED}it's larger than {MAX_BYTES // 1024**3} GB.")
    seen = set()
    for one in entries:
        name = one.orig_filename
        shown = creation.short(name)
        kind = stat.S_IFMT(one.external_attr >> 16)
        if one.is_dir() or not creation.is_plain_name(name):
            raise CreationError(f"{_PACKED}it has folders, or a path outside its own folder: {shown}")
        if kind not in (0, stat.S_IFREG):
            raise CreationError(f"{_PACKED}it has a link or something else that isn't a file: {shown}")
        if one.flag_bits & 1:
            raise CreationError(f"{_PACKED}it's protected with a password.")
        if name != creation.FILE and Path(name).suffix.lower() not in {**creation.PICTURES, **creation.VIDEOS}:
            raise CreationError(f"{_PACKED}only pictures and videos are allowed, not {shown}")
        if name.casefold() in seen:
            raise CreationError(f"{_PACKED}two files in it have the same name: {shown}")
        seen.add(name.casefold())


def add(package: Package, stop: Stop = _never) -> Path:
    """Unpack what :func:`inspect` found. One that is already here stays, and this becomes another one."""
    made = package.made
    if (FOLDER / made.id).exists():
        made = replace(made, id=str(uuid.uuid4()), name=_copy_name(made.name))
    try:
        with _unfinished() as work:
            if _state(package.path) != package.state:
                raise CreationError(f"{package.path.name} was changed in the meantime. Choose it again.")
            inside = work / made.id
            inside.mkdir()
            with zipfile.ZipFile(package.path) as packed:
                for name, size in package.files[1:]:
                    with packed.open(name) as file:
                        _copy(file, inside / name, stop, limit=size)
            # Written again instead of copied: only what Mural knows gets in.
            _write_json(inside, made)
            _sure(inside)
            return _move_in(inside, made.id)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, KeyError, ValueError) as exc:
        raise CreationError(f"{package.path.name} is damaged. Nothing was added.") from exc
    except Exception as exc:
        if type(exc).__name__ in ("error", "LZMAError"):  # zlib, bz2 and lzma have their own
            raise CreationError(f"{package.path.name} is damaged. Nothing was added.") from exc
        raise
