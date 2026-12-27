# tests/test_properties.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What authors provide in project.json: options, conditions, labels and presets."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mural.utils import properties
from mural.utils.conditions import holds
from mural.utils.properties import has_properties, parse_properties, resolve


def _wallpaper(folder: Path, options: dict, **more) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    general = {"properties": options, **more.pop("general", {})}
    (folder / "project.json").write_text(
        json.dumps({"type": "scene", "file": "scene.json", "general": general, **more}),
        encoding="utf-8",
    )
    return str(folder)


def _one(tmp_path, **item):
    return parse_properties(_wallpaper(tmp_path / "w", {"key": item}))[0]


# ---------------------------------------------------------------------------
# Every type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("written", "expected"),
    [(True, "1"), (False, "0"), (1, "1"), ("true", "1"), (None, "0"), ("", "0")],
)
def test_bool(tmp_path, written, expected):
    option = _one(tmp_path, type="bool", text="Rain", value=written)
    assert (option.type, option.label, option.value) == ("bool", "Rain", expected)


def test_slider(tmp_path):
    option = _one(tmp_path, type="slider", min=0, max=5, step=0.25, value=1.5)
    assert (option.min_val, option.max_val, option.step, option.decimals) == (0, 5, 0.25, 2)
    assert option.value == "1.5" and option.typed(option.value) == 1.5


@pytest.mark.parametrize(
    ("item", "step", "decimals"),
    [
        ({}, 1, 0),
        ({"fraction": True}, 0.01, 2),
        ({"fraction": True, "precision": 2, "step": 0.1}, 0.1, 1),
        ({"fraction": True, "precision": 4, "step": 0.001}, 0.001, 3),
        ({"precision": 0, "step": 25}, 25, 0),
    ],
)
def test_slider_steps(tmp_path, item, step, decimals):
    option = _one(tmp_path, type="slider", min=0, max=100, value=1, **item)
    assert (option.step, option.decimals) == (step, decimals)


def test_slider_with_nonsense_still_works(tmp_path):
    option = _one(tmp_path, type="slider", min="x", max=None, value="?")
    assert (option.min_val, option.max_val, option.value) == (0, 1, "0")


def test_color(tmp_path):
    assert _one(tmp_path, type="color", value="1 0.5 0").value == "1 0.5 0"


def test_combo_keeps_the_values_and_not_their_places(tmp_path):
    option = _one(
        tmp_path, type="combo", value="left",
        options=[{"label": "To the right", "value": "right"}, {"label": "To the left", "value": "left"}],
    )
    assert option.choices == [("To the right", "right"), ("To the left", "left")]
    assert option.value == "left" and option.typed("left") == "left"


def test_combo_with_numbers(tmp_path):
    option = _one(tmp_path, type="combo", value=2, options=[{"label": "A", "value": 1}, {"label": "B", "value": 2}])
    assert option.value == "2" and option.choices[1] == ("B", "2") and option.typed("2") == 2


@pytest.mark.parametrize(
    ("written", "kind"),
    [("textinput", "textinput"), ("scenetexture", "picture"), ("file", "file"), ("directory", "folder"),
     ("usershortcut", "shortcut")],
)
def test_types_with_text(tmp_path, written, kind):
    option = _one(tmp_path, type=written, value="x", fileType="video")
    assert (option.type, option.file_type) == (kind, "video" if option.has_value else "")


@pytest.mark.parametrize("written", ["text", "Text", "", None, "something new"])
def test_everything_else_is_a_line_of_text(tmp_path, written):
    option = _one(tmp_path, type=written, text="<h3>Weather</h3>", value="")
    assert (option.type, option.label, option.has_value) == ("text", "Weather", False)


def test_group_and_divider(tmp_path):
    folder = _wallpaper(tmp_path / "w", {
        "b": {"type": "groupend", "order": 2}, "a": {"type": "group", "text": "Clock", "order": 1},
        "c": {"type": "divider", "order": 3},
    })
    assert [o.type for o in parse_properties(folder)] == ["group", "groupend", "divider"]


def test_picture_between_options_stays_inside_the_wallpaper(tmp_path):
    (tmp_path / "secret.png").write_bytes(b"")
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "logo.png").write_bytes(b"")
    assert _one(tmp_path, type="image", image="logo.png").image.endswith("w/logo.png")
    assert _one(tmp_path, type="image", image="../secret.png").image == ""


def test_order(tmp_path):
    folder = _wallpaper(tmp_path / "w", {
        "last": {"type": "bool"}, "second": {"type": "bool", "order": 2}, "first": {"type": "bool", "order": 1},
    })
    assert [option.key for option in parse_properties(folder)] == ["first", "second", "last"]


def test_every_kind_of_wallpaper_has_options(tmp_path):
    for kind in ("scene", "video", "web"):
        folder = _wallpaper(tmp_path / kind, {"rain": {"type": "bool"}}, type=kind)
        assert has_properties(folder) and len(parse_properties(folder)) == 1


def test_only_headings_are_not_options(tmp_path):
    assert not has_properties(_wallpaper(tmp_path / "w", {"a": {"type": "text"}}))


@pytest.mark.parametrize("content", ["", "[]", "{", '{"general": []}', '{"general": {"properties": [1]}}'])
def test_broken_files(tmp_path, content):
    (tmp_path / "project.json").write_text(content)
    assert parse_properties(str(tmp_path)) == [] and not has_properties(str(tmp_path))


def test_byte_order_mark_and_line_breaks_in_text(tmp_path):
    (tmp_path / "project.json").write_bytes(
        b'\xef\xbb\xbf{"general": {"properties": {"a": {"type": "bool", "text": "one\ntwo"}}}}'
    )
    assert parse_properties(str(tmp_path))[0].label == "one\ntwo"


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("<b>Rain</b>&nbsp;speed", "Rain speed"),
        ("Line<br/>break", "Line\nbreak"),
        ("<hr/><font color=#ff0000>Red</font>", "Red"),
        ("ui_browse_properties_scheme_color", "Scheme color"),
        ("ui_editor_properties_size", "Size"),
        ("a < b", "a < b"),
        ("<img src='x.png'>", "Key"),
        ("", "Key"),
    ],
)
def test_labels(tmp_path, monkeypatch, text, label):
    monkeypatch.setattr(properties, "_installed_words", lambda: {})
    assert _one(tmp_path, type="bool", text=text).label == label


def test_labels_in_the_users_language(tmp_path, monkeypatch):
    monkeypatch.setattr(properties, "_languages", lambda: ["de-de"])
    monkeypatch.setattr(properties, "_installed_words", lambda: {"ui_known": "Bekannt"})
    folder = _wallpaper(
        tmp_path / "w",
        {"a": {"type": "bool", "text": "ui_rain"}, "b": {"type": "bool", "text": "ui_snow"},
         "c": {"type": "bool", "text": "ui_known"}},
        general={"localization": {"en-us": {"ui_rain": "Rain", "ui_snow": "Snow"}, "de-de": {"ui_rain": "Regen"}}},
    )
    assert [option.label for option in parse_properties(folder)] == ["Regen", "Snow", "Bekannt"]


# ---------------------------------------------------------------------------
# Conditions
# ---------------------------------------------------------------------------

VALUES = {"on": True, "off": False, "mode": "2", "count": 3.0, "name": "", "number": 2.0}


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ("", True),
        ("on.value", True),
        ("!on.value", False),
        ("on.value == true", True),
        ("off.value === false", True),
        ("on.value && off.value", False),
        ("on.value || off.value", True),
        ("off.value && off.value || on.value", True),
        ("off.value && (off.value || on.value)", False),
        ("mode.value == 2", True),
        ("mode.value === 2", False),
        ('mode.value === "2"', True),
        ("mode.value != '3'", True),
        ("mode.value!==\"2\"", False),
        ("count.value > 2 && count.value<=3", True),
        ("[1,2,].includes(number.value)", True),
        ("[1, 3].includes(number.value)", False),
        ("!(mode.value == 1)", True),
        ("name.value", False),
        ("on.value == 1;", True),
        ("count.value > -1", True),
        # Not understood, so the option is shown
        ("missing.value == 1", True),
        ("on.value = false", True),
        ("on.value ? off.value : off.value", True),
        ("on.text", True),
        ("off.value &&", True),
        ("__import__('os')", True),
        ("(" * 500 + "off.value" + ")" * 500, True),
    ],
)
def test_conditions(condition, expected):
    assert holds(condition, VALUES) is expected


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------


def _preset(tmp_path, base="100", **values) -> str:
    folder = tmp_path / "200"
    (folder / "files").mkdir(parents=True)
    (folder / "files" / "own.png").write_bytes(b"")
    (folder / "project.json").write_text(
        json.dumps({"title": "P", "dependency": base, "preset": values}), encoding="utf-8"
    )
    return str(folder)


def test_preset_changes_the_defaults_of_its_wallpaper(tmp_path):
    base = _wallpaper(tmp_path / "100", {
        "rain": {"type": "bool", "value": True, "order": 1},
        "fog": {"type": "slider", "value": 1, "order": 2},
        "photo": {"type": "scenetexture", "value": "", "order": 3},
        "other": {"type": "scenetexture", "value": "", "order": 4},
    })
    preset = _preset(
        tmp_path, rain=False, photo="files/own.png", other="../100/project.json",
        unknown=5, rate=96, alignmentfliph=True, _d0=None,
    )
    found = resolve(preset)
    assert found.path == base and found.display == {"speed": 96, "flip-x": True}
    assert found.properties == {"rain": "0", "photo": f"{preset}/files/own.png", "other": ""}
    assert [option.value for option in parse_properties(preset)] == ["0", "1", f"{preset}/files/own.png", ""]
    assert has_properties(preset)


def test_preset_without_its_wallpaper(tmp_path):
    assert resolve(_preset(tmp_path, rain=False)).missing == "100"


def test_preset_cannot_point_somewhere_else(tmp_path):
    preset = _preset(tmp_path, base="../../etc", rain=False)
    assert resolve(preset).path == preset


def test_ordinary_wallpaper_is_its_own(tmp_path):
    folder = _wallpaper(tmp_path / "1", {})
    assert resolve(folder) == properties.Project(folder)
