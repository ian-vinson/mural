# mural/gui/shortcut_button.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Chooses what one of a wallpaper's shortcuts opens."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from mural.core import shortcuts


class AppChooser(QDialog):
    """All installed apps, to search."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Choose an App")
        self.resize(380, 440)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search apps…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        self.list = QListWidget()
        for desktop_file, name in shortcuts.apps().items():
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, desktop_file)
            self.list.addItem(item)
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())
        layout.addWidget(self.list)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok.setEnabled(False)
        self.list.currentItemChanged.connect(lambda item, _old: ok.setEnabled(item is not None))
        layout.addWidget(buttons)

    def _filter(self, text: str) -> None:
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setHidden(text.casefold().strip() not in item.text().casefold())
        current = self.list.currentItem()
        if current is not None and current.isHidden():
            self.list.setCurrentItem(None)

    def app(self) -> str:
        """The desktop file of the chosen app, or an empty text."""
        item = self.list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else ""


class ShortcutButton(QPushButton):
    """Shows what a shortcut opens, with a menu to choose something else."""

    changed: ClassVar[Signal] = Signal(str)

    def __init__(self, target: str = "") -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        menu = QMenu(self)
        menu.addAction("App…", self._choose_app)
        menu.addAction("File…", self._choose_file)
        menu.addAction("Folder…", self._choose_folder)
        menu.addAction("Website…", self._choose_link)
        menu.addSeparator()
        for action, text in shortcuts.MEDIA.items():
            menu.addAction(text, lambda a=action: self._set(f"media:{a}"))
        menu.addSeparator()
        self._nothing = menu.addAction("Nothing", lambda: self._set(""))
        self.setMenu(menu)
        self._show(target)

    def _show(self, target: str) -> None:
        text = shortcuts.describe(target) if target else "Choose what it opens…"
        self.setText(text.replace("&", "&&"))
        self.setToolTip(target.partition(":")[2])
        self._nothing.setEnabled(bool(target))

    def _set(self, target: str) -> None:
        self._show(target)
        self.changed.emit(target)

    def _choose_app(self) -> None:
        dialog = AppChooser(self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.app():
            self._set(f"app:{dialog.app()}")

    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a file", str(Path.home()))
        if path:
            self._set(f"open:{path}")

    def _choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose a folder", str(Path.home()))
        if path:
            self._set(f"open:{path}")

    def _choose_link(self) -> None:
        text, ok = QInputDialog.getText(self, "Website", "Address:", text="https://")
        if not ok:
            return
        address = shortcuts.link(text)
        if address and not address.endswith("://"):
            self._set(f"open:{address}")
        else:
            QMessageBox.warning(self, "Website", "This isn't an address that can be opened.")
