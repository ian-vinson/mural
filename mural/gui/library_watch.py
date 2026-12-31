# mural/gui/library_watch.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Notices when wallpapers arrive or go while Mural is open."""

from __future__ import annotations

import time
from collections.abc import Iterable
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal

from mural.backend import steam

# Steam and file managers change many files one after the other.
_SOON_MS = 1500
_BETWEEN_SECONDS = 5.0
_LOOK_AGAIN_MS = 3000


class LibraryWatch(QObject):
    """Watches the folders with wallpapers.

    Signals:
        changed: Something may have arrived, changed or gone.
    """

    changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_directory)
        self._lists: dict[str, tuple[Path, object]] = {}
        self._waiting: list[Path] = []
        self._last = 0.0
        self._soon = QTimer(self)
        self._soon.setSingleShot(True)
        self._soon.timeout.connect(self._tell)
        self._again = QTimer(self)
        self._again.setInterval(_LOOK_AGAIN_MS)
        self._again.timeout.connect(self._look_again)

    def watch(self, folders: Iterable[Path]) -> None:
        """Watch *folders*, and Steam's list of installed Workshop items."""
        wanted = {str(folder) for folder in folders}
        self._lists = {}
        for library in steam.libraries():
            workshop = library / "steamapps" / "workshop"
            # Steam replaces this file, so its folder is watched. Lists of other games are in there too.
            file = workshop / f"appworkshop_{steam.APP_ID}.acf"
            if workshop.is_dir():
                self._lists[str(workshop)] = (file, _stamp(file))
                wanted.add(str(workshop))
            # Before the first download, the folder isn't there yet.
            if not (workshop / "content" / steam.APP_ID).is_dir():
                wanted.add(str(next(
                    p for p in (workshop / "content", workshop, library / "steamapps", library) if p.is_dir())))
        before = set(self._watcher.directories())
        if gone := list(before - wanted):
            self._watcher.removePaths(gone)
        if new := list(wanted - before):
            self._watcher.addPaths(new)

    def wait_for(self, unfinished: Iterable[Path]) -> None:
        """Say so when one of these is complete."""
        self._waiting = list(unfinished)
        if self._waiting:
            self._again.start()
        else:
            self._again.stop()

    def _on_directory(self, folder: str) -> None:
        if folder in self._lists:
            file, before = self._lists[folder]
            now = _stamp(file)
            content = file.parent / "content" / steam.APP_ID
            if now == before and (str(content) in self._watcher.directories() or not content.is_dir()):
                return  # another game's
            self._lists[folder] = (file, now)
        self._later()

    def _later(self) -> None:
        if not self._soon.isActive():
            pause = _BETWEEN_SECONDS - (time.monotonic() - self._last)
            self._soon.start(max(_SOON_MS, int(pause * 1000)))

    def _tell(self) -> None:
        self._last = time.monotonic()
        self.changed.emit()

    def _look_again(self) -> None:
        if any(steam.is_complete(path) for path in self._waiting):
            self._again.stop()
            self._later()


def _stamp(file: Path) -> object:
    try:
        stat = file.stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None
