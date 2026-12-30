# mural/gui/preview_run.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""A wallpaper in a window of its own, for as long as somebody looks at it."""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading

from PySide6.QtCore import QCoreApplication, QObject, Signal

logger = logging.getLogger(__name__)

_NOISE = (
    "GLFW error 65548",
    "The platform does not support setting the window position",
    "Failed to initialize GLEW",
)


class PreviewRun(QObject):
    """An engine that shows a preview. Raises ``OSError`` if it can't be started.

    Signals:
        ended: The engine is gone, whoever or whatever ended it.
    """

    ended = Signal()

    def __init__(self, command: list[str]) -> None:
        super().__init__(QCoreApplication.instance())
        # Then the window also goes if Mural crashes or is killed.
        tied = shutil.which("setpriv")
        if tied:
            command = [tied, "--pdeathsig", "KILL", "--", *command]
        self._process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )
        self._stopped = False
        QCoreApplication.instance().aboutToQuit.connect(self.stop)
        self.ended.connect(self.deleteLater)
        # Apart, because helpers of a web wallpaper can keep the pipe open for longer.
        for work in (self._log, self._watch):
            threading.Thread(target=work, name=f"preview{work.__name__}", daemon=True).start()

    def stop(self) -> None:
        """Close the window at once. ``ended`` still follows."""
        self._stopped = True
        if self._process.poll() is None:
            self._process.kill()

    def _log(self) -> None:
        for raw in self._process.stderr:  # type: ignore[union-attr]
            line = raw.decode("utf-8", errors="replace").strip()
            if line and not any(noise in line for noise in _NOISE):
                logger.debug("preview: %s", line)

    def _watch(self) -> None:
        code = self._process.wait()
        if code and not self._stopped:
            logger.warning("The preview ended with code %d", code)
        try:
            self.ended.emit()
        except RuntimeError:  # Mural closed first
            pass
