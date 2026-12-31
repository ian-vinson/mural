# mural/gui/thumbnails.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Makes clear pictures of the wallpapers while Mural is open, one after the other.

It waits while something is fullscreen, so games keep all of the PC.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable, Iterable
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal
from shiboken6 import isValid

from mural.backend.discovery import find_lwe_binary
from mural.gui.workers import Worker
from mural.utils import real_picture, thumbnail_gen
from mural.utils.real_picture import Wanted

logger = logging.getLogger(__name__)

_LOOK_MS = 2000

NO_ENGINE = "The engine is missing, so Mural can't take pictures of wallpapers."
OLD_ENGINE = "Your engine can't take pictures without opening a window. A newer one can."


class _Maker(Worker):
    """Works through the lists of *of*, and ends when they are empty."""

    made = Signal(str, str)
    failed = Signal(str)
    real_made = Signal(object)

    def __init__(self, of: Thumbnails) -> None:
        # Not a child of *of*: a thread must not be deleted while it works.
        super().__init__(QCoreApplication.instance())
        self._of = of
        self._leaving = threading.Event()  # Mural is being closed
        self.finished.connect(self.deleteLater)

    @property
    def told_to_leave(self) -> bool:
        return self._leaving.is_set()

    def stop(self) -> None:
        self._leaving.set()

    def _must_wait(self) -> bool:
        return self._must_leave() or self._of.waiting

    def _must_leave(self) -> bool:
        return self._leaving.is_set() or not isValid(self._of)

    def run(self) -> None:
        of = self._of
        while not self._must_leave():
            if of.waiting:
                self._leaving.wait(0.5)
            elif (real := of.next_real()) is not None:
                self._real(real)
            elif of.wanted:
                self._with_engine(of.wanted, asked=True)
            elif of.previews:
                path = of.previews.popleft()
                picture = thumbnail_gen.make_from_preview(path)
                if picture is not None:
                    self.made.emit(path, str(picture))
                else:
                    of.unclear.append(path)
            elif of.unclear and of.engine and thumbnail_gen.can_hide(of.engine):
                self._with_engine(of.unclear, asked=False)
            else:
                of.unclear.clear()
                return

    def _real(self, what: Wanted) -> None:
        """Make a picture somebody is waiting for, unless they look at something else by now."""
        interrupted = False

        def _stop() -> bool:
            nonlocal interrupted
            interrupted = interrupted or self._must_wait() or what not in self._of.real
            return interrupted

        try:
            found = real_picture.find(what) or real_picture.make(what, self._of.engine, _stop)
        except (OSError, ValueError) as exc:
            logger.warning("Can't make the picture of %s: %s", what.wallpaper, exc)
            found = None
        if found is None and interrupted:
            return
        self._of.tried.add(what)
        if found is not None:
            self.real_made.emit(what)

    def _with_engine(self, paths: deque[str], asked: bool) -> None:
        path = paths[0]
        interrupted = False

        def _stop() -> bool:
            # Remembered: until the engine is gone, the game may be too.
            nonlocal interrupted
            interrupted = interrupted or self._must_wait() or self._of.next_real() is not None
            return interrupted

        try:
            picture = thumbnail_gen.make_with_engine(self._of.engine, path, _stop)
        except OSError as exc:
            logger.warning("Can't save the picture of %s: %s", path, exc)
            picture = None
        if picture is None and interrupted:
            return  # again afterwards
        paths.popleft()
        if picture is not None:
            self.made.emit(path, str(picture))
        elif asked:
            self.failed.emit(path)


class Thumbnails(QObject):
    """The wallpapers that need a picture.

    Args:
        is_fullscreen: Whether something is fullscreen. Asked again and again while there is work.

    Signals:
        made: Wallpaper and its new picture.
        failed: A wallpaper somebody asked a picture for, and why there is none.
        real_made: A :class:`Wanted` that is there now, see :meth:`want_real`.
        progress: How many are done and how many there were; the same number when it's over.
    """

    made = Signal(str, str)
    failed = Signal(str, str)
    real_made = Signal(object)
    progress = Signal(int, int)

    def __init__(self, is_fullscreen: Callable[[], bool], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._is_fullscreen = is_fullscreen
        self.engine = ""
        self.waiting = False
        # Asked for by somebody, those with a preview to look at, and those that need the engine
        self.wanted: deque[str] = deque()
        self.previews: deque[str] = deque()
        self.unclear: deque[str] = deque()
        # What can be seen now, and what was made or can't be made
        self._real: dict[str, tuple[Wanted, ...]] = {}
        self.real: tuple[Wanted, ...] = ()
        self.tried: set[Wanted] = set()
        self._total = 0
        self._maker: _Maker | None = None
        self._look = QTimer(self)
        self._look.setInterval(_LOOK_MS)
        self._look.timeout.connect(self._look_around)

    def left(self) -> int:
        return len(self.wanted) + len(self.previews) + len(self.unclear)

    def want_real(self, who: str, wanted: Iterable[Wanted]) -> None:
        """Make these pictures before anything else. They replace what *who* wanted until now."""
        new = tuple(wanted)
        if self._real.get(who, ()) != new:
            self._real[who] = new
            self.real = tuple(dict.fromkeys(what for them in self._real.values() for what in them))
        self._start()

    def next_real(self) -> Wanted | None:
        return next((what for what in self.real if what not in self.tried), None)

    def make_missing(self, wallpapers: Iterable[str]) -> int:
        """Make a picture of each wallpaper without one. Returns how many that are."""
        known = {*self.previews, *self.unclear, *self.wanted}
        new = [path for path in wallpapers if path not in known and thumbnail_gen.cached(path) is None]
        self.previews.extend(new)
        self._total += len(new)
        self._start()
        return self.left()

    def make_new(self, wallpaper: str) -> str:
        """Let the engine draw *wallpaper* again. Returns why it can't, or an empty text."""
        self.engine = str(find_lwe_binary() or "")
        if not self.engine:
            return NO_ENGINE
        if not thumbnail_gen.can_hide(self.engine):
            return OLD_ENGINE
        real_picture.forget(wallpaper)
        self.tried = {what for what in self.tried if what.wallpaper != wallpaper}
        if wallpaper not in self.wanted:
            self.wanted.append(wallpaper)
            self._total += 1
        self._start()
        return ""

    def _start(self) -> None:
        if self._maker is not None or not (self.left() or self.next_real()):
            return
        self.engine = str(find_lwe_binary() or "")
        self._look_around()
        self._look.start()
        self._maker = maker = _Maker(self)
        maker.made.connect(self._on_made)
        maker.failed.connect(self._on_failed)
        maker.real_made.connect(self.real_made)
        maker.finished.connect(self._on_finished)
        maker.start(Worker.Priority.LowestPriority)

    def _look_around(self) -> None:
        try:
            self.waiting = bool(self._is_fullscreen())
        except Exception:
            logger.debug("Can't tell whether something is fullscreen", exc_info=True)
            self.waiting = False

    def _on_made(self, wallpaper: str, picture: str) -> None:
        self.made.emit(wallpaper, picture)
        self.progress.emit(self._total - self.left(), self._total)

    def _on_failed(self, wallpaper: str) -> None:
        name = "it" if not Path(wallpaper).exists() else "this wallpaper"
        self.failed.emit(wallpaper, f"The engine couldn't take a picture of {name}.")

    def _on_finished(self) -> None:
        leaving = self._maker.told_to_leave
        self._maker = None
        if (self.left() or self.next_real()) and not leaving:  # came in at the last moment
            self._start()
            return
        self._look.stop()
        if self._total:
            self.progress.emit(self._total, self._total)
        self._total = 0
