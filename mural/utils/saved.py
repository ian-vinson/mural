# mural/utils/saved.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Small files with things Mural remembers. A damaged one counts as empty."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def read(file: Path, version: int) -> dict[str, Any]:
    """The items in *file*."""
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
        items = data["items"] if data["version"] == version else {}
        return {str(key): value for key, value in items.items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("Can't read %s: %s", file, exc)
        return {}


def write(file: Path, version: int, items: Mapping[str, Any]) -> None:
    """Replace *file*, at once and completely. Raises ``OSError``."""
    file.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=file.parent, prefix=file.name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump({"version": version, "items": items}, out)
        os.replace(name, file)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise
