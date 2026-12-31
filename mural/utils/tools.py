# mural/utils/tools.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Running other programs, with an error that says what went wrong."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

_COLOUR_CODES = re.compile(r"\x1b\[[0-9;]*m")
# Where pip, pipx and cargo put programs. A service often doesn't have them in its PATH.
_OWN_PROGRAMS = ("~/.local/bin", "~/.cargo/bin")


class ToolError(Exception):
    """Why a tool didn't work, in words for the user."""


def find(program: str) -> str | None:
    folders = [os.environ.get("PATH", os.defpath), *(str(Path(f).expanduser()) for f in _OWN_PROGRAMS)]
    return shutil.which(program, path=os.pathsep.join(folders))


def run(command: list[str], timeout: float) -> str:
    """Run a program without a terminal, and return what it printed."""
    name = Path(command[0]).name
    try:
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, text=True, errors="replace",
        )
    except subprocess.TimeoutExpired:
        raise ToolError(f"{name} took too long.") from None
    except OSError as exc:
        raise ToolError(f"{name} can't be started: {exc.strerror}") from exc
    said = _COLOUR_CODES.sub("", done.stdout)
    if done.returncode:
        raise ToolError(f"{name} failed: {_reason(said) or f'error {done.returncode}'}")
    return said


def _reason(said: str) -> str:
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    errors = [line for line in lines if re.search(r"error|fail|not found|no such|multiple", line, re.IGNORECASE)]
    # The first error is the cause, what follows are its results.
    return (errors or lines[-1:] or [""])[0][:200]
