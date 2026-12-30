# mural/gui/presets.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The button for the user's own presets of a wallpaper."""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog, QMenu, QMessageBox, QPushButton, QWidget

from mural.core import options
from mural.core.options import WallpaperOptions

logger = logging.getLogger(__name__)

_LONGEST = 60


class PresetsButton(QPushButton):
    """Saves, loads, renames and deletes presets.

    Args:
        current: Gives the options shown now.
        load: Shows other ones instead.
    """

    def __init__(
        self,
        current: Callable[[], WallpaperOptions],
        load: Callable[[WallpaperOptions], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._current, self._load = current, load
        self._wallpaper = ""
        self.setToolTip("Save all options of this wallpaper under a name, and load them again on any monitor")
        self._menu = QMenu(self)
        self._menu.aboutToShow.connect(self.fill_menu)
        self.setMenu(self._menu)
        self.refresh()

    def set_wallpaper(self, wallpaper: str) -> None:
        self._wallpaper = wallpaper
        self.refresh()

    def _active(self) -> str:
        """The preset that has exactly the options shown now, or an empty text."""
        now = self._current()
        return next((n for n, saved in self._saved().items() if saved == now), "")

    def _saved(self) -> dict[str, WallpaperOptions]:
        return options.presets(self._wallpaper) if self._wallpaper else {}

    def refresh(self) -> None:
        """Say on the button which preset is in use."""
        self.setEnabled(bool(self._wallpaper))
        name = self._active()
        short = self.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 150)
        self.setText(f"Preset: {_plain(short)}" if name else "Presets")

    def fill_menu(self) -> None:
        """List the presets, and what can be done with them."""
        self._menu.clear()
        saved, active = self._saved(), self._active()
        for name in saved:
            action = self._menu.addAction(_plain(name))
            action.setCheckable(True)
            action.setChecked(name == active)
            action.triggered.connect(lambda _=False, n=name: self.load(n))
        if saved:
            self._menu.addSeparator()
        self._menu.addAction("Save as…").triggered.connect(self._ask_and_save)
        for title, act in (("Rename", self._ask_and_rename), ("Delete", self._ask_and_delete)):
            if saved:
                more = self._menu.addMenu(title)
                for name in saved:
                    more.addAction(_plain(name)).triggered.connect(lambda _=False, n=name, a=act: a(n))

    def load(self, name: str) -> None:
        """Use the options saved as *name*."""
        saved = self._saved().get(name)
        if saved is not None:
            self._load(saved)

    def _ask_name(self, title: str, name: str) -> str:
        """A new name, or an empty text if there shall be none."""
        text, ok = QInputDialog.getText(self, title, "Name:", text=name)
        text = " ".join(text.split())[:_LONGEST]
        if not ok or not text or text == name:
            return ""
        if text in self._saved() and not self._sure(title, f"Replace the preset “{text}”?"):
            return ""
        return text

    def _sure(self, title: str, question: str) -> bool:
        return QMessageBox.question(self, title, question) == QMessageBox.StandardButton.Yes

    def _ask_and_save(self) -> None:
        name = self._ask_name("Save Preset", "")
        if name:
            self._change(lambda: options.save_preset(self._wallpaper, name, self._current()))

    def _ask_and_rename(self, old: str) -> None:
        name = self._ask_name("Rename Preset", old)
        if name:
            self._change(lambda: options.rename_preset(self._wallpaper, old, name))

    def _ask_and_delete(self, name: str) -> None:
        if self._sure("Delete Preset", f"Delete the preset “{name}”? The wallpaper stays as it is."):
            self._change(lambda: options.delete_preset(self._wallpaper, name))

    def _change(self, change: Callable[[], None]) -> None:
        try:
            change()
        except OSError as exc:
            logger.error("Can't save presets: %s", exc)
            QMessageBox.warning(self, "Not Saved", f"Mural couldn't save this:\n{exc}")
        self.refresh()


def _plain(text: str) -> str:
    # Qt would take a single & for a shortcut.
    return text.replace("&", "&&")
