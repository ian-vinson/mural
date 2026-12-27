# tests/test_options.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Saving what was chosen, for each monitor on its own, and what the engine gets."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mural.backend import runner as runner_mod
from mural.backend.features import EngineFeatures
from mural.backend.runner import BackendRunner, WallpaperAssignment
from mural.core import monitor_manager, options
from mural.core.options import WallpaperOptions


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(options, "OPTIONS_FILE", tmp_path / "wallpaper_options.json")
    monkeypatch.setattr(options, "_OLD_FILE", tmp_path / "wallpaper_properties.json")
    monkeypatch.setattr(options, "_MONITORS_FILE", tmp_path / "monitors.json")


def _wallpaper(tmp_path, name="w", **properties) -> str:
    folder = tmp_path / name
    folder.mkdir(exist_ok=True)
    (folder / "project.json").write_text(
        json.dumps({"title": name, "file": "a", "general": {"properties": properties}})
    )
    return str(folder)


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------


def test_monitors_are_separate_even_with_the_same_wallpaper(tmp_path):
    path = _wallpaper(tmp_path)
    options.save(path, "DP-3", WallpaperOptions({"zoom": 150}, {"rain": "1"}))
    options.save(path, "HDMI-A-1", WallpaperOptions({"zoom": 80}, {"rain": "0"}))
    assert options.load(path, "DP-3") == WallpaperOptions({"zoom": 150}, {"rain": "1"})
    assert options.load(path, "HDMI-A-1") == WallpaperOptions({"zoom": 80}, {"rain": "0"})
    assert options.load(path, "eDP-1") == WallpaperOptions()
    assert options.is_customised(path)


def test_wallpapers_are_separate(tmp_path):
    options.save(_wallpaper(tmp_path, "a"), "DP-3", WallpaperOptions(properties={"x": "1"}))
    assert options.load(_wallpaper(tmp_path, "b"), "DP-3") == WallpaperOptions()


def test_the_same_folder_through_a_link(tmp_path):
    path = _wallpaper(tmp_path)
    (tmp_path / "link").symlink_to(path)
    options.save(str(tmp_path / "link"), "DP-3", WallpaperOptions({"zoom": 150}))
    assert options.load(path, "DP-3").display == {"zoom": 150}


def test_damaged_file_is_kept_aside(tmp_path):
    options.OPTIONS_FILE.write_text("{broken")
    path = _wallpaper(tmp_path)
    assert options.load(path, "DP-3") == WallpaperOptions()
    options.save(path, "DP-3", WallpaperOptions({"zoom": 150}))
    assert (tmp_path / "wallpaper_options.unreadable.json").read_text() == "{broken"
    assert options.load(path, "DP-3").display == {"zoom": 150}


def test_no_leftover_files(tmp_path):
    options.save(_wallpaper(tmp_path), "DP-3", WallpaperOptions({"zoom": 150}))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["w", "wallpaper_options.json"]


# ---------------------------------------------------------------------------
# From the old file
# ---------------------------------------------------------------------------


def test_old_options_are_taken_over_for_every_monitor(tmp_path):
    path = _wallpaper(
        tmp_path,
        size={"type": "combo", "value": "big",
              "options": [{"label": "S", "value": "small"}, {"label": "B", "value": "big"}]},
        rain={"type": "bool", "value": False},
    )
    old = {path: {"size": "0", "rain": "1", "scaling": "fill", "speed": "1.5", "loop_mode": "no_loop"}}
    options._OLD_FILE.write_text(json.dumps(old))
    expected = WallpaperOptions(
        {"scaling": "fill", "repeat": False, "speed": 150}, {"size": "small", "rain": "1"}
    )
    assert options.load(path, "DP-3") == expected == options.load(path, "HDMI-A-1")
    assert json.loads(options._OLD_FILE.read_text()) == old

    # The first change makes a monitor's own copy, the others keep theirs
    options.save(path, "DP-3", WallpaperOptions())
    assert options.load(path, "DP-3") == WallpaperOptions()
    assert options.load(path, "HDMI-A-1") == expected


def test_scaling_of_a_monitor_is_taken_over(tmp_path):
    path = _wallpaper(tmp_path)
    options._MONITORS_FILE.write_text(json.dumps(
        {"DP-3": {"wallpaper": path, "scaling": "fit"}, "HDMI-A-1": {"wallpaper": path, "scaling": "default"}}
    ))
    assert options.load(path, "DP-3").display == {"scaling": "fit"}
    assert options.load(path, "HDMI-A-1").display == {}


def test_nothing_old_leaves_no_file(tmp_path):
    options.load(_wallpaper(tmp_path), "DP-3")
    assert not options.OPTIONS_FILE.exists()


# ---------------------------------------------------------------------------
# What the engine gets
# ---------------------------------------------------------------------------

OWN = EngineFeatures(
    name="x", options=frozenset(
        {"--display", "--screen-properties", "--screen-span", "--scaling", "--set-property"}
    ),
    commands=frozenset({"set-display"}),
)
OTHER = EngineFeatures(options=frozenset({"--scaling", "--set-property"}))


def _command(monkeypatch, features, assignments, **settings) -> list[str]:
    monkeypatch.setattr(BackendRunner, "features", lambda self: features)
    command = BackendRunner(binary_path="/engine", **settings)._build_command(assignments)
    return command[command.index("--screen-root" if "--screen-root" in command else "--screen-span"):]


def test_each_monitor_starts_with_its_own_options(tmp_path, monkeypatch):
    path = _wallpaper(tmp_path)
    options.save(path, "DP-3", WallpaperOptions({"zoom": 150}, {"rain": "1"}))
    options.save(path, "HDMI-A-1", WallpaperOptions({}, {"rain": "0"}))
    both = [WallpaperAssignment("DP-3", path), WallpaperAssignment("HDMI-A-1", path)]
    assert _command(monkeypatch, OWN, both) == [
        "--screen-root", "DP-3", "--display", '{"zoom": 150}', "--bg", path,
        "--screen-properties", '{"rain": "1"}',
        "--screen-root", "HDMI-A-1", "--bg", path, "--screen-properties", '{"rain": "0"}',
    ]


def test_other_engines_get_what_they_know(tmp_path, monkeypatch):
    path = _wallpaper(tmp_path)
    options.save(path, "DP-3", WallpaperOptions({"zoom": 150, "scaling": "fill"}, {"rain": "1"}))
    assert _command(monkeypatch, OTHER, [WallpaperAssignment("DP-3", path)]) == [
        "--screen-root", "DP-3", "--scaling", "fill", "--bg", path, "--set-property", "rain=1",
    ]


def test_one_wallpaper_across_all_monitors(tmp_path, monkeypatch):
    path = _wallpaper(tmp_path)
    options.save(path, "DP-3", WallpaperOptions({"zoom": 150}))
    both = [WallpaperAssignment("DP-3", path), WallpaperAssignment("HDMI-A-1", path)]
    assert _command(monkeypatch, OWN, both, screen_span=True) == [
        "--screen-span", "DP-3,HDMI-A-1", "--display", '{"zoom": 150}', "--bg", path,
    ]


def test_preset_starts_its_wallpaper(tmp_path, monkeypatch):
    base = _wallpaper(tmp_path, "100", rain={"type": "bool", "value": True}, fog={"type": "bool"})
    preset = tmp_path / "200"
    preset.mkdir()
    (preset / "project.json").write_text(
        json.dumps({"dependency": "100", "preset": {"rain": False, "fog": True, "rate": 50}})
    )
    options.save(str(preset), "DP-3", WallpaperOptions({}, {"fog": "0"}))
    assert _command(monkeypatch, OWN, [WallpaperAssignment("DP-3", str(preset))]) == [
        "--screen-root", "DP-3", "--display", '{"speed": 50}', "--bg", base,
        "--screen-properties", '{"rain": "0", "fog": "0"}',
    ]
    Path(base, "project.json").unlink()
    assert "number 100 in the Steam Workshop" in runner_mod._why_not(str(preset))


def test_new_monitor_gets_the_options_too(tmp_path):
    path = _wallpaper(tmp_path)
    options.save(path, "A", WallpaperOptions({"zoom": 150}))
    manager = monitor_manager.MonitorManager(config_path=tmp_path / "m.json")
    manager.assign_wallpaper("A", path)
    manager.assign_wallpaper("B", path)
    manager._monitors = [monitor_manager.Monitor(name=n, width=1, height=1, x=0, y=0) for n in "ABC"]
    assert manager.adopt_new_monitors() == ["C"]
    assert options.load(path, "C").display == {"zoom": 150}


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        ("Cannot find file project.json", "Its project.json is missing or damaged."),
        ("filesystem error: No such file or directory [scene.pkg]", "One of its files is missing."),
        ("[json.exception.parse_error.101] x", "One of its files is damaged."),
        ("Shader failed.", "The engine says: Shader failed."),
        ("", ""),
    ],
)
def test_reasons_for_people(error, reason):
    assert runner_mod._reason(error) == reason
