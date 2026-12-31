# mural/gui/workers.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Threads that may still be busy when Mural is closed.

Qt ends the program with an error if a running thread is deleted, and a thread
that waits for a server can't be stopped.
"""

from __future__ import annotations

import logging
import os
import sys
import time
import weakref
from typing import Any

from PySide6.QtCore import QThread, QTimer
from shiboken6 import isValid

logger = logging.getLogger(__name__)

_WAIT_MS = 1000

_workers: weakref.WeakSet[Worker] = weakref.WeakSet()
# Python would delete a thread nobody holds, and Qt ends the program if it was still working.
_running: set[Worker] = set()


class Worker(QThread):
    """A thread that :func:`leave` knows about."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _workers.add(self)
        self.finished.connect(self._ended)

    def start(self, *args: Any) -> None:
        _running.add(self)
        super().start(*args)

    def _ended(self) -> None:
        # Not in here, because letting go can delete this object.
        QTimer.singleShot(0, lambda: _running.discard(self))

    def stop(self) -> None:
        """End soon. For threads that can."""


def leave(code: int) -> int:
    """Return *code* to end the program with, or end it here if a thread is still busy."""
    # some are deleted by Qt when they end, while Python still holds its half
    workers = [worker for worker in list(_workers) if isValid(worker)]
    for worker in workers:
        worker.stop()
    until = time.monotonic() + _WAIT_MS / 1000
    busy = [
        worker for worker in workers
        if worker.isRunning() and not worker.wait(max(0, int((until - time.monotonic()) * 1000)))
    ]
    if busy:
        logger.info("Not waiting for %s", ", ".join(type(worker).__name__ for worker in busy))
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    return code
