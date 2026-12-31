# tests/test_settings_pages.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The Settings: every setting on one page, nothing lost by saving, the search and the marks."""

from __future__ import annotations

import json
import os
from collections import Counter

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QGroupBox  # noqa: E402

from mural.gui import settings_tab  # noqa: E402

APP = QApplication.instance() or QApplication([])

OTHER = {
    "fps_limit": 75, "mute_audio": True, "volume": 12, "no_automute": True, "no_audio_processing": True,
    "pause_on_battery": False, "fullscreen_pause_only_active": True, "fullscreen_ignore_appids": ["570", "mpv"],
    "disable_mouse": True, "disable_parallax": True, "disable_particles": True, "screen_span": True,
    "clamping": "repeat", "render_debug": True, "render_debug_type": "base-only", "antialiasing": "x4",
    "texture_resolution": "half", "post_processing": "disabled", "reflections": "off", "autostart": False, "steam_ratings": False,
    "playlist_interval_minutes": 7, "pywal_source": "last", "show_now_playing": False, "mpris_to_wallpaper": True,
    "matugen_sync": True, "hyprland_sync": True, "openrgb_sync": True, "openrgb_color_source": "average", "show_all_tools": True, "screensaver_enabled": True,
    "screensaver_timeout_minutes": 9, "auto_sddm_update": True, "plasma_desktop_integration": False,
    "fade_transition": False, "fade_duration_ms": 900, "transition_mode": "overlap", "transition": "random",
    "transition_ms": 2100, "transition_pool": ["ice"], "activity_sync_enabled": True,
    "activity_wallpapers": {"one": "/w/1", "gone": "/w/2"}, "pause_app_list": ["obs"], "on_app_focused": "pause",
    "on_app_maximized": "stop", "on_app_fullscreen": "keep", "fullscreen_pause": False, "on_display_sleep": "keep",
    "process_priority": "idle", "pause_on_vram_exhausted": True, "vram_threshold_mb": 700, "video_hwaccel": "vaapi",
    "time_schedule_enabled": True, "time_schedule": [
        {"slot": "morning", "time": "05:30", "path": "/w/3"}, {"slot": "afternoon", "time": "13:00", "path": ""},
        {"slot": "evening", "time": "18:01", "path": ""}, {"slot": "night", "time": "23:15", "path": ""},
    ],
    "monitor_assignments": {"DP-1": {"enabled": False}, "DP-2": {"enabled": False}},
    "engine_path": "", "hide_desktop_icons": True, "from_a_newer_mural": [1],
}


class _Core:
    monitors: tuple[str, ...] = ("DP-1",)

    def GetMonitors(self):
        return list(self.monitors)

    def GetActivities(self):
        return json.dumps([{"id": "one", "name": "One"}, {"id": "two", "name": "Two"}])

    def __getattr__(self, name):
        if not name[0].isupper():
            raise AttributeError(name)
        return lambda *_: "{}" if name == "GetPlaylistStatus" else "[]"


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_tab, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", tmp_path / "settings.json")
    monkeypatch.setattr(settings_tab, "_systemctl_user", lambda *_: True)

    def make(saved=None, core=None):
        if saved is not None:
            (tmp_path / "settings.json").write_text(json.dumps(saved))
        return settings_tab.SettingsTab(core_proxy=core)

    return make


def _saved():
    return json.loads(settings_tab._SETTINGS_JSON.read_text())


# --- nothing gets lost ----------------------------------------------------------


@pytest.mark.parametrize("shown", [False, True])
@pytest.mark.parametrize("core", [None, _Core()])
def test_saving_changes_nothing_by_itself(make, core, shown):
    tab = make(OTHER, core)
    if shown:
        tab.show()
    tab._save()
    assert _saved() == OTHER


def test_every_setting_is_covered():
    assert set(settings_tab._DEFAULT_SETTINGS) <= set(OTHER)


def test_changes_to_activities_and_monitors_are_saved(make):
    tab = make(OTHER, _Core())
    tab.show()
    tab._set_activity_path(tab._activity_rows[0], "")
    tab._set_activity_path(tab._activity_rows[1], "/w/9")
    tab._monitor_table.cellWidget(0, 2).findChild(settings_tab.QCheckBox).setChecked(True)
    tab._save()
    assert _saved()["activity_wallpapers"] == {"gone": "/w/2", "two": "/w/9"}
    assert _saved()["monitor_assignments"] == {"DP-1": {"enabled": True}, "DP-2": {"enabled": False}}


def test_defaults(make):
    tab = make(OTHER, _Core())
    tab.show()
    tab._reset_to_defaults()
    assert _saved() == OTHER  # not before Save
    tab._save()
    now, defaults = _saved(), settings_tab._DEFAULT_SETTINGS
    # The monitors come from the service, and the default type of debugging isn't one that can be chosen.
    keys = set(defaults) - {"monitor_assignments", "render_debug_type"}
    assert {k: now[k] for k in keys} == {k: defaults[k] for k in keys}
    assert now["from_a_newer_mural"] == [1]


# --- pages ----------------------------------------------------------------------


def test_every_setting_is_on_one_page(make):
    tab = make()
    times = Counter(key for keys in settings_tab._ON_PAGE.values() for key in keys)
    assert set(times.values()) == {1}
    assert set(times) == set(tab._values())
    assert list(settings_tab._ON_PAGE) == tab._pages.names


def test_marks_are_on_the_page_with_the_control(make):
    """The table of pages has to agree with where the controls really are."""
    tab = make()
    for control, change in (
        (tab._volume_slider, lambda: tab._volume_slider.setValue(5)),
        (tab._screen_span_chk, tab._screen_span_chk.toggle),
        (tab._battery_chk, tab._battery_chk.toggle),
        (tab._app_list_edit, lambda: tab._app_list_edit.setPlainText("obs")),
        (tab._pause_on_vram_chk, tab._pause_on_vram_chk.toggle),
        (tab._quality_combos["reflections"], lambda: tab._quality_combos["reflections"].setCurrentIndex(1)),
        (tab._process_priority_combo, lambda: tab._process_priority_combo.setCurrentIndex(1)),
        (tab._transition_picker, lambda: tab._transition_picker.duration.setValue(700)),
        (tab._playlist_spin, lambda: tab._playlist_spin.setValue(3)),
        (tab._activity_sync_chk, tab._activity_sync_chk.toggle),
        (tab._openrgb_sync_chk, tab._openrgb_sync_chk.toggle),
        (tab._matugen_sync_chk, tab._matugen_sync_chk.toggle),
        (tab._hyprland_sync_chk, tab._hyprland_sync_chk.toggle),
        (tab._all_tools_chk, tab._all_tools_chk.toggle),
        (tab._mpris_to_wallpaper_chk, tab._mpris_to_wallpaper_chk.toggle),
        (tab._auto_sddm_update_chk, tab._auto_sddm_update_chk.toggle),
        (tab._clamping_combo, lambda: tab._clamping_combo.setCurrentIndex(1)),
        (tab._fade_transition_chk, tab._fade_transition_chk.toggle),
        (tab._render_debug_chk, tab._render_debug_chk.toggle),
    ):
        change()
        tab._show_unsaved()
        assert tab._changed_pages == {tab._pages.page_of(control)}
        assert tab._status_label.text() == settings_tab._UNSAVED
        tab._save()
        assert not tab._changed_pages and "•" not in "".join(
            tab._pages.list.item(i).text() for i in range(tab._pages.list.count()))


def test_undoing_a_change_removes_the_mark(make):
    tab = make()
    tab._volume_slider.setValue(5)
    tab._show_unsaved()
    tab._volume_slider.setValue(80)
    tab._show_unsaved()
    assert not tab._changed_pages and tab._status_label.text() == ""


def test_muting_elsewhere_is_no_unsaved_change(make):
    tab = make()
    tab.show_muted(True)
    tab._show_unsaved()
    assert not tab._changed_pages


# --- search ---------------------------------------------------------------------


@pytest.mark.parametrize(("typed", "page"), [
    ("volume", "General"), ("VRAM", "Pausing"), ("anti", "Picture and Speed"), ("nice", "Picture and Speed"),
    ("rotate", "Changing Wallpapers"), ("rgb", "Colours and Lights"), ("sddm", "Desktop"), ("clamp", "Advanced"),
    ("parallax", "Picture and Speed"), ("age rating", "General"), ("privacy", "General"), ("autostart", "General"),
])
def test_search(make, typed, page):
    pages = make()._pages
    pages.search.setText(typed)
    assert pages._lists.currentWidget() is pages.results
    pages.search.returnPressed.emit()
    assert pages.current() == page


def test_search_with_the_keyboard_ends_at_the_control(make):
    tab = make()
    tab.show()
    tab.activateWindow()
    QTest.qWait(20)
    pages = tab._pages
    pages.search.setFocus()
    QTest.keyClicks(pages.search, "xyz")
    assert pages.results.item(0).text() == "Nothing found"
    QTest.keyClick(pages.search, Qt.Key.Key_Escape)
    assert pages.search.text() == "" and pages._lists.currentWidget() is pages.list
    QTest.keyClicks(pages.search, "volume")
    QTest.keyClick(pages.search, Qt.Key.Key_Down)
    assert APP.focusWidget() is pages.results
    QTest.keyClick(pages.results, Qt.Key.Key_Return)
    assert APP.focusWidget() is tab._volume_slider


def test_developer_settings_are_found_only_when_shown(make):
    tab = make()
    assert "Render debug" not in [e.text for e in tab._pages.entries()]
    tab.toggle_dev_mode()
    assert "Render debug" in [e.text for e in tab._pages.entries()] and tab._pages.current() == "Advanced"
    tab.toggle_dev_mode()
    assert tab._dev_section.isHidden()


def test_no_group_is_left_out(make):
    tab = make()
    assert all(tab._pages.page_of(box) for box in tab.findChildren(QGroupBox))


# --- tools for colours and lights ---------------------------------------------------


@pytest.fixture
def installed(monkeypatch, tmp_path):
    programs = set()
    monkeypatch.setattr(settings_tab, "find", lambda name: f"/usr/bin/{name}" if name in programs else None)
    monkeypatch.setattr(settings_tab.shortcuts, "app_name", lambda _name: "")
    monkeypatch.setattr(settings_tab.openrgb, "is_available", lambda: False)
    monkeypatch.setattr(settings_tab.hyprland, "is_running", lambda: False)
    monkeypatch.setattr(settings_tab.SettingsTab, "_WAYBAR_MODULE_PATH", tmp_path / "mural-waybar.py")
    return programs


def _tools(tab):
    return {tool.name for tool in tab._tools if not tool.box.isHidden()}


ALL = {"OpenRGB", "pywal", "matugen", "Waybar", "Hyprland"}


def test_only_tools_this_pc_has_are_shown(make, installed):
    installed |= {"wal", "waybar"}
    tab = make()
    assert _tools(tab) == {"pywal", "Waybar"}
    assert tab._hidden_tools_note.text() == "Hidden, because they aren't installed: OpenRGB, matugen, Hyprland."
    assert not [entry for entry in tab._pages.entries() if "matugen's settings" in entry.text]
    tab._pages.search.setText("matugen")  # finds the way to it
    assert tab._pages.results.item(0).text().startswith("Show all tools")
    installed.add("matugen")
    tab.show()
    assert _tools(tab) == {"pywal", "Waybar", "matugen"}
    tab._all_tools_chk.setChecked(True)
    assert _tools(tab) == ALL
    tab._save()
    assert _saved()["show_all_tools"] is True and _tools(make()) == ALL


def test_a_tool_that_is_on_is_never_hidden(make, installed):
    on = {"openrgb_sync": True, "pywal_source": "primary", "matugen_sync": True, "hyprland_sync": True}
    settings_tab.SettingsTab._WAYBAR_MODULE_PATH.write_text("")
    tab = make(on)
    assert _tools(tab) == ALL
    settings_tab.SettingsTab._WAYBAR_MODULE_PATH.unlink()
    tab._matugen_sync_chk.setChecked(False)
    assert "matugen" in _tools(tab), "not under the pointer"
    tab.show()
    assert _tools(tab) == ALL - {"Waybar"}, "matugen is still on until that is saved"
    tab._save()
    tab.hide()
    tab.show()
    assert _tools(tab) == ALL - {"Waybar", "matugen"}


def test_tools_that_run_without_a_program_in_the_path(make, installed, monkeypatch):
    monkeypatch.setattr(settings_tab.openrgb, "is_available", lambda: True)
    monkeypatch.setattr(settings_tab.hyprland, "is_running", lambda: True)
    assert _tools(make()) == {"OpenRGB", "Hyprland"}
