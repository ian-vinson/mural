# mural/gui/smart_playlist.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Making a playlist from a word: the results to choose from, the words, and what Mural suggests."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any, ClassVar

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from mural.core import ratings, smart
from mural.core.playlist import Smart
from mural.core.smart import Match, Suggestion, Theme
from mural.gui import look
from mural.gui.creation_editor import Job
from mural.utils.thumbnail_gen import picture_of
from mural.utils.workshop import wallpaper_key

logger = logging.getLogger(__name__)

_PICTURE = QSize(72, 48)
_SMALL = QSize(88, 56)
_TYPING_MS = 300
# How many pictures are read before the window reacts again
_AT_ONCE = 6
_PATH = Qt.ItemDataRole.UserRole
_SURE = Qt.ItemDataRole.UserRole + 1


def picture(path: str, size: QSize) -> QPixmap:
    """The wallpaper's thumbnail, filling *size*. Null if there is none."""
    reader = QImageReader(str(picture_of(path) or ""))
    reader.setDecideFormatFromContent(True)
    image = reader.read()
    if image.isNull():
        return QPixmap()
    fitted = look.fitted(
        QPixmap.fromImage(image), size.width(), size.height(), Qt.AspectRatioMode.KeepAspectRatioByExpanding)
    ratio = fitted.devicePixelRatio()
    width, height = round(size.width() * ratio), round(size.height() * ratio)
    cut = fitted.copy((fitted.width() - width) // 2, (fitted.height() - height) // 2, width, height)
    cut.setDevicePixelRatio(ratio)
    return cut


def count(number: int) -> str:
    return f"{number} wallpaper{'' if number == 1 else 's'}"


class SmartDialog(QDialog):
    """What somebody types, what is found, and which of it they want.

    Args:
        paths: All installed wallpapers.
        typed: What to begin with.
        name: The playlist's name. Follows what is typed until it's changed.
        before: The smart playlist to change, instead of making a new one.
        there: What is in that one now.
    """

    def __init__(
        self, paths: Sequence[str], typed: str = "", name: str = "", before: Smart | None = None,
        there: Sequence[str] = (), parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._paths, self._there = list(paths), list(there)
        self._before = before
        self._job: Job | None = None
        # What was ticked or unticked by hand, by wallpaper. Stays while the words change.
        self._wanted: dict[str, bool] = {}
        if before is not None:
            self._wanted = {
                **{wallpaper_key(path): True for path in there}, **{wallpaper_key(path): False for path in before.removed}}
        self._matching: set[str] = set()
        self._without_picture: list[int] = []
        self._first = ""
        self._changing = False
        self.setWindowTitle("Change Smart Playlist" if before else "New Smart Playlist")
        self.resize(look.grown(640), look.grown(640))
        self._build_ui()
        self.typed.setText(typed)
        self.name.setText(name or typed)
        self._name_is_own = bool(name) and name != typed
        self._soon = QTimer(self)
        self._soon.setSingleShot(True)
        self._soon.setInterval(_TYPING_MS)
        self._soon.timeout.connect(self.look_again)
        self._pictures = QTimer(self)
        self._pictures.setInterval(0)
        self._pictures.timeout.connect(self._show_pictures)
        self.typed.textChanged.connect(self._on_typed)
        self.look_again()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        row = QHBoxLayout()
        label = QLabel("&Look for:")
        self.typed = QLineEdit()
        self.typed.setPlaceholderText("For example Car, or Rain, Snow")
        self.typed.setClearButtonEnabled(True)
        label.setBuddy(self.typed)
        row.addWidget(label)
        row.addWidget(self.typed, 1)
        layout.addLayout(row)

        row = QHBoxLayout()
        self.related = QLabel()
        self.related.setWordWrap(True)
        self.related.setTextFormat(Qt.TextFormat.PlainText)
        look.text(self.related, "muted", 11)
        row.addWidget(self.related, 1)
        self.words = QPushButton("&Words…")
        self.words.setToolTip("Add or remove words that are looked for, too")
        self.words.clicked.connect(self._on_words)
        row.addWidget(self.words)
        layout.addLayout(row)

        self.results = QListWidget()
        self.results.setAccessibleName("Wallpapers that were found")
        self.results.setIconSize(_PICTURE)
        self.results.setSpacing(1)
        self.results.itemChanged.connect(self._on_ticked)
        layout.addWidget(self.results, 1)

        row = QHBoxLayout()
        self.counted = QLabel()
        look.text(self.counted, "muted", 11)
        row.addWidget(self.counted, 1)
        for text, ticked in (("&All", True), ("N&one", False)):
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, t=ticked: self._tick_all(t))
            row.addWidget(button)
        layout.addLayout(row)

        row = QHBoxLayout()
        label = QLabel("&Name:")
        self.name = QLineEdit()
        label.setBuddy(self.name)
        self.name.textEdited.connect(self._on_named)
        row.addWidget(label)
        row.addWidget(self.name, 1)
        layout.addLayout(row)
        self.joins = QCheckBox("New &downloads that match join by themselves")
        self.joins.setChecked(self._before.joins if self._before else True)
        layout.addWidget(self.joins)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.create = self.buttons.addButton(
            "Save" if self._before else "Create Playlist", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    # --- looking --------------------------------------------------------------------

    def _on_typed(self, text: str) -> None:
        if not self._name_is_own:
            self.name.setText(text.strip())
        self._soon.start()

    def _on_named(self, text: str) -> None:
        self._name_is_own = bool(text.strip())

    def look_again(self) -> None:
        """Look for what is typed now."""
        self._soon.stop()
        if self._job is not None:
            self._job.stop()
        typed, paths, known = self.typed.text(), self._paths, ratings.current()

        def _look(_stop: Callable[[], bool]) -> tuple[str, list[Match]]:
            return typed, smart.search(typed).matches(map(smart.describe, paths), known.hides)

        self._show_related()
        self._show_count(looking=True)
        self._job = job = Job(_look)
        job.done.connect(self._on_found)
        job.failed.connect(lambda why: self.counted.setText(why))
        job.start()

    def _on_found(self, found: tuple[str, list[Match]]) -> None:
        typed, matches = found
        if typed != self.typed.text():
            return  # there will be another answer
        self._job = None
        self._matching = {wallpaper_key(match.path) for match in matches}
        self._changing = True
        self.results.clear()
        for match in [*self._kept(matches), *matches]:
            item = QListWidgetItem(f"{match.title}\n{match.reason}")
            item.setData(_PATH, match.path)
            item.setData(_SURE, match.is_sure and wallpaper_key(match.path) in self._matching)
            item.setToolTip(match.reason)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            ticked = self._wanted.get(wallpaper_key(match.path), match.is_sure)
            item.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
            item.setIcon(QIcon(self._nothing()))
            self.results.addItem(item)
        self._changing = False
        self._without_picture = list(range(self.results.count()))
        self._pictures.start()
        self._show_count()

    def _kept(self, matches: Sequence[Match]) -> list[Match]:
        """What is in the playlist to change, but doesn't match."""
        if self._before is None:
            return []
        hides = ratings.current().hides
        return [
            Match(path, smart.describe(path).title, "in the playlist, but doesn't match", True)
            for path in self._there if wallpaper_key(path) not in self._matching and not hides(path)
        ]

    @staticmethod
    def _nothing() -> QPixmap:
        empty = QPixmap(_PICTURE)
        empty.fill(Qt.GlobalColor.transparent)
        return empty

    def _show_pictures(self) -> None:
        self._changing = True
        for row in self._without_picture[:_AT_ONCE]:
            item = self.results.item(row)
            found = picture(item.data(_PATH), _PICTURE)
            if not found.isNull():
                item.setIcon(QIcon(found))
        self._changing = False
        del self._without_picture[:_AT_ONCE]
        if not self._without_picture:
            self._pictures.stop()

    # --- choosing -------------------------------------------------------------------

    def _on_ticked(self, item: QListWidgetItem) -> None:
        if not self._changing:
            self._wanted[wallpaper_key(item.data(_PATH))] = item.checkState() == Qt.CheckState.Checked
            self._show_count()

    def _tick_all(self, ticked: bool) -> None:
        for item in self._items():
            item.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)

    def _items(self) -> list[QListWidgetItem]:
        return [self.results.item(row) for row in range(self.results.count())]

    def _show_count(self, looking: bool = False) -> None:
        chosen, everything = len(self.chosen()), self.results.count()
        if looking:
            self.counted.setText("Looking…")
        elif not self.typed.text().strip():
            self.counted.setText("Type what the wallpapers should have in common.")
        elif not everything:
            self.counted.setText("Nothing was found. “Words…” can add more to look for.")
        else:
            self.counted.setText(f"{chosen} of {count(everything)} chosen")
        # An empty one can fill itself later.
        self.create.setEnabled(not looking and bool(self.typed.text().strip()))

    def _show_related(self) -> None:
        typed = self.typed.text()
        parts = [one.strip() for one in typed.replace("，", ",").replace("、", ",").split(",") if one.strip()]
        found = [theme for part in parts if (theme := smart.theme_called(part))]
        words = [word for theme in found for word in _words_of(theme) if word.isascii()]
        inside = [one.name for theme in found for one in smart.parts_of(theme)]
        text = ""
        if words:
            text = f"Also looks for {', '.join(words[:9])}{' and more' if len(words) > 9 else ''}."
        if inside:
            text += f" With {', '.join(inside[:4])}{' and more' if len(inside) > 4 else ''}."
        self.related.setText(text.strip() or ("Mural has no related words for this yet." if parts else ""))
        self.words.setEnabled(bool(parts))
        self._first = parts[0] if parts else ""

    def _on_words(self) -> None:
        dialog = WordsDialog(self._first, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.look_again()

    def chosen(self) -> list[str]:
        return [item.data(_PATH) for item in self._items() if item.checkState() == Qt.CheckState.Checked]

    def smart(self) -> Smart:
        """What the playlist looks for, and what was chosen differently."""
        chosen = {wallpaper_key(path): path for path in self.chosen()}
        refused = {wallpaper_key(path): path for path in (self._before.removed if self._before else ())}
        added = []
        for item in self._items():
            path, sure = item.data(_PATH), item.data(_SURE)
            key = wallpaper_key(path)
            # Only what differs from what would happen by itself.
            if key not in chosen and (sure or key in self._wanted):
                refused[key] = path
            elif key in chosen and not sure:
                added.append(path)
        return Smart(self.typed.text().strip(), self.joins.isChecked(), added,
                     [path for key, path in refused.items() if key not in chosen])

    def accept(self) -> None:
        if not self.name.text().strip():
            self.name.setText(self.typed.text().strip())
        super().accept()

    def done(self, result: int) -> None:
        self._soon.stop()
        self._pictures.stop()
        if self._job is not None:
            self._job.stop()
        super().done(result)


def _words_of(theme: Theme) -> list[str]:
    removed = set(theme.removed)
    return [word for word in dict.fromkeys([*theme.added, *theme.words]) if word not in removed]


class WordsDialog(QDialog):
    """The words that are looked for if somebody types *typed*."""

    def __init__(self, typed: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        theme = smart.theme_called(typed)
        self._theme = theme or Theme(typed)
        self._built_in = {*self._theme.words, *self._theme.unsure}
        self.setWindowTitle(f"Words for “{self._theme.name}”")
        self.resize(look.grown(420), look.grown(520))
        layout = QVBoxLayout(self)
        note = QLabel("Whole words only, in the name, the tags and the description of a wallpaper. "
                      "Words in italics mean something else, too, and only count together with another one.")
        note.setWordWrap(True)
        look.text(note, "muted", 11)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.new = QLineEdit()
        self.new.setPlaceholderText("Another word")
        self.new.setAccessibleName("Another word")
        self.new.textChanged.connect(self._on_typed)
        self.add = QPushButton("&Add")
        self.add.setEnabled(False)
        self.add.setAutoDefault(False)
        self.add.clicked.connect(self._on_add)
        row.addWidget(self.new, 1)
        row.addWidget(self.add)
        layout.addLayout(row)
        self.list = QListWidget()
        self.list.setAccessibleName("Words")
        self.list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.list.itemSelectionChanged.connect(lambda: self.remove.setEnabled(bool(self.list.selectedItems())))
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.remove = QPushButton("&Remove")
        self.remove.setEnabled(False)
        self.remove.setAutoDefault(False)
        self.remove.clicked.connect(self._on_remove)
        self.reset = QPushButton("As It Came")
        self.reset.setToolTip("Forget what you added and removed")
        self.reset.setAutoDefault(False)
        self.reset.clicked.connect(self._on_reset)
        row.addWidget(self.remove)
        row.addWidget(self.reset)
        row.addStretch()
        layout.addLayout(row)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        for button in buttons.buttons():
            button.setAutoDefault(False)
        layout.addWidget(buttons)
        self.new.returnPressed.connect(self._on_add)
        self._show(set(self._theme.added), set(self._theme.removed))

    def _show(self, added: set[str], removed: set[str]) -> None:
        self.added, self.removed = added, removed
        self.list.clear()
        for word in sorted((self._built_in | added) - removed, key=smart.plain):
            item = QListWidgetItem(word)
            font = item.font()
            font.setBold(word in added)
            font.setItalic(word in self._theme.unsure and word not in added)
            item.setFont(font)
            self.list.addItem(item)
        self.reset.setEnabled(bool(added or removed))

    def _on_typed(self, text: str) -> None:
        self.add.setEnabled(bool(text.strip()))

    def _on_add(self) -> None:
        words = {word.strip() for word in self.new.text().split(",") if word.strip()}
        if words:
            self.new.clear()
            self._show(self.added | (words - set(self._theme.words)), self.removed - words)

    def _on_remove(self) -> None:
        words = {item.text() for item in self.list.selectedItems()}
        self._show(self.added - words, self.removed | (words & self._built_in))

    def _on_reset(self) -> None:
        self._show(set(), set())

    def accept(self) -> None:
        self._on_add()  # typed, but not added
        try:
            smart.save_words(self._theme.name, self.added, self.removed)
        except OSError as exc:
            QMessageBox.warning(self, "Not Saved", f"The words couldn't be saved: {exc}")
            return
        super().accept()


# --- suggestions ------------------------------------------------------------------


class _Offer(QFrame):
    """One suggested playlist."""

    wanted: ClassVar[Signal] = Signal(str)

    def __init__(self, offer: Suggestion) -> None:
        super().__init__()
        self.offer = offer
        self.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        pictures = QGridLayout()
        pictures.setSpacing(3)
        shown = 0
        for match in offer.matches:
            found = picture(match.path, _SMALL)
            if found.isNull():
                continue
            label = QLabel()
            label.setPixmap(found)
            label.setFixedSize(_SMALL)
            pictures.addWidget(label, shown // 2, shown % 2)
            shown += 1
            if shown == 4:
                break
        layout.addLayout(pictures)
        layout.addStretch()
        name = QLabel(offer.name)
        name.setTextFormat(Qt.TextFormat.PlainText)
        name.setWordWrap(True)
        look.text(name, "plain", 13, bold=True)
        layout.addWidget(name)
        row = QHBoxLayout()
        number = QLabel(count(len(offer.matches)))
        look.text(number, "muted", 11)
        row.addWidget(number, 1)
        self.button = QPushButton("Look…")
        self.button.setAccessibleName(f"Look at the suggestion {offer.name}")
        self.button.clicked.connect(lambda: self.wanted.emit(offer.name))
        row.addWidget(self.button)
        layout.addLayout(row)


class Suggestions(QWidget):
    """Playlists that could be made of what is installed. It only looks, and makes none.

    Signals:
        wanted: Name of the suggestion somebody wants to see.
    """

    wanted: ClassVar[Signal] = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._job: Job | None = None
        self._known: Any = None
        self.offers: list[_Offer] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._title = QLabel("Suggested for you")
        look.text(self._title, "plain", 14, bold=True)
        layout.addWidget(self._title)
        self._note = QLabel()
        self._note.setWordWrap(True)
        look.text(self._note, "muted", 11)
        layout.addWidget(self._note)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        self._inside = QWidget()
        self._grid = QGridLayout(self._inside)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(10)
        area.setWidget(self._inside)
        layout.addWidget(area, 1)

    def look(self, paths: Sequence[str], there: Sequence[Sequence[str]]) -> None:
        """Look for suggestions, unless nothing has changed."""
        known = ratings.current()
        state = (tuple(paths), tuple(map(tuple, there)), known, id(smart.themes()))
        if state == self._known:
            return
        self._known = state
        if self._job is not None:
            self._job.stop()
        if not self.offers:
            self._note.setText("Looking at your wallpapers…")

        def _look(_stop: Callable[[], bool]) -> tuple[Any, list[Suggestion]]:
            return state, smart.suggestions([smart.describe(path) for path in paths], known.hides, there)

        self._job = job = Job(_look)
        job.done.connect(self._on_found)
        job.start()

    def _on_found(self, found: tuple[Any, list[Suggestion]]) -> None:
        state, offers = found
        if state is not self._known:
            return
        self._job = None
        for old in self.offers:
            old.hide()
            old.deleteLater()
        self.offers = [_Offer(offer) for offer in offers]
        for offer in self.offers:
            offer.wanted.connect(self.wanted)
        self._note.setText(
            "Made from the names and tags of your wallpapers, on this PC. Nothing is created until you say so."
            if offers else "There is nothing to suggest yet. It takes at least five wallpapers that have something in common.")
        self._arrange()

    def _arrange(self) -> None:
        while self._grid.count():
            self._grid.takeAt(0)
        across = max(1, self.width() // look.grown(225))
        for at, offer in enumerate(self.offers):
            self._grid.addWidget(offer, at // across, at % across, Qt.AlignmentFlag.AlignTop)
        for column in range(8):
            self._grid.setColumnStretch(column, 1 if column < across else 0)
        self._grid.setRowStretch(smart.SUGGESTIONS, 1)  # below all of them

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._arrange()
