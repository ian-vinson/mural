# mural/gui/welcome.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The guide for new users: is everything there, and where is what."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from html import escape

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from mural.config import CONFIG_DIR, MONITORS_FILE, SETTINGS_FILE
from mural.gui.icon import app_icon

logger = logging.getLogger(__name__)

SEEN_FILE = CONFIG_DIR / "welcome.json"

Action = Callable[[], object]


def is_new_user() -> bool:
    """Whether nobody has used Mural here, or seen this guide."""
    return not any(file.exists() for file in (SEEN_FILE, SETTINGS_FILE, MONITORS_FILE))


def remember_seen() -> None:
    """Don't open the guide by itself again."""
    try:
        SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        SEEN_FILE.write_text(json.dumps({"seen": True}), encoding="utf-8")
    except OSError as exc:
        logger.warning("Can't remember that the guide was seen: %s", exc)


@dataclass(frozen=True)
class Checks:
    """What the guide asks and can do. It never does anything without a click."""

    steam: Callable[[], bool]
    wallpaper_engine: Callable[[], bool]
    wallpapers: Callable[[], int]
    engine: Callable[[], bool]
    helper: Callable[[], bool]
    at_login: Callable[[], bool]

    get_steam: Action
    show_in_store: Action
    open_workshop: Action
    add_folder: Action
    how_to_install: Action
    choose_engine: Action
    look_for_engine: Action
    start_helper: Action
    start_at_login: Action
    open_library: Action


@dataclass(frozen=True)
class Step:
    """One page. *fine* is ``None`` where there is nothing to check."""

    title: str
    text: str
    fine: bool | None = None
    buttons: tuple[tuple[str, Action], ...] = ()


class WelcomeGuide(QDialog):
    """Seven short steps. Esc or "Skip Guide" leaves it at any time."""

    def __init__(self, checks: Checks, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Welcome Guide")
        self._checks = checks
        self._steps = (
            self._welcome, self._steam, self._wallpaper_engine, self._engine, self._helper, self._places, self._done,
        )
        self._now = 0

        column = QVBoxLayout(self)
        column.setContentsMargins(24, 20, 24, 16)
        column.setSpacing(12)
        self.count = QLabel()
        self.title = QLabel()
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.5)
        font.setBold(True)
        self.title.setFont(font)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.TextFormat.RichText)
        self.text.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        picture = QLabel()
        picture.setPixmap(app_icon().pixmap(QSize(64, 64), self.devicePixelRatioF()))
        picture.setAccessibleName("Mural")
        words = QVBoxLayout()
        words.addWidget(self.count)
        words.addWidget(self.title)
        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(picture)
        head.addLayout(words, 1)
        column.addLayout(head)
        column.addWidget(self.text)
        self._actions = QHBoxLayout()
        column.addLayout(self._actions)
        column.addStretch()

        row = QHBoxLayout()
        self.skip = QPushButton("Skip Guide")
        self.skip.clicked.connect(self.reject)
        row.addWidget(self.skip)
        row.addStretch()
        self.back = QPushButton("Back")
        self.back.clicked.connect(lambda: self.go(self._now - 1))
        row.addWidget(self.back)
        self.next = QPushButton()
        self.next.clicked.connect(self._forward)
        row.addWidget(self.next)
        column.addLayout(row)
        # Enter means Next, unless another button has the focus.
        for button in (self.skip, self.back):
            button.setAutoDefault(False)
        self.next.setDefault(True)

        # The same for every step, so the buttons stay where they are.
        self.setMinimumWidth(600)
        self.setMinimumHeight(max(self._height_of(number) for number in range(len(self._steps))))
        self.finished.connect(lambda _result: remember_seen())
        self.go(0)
        self.next.setFocus()

    def go(self, number: int) -> None:
        """Show a step, looking again at what it's about."""
        self._now = max(0, min(number, len(self._steps) - 1))
        last = self._now == len(self._steps) - 1
        step = self._steps[self._now]()
        self.count.setText(f"Step {self._now + 1} of {len(self._steps)}")
        self.title.setText(step.title)
        sign = "" if step.fine is None else "✓ " if step.fine else "⚠ "
        self.text.setText(sign + step.text)
        while self._actions.count():
            widget = self._actions.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        for text, action in step.buttons:
            button = QPushButton(text)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, act=action: self._do(act))
            self._actions.addWidget(button)
        self._actions.addStretch()
        self.back.setEnabled(self._now > 0)
        self.skip.setVisible(not last)
        self.next.setText("Open Library" if last else "Next")

    def _height_of(self, number: int) -> int:
        self.go(number)
        self.layout().activate()
        return self.layout().totalHeightForWidth(600)

    def buttons(self) -> dict[str, QPushButton]:
        """What the current step offers, by its text."""
        found = (self._actions.itemAt(i).widget() for i in range(self._actions.count()))
        return {button.text(): button for button in found if button}

    def _do(self, action: Action) -> None:
        action()
        self.go(self._now)
        # The button that had the focus is gone.
        self.next.setFocus()

    def _forward(self) -> None:
        if self._now == len(self._steps) - 1:
            self._checks.open_library()
            self.accept()
        else:
            self.go(self._now + 1)
            self.next.setFocus()

    # --- the steps ----------------------------------------------------------------

    def _welcome(self) -> Step:
        return Step(
            "Welcome to Mural",
            "Mural shows moving wallpapers on your desktop. This short guide checks that everything is ready."
            "<br><br>You can skip it and open it again from the Help menu.",
        )

    def _again(self) -> tuple[str, Action]:
        return ("Check Again", lambda: None)  # every step looks again when it's shown

    def _steam(self) -> Step:
        if self._checks.steam():
            return Step("Steam", "Steam is installed.", True)
        return Step(
            "Steam",
            "Mural couldn't find Steam. Wallpapers from the Workshop come through Steam. "
            "Install it, add a folder with your own wallpapers, or make some in the Create tab.",
            False,
            (("Get Steam", self._checks.get_steam), ("Add Folder…", self._checks.add_folder), self._again()),
        )

    def _wallpaper_engine(self) -> Step:
        if not self._checks.wallpaper_engine():
            return Step(
                "Wallpaper Engine",
                "Mural needs files from Wallpaper Engine to show most wallpapers. You have to own it on Steam and "
                "install it there. It doesn't have to run.",
                False,
                (("Show in Steam's Store", self._checks.show_in_store), self._again()),
            )
        count = self._checks.wallpapers()
        if count:
            found = "1 wallpaper" if count == 1 else f"{count} wallpapers"
            return Step("Wallpaper Engine", f"Wallpaper Engine is installed. Mural found {found}.", True)
        return Step(
            "Wallpaper Engine",
            "Wallpaper Engine is installed, but there are no wallpapers yet. Subscribe to some in the Steam Workshop, "
            "and Steam downloads them.",
            True,
            (("Open Workshop", self._checks.open_workshop), self._again()),
        )

    def _engine(self) -> Step:
        if self._checks.engine():
            return Step("The engine", "The program that draws wallpapers is ready.", True)
        return Step(
            "The engine",
            "The program that draws wallpapers is missing. Without it, Mural can't show anything. "
            "If you already have it, choose the file.",
            False,
            (
                ("Choose File…", self._checks.choose_engine),
                ("How to Install", self._checks.how_to_install),
                ("Check Again", self._checks.look_for_engine),
            ),
        )

    def _helper(self) -> Step:
        title = "Mural's helper"
        at_login = () if self._checks.at_login() else (("Start at Every Login", self._checks.start_at_login),)
        if self._checks.helper():
            text = "Mural's helper is running. It keeps your wallpapers going when this window is closed."
            if at_login:
                text += "<br><br>It doesn't start by itself yet when you log in."
            return Step(title, text, True, at_login)
        return Step(
            title,
            "Mural's helper isn't running, so wallpapers can't change.",
            False,
            (("Start It", self._checks.start_helper), *at_login),
        )

    def _places(self) -> Step:
        return Step("Where things are", "<br><br>".join(
            f"<b>{escape(place)}</b>: {what}" for place, what in (
                ("Library", "click a wallpaper, then <i>Set as Wallpaper</i>."),
                ("Panel on the right", "the options of a wallpaper, and which monitor shows it."),
                ("Create", "make wallpapers from your own pictures and videos."),
                ("Playlist", "change wallpapers by themselves."),
                ("Community", "isn't open yet."),
                ("Settings", "pausing, picture quality and colours."),
                ("Tray icon", "next wallpaper, pause, stop, mute, and closing Mural."),
            )
        ))

    def _done(self) -> Step:
        missing = [name for name, there in (
            ("Steam", self._checks.steam()),
            ("Wallpaper Engine", self._checks.wallpaper_engine()),
            ("the program that draws wallpapers", self._checks.engine()),
            ("Mural's helper", self._checks.helper()),
        ) if not there]
        if missing:
            return Step("Almost ready", f"You can start, but this is still missing: {', '.join(missing)}.", False)
        return Step("You're ready", "Choose your first wallpaper.", True)
