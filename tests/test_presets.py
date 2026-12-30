# tests/test_presets.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The user's own presets of a wallpaper."""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox  # noqa: E402

from mural.core import options  # noqa: E402
from mural.core.options import WallpaperOptions  # noqa: E402
from mural.gui.options_panel import OptionsPanel, PositionPreview  # noqa: E402
from tests.test_live_switching import _isolate  # noqa: E402

APP = QApplication.instance() or QApplication([])
RED = WallpaperOptions({"zoom": 150}, {"colour": "1 0 0"})
BLUE = WallpaperOptions({"flip-x": True}, {"colour": "0 0 1"})


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)


def _wallpaper(tmp_path, name, **properties):
    folder = tmp_path / name
    folder.mkdir()
    (folder / "project.json").write_text(json.dumps(
        {"title": name, "type": "scene", "general": {"properties": properties}}
    ))
    return str(folder)


# --- presets in the file -----------------------------------------------------


def test_presets_and_options_do_not_touch_each_other():
    options.save("/w", "DP-3", RED)
    options.save_preset("/w", "night", BLUE)
    options.save_preset("/w", "Day", RED)
    options.save("/w", "DP-3", WallpaperOptions())
    assert options.presets("/w") == {"Day": RED, "night": BLUE}
    assert list(options.presets("/w")) == ["Day", "night"]
    assert options.load("/w", "DP-3") == WallpaperOptions() and options.presets("/v") == {}


def test_a_preset_alone_changes_nothing():
    options.save_preset("/w", "night", BLUE)
    assert options.load("/w", "DP-3") == WallpaperOptions() and not options.is_customised("/w")
    options.delete_preset("/w", "night")
    assert json.loads(options.OPTIONS_FILE.read_text())["wallpapers"] == {}


def test_renaming():
    options.save_preset("/w", "a", RED)
    options.save_preset("/w", "b", BLUE)
    options.rename_preset("/w", "a", "b")
    options.rename_preset("/w", "gone", "c")
    assert options.presets("/w") == {"b": RED}


def test_presets_that_make_no_sense():
    options.OPTIONS_FILE.write_text(json.dumps(
        {"version": 1, "wallpapers": {"/w": {"presets": {"a": 5, "b": RED.to_json()}}, "/v": {"presets": []}}}
    ))
    assert options.presets("/w") == {"a": WallpaperOptions(), "b": RED} and options.presets("/v") == {}
    options.save_preset("/v", "x", RED)
    assert options.presets("/v") == {"x": RED}


# --- the button --------------------------------------------------------------


def _panel(path, monitor="DP-3"):
    preview = PositionPreview()
    panel = OptionsPanel(preview)
    panel.show_wallpaper(path, "scene", monitor)
    return panel, preview


def _entries(panel):
    panel.presets.fill_menu()
    return {action.text(): action for action in panel.presets.menu().actions() if action.text()}


def test_save_change_and_load(tmp_path, monkeypatch):
    path = _wallpaper(tmp_path, "w", snow={"type": "bool", "value": False, "text": "Snow"})
    panel, _preview = _panel(path)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("  My   & night ", True))
    assert panel.presets.text() == "Presets"
    panel._choose_display("zoom", 150.0, show=True)
    panel._choose_property(panel._properties[0], "1", 0)
    _entries(panel)["Save as…"].trigger()
    assert panel.presets.text() == "Preset: My && night"
    panel.reset_display()
    panel.reset_properties()
    assert panel.presets.text() == "Presets"
    panel.flush()

    # On another monitor, and the saved preset isn't changed by what comes after.
    panel.show_wallpaper(path, "scene", "HDMI-A-1")
    assert not _entries(panel)["My && night"].isChecked()
    _entries(panel)["My && night"].trigger()
    assert panel.numbers["zoom"].value() == 150 and _entries(panel)["My && night"].isChecked()
    panel.flush()
    chosen = options.load(path, "HDMI-A-1")
    assert chosen == WallpaperOptions({"zoom": 150.0}, {"snow": "1"})
    assert options.load(path, "DP-3") == WallpaperOptions()
    panel._choose_display("zoom", 200.0)
    assert options.presets(path)["My & night"].display == {"zoom": 150.0}


def test_replacing_renaming_and_deleting_ask_first(tmp_path, monkeypatch):
    path = _wallpaper(tmp_path, "w")
    options.save_preset(path, "a", RED)
    options.save_preset(path, "b", BLUE)
    panel, _preview = _panel(path)
    answers = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: answers.pop(0))
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("b", True))
    no, yes = QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes

    answers += [no, no, no]
    panel.presets._ask_and_save()
    panel.presets._ask_and_rename("a")
    panel.presets._ask_and_delete("a")
    assert options.presets(path) == {"a": RED, "b": BLUE} and not answers
    answers += [yes, yes]
    panel.presets._ask_and_rename("a")
    assert options.presets(path) == {"b": RED}
    panel.presets._ask_and_delete("b")
    assert options.presets(path) == {} and not answers


def test_no_name_no_preset(tmp_path, monkeypatch):
    path = _wallpaper(tmp_path, "w")
    panel, _preview = _panel(path)
    for answer in (("  ", True), ("x", False)):
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, answer=answer, **k: answer)
        panel.presets._ask_and_save()
    assert options.presets(path) == {}
