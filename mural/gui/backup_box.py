# mural/gui/backup_box.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Making a backup and restoring one, in the Settings."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any, ClassVar

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from mural.core import backup
from mural.core.backup import Backup, BackupError
from mural.gui import look

logger = logging.getLogger(__name__)
_FILES = f"Backups of Mural (*{backup.ENDING});;All files (*)"


class BackupBox(QGroupBox):
    """Two buttons, and what they do."""

    # Changes that wait to be saved have to be saved now.
    about_to_read: ClassVar[Signal] = Signal()
    # Everything was replaced.
    restored: ClassVar[Signal] = Signal()

    def __init__(self, core: Any | None = None, parent: QWidget | None = None) -> None:
        super().__init__("Backup", parent)
        self.core = core
        column = QVBoxLayout(self)
        row = QHBoxLayout()
        self.make = QPushButton("Make a Backup…")
        self.make.clicked.connect(self._make)
        self.restore = QPushButton("Restore a Backup…")
        self.restore.clicked.connect(self._restore)
        row.addWidget(self.make)
        row.addWidget(self.restore)
        row.addStretch()
        column.addLayout(row)
        note = QLabel(
            "One file with your settings, monitors, playlists, favourites, age ratings, wallpaper options, presets, "
            "profiles and automation. It has no wallpapers, and no passwords or keys."
        )
        note.setWordWrap(True)
        look.text(note, "muted", 11)
        column.addWidget(note)

    # --- making ---------------------------------------------------------------------

    def _make(self) -> None:
        name = str(Path.home() / f"mural-{date.today().isoformat()}{backup.ENDING}")
        path, _ = QFileDialog.getSaveFileName(self, "Make a Backup", name, _FILES)
        if not path:
            return
        target = Path(path if path.endswith(backup.ENDING) else path + backup.ENDING)
        if str(target) != path and target.exists() and not self._sure(f"Replace {target.name}?"):
            return
        self.about_to_read.emit()
        try:
            made = backup.current()
            backup.write(target, made)
        except BackupError as exc:
            _say(self, QMessageBox.Icon.Warning, "No Backup", str(exc))
            return
        _say(self, QMessageBox.Icon.Information, "Backup Saved", "\n\n".join([f"Saved as {target}", *not_in_it(made)]))

    def _sure(self, question: str) -> bool:
        return QMessageBox.question(self, "Make a Backup", question) == QMessageBox.StandardButton.Yes

    # --- restoring ------------------------------------------------------------------

    def _restore(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Restore a Backup", str(Path.home()), _FILES)
        if not path:
            return
        self.about_to_read.emit()
        try:
            chosen = backup.read(Path(path))
            text = summary(chosen)
        except BackupError as exc:
            _say(self, QMessageBox.Icon.Warning, "Can't Restore This", f"{exc}\n\nNothing was changed.")
            return
        if not text:
            _say(self, QMessageBox.Icon.Information, "Nothing to Restore", "Everything is already as in this backup.")
            return
        if RestoreDialog(chosen, text, self).exec() != QDialog.DialogCode.Accepted:
            return
        try:
            before = self._use(path, chosen)
        except BackupError as exc:
            _say(self, QMessageBox.Icon.Warning, "Not Restored", str(exc))
            return
        self.restored.emit()
        _say(self, QMessageBox.Icon.Information, "Backup Restored",
             f"Everything as it was before is in this file, so you can go back:\n{before}")

    def _use(self, path: str, chosen: Backup) -> str:
        """Let the helper do it, which would otherwise save over it. Returns the file with what was before."""
        if self.core is None:
            return str(backup.restore(chosen))
        try:
            answer = json.loads(self.core.RestoreBackup(path))
        except Exception as exc:
            logger.error("The helper can't restore a backup: %s", exc)
            raise BackupError(f"Mural's helper didn't answer: {exc}") from exc
        if answer.get("error"):
            raise BackupError(answer["error"])
        return answer["before"]


def not_in_it(made: Backup) -> list[str]:
    """What somebody has to take care of besides the backup."""
    texts = []
    if made.creations:
        texts.append("Your own creations are not in it. Export each of them in the Create tab:\n" + _list(made.creations))
    if made.left_out:
        texts.append("These look like passwords or keys, so they were left out:\n"
                     + _list([f"{option} of {name}" for name, option in made.left_out]))
    return texts


def summary(chosen: Backup) -> str:
    """What restoring *chosen* changes, or an empty text."""
    changes = backup.compare(chosen)
    if not changes:
        return ""
    texts = [f"{change.title}\n{_list(change.lines)}" for change in changes]
    missing = backup.missing(chosen)
    if missing:
        texts.append(
            "Wallpapers that aren't on this PC. They stay in your lists, and are skipped until you have them\n"
            + _list([backup.title_of(path) for path in missing])
        )
    here = {name.casefold() for name in backup.creations()}
    lost = [name for name in chosen.creations if name.casefold() not in here]
    if lost:
        texts.append("Your own creations that aren't on this PC. Import the files you exported\n" + _list(lost))
    if chosen.left_out:
        texts.append("Passwords and keys that aren't in the backup. Those on this PC stay, others you type again\n"
                     + _list([f"{option} of {name}" for name, option in chosen.left_out]))
    return "\n\n".join(texts)


def _list(lines: list[str]) -> str:
    return "\n".join(f"  • {line}" for line in lines)


def _say(parent: QWidget, icon: QMessageBox.Icon, title: str, text: str) -> None:
    box = QMessageBox(icon, title, text, QMessageBox.StandardButton.Ok, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)  # it has names from files
    box.exec()


class RestoreDialog(QDialog):
    """Shows what will change before it does."""

    def __init__(self, chosen: Backup, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Restore a Backup")
        self.resize(look.grown(620), look.grown(460))
        column = QVBoxLayout(self)
        try:
            made = f" from {datetime.fromisoformat(chosen.created):%d %B %Y, %H:%M}"
        except ValueError:
            made = ""
        title = QLabel(f"Restoring this backup{made} changes:")
        title.setTextFormat(Qt.TextFormat.PlainText)
        look.text(title, "plain", bold=True)
        column.addWidget(title)
        self.text = QPlainTextEdit(text)
        self.text.setReadOnly(True)
        self.text.setAccessibleName("What will change")
        self.text.setTabChangesFocus(True)
        column.addWidget(self.text, 1)
        note = QLabel("Everything as it is now is saved first, so you can go back.")
        look.text(note, "muted", 11)
        column.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.restore = buttons.addButton("Restore", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)
