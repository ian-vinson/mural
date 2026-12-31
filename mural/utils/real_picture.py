# mural/utils/real_picture.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Sharp pictures of wallpapers as they really look, whole and in their own shape.

The library's thumbnails are something else: those are small, and often only what
the author made for the Workshop, which is square. Here the engine draws scenes,
videos and pages; a picture is used itself. They are kept in ``~/.cache``, for as
long as the wallpaper's files and options stay the same.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from mural.utils import thumbnail_gen
from mural.utils.properties import read_project, resolve

logger = logging.getLogger(__name__)

FOLDER = Path("~/.cache/mural/pictures").expanduser()

_LONGEST_SIDE = 1920
# Raise this when they are made in another way.
_VERSION = 1
# Of one wallpaper: for different options, and pages on differently shaped monitors
_KEPT = 4
_FORGET_SECONDS = 30 * 24 * 3600
_SIZE = re.compile(r"-(\d+)x(\d+)\.jpg$")


@dataclass(frozen=True)
class Wanted:
    """One picture, whether it's there already or not.

    Attributes:
        screen: Size of the monitor. Pages and some scenes have its shape.
        is_page: Whether it's known that this one has.
        files: What its name begins with while the wallpaper's files are as they are now.
        options: Says which options it has.
    """

    wallpaper: str
    screen: tuple[int, int]
    is_page: bool
    files: str
    options: str
    properties: Mapping[str, str] = field(default_factory=dict, compare=False)

    @property
    def shapes(self) -> tuple[str, ...]:
        """In the file's name: its own shape, which is the same on every monitor, or that of this one."""
        on_screen = f"{self.screen[0]}x{self.screen[1]}"
        return (on_screen,) if self.is_page else ("own", on_screen)


@dataclass(frozen=True)
class Found:
    """A picture, and how large the wallpaper itself is."""

    file: Path
    size: tuple[int, int]


def _is_page(path: str) -> bool:
    folder = Path(path)
    kind = str(read_project(folder).get("type") or "").lower()
    return kind == "web" or (not kind and (folder / "index.html").is_file())


def wanted(wallpaper: str, screen: tuple[int, int], properties: Mapping[str, str] | None = None) -> Wanted:
    """What to look for, or to make, for *wallpaper* with these options on such a monitor."""
    project = resolve(wallpaper)
    state = thumbnail_gen.state_of(wallpaper)
    if project.path != wallpaper:  # the wallpaper a preset belongs to, or the file of one's own
        state += thumbnail_gen.state_of(project.path)
    chosen = {**project.properties, **(properties or {})}
    return Wanted(
        wallpaper, screen, _is_page(project.path), f"{thumbnail_gen.name_of(wallpaper)}-{_short([_VERSION, state])}",
        _short(sorted(chosen.items())), chosen,
    )


def _short(what: object) -> str:
    return hashlib.sha1(json.dumps(what).encode()).hexdigest()[:12]


def find(what: Wanted, similar: bool = False) -> Found | None:
    """The picture, if there is one. With *similar*, the last one with other options will do."""
    files = [file for shape in what.shapes for file in FOLDER.glob(f"{what.files}-{shape}-{what.options}-*.jpg")]
    if not files and similar:
        files = [file for shape in what.shapes for file in FOLDER.glob(f"{what.files}-{shape}-*.jpg")]
        files.sort(key=_changed, reverse=True)
    for file in files:
        size = _SIZE.search(file.name)
        if size:
            return Found(file, (int(size[1]), int(size[2])))
    return None


def _changed(file: Path) -> float:
    try:
        return file.stat().st_mtime
    except OSError:
        return 0.0


def make(what: Wanted, engine: str, stop: Callable[[], bool] = lambda: False) -> Found | None:
    """Make and keep the picture. ``None`` if that isn't possible, or *stop* said so.

    It takes the engine some seconds. There is no window and no sound.
    """
    path = Path(resolve(what.wallpaper).path)
    if path.is_file() and path.suffix.lower() in thumbnail_gen.PICTURES:
        try:
            image = thumbnail_gen.clearest(path)
        except OSError as exc:
            logger.info("Can't read %s: %s", path, exc)
            return None
        made = thumbnail_gen.Whole(image, image.size)
    else:
        if not engine or not thumbnail_gen.can_hide(engine):
            return None
        is_video = path.is_file() or str(read_project(path).get("type") or "").lower() == "video"
        made = thumbnail_gen.whole_picture(
            engine, what.wallpaper, stop, screen=what.screen, has_size=not what.is_page, properties=dict(what.properties),
            enough=1 if is_video else 2,  # a scene can still lack something in the first
        )
        if made is None or stop():
            return None
    return _save(made, what)


def _save(made: thumbnail_gen.Whole, what: Wanted) -> Found:
    from PIL import Image

    image, size = made.image, made.size
    if max(image.size) > _LONGEST_SIDE:
        image = image.copy()
        image.thumbnail((_LONGEST_SIDE, _LONGEST_SIDE), Image.Resampling.LANCZOS)
    FOLDER.mkdir(parents=True, exist_ok=True)
    shape = what.shapes[0 if made.is_own else -1]
    target = FOLDER / f"{what.files}-{shape}-{what.options}-{size[0]}x{size[1]}.jpg"
    handle, name = tempfile.mkstemp(dir=FOLDER, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as file:
            image.convert("RGB").save(file, "JPEG", quality=92)
        os.replace(name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise
    _tidy(what, target)
    return Found(target, size)


def _tidy(what: Wanted, new: Path) -> None:
    """Delete pictures from before an update of the wallpaper, and all but the last few."""
    mine = sorted(FOLDER.glob(f"{thumbnail_gen.name_of(what.wallpaper)}-*.jpg"), key=_changed, reverse=True)
    for at, file in enumerate(mine):
        outdated = file.name.split("-")[1] != what.files.split("-")[1]
        if file != new and (outdated or at >= _KEPT):
            with contextlib.suppress(OSError):
                file.unlink()


def forget(wallpaper: str) -> None:
    """Delete every picture of *wallpaper*, for example because somebody wants a new one."""
    for file in FOLDER.glob(f"{thumbnail_gen.name_of(wallpaper)}-*.jpg"):
        with contextlib.suppress(OSError):
            file.unlink()


def forget_others(wallpapers: Iterable[str]) -> None:
    """Delete the pictures of wallpapers that have been gone for a month."""
    known = {thumbnail_gen.name_of(path) for path in wallpapers}
    if not known:
        return
    for file in FOLDER.glob("*.jpg"):
        if file.name.split("-")[0] not in known and time.time() - _changed(file) > _FORGET_SECONDS:
            with contextlib.suppress(OSError):
                file.unlink()
