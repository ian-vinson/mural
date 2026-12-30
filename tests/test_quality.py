"""How good scenes look: the settings, their profiles, and what the engine is told."""

from __future__ import annotations

import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mural.backend import quality  # noqa: E402
from mural.backend.runner import BackendRunner  # noqa: E402
from mural.config import MuralConfig  # noqa: E402
from mural.gui import settings_tab  # noqa: E402
from tests.test_live_switching import Engine, _assign, _isolate  # noqa: E402

APP = QApplication.instance() or QApplication([])
LOW = quality.PROFILES["Low"]


def _tab(tmp_path, monkeypatch, **saved):
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", tmp_path / "settings.json")
    if saved:
        (tmp_path / "settings.json").write_text(json.dumps(saved))
    return settings_tab.SettingsTab()


def test_only_engines_that_can_are_told(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    for name, options in (("new", " ".join(quality.OPTIONS.values())), ("old", "--fps --clamp")):
        (tmp_path / name).mkdir()
        engine = Engine(tmp_path / name, options)
        command = BackendRunner(binary_path=engine.binary, quality=LOW)._build_command(_assign(tmp_path, "one"))
        for setting, option in quality.OPTIONS.items():
            assert (option in command) == (name == "new")
            if name == "new":
                assert command[command.index(option) + 1] == LOW[setting]


def test_every_level_can_be_chosen():
    for values in quality.PROFILES.values():
        assert set(values) == set(quality.OPTIONS) == set(settings_tab._QUALITY_CHOICES)
        for setting, value in values.items():
            assert value in dict(settings_tab._QUALITY_CHOICES[setting][1]).values()


def test_an_old_profile_changes_nothing():
    # it never made the picture worse, and it must not start to
    assert quality.chosen({"quality_profile": "Low"}) == quality.DEFAULTS
    assert quality.chosen(MuralConfig()) == quality.DEFAULTS
    assert quality.profile_of(quality.DEFAULTS) == "Ultra"


def test_profile_fills_in_the_settings(tmp_path, monkeypatch):
    tab = _tab(tmp_path, monkeypatch)
    assert tab._quality_combo.currentText() == "Ultra"
    fps = tab._fps_spin.value()
    tab._quality_combo.setCurrentText("Low")
    tab._quality_combo.textActivated.emit("Low")
    assert tab._chosen_quality() == LOW and tab._fps_spin.value() == fps

    combo = tab._quality_combos["antialiasing"]
    combo.setCurrentIndex(combo.findData("x8"))
    assert tab._quality_combo.currentText() == "Custom"
    combo.setCurrentIndex(combo.findData("none"))
    assert tab._quality_combo.currentText() == "Low"


def test_settings_and_frame_limit_come_back(tmp_path, monkeypatch):
    tab = _tab(tmp_path, monkeypatch, fps_limit=75, quality_profile="Medium", antialiasing="x4")
    assert tab._fps_spin.value() == 75
    assert tab._chosen_quality() == {**quality.DEFAULTS, "antialiasing": "x4"}
    assert tab._quality_combo.currentText() == "Custom"


def test_turned_off_without_an_engine_that_can(tmp_path, monkeypatch):
    tab = _tab(tmp_path, monkeypatch)
    tab.show_engine_abilities({"engine": json.dumps({"options": ["--fps", "--msaa"]})})
    assert tab._quality_combos["antialiasing"].isEnabled()
    assert not tab._quality_combos["reflections"].isEnabled()
