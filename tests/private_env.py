# tests/private_env.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Stops tests before they can touch the real desktop's files.

Mural finds its folders from the environment when its modules are imported, so
a test run with the wrong environment, or a mistake in a path, reaches the
settings and the running wallpaper of whoever runs it. Two checks prevent that:

* ``check()`` refuses to start unless every folder in the environment is
  private.
* ``watch()`` ends the program at the first attempt to open, change or connect
  to anything in the real folders, whatever the environment says. It exits
  instead of raising, because Mural catches and logs most exceptions.

``tests/__init__.py`` runs both before any test. ``make test`` and
``scripts/run-tests.sh`` create the private folders. To try Mural itself in a
private session, start it through this module, which applies the same checks:

    python -m tests.private_env mural.core.service --debug

Only Python code is watched; programs it starts just inherit the environment.
The real folders come from the user database, because $HOME is one of the
things that can be wrong.
"""

from __future__ import annotations

import os
import pwd
import runpy
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

EXIT_CODE = 97

REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
REAL_FOLDERS = (
    Path(f"/run/user/{os.getuid()}"),
    REAL_HOME / ".config",
    REAL_HOME / ".cache",
    REAL_HOME / ".local/share",
    REAL_HOME / ".local/state",
)
# Inside the folders above, but needed: installed programs and wallpapers.
ALLOWED = (
    REAL_HOME / ".local/share/Steam",
    REAL_HOME / ".local/share/mural/venv",
)

_VARIABLES = {
    "HOME": "",
    "XDG_CONFIG_HOME": ".config",
    "XDG_CACHE_HOME": ".cache",
    "XDG_DATA_HOME": ".local/share",
    "XDG_STATE_HOME": ".local/state",
}

# Audit events that carry paths, and which of their arguments those are.
# https://docs.python.org/3/library/audit_events.html
_EVENTS = {
    "open": (0,),
    "os.chmod": (0,),
    "os.link": (0, 1),
    "os.listdir": (0,),
    "os.mkdir": (0,),
    "os.remove": (0,),
    "os.rename": (0, 1),
    "os.rmdir": (0,),
    "os.scandir": (0,),
    "os.symlink": (0, 1),
    "os.truncate": (0,),
    "os.utime": (0,),
    "shutil.rmtree": (0,),
    "socket.bind": (1,),
    "socket.connect": (1,),
    "sqlite3.connect": (0,),
}


def _inside(path: Path, folders: tuple[Path, ...]) -> bool:
    return any(path == folder or folder in path.parents for folder in folders)


def problems(
    env: Mapping[str, str], home: Path = REAL_HOME, folders: tuple[Path, ...] = REAL_FOLDERS
) -> list[str]:
    """Return what in *env* leads to the real folders; empty if it's private."""
    found = []
    private_home = env.get("HOME", "")
    for name, default in _VARIABLES.items():
        value = env.get(name) or (os.path.join(private_home, default) if private_home else "")
        path = Path(os.path.realpath(value)) if value else home
        if path == home.resolve() or _inside(path, tuple(f.resolve() for f in folders)):
            found.append(f"{name} is {value or 'not set'}")

    # Programs fall back to the real one if this isn't set.
    runtime = env.get("XDG_RUNTIME_DIR", "")
    if not runtime or _inside(Path(os.path.realpath(runtime)), folders):
        found.append(f"XDG_RUNTIME_DIR is {runtime or 'not set'}")

    # The same goes for the bus, where the running Mural answers.
    bus = env.get("DBUS_SESSION_BUS_ADDRESS", "")
    if not bus or any(str(folder) in bus for folder in folders):
        found.append(f"DBUS_SESSION_BUS_ADDRESS is {bus or 'not set'}")
    return found


def check() -> None:
    """End the program unless its environment is private."""
    found = problems(os.environ)
    if found:
        _stop("The environment leads to your real folders:\n  " + "\n  ".join(found))


def watch(folders: tuple[Path, ...] = REAL_FOLDERS, allowed: tuple[Path, ...] = ALLOWED) -> None:
    """End the program at the first attempt to use one of *folders*."""

    def _hook(event: str, args: tuple[Any, ...]) -> None:
        for index in _EVENTS.get(event, ()):
            value = args[index] if index < len(args) else None
            if isinstance(value, bytes):
                value = os.fsdecode(value)
            if not isinstance(value, (str, os.PathLike)):
                continue  # a file descriptor or a network address
            path = Path(os.path.abspath(value))
            if _inside(path, folders) and not _inside(path, allowed):
                _stop(f"{event} on {path}, which is in your real folders.")

    sys.addaudithook(_hook)


def _stop(reason: str) -> None:
    message = f"\nSTOPPED by tests/private_env.py: {reason}\nRun the tests with: make test\n"
    os.write(2, message.encode())
    os._exit(EXIT_CODE)


if __name__ == "__main__":
    # Importing the package has already checked the environment.
    sys.argv = sys.argv[1:]
    runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
