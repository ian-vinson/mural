# mural/gui/monitors_dialog.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Asks which monitors shall show a wallpaper, and on which it's mirrored."""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QGridLayout, QLabel, QVBoxLayout, QWidget

from mural.gui.monitors import MonitorBox, called


class MonitorsDialog(QDialog):
    """One row for every monitor.

    Args:
        name: Name of the wallpaper.
        flipped: The monitors, and whether it's mirrored there now.
        source: Monitor whose options can be used for all of them.
    """

    def __init__(
        self, name: str, flipped: Mapping[str, bool], source: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Show on Several Monitors")
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        title = QLabel(f"Where shall “{name}” be shown?")
        title.setWordWrap(True)
        layout.addWidget(title)

        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        self.shown: dict[str, QCheckBox] = {}
        self.flip: dict[str, QCheckBox] = {}
        for row, (monitor, flip) in enumerate(flipped.items()):
            box, mirrored = MonitorBox(monitor), QCheckBox("Flip left to right")
            box.setChecked(True)
            mirrored.setChecked(flip)
            mirrored.setAccessibleName(f"Flip left to right on {called(monitor)}")
            box.toggled.connect(mirrored.setEnabled)
            box.toggled.connect(self._check)
            grid.addWidget(box, row, 0)
            grid.addWidget(mirrored, row, 1)
            self.shown[monitor], self.flip[monitor] = box, mirrored
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        self.same_options = QCheckBox(f"Use the options of {called(source)} on all of them")
        self.same_options.setToolTip("Otherwise each monitor keeps its own options for this wallpaper")
        layout.addWidget(self.same_options)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Show")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    def _check(self) -> None:
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.chosen()))

    def chosen(self) -> dict[str, bool]:
        """The ticked monitors, and whether to mirror the wallpaper there."""
        return {m: self.flip[m].isChecked() for m, box in self.shown.items() if box.isChecked()}
