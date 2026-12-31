# mural/gui/community_tab.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The Community tab, while there is no service behind it. It never uses the network."""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

# True brings back the browser in platform_tab.py, once there is a service.
IS_OPEN = False


class MessagePage(QWidget):
    """A title, a sentence and some buttons in the middle of the page."""

    def __init__(self, title: str, text: str, buttons: dict[str, Callable[[], None]]) -> None:
        super().__init__()
        column = QVBoxLayout(self)
        column.setSpacing(12)
        column.addStretch()
        self.title, self.text = QLabel(title), QLabel(text)
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.5)
        font.setBold(True)
        self.title.setFont(font)
        for label in (self.title, self.text):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            column.addWidget(label)
        row = QHBoxLayout()
        row.addStretch()
        self.buttons: dict[str, QPushButton] = {}
        for name, action in buttons.items():
            self.buttons[name] = button = QPushButton(name)
            button.clicked.connect(lambda _=False, act=action: act())
            row.addWidget(button)
        row.addStretch()
        column.addLayout(row)
        column.addStretch()


class CommunityTab(MessagePage):
    """Says that the community isn't open yet, and where to find or make wallpapers until then."""

    workshop_wanted: ClassVar[Signal] = Signal()
    create_wanted: ClassVar[Signal] = Signal()

    def __init__(self) -> None:
        super().__init__(
            "Community isn't open yet",
            "It will be a place to share wallpapers you made with Mural, and to find those of others.",
            {
                # Not the signals themselves: they don't exist before the widget does.
                "Open Steam Workshop": lambda: self.workshop_wanted.emit(),
                "Make a Wallpaper": lambda: self.create_wanted.emit(),
            },
        )
