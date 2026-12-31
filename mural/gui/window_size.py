# mural/gui/window_size.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Remembers how large the window was."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QScreen
from PySide6.QtWidgets import QWidget

from mural.utils import saved

logger = logging.getLogger(__name__)

WINDOW_FILE = Path("~/.local/share/mural/window.json").expanduser()
VERSION = 1

# Six wallpapers in a row, and the details beside them
USUAL = QSize(1940, 1080)
# The title bar isn't part of the window's size.
_TITLE_BAR = 40


def largest_on(screen: QScreen | None) -> QSize:
    """How large a window can be on *screen*, without its title bar."""
    if screen is None:
        return USUAL
    return screen.availableGeometry().size() - QSize(0, _TITLE_BAR)


class WindowSize(QObject):
    """Gives *window* its last size, and saves the size when it changes. Never larger than the screen.

    Args:
        smallest: The window's minimum. On a smaller screen, that of the screen.
    """

    def __init__(self, window: QWidget, smallest: QSize) -> None:
        super().__init__(window)
        self._window = window
        self._smallest = smallest
        self._new = True
        notes = saved.read(WINDOW_FILE, VERSION)
        width, height = notes.get("width"), notes.get("height")
        known = all(isinstance(n, int) and 0 < n < 100_000 for n in (width, height))
        self._size = QSize(width, height) if known else USUAL
        self._fit()
        if notes.get("maximized") is True:
            window.setWindowState(window.windowState() | Qt.WindowState.WindowMaximized)
        self._soon = QTimer(self)
        self._soon.setSingleShot(True)
        self._soon.setInterval(500)
        self._soon.timeout.connect(self._save)
        window.installEventFilter(self)

    def _fit(self) -> None:
        most = largest_on(self._window.screen())
        self._window.setMinimumSize(self._smallest.boundedTo(most))
        self._window.resize(self._size.boundedTo(most))

    def _fit_where_it_opened(self) -> None:
        """The desktop may have put the window on a smaller monitor than expected."""
        most = largest_on(self._window.screen())
        if self._large() or self._window.size().boundedTo(most) == self._window.size():
            return
        self._window.setMinimumSize(self._smallest.boundedTo(most))
        self._window.resize(self._window.size().boundedTo(most))

    def _large(self) -> bool:
        return bool(self._window.windowState() & (Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if "_soon" not in self.__dict__:
            return False  # Python is taking the window apart
        if event.type() == QEvent.Type.Show and self._new:
            self._new = False
            QTimer.singleShot(200, self, self._fit_where_it_opened)
        elif event.type() in (QEvent.Type.Resize, QEvent.Type.WindowStateChange) and self._window.isVisible():
            self._soon.start()
        elif event.type() == QEvent.Type.Hide and self._soon.isActive():
            self._soon.stop()
            self._save()
        return False

    def _save(self) -> None:
        if self._window.windowState() & (Qt.WindowState.WindowMinimized | Qt.WindowState.WindowFullScreen):
            return
        size = self._window.normalGeometry().size() if self._large() else self._window.size()
        if not size.isEmpty():
            self._size = size
        try:
            saved.write(WINDOW_FILE, VERSION, {
                "width": self._size.width(), "height": self._size.height(), "maximized": self._large()})
        except OSError as exc:
            logger.warning("Can't note the size of the window: %s", exc)
