# mural/gui/transition_picker.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Choose how wallpapers change: the effect, how long it takes, and what random picks from."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QMenu, QPushButton, QSpinBox, QWidget

from mural.backend import transitions


def can_show_transitions(status: dict[str, Any]) -> bool:
    """Whether the engine that the Core Service's *status* tells about has transitions."""
    try:
        return bool(status.get("switches_live", True) and json.loads(status.get("engine", "{}")).get("transitions"))
    except (ValueError, AttributeError):
        return False


class _StayingMenu(QMenu):
    """Stays open while its boxes are ticked."""

    def mouseReleaseEvent(self, event) -> None:
        action = self.activeAction()
        if action and action.isCheckable():
            action.trigger()
        else:
            super().mouseReleaseEvent(event)


class TransitionPicker(QWidget):
    """One row. A playlist can also leave it to the settings, and has no pool of its own."""

    changed = Signal()

    def __init__(self, for_playlist: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)

        self.effects = QComboBox()
        if for_playlist:
            self.effects.addItem("As in Settings", transitions.AS_IN_SETTINGS)
        self.effects.addItem("None", transitions.NONE)
        self.effects.addItem("Random", transitions.RANDOM)
        self.effects.insertSeparator(self.effects.count())
        for effect in transitions.EFFECTS:
            self.effects.addItem(transitions.label(effect), effect)
        row.addWidget(self.effects)

        self.duration = QSpinBox()
        self.duration.setRange(transitions.SHORTEST_MS, transitions.LONGEST_MS)
        self.duration.setSingleStep(50)
        self.duration.setSuffix(" ms")
        self.duration.setValue(transitions.DEFAULT_MS)
        self.duration.setToolTip("How long it takes")
        # not for every digit that is typed
        self.duration.setKeyboardTracking(False)
        row.addWidget(self.duration)

        self.pool_button = QPushButton()
        self.pool_button.setVisible(False)
        self._pool_menu = _StayingMenu(self)
        for text, checked in (("Choose all", True), ("Choose none", False)):
            self._pool_menu.addAction(text).triggered.connect(lambda _=False, on=checked: self._tick_all(on))
        self._pool_menu.addSeparator()
        self._ticks = {}
        for effect in transitions.EFFECTS:
            tick = self._pool_menu.addAction(transitions.label(effect))
            tick.setCheckable(True)
            tick.setChecked(True)
            tick.toggled.connect(self._pool_changed)
            self._ticks[effect] = tick
        self.pool_button.setMenu(self._pool_menu)
        row.addWidget(self.pool_button)
        row.addStretch()

        self._has_pool = not for_playlist
        self.effects.currentIndexChanged.connect(self._effect_changed)
        self.duration.valueChanged.connect(lambda _value: self.changed.emit())
        self._show_what_matters()

    def choice(self) -> tuple[str, int, list[str]]:
        """Effect, milliseconds and what random picks from, empty for everything."""
        pool = [effect for effect, tick in self._ticks.items() if tick.isChecked()]
        return (
            self.effects.currentData(),
            self.duration.value(),
            pool if len(pool) < len(self._ticks) else [],
        )

    def show_choice(self, effect: str, milliseconds: int, pool: list[str] | None = None) -> None:
        """Show a saved choice, which isn't a change."""
        self.blockSignals(True)
        self.effects.setCurrentIndex(max(self.effects.findData(effect), 0))
        self.duration.setValue(transitions.limited(milliseconds))
        for name, tick in self._ticks.items():
            tick.setChecked(not pool or name in pool)
        self.blockSignals(False)
        self._show_what_matters()

    def _tick_all(self, on: bool) -> None:
        self.blockSignals(True)
        for tick in self._ticks.values():
            tick.setChecked(on)
        self.blockSignals(False)
        self._pool_changed()

    def _pool_changed(self) -> None:
        self._show_what_matters()
        self.changed.emit()

    def _effect_changed(self) -> None:
        self._show_what_matters()
        self.changed.emit()

    def _show_what_matters(self) -> None:
        effect = self.effects.currentData()
        self.duration.setVisible(effect not in (transitions.AS_IN_SETTINGS, transitions.NONE))
        self.pool_button.setVisible(self._has_pool and effect == transitions.RANDOM)
        count = sum(tick.isChecked() for tick in self._ticks.values())
        # none at all makes no sense, and is saved as everything
        self.pool_button.setText(f"From {count or 'all'} of {len(self._ticks)}…")
