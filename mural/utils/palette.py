# mural/utils/palette.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The colours of a wallpaper, and pywal."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from mural.config import CACHE_DIR
from mural.utils.thumbnail_gen import thumbnail_cache_path
from mural.utils.tools import ToolError, find, run

_PREVIEW_NAMES = (
    "preview.jpg", "preview.png", "preview.gif",
    "thumbnail.jpg", "thumbnail.png",
)
_PICTURES = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")


def picture_of(wallpaper: str) -> Path | None:
    """A picture that looks like *wallpaper*, which is a folder or a file."""
    path = Path(wallpaper)
    if path.is_dir():
        names = [_preview_in(path), *_PREVIEW_NAMES]
        for name in names:
            if name and (path / name).is_file():
                return path / name
    elif path.suffix.lower() in _PICTURES and path.is_file():
        return path
    made = thumbnail_cache_path(wallpaper)
    return made if made.is_file() else None


def _preview_in(folder: Path) -> str:
    try:
        name = json.loads((folder / "project.json").read_text(encoding="utf-8")).get("preview")
    except (OSError, ValueError, AttributeError):
        return ""
    return name if isinstance(name, str) else ""


def title_of(wallpaper: str) -> str:
    try:
        title = json.loads((Path(wallpaper) / "project.json").read_text(encoding="utf-8")).get("title")
    except (OSError, ValueError, AttributeError):
        title = None
    return title if isinstance(title, str) and title else Path(wallpaper).stem


def still(picture: Path) -> Path:
    """The first image of an animation, for tools that would mix all of them. Other pictures stay as they are."""
    from PIL import Image

    with Image.open(picture) as image:
        if getattr(image, "n_frames", 1) == 1:
            return picture
        state = picture.stat()
        name = hashlib.sha1(f"{picture}{state.st_size}{state.st_mtime_ns}".encode()).hexdigest()
        copy = CACHE_DIR / "stills" / f"{name}.png"
        if not copy.exists():
            copy.parent.mkdir(parents=True, exist_ok=True)
            image.convert("RGB").save(copy)
    return copy


def extract_palette(image_path: str, n_colors: int = 6) -> list[str]:
    """Up to *n_colors* colours of a picture, the most used first.

    Returns a list of HEX strings (e.g. ``["#1a2b3c", ...]``).
    Raises on I/O error or unsupported image format.
    """
    from PIL import Image  # local import keeps startup fast

    img = Image.open(image_path).convert("RGB")
    img.thumbnail((150, 150))
    quantized = img.quantize(colors=n_colors, method=Image.Quantize.FASTOCTREE)
    # The list is filled up with black if the picture has fewer colours.
    used = sorted(quantized.getcolors(), reverse=True)
    palette = quantized.getpalette()
    return ["#{:02x}{:02x}{:02x}".format(*palette[i * 3:i * 3 + 3]) for _count, i in used]


def palette_of(wallpaper: str) -> list[str]:
    """The colours of a wallpaper."""
    picture = picture_of(wallpaper)
    if picture is None:
        raise ToolError("This wallpaper has no picture to take colours from.")
    try:
        return extract_palette(str(picture))
    except Exception as exc:
        raise ToolError(f"The picture of this wallpaper can't be read: {exc}") from exc


def pick(colours: list[str], source: str) -> str:
    """One colour for the lights: dominant, secondary, tertiary or average."""
    if source == "average":
        parts = [bytes.fromhex(colour[1:]) for colour in colours]
        return "#" + bytes(sum(part[i] for part in parts) // len(parts) for i in range(3)).hex()
    index = {"secondary": 1, "tertiary": 2}.get(source, 0)
    return colours[min(index, len(colours) - 1)]


def apply_pywal(picture: Path) -> None:
    """Match open terminals, and what else uses pywal, to a picture."""
    wal = find("wal")
    if wal is None:
        raise ToolError("pywal isn't installed.")
    # -n: Mural shows the wallpaper itself.
    run([wal, "--backend", "wal", "-i", str(still(picture)), "-n"], timeout=30)
