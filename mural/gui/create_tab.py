# mural/gui/create_tab.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The Create tab: a list of the wallpapers somebody made, and the page to make one."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any, ClassVar

from PySide6.QtCore import QFile, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from mural.core import creations
from mural.core.creations import Found, Package
from mural.gui import look
from mural.gui.creation_editor import Editor, Job, ask, ask_where, heading, say
from mural.utils import creation, thumbnail_gen
from mural.utils.creation import CreationError

logger = logging.getLogger(__name__)

_PICTURES = f"Pictures ({' '.join('*' + ending for ending in creation.PICTURES)})"
_VIDEOS = f"Videos ({' '.join('*' + ending for ending in creation.VIDEOS)})"
EFFECTS = "Effects are coming later."
_KINDS = {creation.PICTURE: "Picture", creation.VIDEO: "Video"}


def to_trash(folder: Path) -> bool:
    """Move *folder* to the desktop's trash. ``False`` if there is none for it."""
    moved = QFile.moveToTrash(str(folder))
    return moved[0] if isinstance(moved, tuple) else bool(moved)


def when(changed: float, today: date | None = None) -> str:
    day, today = datetime.fromtimestamp(changed).date(), today or date.today()
    ago = (today - day).days
    if ago in (0, 1):
        return ("today", "yesterday")[ago]
    return f"{day.day} {day:%B}" + (f" {day.year}" if day.year != today.year else "")


def size_text(size: int) -> str:
    return f"{size / 1024**3:.1f} GB" if size >= 1024**3 else f"{size / 1024**2:.1f} MB" if size >= 1024**2 \
        else f"{max(1, round(size / 1024))} KB"


class Row(QFrame):
    """One creation with its buttons."""

    def __init__(self, found: Found, actions: dict[str, Callable[[Path], None]]) -> None:
        super().__init__()
        self.found = found
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        row = QHBoxLayout(self)
        picture = QLabel()
        width, height = look.grown(150), look.grown(84)
        picture.setFixedSize(width, height)
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        file = thumbnail_gen.preview_of(found.folder) if found.made else None
        pixmap = QPixmap(str(file)) if file else QPixmap()
        if not pixmap.isNull():
            ratio = self.devicePixelRatioF()
            pixmap = pixmap.scaled(
                round(width * ratio), round(height * ratio), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            pixmap.setDevicePixelRatio(ratio)
            picture.setPixmap(pixmap)
        row.addWidget(picture)
        texts = QVBoxLayout()
        texts.addStretch()
        self.name = QLabel(found.name)
        look.text(self.name, "plain", bold=True)
        self.about = QLabel(
            f"{_KINDS[found.made.type]} · {found.made.age_rating} · changed {when(found.changed)}" if found.made
            else "It can't be used. " + " ".join(found.mistakes))
        look.text(self.about, "muted" if found.made else "warning", 12)
        for label in (self.name, self.about):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            # A long name must not push the buttons out of the window.
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            texts.addWidget(label)
        texts.addStretch()
        row.addLayout(texts, 1)
        self.buttons: dict[str, QPushButton] = {}
        for text, action in actions.items():
            if found.made is None and text not in ("Show in Folder", "Delete"):
                continue
            self.buttons[text] = button = QPushButton(text)
            button.setAccessibleName(f"{text.rstrip('…')}: {found.name}")
            button.clicked.connect(lambda _=False, act=action: act(found.folder))
            row.addWidget(button)


class ImportDialog(QDialog):
    """Shows what is in a ``.mural`` file before anything of it is added."""

    def __init__(self, package: Package, hidden: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import a Wallpaper")
        self.resize(look.grown(560), look.grown(420))
        column = QVBoxLayout(self)
        title = QLabel(f"This is in {creation.short(package.path.name)}:")
        title.setTextFormat(Qt.TextFormat.PlainText)
        look.text(title, "plain", bold=True)
        column.addWidget(title)
        self.text = QPlainTextEdit(contents(package))
        self.text.setReadOnly(True)
        self.text.setTabChangesFocus(True)
        self.text.setAccessibleName("What is in the file")
        column.addWidget(self.text, 1)
        self.notes = []
        if package.is_here:
            self.notes.append("You have this wallpaper already. That one stays, and this is added as a copy.")
        if hidden:
            self.notes.append("Your Library hides wallpapers with this age rating.")
        for text in self.notes:
            note = QLabel(text)
            note.setWordWrap(True)
            look.text(note, "warning", 12)
            column.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.add = buttons.addButton("Add to Library", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)


def contents(package: Package) -> str:
    """What is in a file, as text."""
    made = package.made
    lines = [
        f"Name: {made.name}", f"Creator: {made.creator or 'not given'}", f"Tags: {', '.join(made.tags) or 'none'}",
        f"Age rating: {made.age_rating} (chosen by its creator)", f"Type: {_KINDS[made.type]}", "", "Files:",
        *(f"  • {name}, {size_text(size)}" for name, size in package.files),
    ]
    if package.left_out:
        lines += ["", "Files that don't belong to it and are left out:", *(f"  • {name}" for name in package.left_out)]
    return "\n".join(lines)


class StartPage(QWidget):
    """What can be made, and what was made."""

    def __init__(self, tab: CreateTab) -> None:
        super().__init__()
        self._tab = tab
        column = QVBoxLayout(self)
        column.setContentsMargins(40, 28, 40, 20)
        column.setSpacing(14)
        column.addWidget(heading("Make a wallpaper"))
        row = QHBoxLayout()
        self.from_picture, self.from_video = QPushButton("From a Picture…"), QPushButton("From a Video…")
        for button, kind in ((self.from_picture, creation.PICTURE), (self.from_video, creation.VIDEO)):
            button.setMinimumSize(look.grown(200), look.grown(74))
            button.clicked.connect(lambda _=False, what=kind: tab.choose(what))
            row.addWidget(button)
        row.addSpacing(20)
        self.import_button = QPushButton("Import a .mural File…")
        self.import_button.clicked.connect(tab.import_one)
        row.addWidget(self.import_button, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch()
        column.addLayout(row)
        column.addSpacing(14)
        column.addWidget(heading("My creations"))
        self.nothing = QLabel("Nothing yet. Start with a picture or a video. Mural copies it, and your original stays as it is.")
        self.nothing.setWordWrap(True)
        look.text(self.nothing, "muted")
        column.addWidget(self.nothing)
        inside = QWidget()
        self._list = QVBoxLayout(inside)
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(inside)
        column.addWidget(scroll, 1)
        self.rows: list[Row] = []
        bottom = QHBoxLayout()
        self.note = QLabel(EFFECTS)
        look.text(self.note, "muted", 12)
        bottom.addWidget(self.note, 1)
        self.give_up = QPushButton("Cancel")
        self.give_up.hide()
        bottom.addWidget(self.give_up)
        column.addLayout(bottom)

    def show_made(self) -> None:
        """Read the creations again."""
        tab = self._tab
        for row in self.rows:
            self._list.removeWidget(row)
            row.hide()
            row.deleteLater()
        self.rows = [
            Row(found, {
                "Edit": tab.edit, "Duplicate": tab.duplicate, "Export…": tab.export,
                "Show in Folder": tab.show_folder, "Delete": tab.delete,
            }) for found in creations.all_made()
        ]
        for at, row in enumerate(self.rows):
            self._list.insertWidget(at, row)
        self.nothing.setVisible(not self.rows)


class CreateTab(QStackedWidget):
    """Both pages, and everything that can be done with a creation.

    Signals:
        changed: The creations aren't the same any more. The folder that was saved, or an empty text.
        apply_wanted: Folder and monitor to show it on.
    """

    changed: ClassVar[Signal] = Signal(str)
    apply_wanted: ClassVar[Signal] = Signal(str, str)

    def __init__(
        self, shown_on: Callable[[str], list[str]] = lambda _path: [],
        is_hidden: Callable[[str], bool] = lambda _rating: False,
    ) -> None:
        super().__init__()
        self._shown_on, self._is_hidden = shown_on, is_hidden
        self._job: Job | None = None
        self.start, self.editor = StartPage(self), Editor()
        self.addWidget(self.start)
        self.addWidget(self.editor)
        self.start.give_up.clicked.connect(self._give_up)
        self.editor.closed.connect(self._show_start)
        self.editor.saved.connect(self.changed)
        self.editor.apply_wanted.connect(self.apply_wanted)

    @property
    def is_editing(self) -> bool:
        return self.currentWidget() is self.editor

    def refresh(self) -> None:
        """Look what is there now. For whenever this page is opened."""
        if not self.is_editing:
            self.start.show_made()

    def _show_start(self) -> None:
        self.setCurrentWidget(self.start)
        self.refresh()

    # --- making and changing --------------------------------------------------------

    def choose(self, kind: str) -> None:
        """Ask for a picture or video, and open it."""
        title, files = ("From a Picture", _PICTURES) if kind == creation.PICTURE else ("From a Video", _VIDEOS)
        path, _ = QFileDialog.getOpenFileName(self, title, str(Path.home()), f"{files};;All files (*)")
        if path:
            self.make_from(Path(path))

    def make_from(self, source: Path) -> None:
        # Whoever made one before is probably making this one too.
        creator = next((one.made.creator for one in creations.all_made() if one.made and one.made.creator), "")
        self._open(lambda: self.editor.start(source, creator))

    def edit(self, folder: Path) -> None:
        self._open(lambda: self.editor.edit(folder))

    def _open(self, how: Callable[[], None]) -> None:
        if self._job:
            return
        try:
            self.setCurrentWidget(self.editor)
            how()
        except CreationError as exc:
            self._show_start()
            say(self, "Can't Use This", str(exc))

    # --- the list -------------------------------------------------------------------

    def _run(self, work: Callable[[creations.Stop], Any], done: Callable[[Any], None], text: str) -> None:
        if self._job:
            return
        job = self._job = Job(work)

        def _finish() -> None:
            self._job = None
            self.start.give_up.hide()
            self.start.note.setText(EFFECTS)
            for button in self._buttons():
                button.setEnabled(True)

        def _done(result: Any) -> None:
            _finish()
            done(result)

        def _failed(why: str) -> None:
            _finish()
            if why:
                say(self, "That Didn't Work", why)

        job.done.connect(_done)
        job.failed.connect(_failed)
        for button in self._buttons():
            button.setEnabled(False)
        self.start.note.setText(text)
        self.start.give_up.setEnabled(True)
        self.start.give_up.show()
        job.start()

    def _buttons(self) -> list[QPushButton]:
        page = self.start
        return [page.from_picture, page.from_video, page.import_button,
                *(button for row in page.rows for button in row.buttons.values())]

    def _give_up(self) -> None:
        if self._job:
            self.start.give_up.setEnabled(False)
            self._job.stop()

    def _on_added(self, folder: Path) -> None:
        self.refresh()
        self.changed.emit(str(folder))

    def duplicate(self, folder: Path) -> None:
        self._run(lambda stop: creations.duplicate(folder, stop), self._on_added, "Duplicating…")

    def export(self, folder: Path) -> None:
        try:
            target = ask_where(self, folder)
        except CreationError as exc:
            say(self, "Can't Export This", str(exc))
            return
        if target:
            self._run(
                lambda stop: creations.export(folder, target, stop),
                lambda _none: say(self, "Exported", f"Saved as {target}", QMessageBox.Icon.Information), "Exporting…")

    def show_folder(self, folder: Path) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def delete(self, folder: Path) -> None:
        name = next((row.found.name for row in self.start.rows if row.found.folder == folder), folder.name)
        text = f"Move “{name}” to the trash? The picture or video you made it from stays where it is."
        where = self._shown_on(str(folder))
        if where:
            text += f"\n\nIt's the wallpaper on {' and '.join(where)} right now."
        if ask(self, "Delete a Wallpaper", text, "Move to Trash", "Cancel") != "Move to Trash":
            return
        if not to_trash(folder):
            say(self, "Not Deleted", f"“{name}” couldn't be moved to the trash, so it's still there.")
            return
        self._on_added(Path())

    # --- importing ------------------------------------------------------------------

    def import_one(self) -> None:
        ending = creations.ENDING
        path, _ = QFileDialog.getOpenFileName(
            self, "Import a Wallpaper", str(Path.home()), f"Wallpapers made with Mural (*{ending});;All files (*)")
        if path:
            self.import_from(Path(path))

    def import_from(self, path: Path) -> None:
        """Show what is in *path*, and add it if that's fine."""
        try:
            package = creations.inspect(path)
        except CreationError as exc:
            say(self, "Can't Import This", f"{exc}\n\nNothing was added.")
            return
        if ImportDialog(package, self._is_hidden(package.made.age_rating), self).exec() == QDialog.DialogCode.Accepted:
            self._run(lambda stop: creations.add(package, stop), self._on_added, "Adding it…")

    # --- leaving --------------------------------------------------------------------

    def may_leave(self) -> bool:
        """Ask before Mural is closed with unsaved changes."""
        if not self.is_editing or not self.editor.is_changed():
            return True
        return ask(
            self, "Not Saved", "Your wallpaper in the Create tab has unsaved changes.", "Discard", "Keep Editing"
        ) == "Discard"

    def stop(self) -> None:
        self.editor.stop()
