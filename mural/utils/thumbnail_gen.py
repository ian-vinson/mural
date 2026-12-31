# mural/utils/thumbnail_gen.py
#
# Mural — Animated Wallpaper Platform for Linux
# Copyright (C) 2024  Mural Contributors
# GPL v3 — see LICENSE

"""A clear, small picture of every wallpaper.

Most authors provide an animation as preview, and many of those begin black. So
the clearest picture of the whole animation is taken. If there is none, the
engine draws the wallpaper itself, without a window and without sound.

The pictures are in ``~/.cache/mural/thumbnails`` and are named after the
wallpaper and the state of its files: an updated wallpaper gets a new one.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from mural.utils import creation
from mural.utils.properties import read_project, resolve

if TYPE_CHECKING:
    from PIL.Image import Image as Picture

logger = logging.getLogger(__name__)

_CACHE_DIR = Path("~/.cache/mural/thumbnails").expanduser()

PICTURES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"})
_PREVIEW_NAMES = (
    "preview.jpg", "preview.png", "preview.gif", "preview.webp", "thumbnail.jpg", "thumbnail.png",
)

# Large enough for the details beside the library, also on a dense screen.
_LONGEST_SIDE = 640
_ENGINE_SIZE = (1280, 720)
_LARGEST_WINDOW = 3840
# Nobody makes a wallpaper of this size, so one that has it took it from the window.
_UNUSUAL_SIZE = (1278, 718)
# How many pictures of an animation are compared.
_SAMPLES = 24
# From 0 to 255: a picture whose brightest parts are darker than this looks black.
_DARK = 40
# Drawn, but nothing on it yet.
_FLAT = 2.0
_FORGET_SECONDS = 30 * 24 * 3600

HIDDEN = "--window-hidden"
AGAIN = "--screenshot-every"


# --- where the pictures are -----------------------------------------------------


def preview_of(wallpaper: str | Path) -> Path | None:
    """The picture that came with *wallpaper*, or that it is."""
    path = Path(wallpaper)
    if path.is_dir():
        named = read_project(path).get("preview")
        for name in (named if isinstance(named, str) else "", *_PREVIEW_NAMES):
            # Some authors name a video.
            if name and Path(name).suffix.lower() in PICTURES and (path / name).is_file():
                return path / name
        return None
    if path.suffix.lower() in PICTURES:
        return path if path.is_file() else None
    beside = (path.with_suffix(suffix) for suffix in (".jpg", ".png", ".jpeg", ".webp"))
    return next((file for file in beside if file.is_file()), None)


def name_of(wallpaper: str | Path) -> str:
    return hashlib.sha1(os.path.realpath(wallpaper).encode()).hexdigest()


def thumbnail_cache_path(wallpaper: str | Path) -> Path:
    """Where the picture of *wallpaper*, the way its files are now, belongs."""
    return _CACHE_DIR / f"{name_of(wallpaper)}-{state_of(wallpaper)}.jpg"


def state_of(wallpaper: str | Path) -> str:
    """Another text whenever the files of *wallpaper* have changed."""
    path = Path(wallpaper)
    files = [path]
    if path.is_dir():
        project = read_project(path)
        shown = project.get("file")
        files = [path / "project.json", path / "scene.pkg", path / creation.FILE]
        files += [path / shown] if isinstance(shown, str) and shown else []
    files += filter(None, [preview_of(path)])
    state = []
    for file in files:
        with contextlib.suppress(OSError):
            stat = file.stat()
            state.append(f"{file.name} {stat.st_size} {stat.st_mtime_ns}")
    return hashlib.sha1("|".join(state).encode()).hexdigest()[:12]


def cached(wallpaper: str | Path) -> Path | None:
    """The clear picture of *wallpaper*, if there is one already."""
    made = thumbnail_cache_path(wallpaper)
    return made if made.is_file() else None


def picture_of(wallpaper: str | Path) -> Path | None:
    """The best picture of *wallpaper* there is now."""
    return cached(wallpaper) or preview_of(wallpaper)


def forget_old(wallpapers: Iterable[str | Path]) -> None:
    """Delete pictures of wallpapers that have been gone for a month."""
    known = {name_of(path) for path in wallpapers}
    if not known or not _CACHE_DIR.is_dir():
        return
    for file in _CACHE_DIR.glob("*.jpg"):
        with contextlib.suppress(OSError):
            if file.stem.split("-")[0] not in known and time.time() - file.stat().st_mtime > _FORGET_SECONDS:
                file.unlink()


# --- which picture is clear -----------------------------------------------------


def _measure(image: Picture) -> tuple[float, float, int]:
    """Brightness and contrast of a picture, and how bright its brightest parts are."""
    from PIL import ImageStat

    small = image.convert("L")
    small.thumbnail((160, 160))
    stat, values = ImageStat.Stat(small), sorted(small.tobytes())
    return stat.mean[0], stat.stddev[0], values[int(len(values) * 0.98)]


def is_dark(image: Picture) -> bool:
    """Whether somebody would take *image* for a black picture."""
    return _measure(image)[2] < _DARK


def _clarity(image: Picture) -> float:
    """More for pictures that show more: contrast counts most, and it shouldn't be dark."""
    brightness, contrast, _brightest = _measure(image)
    return contrast + min(brightness, 110) / 2


def _flattened(image: Picture) -> Picture:
    from PIL import Image

    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        layer = image.convert("RGBA")
        below = Image.new("RGBA", layer.size, (0, 0, 0, 255))
        return Image.alpha_composite(below, layer).convert("RGB")
    return image.convert("RGB")


def clearest(file: Path) -> Picture:
    """The clearest picture of an animation, or the only one. Raises ``OSError`` if it can't be read."""
    from PIL import Image, ImageOps

    try:
        with Image.open(file) as image:
            count = getattr(image, "n_frames", 1)
            if count == 1:
                return _flattened(ImageOps.exif_transpose(image))
            best: tuple[float, Picture] | None = None
            step = max(1, count // _SAMPLES)
            for at in range(count):
                try:
                    image.seek(at)  # each picture only says what changed
                    if at % step:
                        continue
                    picture = _flattened(image)
                except (EOFError, OSError, ValueError):  # the rest is damaged
                    break
                clarity = _clarity(picture)
                if best is None or clarity > best[0]:
                    best = (clarity, picture)
            if best is None:
                raise OSError("no picture in it")
            return best[1]
    except (ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise OSError(str(exc)) from exc


# --- making them ----------------------------------------------------------------


def _save(image: Picture, wallpaper: str | Path) -> Path:
    from PIL import Image

    target = thumbnail_cache_path(wallpaper)
    image = image.convert("RGB")
    image.thumbnail((_LONGEST_SIDE, _LONGEST_SIDE), Image.Resampling.LANCZOS)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as file:
            image.save(file, "JPEG", quality=90)
        for old in target.parent.glob(f"{name_of(wallpaper)}-*.jpg"):
            if old != target:
                old.unlink(missing_ok=True)
        os.replace(name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise
    return target


def make_from_preview(wallpaper: str) -> Path | None:
    """Keep the clearest picture of the author's preview. ``None`` if all of it is dark, or it can't be read."""
    preview = preview_of(wallpaper)
    if preview is None:
        return None
    try:
        picture = clearest(preview)
        return None if is_dark(picture) else _save(picture, wallpaper)
    except OSError as exc:
        logger.info("No picture from the preview of %s: %s", wallpaper, exc)
        return None


def make_with_engine(engine: str, wallpaper: str, stop: Callable[[], bool] = lambda: False) -> Path | None:
    """Let the engine draw *wallpaper* and keep that, or the author's preview if it's clearer.

    ``None`` if the engine didn't draw anything, or can't do it without a window.
    """
    from PIL import Image

    if not can_hide(engine):
        logger.info("This engine can't draw without a window, so there is no picture of %s", wallpaper)
        return None
    with tempfile.TemporaryDirectory(prefix="mural-picture-") as folder:
        file = Path(folder) / "picture.png"
        if not take_picture(engine, wallpaper, str(file), size=_ENGINE_SIZE, stop=stop):
            return None
        with Image.open(file) as image:
            picture = image.convert("RGB")
    preview = preview_of(wallpaper)
    if is_dark(picture) and preview is not None:
        with contextlib.suppress(OSError):
            picture = max((picture, clearest(preview)), key=_clarity)
    return _save(picture, wallpaper)


class Whole(NamedTuple):
    """All of a wallpaper.

    Attributes:
        size: How large it really is.
        is_own: Whether that is its own size. Pages and some scenes are as large as their monitor.
    """

    image: Picture
    size: tuple[int, int]
    is_own: bool = True


def whole_picture(
    engine: str, wallpaper: str, stop: Callable[[], bool] = lambda: False, *,
    screen: tuple[int, int] = _ENGINE_SIZE, has_size: bool = True, properties: dict[str, str] | None = None,
    enough: int = 2,
) -> Whole | None:
    """All of *wallpaper* in its own shape. ``None`` if the engine can't show it.

    Args:
        screen: The size of its monitor, for a wallpaper that has none of its own.
        has_size: ``False`` if it's known that it has none.
        properties: The author's options, instead of their defaults.
    """
    from PIL import Image

    size = _own_size(engine, wallpaper, properties, stop) if has_size else screen
    if size is None or stop():
        return None
    is_own = has_size and size != _UNUSUAL_SIZE
    size = size if is_own else screen
    # As large as it is: the engine leaves out pixels to make a picture smaller.
    factor = min(1.0, _LARGEST_WINDOW / max(size))
    window = max(1, round(size[0] * factor)), max(1, round(size[1] * factor))
    with tempfile.TemporaryDirectory(prefix="mural-picture-") as folder:
        file = Path(folder) / "picture.bmp"
        if not take_picture(
            engine, wallpaper, str(file), size=window, stop=stop, properties=properties, enough=enough,
            display={"scaling": "stretch"},  # else it cuts off what doesn't fit, or repeats the edge beside it
        ):
            return None
        with Image.open(file) as image:
            return Whole(image.convert("RGB"), size, is_own)


def _own_size(
    engine: str, wallpaper: str, properties: dict[str, str] | None, stop: Callable[[], bool]
) -> tuple[int, int] | None:
    """How large the wallpaper's own picture is, or the window if it has the size of that."""
    from mural.backend.control import EngineControl

    size: tuple[int, int] | None = None
    with tempfile.TemporaryDirectory(prefix="mural-size-") as folder:
        control = EngineControl(Path(folder) / "engine.sock")

        def _ask() -> bool:
            nonlocal size
            if control.path.exists():
                with contextlib.suppress(OSError, ValueError, KeyError, AttributeError, TypeError):
                    known = next(iter(control.request("status", timeout=0.5)["sizes"].values()), None)
                    if known and known["width"] > 0 and known["height"] > 0:
                        size = known["width"], known["height"]
            return size is not None or stop()

        take_picture(engine, wallpaper, str(Path(folder) / "unused.bmp"), size=_UNUSUAL_SIZE, stop=_ask,
                     properties=properties, control=control.path, patience=5)
    return size


# --- the engine -----------------------------------------------------------------


def can_hide(engine: str) -> bool:
    """Whether *engine* can draw without showing a window."""
    try:
        stat = os.stat(engine)
    except OSError:
        return False
    return {HIDDEN, AGAIN} <= _options(engine, stat.st_mtime_ns)


@lru_cache(maxsize=4)
def _options(engine: str, _changed: int) -> frozenset[str]:
    from mural.backend.features import EngineFeatures

    return EngineFeatures.ask(Path(engine)).options


def _own_home(folder: Path) -> dict[str, str]:
    """An environment in which pages and scripts can't change what they saved for the real wallpaper."""
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    own = folder / ".local/share"
    own.mkdir(parents=True)
    if (data / "fonts").is_dir():
        (own / "fonts").symlink_to(data / "fonts")
    return {
        **os.environ, "HOME": str(folder), "XDG_DATA_HOME": str(own),
        "XDG_CACHE_HOME": os.environ.get("XDG_CACHE_HOME") or str(home / ".cache"),
        "XDG_CONFIG_HOME": os.environ.get("XDG_CONFIG_HOME") or str(home / ".config"),
    }


def take_picture(
    engine: str,
    wallpaper: str,
    output_path: str,
    assets_dir: str | None = None,
    size: tuple[int, int] | None = None,
    timeout: float = 45.0,
    patience: float = 20.0,
    stop: Callable[[], bool] = lambda: False,
    *,
    control: Path | None = None,
    enough: int = 2,
    properties: dict[str, str] | None = None,
    display: dict[str, Any] | None = None,
) -> bool:
    """Let the engine save a picture of a wallpaper. Returns True on success.

    Newer engines draw without a window and take one picture after the other. The
    first can still lack something, so a later one is used. As long as they are
    dark, this waits for up to *patience* seconds and then uses the clearest.
    Older engines open a window, *size* large, and take a single picture.

    Args:
        timeout: Seconds until the first picture.
        stop: Asked all the time; ``True`` ends it at once, without a picture.
        enough: Of how many pictures one is chosen, if they aren't dark.
        properties: The author's options, on top of those of a preset.
        display: How to show it, see the engine's docs/CONTROL_SOCKET.md.
        control: Where the engine should listen for questions meanwhile.
    """
    from mural.backend.discovery import find_assets_path

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    project = resolve(wallpaper)
    assets = assets_dir or find_assets_path()
    hidden = can_hide(engine)
    command = [engine, "--silent"]
    if hidden:
        command += [HIDDEN, AGAIN, "2", "--no-audio-processing"]
    if assets:
        command += ["--assets-dir", str(assets)]
    if control:
        command += ["--control-socket", str(control)]
    width, height = size or _ENGINE_SIZE
    command += ["--window", f"0x0x{width}x{height}"]
    if display:
        command += ["--display", json.dumps(display)]
    for key, value in {**project.properties, **(properties or {})}.items():
        command += ["--set-property", f"{key}={value}"]
    command += ["--screenshot", str(output), "--screenshot-delay", "5", "--bg", project.path]
    # It shouldn't be noticed, and has to end with Mural.
    if tied := shutil.which("setpriv"):
        command = [tied, "--pdeathsig", "KILL", "--", *command]
    if nice := shutil.which("nice"):
        command = [nice, "-n", "19", *command]
    with tempfile.TemporaryDirectory(prefix="mural-home-", ignore_cleanup_errors=True) as home:
        try:
            process = subprocess.Popen(
                command, env=_own_home(Path(home)), start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            logger.warning("The engine can't take a picture: %s", exc)
            return False
        try:
            return _wait_for_picture(process, output, hidden, timeout, patience, stop, enough)
        finally:
            _end(process)


def _wait_for_picture(
    process: subprocess.Popen[Any], output: Path, several: bool, timeout: float, patience: float,
    stop: Callable[[], bool], enough: int = 2,
) -> bool:
    end = time.monotonic() + timeout
    best: tuple[bool, float, Picture] | None = None
    seen, count = None, 0
    while time.monotonic() < end and not stop():
        ended = process.poll() is not None
        picture, state = _complete(output, seen)
        if picture is not None:
            seen, count = state, count + 1
            if not several:
                return True
            if count == 1:
                end = time.monotonic() + patience
            empty = is_dark(picture) or _measure(picture)[1] < _FLAT
            if best is None or (not empty, _clarity(picture)) >= best[:2]:
                best = (not empty, _clarity(picture), picture)
            if count >= enough and best[0]:
                break
        if ended:
            break
        time.sleep(0.1)
    if stop() or best is None:
        logger.info("No picture from the engine (%s)", process.poll())
        return False
    best[2].save(output)
    return True


def _complete(file: Path, seen: tuple[int, int] | None) -> tuple[Picture | None, tuple[int, int] | None]:
    """The picture in *file* if it's another one than *seen* and complete."""
    from PIL import Image

    try:
        stat = file.stat()
        state = (stat.st_mtime_ns, stat.st_ino)
        if state == seen:
            return None, seen
        with Image.open(file) as image:
            return image.convert("RGB"), state
    except (OSError, SyntaxError, ValueError):  # not there, or still being written
        return None, seen


def _end(process: subprocess.Popen[Any]) -> None:
    """End the engine and the browser that belongs to it."""
    for how, seconds in ((signal.SIGTERM, 2), (signal.SIGKILL, 5)):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, how)
        try:
            process.wait(seconds)
        except subprocess.TimeoutExpired:
            continue
        if how == signal.SIGTERM:
            time.sleep(0.2)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)  # whatever is left of the browser
        return
