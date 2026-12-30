# mural/gui/automation.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The list of automation rules, and the windows to change one."""

from __future__ import annotations

import calendar
import json
import logging
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSignalBlocker, QSize, Qt
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from mural.config import DOWNLOAD_DIR
from mural.core import automation, wallpapers
from mural.core.automation import Rule
from mural.core.library import LibraryState, extra_folders
from mural.utils.properties import read_project

logger = logging.getLogger(__name__)

_WHEN = (
    ("app", "While an app is running"),
    ("audio", "While an app plays sound"),
    ("login", "Once, at login"),
    ("weekday", "Once a day, on these days"),
)
_THEN = (
    ("wallpaper", "Show a wallpaper"),
    ("playlist", "Show a playlist"),
    ("profile", "Load a profile"),
    ("pause", "Pause the wallpapers"),
)
_DATA = Qt.ItemDataRole.UserRole


def title_of(path: str) -> str:
    """The name of a wallpaper."""
    return str(read_project(path).get("title") or Path(path).stem) if path else ""


def _preview_of(path: Path) -> str:
    """The author's picture of a wallpaper, or an empty text."""
    if path.is_file():
        return str(path)
    named = str(read_project(path).get("preview") or "")
    for name in (named, "preview.jpg", "preview.png", "preview.gif"):
        if name and (path / name).is_file():
            return str(path / name)
    return ""


def describe(rule: Rule, playlists: Mapping[str, str], profiles: Mapping[str, str]) -> str:
    """A rule in words."""
    when = {
        "app": f"While {rule.app} is running",
        "audio": f"While {rule.app or 'any app'} plays sound",
        "login": "At login",
        "weekday": "On " + ", ".join(calendar.day_abbr[day] for day in rule.days),
    }[rule.when]
    gone = "(deleted)"
    then = {
        "wallpaper": f"show “{title_of(rule.target)}”" if Path(rule.target).exists() else f"show {gone}",
        "playlist": f"show playlist “{playlists.get(rule.target, gone)}”",
        "profile": f"load profile “{profiles.get(rule.target, gone)}”",
        "pause": "pause the wallpapers",
    }[rule.then]
    where = f" on {', '.join(rule.monitors)}" if rule.monitors else ""
    return f"{when}: {then}{where}"


class WallpaperChooser(QDialog):
    """Finds an installed wallpaper by name. Hidden age ratings aren't offered."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Choose a Wallpaper")
        self.resize(560, 460)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search wallpapers…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        row = QHBoxLayout()
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._show)
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())
        row.addWidget(self.list, 1)
        self._picture = QLabel()
        self._picture.setFixedSize(220, 220)
        self._picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self._picture)
        layout.addLayout(row, 1)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self._fill()
        self._show()

    def _fill(self) -> None:
        library = LibraryState()
        steam = [
            Path(root).expanduser() / "steamapps/workshop/content/431960"
            for root in ("~/.steam/steam", "~/.local/share/Steam",
                         "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
                         "~/snap/steam/common/.local/share/Steam")
        ]
        found = [
            (title_of(str(path)), path)
            for path in wallpapers.installed([*steam, DOWNLOAD_DIR, *extra_folders(library)])
            if not library.hidden_ratings or wallpapers.rating_of(path) not in library.hidden_ratings
        ]
        for title, path in sorted(found, key=lambda entry: entry[0].casefold()):
            item = QListWidgetItem(title)
            item.setData(_DATA, str(path))
            self.list.addItem(item)

    def _filter(self, text: str) -> None:
        words = text.casefold().split()
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setHidden(not all(word in item.text().casefold() for word in words))
        current = self.list.currentItem()
        if current is not None and current.isHidden():
            self.list.setCurrentItem(None)

    def _show(self, *_items: Any) -> None:
        path = self.path()
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(path))
        picture = QPixmap()
        if path:
            reader = QImageReader(_preview_of(Path(path)))
            reader.setDecideFormatFromContent(True)
            picture = QPixmap.fromImage(reader.read())
        if picture.isNull():
            self._picture.setText("No preview" if path else "")
        else:
            self._picture.setPixmap(picture.scaled(
                QSize(220, 220), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))

    def path(self) -> str:
        """The chosen wallpaper, or an empty text."""
        item = self.list.currentItem()
        return str(item.data(_DATA)) if item is not None else ""


class RuleDialog(QDialog):
    """Asks for everything about one rule.

    Args:
        rule: The rule to change, or ``None`` for a new one.
        playlists: Names by id.
        rotating: Ids of the playlists that go on by themselves.
        profiles: Names by id.
        monitors: Names of the monitors.
    """

    def __init__(
        self, rule: Rule | None, playlists: Mapping[str, str], rotating: set[str],
        profiles: Mapping[str, str], monitors: list[str], parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Change Rule" if rule else "New Rule")
        self.setMinimumWidth(460)
        self._id = rule.id if rule else str(uuid.uuid4())
        self._enabled = rule.enabled if rule else True
        self._rotating = rotating
        self._wallpaper = rule.target if rule and rule.then == "wallpaper" else ""

        layout = QVBoxLayout(self)
        self._form = form = QFormLayout()
        layout.addLayout(form)

        self.when = QComboBox()
        for key, text in _WHEN:
            self.when.addItem(text, key)
        form.addRow("When:", self.when)
        self.app = QComboBox()
        self.app.setEditable(True)
        self.app.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        form.addRow("App:", self.app)
        self._days_row = QWidget()
        row = QHBoxLayout(self._days_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.days = [QCheckBox(name) for name in calendar.day_abbr]
        for box in self.days:
            box.toggled.connect(self._check)
            row.addWidget(box)
        form.addRow("Days:", self._days_row)

        self.then = QComboBox()
        for key, text in _THEN:
            self.then.addItem(text, key)
        form.addRow("Then:", self.then)
        self.wallpaper = QPushButton()
        self.wallpaper.clicked.connect(self._choose_wallpaper)
        form.addRow("Wallpaper:", self.wallpaper)
        self.playlist, self.profile = QComboBox(), QComboBox()
        for box, names in ((self.playlist, playlists), (self.profile, profiles)):
            for key, name in names.items():
                box.addItem(name, key)
            box.currentIndexChanged.connect(self._check)
        form.addRow("Playlist:", self.playlist)
        form.addRow("Profile:", self.profile)
        self._monitors_row = QWidget()
        row = QHBoxLayout(self._monitors_row)
        row.setContentsMargins(0, 0, 0, 0)
        chosen = rule.monitors if rule else ()
        # One that isn't connected now stays part of the rule.
        self.monitors = {m: QCheckBox(m) for m in dict.fromkeys([*monitors, *chosen])}
        for name, box in self.monitors.items():
            box.setChecked(not chosen or name in chosen)
            box.toggled.connect(self._check)
            row.addWidget(box)
        row.addStretch()
        form.addRow("Monitors:", self._monitors_row)

        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet("font-size: 11px; color: #888;")
        layout.addWidget(self.note)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        if rule:
            self.when.setCurrentIndex(self.when.findData(rule.when))
            self.then.setCurrentIndex(self.then.findData(rule.then))
            for day in rule.days:
                self.days[day].setChecked(True)
            for box, kind in ((self.playlist, "playlist"), (self.profile, "profile")):
                if rule.then == kind:
                    box.setCurrentIndex(box.findData(rule.target))
        self._fill_apps(rule.app if rule else "")
        self.when.currentIndexChanged.connect(self._on_when)
        self.then.currentIndexChanged.connect(self._check)
        self.app.editTextChanged.connect(self._check)
        self._check()

    def _on_when(self) -> None:
        self._fill_apps(self.app.currentText())
        self._check()

    def _fill_apps(self, text: str) -> None:
        """Offer what is running, or playing sound, right now."""
        when = self.when.currentData()
        names = automation.running_apps() if when == "app" else set()
        if when == "audio":
            names = automation.playing_apps()
        with QSignalBlocker(self.app):
            self.app.clear()
            self.app.addItems(sorted(names))
            self.app.setEditText(text)
        self.app.lineEdit().setPlaceholderText("any app" if when == "audio" else "for example steam")

    def _choose_wallpaper(self) -> None:
        dialog = WallpaperChooser(self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.path():
            self._wallpaper = dialog.path()
            self._check()

    def rule(self) -> Rule | None:
        """What was chosen, or ``None`` if something is missing."""
        then = self.then.currentData()
        targets = {
            "wallpaper": self._wallpaper, "playlist": self.playlist.currentData(),
            "profile": self.profile.currentData(), "pause": "",
        }
        ticked = [m for m, box in self.monitors.items() if box.isChecked()]
        if self.monitors and not ticked and then in ("wallpaper", "playlist"):
            return None
        return Rule.from_json({
            "id": self._id, "enabled": self._enabled, "when": self.when.currentData(),
            "app": self.app.currentText(), "then": then, "target": targets[then] or "",
            "days": [i for i, box in enumerate(self.days) if box.isChecked()],
            # All of them means also those connected later.
            "monitors": [] if len(ticked) == len(self.monitors) else ticked,
        })

    def _check(self) -> None:
        """Show only what matters for this kind of rule."""
        when, then = self.when.currentData(), self.then.currentData()
        lasting = when in automation.WHILE
        self.then.model().item(self.then.findData("pause")).setEnabled(lasting)
        if then == "pause" and not lasting:
            self.then.setCurrentIndex(0)  # comes back here
            return
        for widget, visible in (
            (self.app, lasting), (self._days_row, when == "weekday"),
            (self.wallpaper, then == "wallpaper"), (self.playlist, then == "playlist"),
            (self.profile, then == "profile"),
            (self._monitors_row, then in ("wallpaper", "playlist") and len(self.monitors) > 1),
        ):
            self._form.setRowVisible(widget, visible)
        self.wallpaper.setText((title_of(self._wallpaper) or "Choose…").replace("&", "&&"))
        notes = [
            "Afterwards, your own wallpaper comes back." if lasting
            else "The wallpaper stays until you or another rule changes it."
        ]
        if then == "playlist" and not self.playlist.count():
            notes.append("There is no playlist yet. Create one in the Playlists tab first.")
        elif then == "playlist" and self.playlist.currentData() not in self._rotating:
            notes.append("This playlist has no interval, so only one of its wallpapers is shown.")
        if then == "profile" and not self.profile.count():
            notes.append("There is no profile yet. Save one first.")
        self.note.setText(" ".join(notes))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(self.rule() is not None)


class AutomationBox(QGroupBox):
    """All rules. Changes count at once, without the page's Save button."""

    def __init__(self, core: Any | None, parent: QWidget | None = None) -> None:
        super().__init__("Automation", parent)
        self._core = core
        self._rules: list[Rule] = []
        layout = QVBoxLayout(self)
        note = QLabel(
            "Change the wallpaper by itself. If several rules hold at the same time, the upper one counts. "
            "Changes here are saved at once."
        )
        note.setWordWrap(True)
        note.setStyleSheet("font-size: 11px; color: #888;")
        layout.addWidget(note)
        self.list = QListWidget()
        self.list.setFixedHeight(130)
        self.list.setWordWrap(True)
        self.list.itemChanged.connect(self._on_ticked)
        self.list.itemDoubleClicked.connect(lambda _item: self._edit())
        self.list.currentRowChanged.connect(self._update_buttons)
        layout.addWidget(self.list)
        row = QHBoxLayout()
        self.buttons: dict[str, QPushButton] = {}
        for text, act in (
            ("Add…", self._add), ("Change…", self._edit), ("Delete", self._delete),
            ("Up", lambda: self._move(-1)), ("Down", lambda: self._move(1)),
        ):
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, a=act: a())
            row.addWidget(button)
            self.buttons[text] = button
        row.addStretch()
        layout.addLayout(row)
        self.refresh()

    def set_core(self, core: Any | None) -> None:
        self._core = core
        self.refresh()

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh()  # which rules hold, and names of playlists

    def _ask(self, method: str) -> list[Any]:
        """The list a method of the service returns, empty if it can't answer."""
        if self._core is None:
            return []
        try:
            answer = getattr(self._core, method)()
            answer = json.loads(answer) if isinstance(answer, str) else answer
            if isinstance(answer, dict):
                answer = answer.get("playlists")
            return list(answer or [])
        except Exception:
            logger.debug("%s failed", method, exc_info=True)
            return []

    def refresh(self, row: int | None = None) -> None:
        """Show the rules as the service has them, and select *row*."""
        self._rules = [r for r in map(Rule.from_json, self._ask("GetRules")) if r is not None]
        active = set(self._ask("GetActiveRules"))
        playlists, profiles = ({p["id"]: p["name"] for p in self._ask(m)} for m in ("GetPlaylists", "GetProfiles"))
        row = self.list.currentRow() if row is None else row
        with QSignalBlocker(self.list):
            self.list.clear()
            for rule in self._rules:
                text = describe(rule, playlists, profiles)
                item = QListWidgetItem(text + "  — active now" if rule.id in active else text)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if rule.enabled else Qt.CheckState.Unchecked)
                self.list.addItem(item)
            self.list.setCurrentRow(min(row, len(self._rules) - 1))
        self._update_buttons()

    def _update_buttons(self, *_row: Any) -> None:
        row, last = self.list.currentRow(), len(self._rules) - 1
        for name, able in (
            ("Add…", self._core is not None), ("Change…", row >= 0), ("Delete", row >= 0),
            ("Up", row > 0), ("Down", 0 <= row < last),
        ):
            self.buttons[name].setEnabled(able)

    def _save(self, rules: list[Rule], row: int) -> None:
        try:
            ok = self._core.SetRules(json.dumps([rule.to_json() for rule in rules]))
        except Exception as exc:
            logger.error("SetRules failed: %s", exc)
            ok = False
        if not ok:
            QMessageBox.warning(self, "Not Saved", "Mural couldn't save the rules. Is its service running?")
        self.refresh(row)

    def _dialog(self, rule: Rule | None) -> Rule | None:
        playlists = self._ask("GetPlaylists")
        try:
            every = json.loads(self._core.GetPlaylistStatus()).get("global_interval_minutes", 0)
        except Exception:
            every = 0
        dialog = RuleDialog(
            rule, {p["id"]: p["name"] for p in playlists},
            {p["id"] for p in playlists if p.get("interval_minutes") or every},
            {p["id"]: p["name"] for p in self._ask("GetProfiles")},
            list(map(str, self._ask("GetMonitors"))), self,
        )
        return dialog.rule() if dialog.exec() == QDialog.DialogCode.Accepted else None

    def _add(self) -> None:
        rule = self._dialog(None)
        if rule:
            self._save([*self._rules, rule], len(self._rules))

    def _edit(self) -> None:
        row = self.list.currentRow()
        rule = self._dialog(self._rules[row]) if row >= 0 else None
        if rule:
            self._save([*self._rules[:row], rule, *self._rules[row + 1:]], row)

    def _delete(self) -> None:
        row = self.list.currentRow()
        question = f"Delete this rule?\n\n{self.list.item(row).text()}"
        if QMessageBox.question(self, "Delete Rule", question) == QMessageBox.StandardButton.Yes:
            self._save([*self._rules[:row], *self._rules[row + 1:]], row)

    def _move(self, by: int) -> None:
        row, rules = self.list.currentRow(), list(self._rules)
        rules[row], rules[row + by] = rules[row + by], rules[row]
        self._save(rules, row + by)

    def _on_ticked(self, item: QListWidgetItem) -> None:
        row = self.list.row(item)
        rule = Rule.from_json({
            **self._rules[row].to_json(), "enabled": item.checkState() == Qt.CheckState.Checked,
        })
        if rule and rule != self._rules[row]:
            self._save([*self._rules[:row], rule, *self._rules[row + 1:]], row)
