# mural/gui/settings_pages.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The frame of the Settings: a list of pages on the left, with a search over all of them."""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from mural.gui import look

# Other words people may look for, as a property of a control or group.
ALSO = "alsoFoundAs"


class Entry(NamedTuple):
    """Something the search can find."""

    text: str
    widget: QWidget
    page: int
    words: str


def _focusable(widget: QWidget | None) -> QWidget | None:
    if widget is None or widget.focusPolicy() != Qt.FocusPolicy.NoFocus:
        return widget
    return next((w for w in widget.findChildren(QWidget) if w.focusPolicy() != Qt.FocusPolicy.NoFocus), widget)


def _field(form: QFormLayout, row: int) -> QWidget | None:
    item = form.itemAt(row, QFormLayout.ItemRole.FieldRole)
    if item is None:
        return None
    if item.layout():
        layout = item.layout()
        return next((w for w in (layout.itemAt(i).widget() for i in range(layout.count())) if w), None)
    return item.widget()


def _name_fields(form: QFormLayout) -> None:
    """Tell screen readers the name that is written beside a control."""
    for row in range(form.rowCount()):
        # Not with the label's buddy(): asking PySide for it can make the control unusable.
        item = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
        label, field = item and item.widget(), _focusable(_field(form, row))
        if isinstance(label, QLabel) and label.text() and field is not None and not field.accessibleName():
            field.setAccessibleName(label.text().replace("&", "").rstrip(":"))


class SettingsPages(QWidget):
    """Pages of groups. :meth:`add` them in the order they are shown."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.names: list[str] = []
        self._contents: list[QWidget] = []

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 8, 0, 0)
        side = QVBoxLayout()
        row.addLayout(side)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search settings…")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Search settings")
        self.search.textChanged.connect(self._look)
        self.search.returnPressed.connect(lambda: self._open(self.results.item(0)))
        self.search.installEventFilter(self)

        self.list = QListWidget()
        self.list.setAccessibleName("Settings pages")
        self.list.currentRowChanged.connect(self._show_page)
        self.results = QListWidget()
        self.results.setAccessibleName("Settings found")
        self.results.setWordWrap(True)
        # Enter counts as "activated" everywhere, one click only on some desktops.
        self.results.itemActivated.connect(self._open)
        self.results.itemClicked.connect(self._open)
        self._lists = QStackedWidget()
        self._lists.addWidget(self.list)
        self._lists.addWidget(self.results)
        for widget in (self.search, self._lists):
            widget.setFixedWidth(look.grown(210))
            side.addWidget(widget)

        self._pages = QStackedWidget()
        row.addWidget(self._pages, 1)

    def add(self, name: str, groups: Iterable[QWidget]) -> None:
        groups = list(groups)
        for form in (form for group in groups for form in group.findChildren(QFormLayout)):
            _name_fields(form)
        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(12, 0, 16, 12)
        column.setSpacing(14)
        for group in groups:
            column.addWidget(group)
        column.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(scroll.Shape.NoFrame)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # its controls have it
        scroll.setWidget(content)
        self.names.append(name)
        self._contents.append(content)
        self._pages.addWidget(scroll)
        self.list.addItem(name)
        if self.list.currentRow() < 0:
            self.list.setCurrentRow(0)

    def page_of(self, widget: QWidget) -> str | None:
        """The page *widget* is on."""
        return next((n for n, c in zip(self.names, self._contents, strict=True) if c.isAncestorOf(widget)), None)

    def current(self) -> str:
        return self.names[self._pages.currentIndex()]

    def open(self, name: str) -> None:
        """Show the page called *name*."""
        self.list.setCurrentRow(self.names.index(name))

    def mark(self, changed: set[str]) -> None:
        """Put a dot behind the pages in *changed*, which have changes that aren't saved."""
        for row, name in enumerate(self.names):
            item, on = self.list.item(row), name in changed
            text = f"{name}  •" if on else name
            if item.text() != text:
                item.setText(text)
                item.setToolTip("Has changes that aren't saved" if on else "")

    def _show_page(self, row: int) -> None:
        if row >= 0:
            self._pages.setCurrentIndex(row)

    # --- search -------------------------------------------------------------------

    def entries(self) -> list[Entry]:
        """Everything on the pages that can be found, without what is hidden."""
        found = []
        for page, content in enumerate(self._contents):
            for group in content.findChildren(QGroupBox):
                if group.isVisibleTo(content):
                    found.append((group.title(), group, group, page))
            for form in content.findChildren(QFormLayout):
                for row in range(form.rowCount()):
                    label = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
                    field = _field(form, row)
                    if label and isinstance(label.widget(), QLabel) and field and field.isVisibleTo(content):
                        found.append((label.widget().text(), field, field, page))
            for button in content.findChildren(QAbstractButton):
                if button.isVisibleTo(content):
                    found.append((button.text(), button, button, page))
        entries, seen = [], set()
        for text, widget, about, page in found:
            text = " ".join(text.replace("&", "").split()).rstrip(":")
            if len(text) < 3 or (text, page) in seen:
                continue
            seen.add((text, page))
            words = f"{text} {about.toolTip()} {about.property(ALSO) or ''}".casefold()
            entries.append(Entry(text, widget, page, words))
        return entries

    def _look(self, text: str) -> None:
        words = text.casefold().split()
        self._lists.setCurrentIndex(1 if words else 0)
        self.results.clear()
        if not words:
            return
        for entry in self.entries():
            if all(word in entry.words for word in words):
                item = QListWidgetItem(f"{entry.text}\n    {self.names[entry.page]}")
                item.setData(Qt.ItemDataRole.UserRole, entry)
                self.results.addItem(item)
        if not self.results.count():
            item = QListWidgetItem("Nothing found")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.results.addItem(item)

    def _open(self, item: QListWidgetItem | None) -> None:
        entry = item.data(Qt.ItemDataRole.UserRole) if item else None
        if entry is None:
            return
        self.list.setCurrentRow(entry.page)
        # A page that was never shown doesn't know yet where its controls are.
        self._contents[entry.page].layout().activate()
        self._pages.currentWidget().ensureWidgetVisible(entry.widget)
        target = _focusable(entry.widget)
        target.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.search and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape and self.search.text():
                self.search.clear()
                return True
            if event.key() == Qt.Key.Key_Down:
                shown = self._lists.currentWidget()
                shown.setFocus(Qt.FocusReason.OtherFocusReason)
                shown.setCurrentRow(max(shown.currentRow(), 0))
                return True
        return super().eventFilter(watched, event)
