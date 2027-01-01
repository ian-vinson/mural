# mural/backend/control.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Client for the engine's control socket.

The protocol is one JSON object per line, documented in the engine's
``docs/CONTROL_SOCKET.md``.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class EngineControl:
    """Talks to one running engine.

    Every request uses its own connection, so an engine that is replaced or
    crashes can never leave a half-read answer behind for the next request.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._pointer_lock = threading.Lock()
        self._pointer_socket: socket.socket | None = None

    def request(self, cmd: str, timeout: float = 2.0, **fields: Any) -> dict[str, Any]:
        """Send one request and return the answer.

        Raises:
            OSError: If the engine can't be reached or doesn't answer in time.
        """
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(self.path))
            sock.sendall(json.dumps({"cmd": cmd, **fields}).encode() + b"\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = sock.recv(65536)
                if not chunk:
                    raise ConnectionError("engine closed the control connection")
                data += chunk
        try:
            answer = json.loads(data)
        except ValueError as exc:
            raise ConnectionError(f"unreadable answer from the engine: {exc}") from exc
        if not isinstance(answer, dict):
            raise ConnectionError("unexpected answer from the engine")
        return answer

    def wait_ready(self, timeout: float, cancelled: Any = None) -> bool:
        """Wait until the engine is drawing.

        Args:
            timeout: Seconds to wait.
            cancelled: Optional callable; stops waiting once it returns True.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not (cancelled and cancelled()):
            try:
                if self.request("status", timeout=1.0).get("ready"):
                    return True
            except OSError:
                pass  # still starting
            time.sleep(0.05)
        return False

    def wait_answer(self, cancelled: Callable[[], bool]) -> bool:
        """Wait until the engine answers, however long it loads.

        Args:
            cancelled: Stops waiting once it returns True.
        """
        while not cancelled():
            try:
                self.request("status", timeout=1.0)
                return True
            except OSError:
                time.sleep(0.1)  # still loading
        return False

    def listen(
        self,
        on_screens: Callable[[dict[str, Any]], None],
        on_shortcut: Callable[[str, str], None] | None = None,
    ) -> None:
        """Report the connected monitors, now and whenever they change.

        *on_shortcut* gets the monitor and name of every shortcut that is clicked.

        Returns when the engine is gone, or right away if it can't do this.
        """
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.connect(str(self.path))
                sock.sendall(b'{"cmd":"subscribe"}\n')
                with sock.makefile(encoding="utf-8", errors="replace") as lines:
                    for line in lines:
                        message = json.loads(line)
                        if message.get("ok") is False:
                            logger.debug("The engine doesn't report monitors: %s", message)
                            return
                        connected = message.get("connected")
                        if isinstance(connected, dict):
                            on_screens(connected)
                        elif message.get("event") == "shortcut" and on_shortcut:
                            on_shortcut(str(message.get("screen", "")), str(message.get("name", "")))
        except (OSError, ValueError, AttributeError) as exc:
            logger.debug("Stopped listening to the engine: %s", exc)

    def pointer(self, screen: str, x: float, y: float, left: bool, right: bool) -> None:
        """Move the pointer. Never blocks: a movement that can't be sent is dropped."""
        line = json.dumps(
            {"cmd": "pointer", "screen": screen, "x": x, "y": y, "left": left, "right": right}
        ).encode() + b"\n"
        with self._pointer_lock:
            try:
                if self._pointer_socket is None:
                    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    sock.setblocking(False)
                    try:
                        sock.connect(str(self.path))
                    except OSError:
                        sock.close()
                        raise
                    self._pointer_socket = sock
                if self._pointer_socket.send(line) != len(line):
                    raise ConnectionError("partial send")
            except BlockingIOError:
                pass  # the engine is busy, the next movement replaces this one
            except OSError:
                self._close_pointer()

    def _close_pointer(self) -> None:
        if self._pointer_socket is not None:
            self._pointer_socket.close()
            self._pointer_socket = None

    def close(self) -> None:
        """Close the pointer connection and remove a socket left by a crash."""
        with self._pointer_lock:
            self._close_pointer()
        self.path.unlink(missing_ok=True)
