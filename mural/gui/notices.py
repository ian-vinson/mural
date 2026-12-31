# mural/gui/notices.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What the window says when something that Mural needs is missing."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPalette
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from mural.backend import steam
from mural.backend.discovery import find_assets_path

ENGINE_PAGE = "https://github.com/ian-vinson/linux-wallpaperengine#readme"
STORE_PAGE = "https://store.steampowered.com/app/431960/"
STEAM_PAGE = "https://store.steampowered.com/about/"

ENGINE_MISSING = "The program that draws wallpapers is missing. Without it, Mural can't show anything."


def open_link(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


class EngineNotice(QFrame):
    """A bar across the window while there is no engine."""

    choose = Signal()
    check_again = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # A style sheet here would keep the desktop's colours from reaching the buttons.
        self.setAutoFillBackground(True)
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor("#FFE08A"))
        palette.setColor(QPalette.ColorRole.WindowText, QColor("#2B2100"))
        self.setPalette(palette)

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        self._text = QLabel()
        self._text.setWordWrap(True)
        row.addWidget(self._text, 1)
        for text, action in (
            ("How to Install", lambda: open_link(ENGINE_PAGE)),
            ("Choose File…", self.choose.emit),
            ("Check Again", self.check_again.emit),
        ):
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, act=action: act())
            row.addWidget(button)
        self.show_missing(False)

    def show_missing(self, missing: bool, again: bool = False) -> None:
        """Show the bar if the engine is *missing*; *again* if somebody just asked to look for it."""
        if again or not missing:
            self._text.setText(
                ("Still not found. " if again else "") + ENGINE_MISSING + " If you already have it, choose the file."
            )
        self.setVisible(missing)


class HiddenNews(QFrame):
    """A line above the library that says that new wallpapers aren't shown, and why."""

    show_them = Signal()
    dismissed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 6, 4)
        self.text = QLabel()
        self.text.setWordWrap(True)
        row.addWidget(self.text, 1)
        self.show_button = QPushButton("Clear Filters")
        self.show_button.clicked.connect(lambda: self.show_them.emit())
        row.addWidget(self.show_button)
        dismiss = QPushButton("OK")
        dismiss.setToolTip("Don't say this about these wallpapers again")
        dismiss.clicked.connect(lambda: self.dismissed.emit())
        row.addWidget(dismiss)
        self.hide()

    def tell(self, by_rating: int, ratings: list[str], by_filter: int) -> None:
        """Say how many are hidden *by_rating*, namely by these *ratings*, and how many *by_filter*."""
        said = []
        if by_rating:
            said.append(f"{_new(by_rating)} hidden by age rating ({', '.join(ratings)}). "
                        f"The Ratings button can show {'it' if by_rating == 1 else 'them'}.")
        if by_filter:
            said.append(f"{_new(by_filter)} hidden by the search or a filter.")
        self.text.setText(" ".join(said))
        self.show_button.setVisible(bool(by_filter))
        self.setVisible(bool(said))


def _new(count: int) -> str:
    return "1 new wallpaper is" if count == 1 else f"{count} new wallpapers are"


class EmptyLibrary(QWidget):
    """Instead of the wallpapers while there are none: why, and what to do."""

    add_folder = Signal()
    open_workshop = Signal()
    check_again = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setSpacing(12)
        column.addStretch()
        self.title = QLabel()
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.5)
        font.setBold(True)
        self.title.setFont(font)
        self.text = QLabel()
        for label in (self.title, self.text):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            column.addWidget(label)
        row = QHBoxLayout()
        row.addStretch()
        self.get_steam = self._button(row, "Get Steam", lambda: open_link(STEAM_PAGE))
        self.get_wallpaper_engine = self._button(row, "Show in Steam's Store", lambda: open_link(STORE_PAGE))
        self.workshop = self._button(row, "Open Workshop", self.open_workshop.emit)
        self._button(row, "Add Folder…", self.add_folder.emit)
        self._button(row, "Check Again", self.check_again.emit)
        row.addStretch()
        column.addLayout(row)
        column.addStretch()

    @staticmethod
    def _button(row: QHBoxLayout, text: str, action) -> QPushButton:
        button = QPushButton(text)
        button.clicked.connect(lambda: action())
        row.addWidget(button)
        return button

    def explain(self, folders: list[Path]) -> None:
        """Say what is missing. *folders* were added by hand."""
        has_steam = bool(steam.installations())
        wallpaper_engine = has_steam and find_assets_path() is not None
        if wallpaper_engine:
            title = "No wallpapers yet"
            text = (
                "Subscribe to wallpapers in the Steam Workshop. Steam downloads them, and then they appear here. "
                "You can also add a folder with your own."
            )
        elif has_steam:
            title = "Mural couldn't find Wallpaper Engine"
            text = (
                "Mural needs files from Wallpaper Engine to show most wallpapers. You have to own it on Steam and "
                "install it there. It doesn't have to run. You can also add a folder with your own videos."
            )
        else:
            title = "Mural couldn't find Steam"
            text = (
                "Wallpapers from the Workshop come through Steam. Install it, or add a folder with your own videos."
            )
        text += " Or make your own from a picture or video in the Create tab."
        if folders:
            text += "\n\nThere are no wallpapers in the " + (
                "folder you added: " if len(folders) == 1 else "folders you added: "
            ) + ", ".join(map(str, folders))
        self.title.setText(title)
        self.text.setText(text)
        self.get_steam.setVisible(not has_steam)
        self.get_wallpaper_engine.setVisible(has_steam and not wallpaper_engine)
        self.workshop.setVisible(wallpaper_engine)
