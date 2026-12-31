# mural/gui/selection_bar.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What can be done with several selected wallpapers at once."""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QMenu, QPushButton, QWidget

from mural.gui.wallpaper_card import WallpaperInfo, fill_with_ratings


class SelectionBar(QWidget):
    """Buttons that are there while several wallpapers are selected."""

    favourite: ClassVar[Signal] = Signal(bool)
    playlist: ClassVar[Signal] = Signal()
    rating: ClassVar[Signal] = Signal(str)
    nothing: ClassVar[Signal] = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self._all_favourites = False
        self.star = QPushButton()
        self.star.clicked.connect(lambda: self.favourite.emit(not self._all_favourites))
        self.add = QPushButton("Add to Playlist")
        self.add.clicked.connect(lambda: self.playlist.emit())
        self.rate = QPushButton("Set Age Rating")
        menu = QMenu(self.rate)
        fill_with_ratings(menu, self.rating.emit)
        for action in menu.actions():
            action.setCheckable(False)
        self.rate.setMenu(menu)
        self.none = QPushButton("Select None")
        self.none.setToolTip("Esc")
        self.none.clicked.connect(lambda: self.nothing.emit())
        for button in (self.star, self.add, self.rate, self.none):
            row.addWidget(button)
        # The wallpapers must not move when it appears under a click.
        policy = self.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.setSizePolicy(policy)
        self.show_for([], lambda _path: False)

    def show_for(self, infos: list[WallpaperInfo], is_favourite: Callable[[str], bool]) -> None:
        """Offer what makes sense for *infos*."""
        several = len(infos) > 1
        self._all_favourites = several and all(is_favourite(info.path) for info in infos)
        self.star.setText("Remove from Favourites" if self._all_favourites else "Add to Favourites")
        self.setVisible(several)
