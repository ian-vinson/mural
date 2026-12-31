# mural/utils/thumbnail_gen.py
#
# Mural — Animated Wallpaper Platform for Linux
# Copyright (C) 2024  Mural Contributors
# GPL v3 — see LICENSE

"""Generate thumbnail images for wallpapers using lwe --screenshot."""

from __future__ import annotations

import hashlib
import logging
import subprocess
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_CACHE_DIR = Path("~/.cache/mural/thumbnails").expanduser()


def thumbnail_cache_path(wallpaper_path: str) -> Path:
    """Return the cache path for a wallpaper's generated thumbnail."""
    h = hashlib.sha1(wallpaper_path.encode()).hexdigest()
    return _CACHE_DIR / f"{h}.jpg"


def take_picture(
    lwe_binary: str,
    wallpaper_path: str,
    output_path: str,
    assets_dir: str | None = None,
    size: tuple[int, int] | None = None,
    timeout: float = 20.0,
) -> bool:
    """Let the engine save a picture of a wallpaper. Returns True on success.

    It opens a window for that, *size* large, and doesn't close it afterwards.
    """
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    cmd = [lwe_binary, "--silent"]
    if assets_dir:
        cmd += ["--assets-dir", assets_dir]
    if size:
        cmd += ["--window", f"0x0x{size[0]}x{size[1]}"]
    cmd += ["--screenshot", str(output), "--screenshot-delay", "2", "--bg", wallpaper_path]
    try:
        engine = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        logger.debug("The engine can't take a picture: %s", exc)
        return False
    end = time.monotonic() + timeout
    try:
        while time.monotonic() < end:
            ended = engine.poll() is not None
            if _is_complete(output):
                return True
            if ended:
                break
            time.sleep(0.1)
        logger.debug("No picture of %s (%s)", wallpaper_path, engine.poll())
        return False
    finally:
        engine.terminate()
        try:
            engine.wait(5)
        except subprocess.TimeoutExpired:
            engine.kill()
            engine.wait()


def _is_complete(picture: Path) -> bool:
    from PIL import Image
    try:
        with Image.open(picture) as image:
            image.load()
        return True
    except OSError:  # not there, or still being written
        return False


def generate_thumbnail(
    lwe_binary: str,
    wallpaper_path: str,
    output_path: str,
    assets_dir: str | None = None,
) -> bool:
    """Take a small picture of a wallpaper that has none. Returns True on success."""
    return take_picture(lwe_binary, wallpaper_path, output_path, assets_dir)
