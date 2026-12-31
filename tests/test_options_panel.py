# tests/test_options_panel.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The panel with every wallpaper's options."""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QSize, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit  # noqa: E402

from mural.core import options  # noqa: E402
from mural.core.options import WallpaperOptions  # noqa: E402
from mural.gui.options_panel import (  # noqa: E402
    DEFAULTS, ColourButton, FilePicker, Number, OptionsPanel, PositionPreview, hidden_settings,
)

APP = QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(options, "OPTIONS_FILE", tmp_path / "options.json")
    monkeypatch.setattr(options, "_OLD_FILE", tmp_path / "old.json")
    monkeypatch.setattr(options, "_MONITORS_FILE", tmp_path / "monitors.json")


def _panel(tmp_path, properties=None, kind="scene", monitor="DP-3", **more):
    folder = tmp_path / "w"
    folder.mkdir(exist_ok=True)
    (folder / "project.json").write_text(
        json.dumps({"title": "w", "type": kind, "general": {"properties": properties or {}}, **more})
    )
    preview = PositionPreview()
    preview.resize(400, 200)
    panel = OptionsPanel(preview)
    panel.seen = []
    panel.changed.connect(lambda *what: panel.seen.append(what))
    panel.show_wallpaper(str(folder), kind, monitor)
    panel.set_engine({"commands": ["set-display"]})
    return panel, preview, str(folder)


def _row(panel, key):
    return next(widget for option, widget in panel._rows if option.key == key)


def test_never_empty(tmp_path):
    for kind in ("scene", "video", "web", "image"):
        panel, _, _ = _panel(tmp_path, kind=kind)
        assert not panel._display_area.isHidden() and not panel.numbers["zoom"].isHidden()
        assert panel._options_box.isHidden()


@pytest.mark.parametrize(
    ("kind", "path", "hidden"),
    [
        ("web", "/w", {"speed", "volume", "repeat"}),
        ("image", "/w.png", {"speed", "volume", "muted", "audio-response", "repeat"}),
        ("image", "/w.gif", {"speed", "volume", "muted", "audio-response", "repeat"}),
        ("video", "/w", {"audio-response"}),
        ("scene", "/w", {"repeat"}),
    ],
)
def test_controls_that_cannot_work_are_hidden(tmp_path, kind, path, hidden):
    if path == "/w.gif":
        hidden = {"volume", "muted", "audio-response"}  # it moves
    assert hidden_settings(kind, path) == hidden
    panel, _, _ = _panel(tmp_path, kind=kind)
    if path == "/w":
        assert {k for k, w in panel._display_rows.items() if w.isHidden()} == hidden


def test_changes_are_saved_for_this_monitor_only(tmp_path):
    panel, _, path = _panel(tmp_path)
    panel.numbers["zoom"].box.setValue(150)
    panel.flush()
    assert options.load(path, "DP-3").display == {"zoom": 150}
    assert options.load(path, "HDMI-A-1").display == {}
    assert panel.seen == [("DP-3", path)]


def test_many_changes_are_sent_together(tmp_path):
    panel, _, _ = _panel(tmp_path)
    for value in range(100, 200):
        panel.numbers["zoom"].box.setValue(value)
    QTest.qWait(150)
    assert len(panel.seen) == 1


def test_choosing_another_wallpaper_keeps_the_last_change(tmp_path):
    panel, _, path = _panel(tmp_path)
    panel.numbers["hue"].box.setValue(90)
    panel.show_wallpaper(path, "scene", "HDMI-A-1")
    assert options.load(path, "DP-3").display == {"hue": 90}
    assert panel.numbers["hue"].value() == 0
    panel.show_wallpaper(path, "scene", "DP-3")
    assert panel.numbers["hue"].value() == 90


def test_showing_changes_nothing(tmp_path):
    panel, _, path = _panel(tmp_path)
    options.save(path, "DP-3", WallpaperOptions(
        {"zoom": 150, "flip-x": True, "muted": True, "scaling": "fit", "border": "#ff0000"}, {}
    ))
    panel.show_wallpaper(path, "scene", "DP-3")
    panel.flush()
    assert panel.seen == []
    assert panel.scaling.currentData() == "fit"
    assert panel.findChild(QCheckBox, "flip-x").isChecked()


def test_reset_display_keeps_the_authors_options(tmp_path):
    panel, _, path = _panel(tmp_path, {"rain": {"type": "bool", "value": False}})
    options.save(path, "DP-3", WallpaperOptions({"zoom": 150}, {"rain": "1"}))
    panel.show_wallpaper(path, "scene", "DP-3")
    panel.display_reset.click()
    panel.flush()
    assert options.load(path, "DP-3") == WallpaperOptions({}, {"rain": "1"})
    panel.options_reset.click()
    panel.flush()
    assert options.load(path, "DP-3") == WallpaperOptions()
    assert not _row(panel, "rain").isChecked()


def test_alignment(tmp_path):
    panel, _, _ = _panel(tmp_path)
    assert panel.alignment[(50, 50)].isChecked()
    panel.alignment[(0, 100)].click()
    assert (panel.display()["x"], panel.display()["y"]) == (0, 100)
    assert [at for at, button in panel.alignment.items() if button.isChecked()] == [(0, 100)]


def test_dragging_the_picture(tmp_path):
    panel, preview, _ = _panel(tmp_path)
    preview.set_sizes(QSize(1920, 1080), QSize(1920, 1080))
    panel.numbers["zoom"].box.setValue(200)
    before = preview.picture_rect()
    QTest.mousePress(preview, Qt.MouseButton.LeftButton, pos=QPoint(200, 100))
    QTest.mouseMove(preview, QPoint(220, 90))
    QTest.mouseRelease(preview, Qt.MouseButton.LeftButton, pos=QPoint(220, 90))
    after = preview.picture_rect()
    assert abs(after.x() - before.x() - 20) < 0.5 and abs(after.y() - before.y() + 10) < 0.5
    assert panel.numbers["x"].value() == panel.display()["x"] != 50


def test_arrow_keys(tmp_path):
    panel, preview, _ = _panel(tmp_path)
    preview.set_sizes(QSize(1920, 1080), QSize(1920, 1080))
    panel.numbers["zoom"].box.setValue(200)
    QTest.keyClick(preview, Qt.Key.Key_Right)
    assert abs(panel.display()["x"] - (50 - 10 / 1920 * 100)) < 0.01
    QTest.keyClick(preview, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert abs(panel.display()["y"] - (50 - 1 / 1080 * 100)) < 0.01


def test_every_type_of_option(tmp_path):
    panel, _, path = _panel(tmp_path, {
        "switch": {"type": "bool", "value": False, "order": 1},
        "size": {"type": "slider", "min": 0, "max": 2, "step": 0.1, "precision": 2, "fraction": True,
                 "value": 1, "order": 2},
        "mode": {"type": "combo", "value": "a", "order": 3,
                 "options": [{"label": "A", "value": "a"}, {"label": "B", "value": "b"}]},
        "tint": {"type": "color", "value": "1 0 0", "order": 4},
        "name": {"type": "textinput", "value": "x", "order": 5},
        "photo": {"type": "scenetexture", "value": "", "order": 6},
        "clip": {"type": "file", "fileType": "video", "value": "", "order": 7},
        "folder": {"type": "directory", "value": "", "order": 8},
        "hint": {"type": "text", "text": "Hint", "order": 9},
        "key": {"type": "usershortcut", "order": 10},
    })
    assert not panel._options_box.isHidden()
    assert [option.key for option, _ in panel._rows] == [
        "switch", "size", "mode", "tint", "name", "photo", "clip", "folder", "hint", "key",
    ]
    assert _row(panel, "key").isHidden()  # this engine can't tell about clicks
    _row(panel, "switch").setChecked(True)
    _row(panel, "size").findChild(Number).box.setValue(1.5)
    _row(panel, "mode").findChild(QComboBox).setCurrentIndex(1)
    colour = _row(panel, "tint").findChild(ColourButton)
    colour._pick(colour._colour.fromRgbF(0, 0, 1))
    QTest.keyClicks(_row(panel, "name").findChild(QLineEdit), "yz")
    for key in ("photo", "clip", "folder"):
        _row(panel, key).findChild(FilePicker)._set(f"/some/{key}")
    panel.flush()
    assert options.load(path, "DP-3").properties == {
        "switch": "1", "size": "1.5", "mode": "b", "tint": "0.00000 0.00000 1.00000", "name": "xyz",
        "photo": "/some/photo", "clip": "/some/clip", "folder": "/some/folder",
    }
    # Back to the author's value: nothing to save
    _row(panel, "switch").setChecked(False)
    panel.flush()
    assert "switch" not in options.load(path, "DP-3").properties


def test_conditions_follow_every_change(tmp_path):
    panel, _, _ = _panel(tmp_path, {
        "clock": {"type": "bool", "value": False, "order": 1},
        "group": {"type": "group", "text": "Clock", "order": 2},
        "size": {"type": "slider", "min": 0, "max": 9, "value": 1, "condition": "clock.value", "order": 3},
    })
    assert _row(panel, "size").isHidden() and _row(panel, "group").isHidden()
    _row(panel, "clock").setChecked(True)
    assert not _row(panel, "size").isHidden() and not _row(panel, "group").isHidden()


def test_preset_is_the_default(tmp_path):
    base = tmp_path / "100"
    base.mkdir()
    (base / "project.json").write_text(
        json.dumps({"type": "scene", "general": {"properties": {"rain": {"type": "bool", "value": False}}}})
    )
    panel, _, path = _panel(tmp_path, dependency="100", preset={"rain": True, "rate": 50})
    assert _row(panel, "rain").isChecked()
    assert panel.numbers["speed"].value() == 50
    panel.numbers["speed"].box.setValue(100)
    panel.flush()
    assert options.load(path, "DP-3").display == {"speed": 100}


def test_engine_that_can_only_scale(tmp_path):
    panel, preview, _ = _panel(tmp_path)
    panel.set_engine({"commands": [], "options": ["--scaling"]})
    assert panel.scaling.isEnabled() and not panel.numbers["zoom"].isEnabled()
    assert not panel._note.isHidden() and not preview._editable


def test_every_setting_has_a_control(tmp_path):
    panel, _, _ = _panel(tmp_path)
    assert set(panel._display_rows) == set(DEFAULTS) == set(panel._show_display)


def test_scrolling_over_a_control_does_not_change_it(tmp_path):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QWheelEvent
    panel, _, _ = _panel(tmp_path)
    zoom = panel.numbers["zoom"]
    event = QWheelEvent(
        QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
    )
    QApplication.sendEvent(zoom.slider, event)
    assert zoom.value() == 100


def test_only_the_first_things_are_shown_until_more_is_opened(tmp_path):
    panel, _, _ = _panel(tmp_path, {"glow": {"type": "bool", "text": "Glow", "value": False, "order": 1}})
    first = (panel.scaling, panel.numbers["speed"], panel.numbers["volume"])
    others = (panel.numbers["zoom"], panel.border, panel.presets, _row(panel, "glow"))
    assert all(control.isVisibleTo(panel) for control in first)
    assert not any(control.isVisibleTo(panel) for control in others)
    panel.more.click()
    assert all(control.isVisibleTo(panel) for control in (*first, *others))
    again, _, _ = _panel(tmp_path)
    assert again.more.isChecked() and again.numbers["zoom"].isVisibleTo(again)
    again.more.click()
    assert not _panel(tmp_path)[0].more.isChecked()


def test_more_has_a_mark_if_something_in_it_was_changed(tmp_path):
    panel, preview, _ = _panel(tmp_path, {"glow": {"type": "bool", "text": "Glow", "value": False, "order": 1}})
    panel.numbers["speed"].box.setValue(50)
    assert panel.more.text() == "More", "speed isn't in there"
    panel.numbers["hue"].box.setValue(20)
    _row(panel, "glow").setChecked(True)
    assert "2 changed" in panel.more.text()
    preview.zoomed.emit(150.0)
    assert "3 changed" in panel.more.text()
    panel.flush()
    assert "3 changed" in _panel(tmp_path, {"glow": {"type": "bool", "text": "Glow", "value": False}})[0].more.text()
    panel.reset_display()
    panel.reset_properties()
    assert panel.more.text() == "More"
