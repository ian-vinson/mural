# mural/utils/hyprland.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Hyprland's window borders."""

from __future__ import annotations

import os
import socket
from pathlib import Path

from mural.utils.tools import ToolError


def _sockets() -> list[Path]:
    """Of each Hyprland, this session's first. A service doesn't always know which one that is."""
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "hypr"
    found = sorted(base.glob("*/.socket.sock"), key=lambda path: path.stat().st_mtime, reverse=True)
    mine = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    return sorted(found, key=lambda path: path.parent.name != mine)


def _connect() -> socket.socket | None:
    for path in _sockets():
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(3.0)
        try:
            sock.connect(str(path))
        except OSError:  # left over from one that has ended
            sock.close()
            continue
        return sock
    return None


def is_running() -> bool:
    sock = _connect()
    if sock is None:
        return False
    sock.close()
    return True


def send_command(command: str) -> str:
    """Send a command to Hyprland, and return its answer."""
    sock = _connect()
    if sock is None:
        raise ToolError("Hyprland isn't running.")
    answer = b""
    try:
        with sock:
            sock.sendall(command.encode())
            while chunk := sock.recv(4096):
                answer += chunk
    except OSError as exc:
        raise ToolError(f"Hyprland doesn't answer: {exc}") from exc
    return answer.decode(errors="replace").strip()


def set_borders(active: str, inactive: str | None = None) -> None:
    """Colour the border of the active window, and half transparent the others. Colours are ``#rrggbb``."""
    colours = {"active_border": f"rgba({active.lstrip('#')}ff)"}
    if inactive:
        colours["inactive_border"] = f"rgba({inactive.lstrip('#')}88)"
    lua = ", ".join(f'{name} = "{colour}"' for name, colour in colours.items())
    # Hyprland 0.55 began to replace "keyword" with Lua, and later versions only know that.
    if send_command(f"eval hl.config({{ general = {{ col = {{ {lua} }} }} }})") == "ok":
        return
    for name, colour in colours.items():
        answer = send_command(f"keyword general:col.{name} {colour}")
        if answer != "ok":
            raise ToolError(f"Hyprland refused the colour: {answer[:120]}")
