# tests/test_automation.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Rules that change the wallpaper by themselves."""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from mural.backend.runner import BackendRunner  # noqa: E402
from mural.core import automation, library, options, playlist, profiles, service, used  # noqa: E402
from mural.core.automation import QUIET_SECONDS, Rule, RuleStore, Watch, names_of_players  # noqa: E402
from mural.core.monitor_manager import MonitorManager  # noqa: E402
from mural.core.options import WallpaperOptions  # noqa: E402
from mural.core.playlist import PlaylistStore  # noqa: E402
from mural.core.profiles import ProfileStore  # noqa: E402
from mural.core.history import History
from mural.core.service import MuralCoreService  # noqa: E402
from mural.gui import automation as page  # noqa: E402
from mural.gui.automation import AutomationBox, RuleDialog, WallpaperChooser  # noqa: E402
from tests.test_live_switching import _isolate, _own_engine  # noqa: E402

APP = QApplication.instance() or QApplication([])
WEDNESDAY = date(2026, 12, 30)


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(automation, "AUTOMATION_FILE", tmp_path / "config" / "automation.json")
    monkeypatch.setattr(playlist, "PLAYLISTS_FILE", tmp_path / "playlists.json")
    monkeypatch.setattr(profiles, "PROFILES_FILE", tmp_path / "profiles.json")
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "library.json")


def _rule(name="r", **more):
    return {"id": name, "when": "app", "app": "Steam", "then": "wallpaper", "target": "/w", **more}


# --- rules -------------------------------------------------------------------


@pytest.mark.parametrize("wrong", [
    {"when": "never"}, {"then": "explode"}, {"app": " "}, {"target": ""}, {"when": "weekday", "days": []},
    {"when": "weekday", "days": [7, True, "1"]}, {"when": "login", "then": "pause"}, {"monitors": "DP-3"},
])
def test_rules_that_make_no_sense(wrong):
    assert Rule.from_json(_rule()) is not None
    assert Rule.from_json({**_rule(), **wrong}) is None and Rule.from_json("x") is None


def test_rules_survive_saving():
    store = RuleStore()
    rules = [_rule("a", monitors=["DP-3"]), _rule("b", when="weekday", days=[6, 0, 0]),
             _rule("c", when="audio", app="", then="pause", enabled=False)]
    assert store.replace(rules)
    again = RuleStore()
    again.load()
    assert again.rules == store.rules and [r.id for r in again.rules] == ["a", "b", "c"]
    assert again.rules[1].days == (0, 6) and not again.rules[2].enabled


def test_all_or_nothing():
    store = RuleStore()
    assert store.replace([_rule("a")])
    for wrong in ([_rule("b"), {"when": "x"}], [_rule("b"), _rule("b")], "nonsense", None):
        assert not store.replace(wrong)
    assert [r.id for r in store.rules] == ["a"]


@pytest.mark.parametrize("content", ["{broken", '{"version": 9, "rules": []}', '{"version": 1, "rules": [{}]}'])
def test_file_that_makes_no_sense_is_kept(content):
    automation.AUTOMATION_FILE.parent.mkdir()
    automation.AUTOMATION_FILE.write_text(content)
    store = RuleStore()
    store.load()
    assert store.rules == [] and store.replace([_rule()])
    assert automation.AUTOMATION_FILE.with_suffix(".unreadable.json").read_text() == content


def test_once_a_day_also_after_a_restart():
    store = RuleStore()
    store.replace([_rule("wed", when="weekday", days=[2]), _rule("sun", when="weekday", days=[6])])
    due = store.for_today(WEDNESDAY)
    assert [r.id for r in due] == ["wed"]
    store.set_done(due, WEDNESDAY)
    again = RuleStore()
    again.load()
    assert again.for_today(WEDNESDAY) == [] and again.for_today(WEDNESDAY + timedelta(1)) == []
    assert [r.id for r in again.for_today(WEDNESDAY + timedelta(7))] == ["wed"]
    # A changed rule counts as new, the others don't.
    again.replace([_rule("wed", when="weekday", days=[2], target="/other")])
    assert len(again.for_today(WEDNESDAY)) == 1


def test_apps_by_name():
    rules = [Rule.from_json(_rule("a")), Rule.from_json(_rule("off", enabled=False)),
             Rule.from_json(_rule("b", app="blender"))]
    watch = Watch()
    assert [r.id for r in watch.holding(rules, {"steam", "bash"}, (), 0)] == ["a"]
    assert watch.holding(rules, {"steamwebhelper"}, (), 1) == []


def test_silence_between_songs_is_not_the_end():
    rules = [Rule.from_json(_rule("any", when="audio", app="")), Rule.from_json(_rule("vlc", when="audio", app="VLC"))]
    watch = Watch()

    def ids(playing, now):
        return [r.id for r in watch.holding(rules, (), playing, now)]

    assert ids((), 0) == []
    assert ids({"firefox"}, 100) == ["any"]
    assert ids({"vlc"}, 103) == ["any", "vlc"]
    assert ids((), 103 + QUIET_SECONDS - 1) == ["any", "vlc"]
    assert ids((), 103 + QUIET_SECONDS) == []
    assert ids((), 104 + QUIET_SECONDS) == []


def test_who_plays_sound():
    def stream(name, binary, **more):
        return {"corked": False, "mute": False, **more,
                "properties": {"application.name": name, "application.process.binary": binary}}

    assert names_of_players([
        stream("Firefox", "firefox", corked=True), stream("Muted", "muted", mute=True),
        stream("RetroRewind", "/usr/bin/wine64-preloader"), stream("wallpaper", "linux-wallpaperengine"),
        {"corked": False}, "nonsense",
    ]) == {"retrorewind", "wine64-preloader"}
    assert names_of_players({}) == set()


def test_login_is_noticed_once(tmp_path, monkeypatch):
    now = ["100"]
    monkeypatch.setattr(automation, "session_id", lambda: now[0])
    folder = tmp_path / "run2"
    assert automation.is_new_session(folder) and not automation.is_new_session(folder)
    now[0] = "200"
    assert automation.is_new_session(folder) and not automation.is_new_session(folder)


# --- temporary wallpapers ----------------------------------------------------


def test_temporary_wallpapers_are_never_saved(tmp_path):
    file = tmp_path / "assigned.json"
    manager = MonitorManager(config_path=file)
    manager.assign_wallpaper("A", "/own")
    manager.assign_wallpaper("OFF", "/own")
    manager.set_enabled("OFF", False)
    options.save("/rule", "A", WallpaperOptions({"scaling": "fit"}))
    saved = file.read_text()
    manager.show_temporarily({"A": "/rule", "B": "/rule", "OFF": "/rule"})
    shown = {a.monitor_name: (a.wallpaper, a.scaling) for a in manager.active_assignments()}
    assert shown == {"A": ("/rule", "fit"), "B": ("/rule", "default")}
    assert file.read_text() == saved
    manager.assign_wallpaper("A", "/new")  # below it, for example by a playlist
    assert manager.get_assignment("A").wallpaper == "/rule"
    manager.show_temporarily({})
    assert manager.get_assignment("A").wallpaper == "/new" and manager.get_assignment("B") is None


# --- the service, with an engine ---------------------------------------------


class Colours:
    """What would match other programs to the wallpaper."""

    def __init__(self):
        self.asked = []

    def changed(self, wallpaper, main_monitor, starting=False):
        self.asked.append((os.path.basename(wallpaper), main_monitor, starting))


class Service(MuralCoreService):
    """What changes wallpapers, without D-Bus, timers and the desktop."""

    def __init__(self, tmp_path, engine=None):
        self._monitor_manager = MonitorManager(config_path=tmp_path / "assigned.json")
        self._monitor_manager.load_assignments()
        self._playlists, self._profile_store = PlaylistStore(), ProfileStore()
        self._playlist_last_tick, self._playlist_next_interval, self._tick_timer_id = {}, {}, None
        self._playlist_went_on = {}
        self._runner = engine and BackendRunner(binary_path=engine.binary, on_running_changed=lambda _running: None)
        self._enabled, self._pause_reasons, self._plasma_desktop = True, set(), None
        self._theming, self._matched = Colours(), None
        self._history = History()
        self._init_automation()
        self._rules.load()
        self.connected = ["A", "B"]

    def GetMonitors(self):
        return self.connected

    def _update_tick_timer(self):
        pass

    def _update_automation_timer(self):
        pass

    def shown(self):
        return "".join(os.path.basename(self.GetCurrentWallpaper(m)) or "-" for m in ("A", "B"))

    def saved(self):
        found = json.loads(self._monitor_manager._config_path.read_text())
        return "".join(os.path.basename(found[m]["wallpaper"]) for m in ("A", "B"))


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    """What runs and plays, and which day it is, as the tests say."""
    global RUNNING, PLAYING, TODAY, CLOCK
    RUNNING, PLAYING, TODAY, CLOCK = set(), set(), [WEDNESDAY], [1000.0]

    class Day(date):
        @classmethod
        def today(cls):
            return TODAY[0]

    monkeypatch.setattr(automation, "running_apps", lambda: RUNNING)
    monkeypatch.setattr(automation, "playing_apps", lambda: PLAYING)
    monkeypatch.setattr(service.datetime, "date", Day)
    monkeypatch.setattr(service.time, "monotonic", lambda: CLOCK[0])


def _service(tmp_path, engine=None):
    for name in "123456":
        (tmp_path / name).mkdir(exist_ok=True)
    core = Service(tmp_path, engine)
    core._monitor_manager.assign_wallpaper("A", str(tmp_path / "1"))
    core._monitor_manager.assign_wallpaper("B", str(tmp_path / "2"))
    return core


def _set(core, *rules):
    assert core.SetRules(json.dumps(list(rules)))


def test_while_an_app_runs(tmp_path):
    core = _service(tmp_path)
    _set(core, _rule(target=str(tmp_path / "3"), monitors=["B"]))
    assert core.shown() == "12"
    RUNNING.add("steam")
    core._check_automation()
    assert core.shown() == "13" and core.saved() == "12" and core.GetActiveRules() == ["r"]
    RUNNING.clear()
    core._check_automation()
    assert core.shown() == "12" and core.GetActiveRules() == []


def test_colours_follow_every_change(tmp_path):
    core = _service(tmp_path)
    core._runner = type("Runner", (), {"paused": False, "resume": lambda s: None, "start": lambda s, a: None})()
    core._apply_all()
    assert core._theming.asked == [("1", True, True), ("2", False, True)]  # the first after a start
    core._theming.asked.clear()
    core._apply_all()
    assert not core._theming.asked
    RUNNING.add("steam")
    _set(core, _rule(target=str(tmp_path / "3"), monitors=["B"]))
    assert core._theming.asked == [("3", False, False)]
    assert core.SetWallpaper("A", str(tmp_path / "1"))  # the same again, for a tool that failed
    assert core._theming.asked[1:] == [("1", True, False)]


def test_notes_when_a_wallpaper_is_used(tmp_path):
    core = _service(tmp_path)
    core._runner = type("Runner", (), {"paused": False, "resume": lambda s: None, "start": lambda s, a: None})()
    core._apply_all()
    assert not used.used()  # it was used before, nobody knows since when
    core.SetWallpaper("A", str(tmp_path / "4"))
    assert list(used.used()) == [str(tmp_path / "4")]
    RUNNING.add("steam")
    _set(core, _rule(target=str(tmp_path / "3"), monitors=["B"]))  # also if a rule does it
    assert set(used.used()) == {str(tmp_path / "3"), str(tmp_path / "4")}


def test_colours_go_back_with_a_wallpaper_that_fails(tmp_path, monkeypatch):
    core = _service(tmp_path)
    core._runner = type("Runner", (), {"paused": False, "resume": lambda s: None, "start": lambda s, a: None})()
    core._apply_all()
    core.SetWallpaper("A", str(tmp_path / "4"))
    monkeypatch.setattr(service.GLib, "idle_add", lambda call: call())
    core._on_wallpaper_failed("A", str(tmp_path / "4"), str(tmp_path / "1"))
    assert core.shown() == "12"
    assert core._theming.asked[2:] == [("4", True, False), ("1", True, False)]


def test_own_choice_counts_more_than_a_rule(tmp_path):
    core = _service(tmp_path)
    core._runner = type("Runner", (), {"paused": False, "resume": lambda s: None, "start": lambda s, a: None})()
    RUNNING.add("steam")
    _set(core, _rule(target=str(tmp_path / "3")))
    assert core.shown() == "33"
    assert core.SetWallpaper("A", str(tmp_path / "4"))
    core._check_automation()
    assert core.shown() == "43" and core.saved() == "42"
    # The next time the app starts, the rule counts again.
    RUNNING.clear()
    core._check_automation()
    assert core.shown() == "42"
    RUNNING.add("steam")
    core._check_automation()
    assert core.shown() == "33"
    # Copying takes what is seen.
    assert core.CopyMonitor("B", "A") and core.shown() == "33" and core.saved() == "32"


def test_the_upper_rule_counts_for_each_monitor(tmp_path):
    core = _service(tmp_path)
    RUNNING.update({"steam", "obs"})
    _set(core, _rule("a", target=str(tmp_path / "3"), monitors=["A"]),
         _rule("b", app="obs", target=str(tmp_path / "4")))
    assert core.shown() == "34"
    RUNNING.discard("steam")
    core._check_automation()
    assert core.shown() == "44"


def test_changed_and_deleted_rules_count_at_once(tmp_path):
    core = _service(tmp_path)
    RUNNING.add("steam")
    _set(core, _rule(target=str(tmp_path / "3")))
    core._release(["A"])
    assert core.shown() == "13"
    _set(core, _rule(target=str(tmp_path / "4")))
    assert core.shown() == "44"
    _set(core, _rule(target=str(tmp_path / "4"), enabled=False))
    assert core.shown() == "12"
    assert not core.SetRules("{") and not core.SetRules('[{"when": 1}]') and len(core._rules.rules) == 1


def test_deleted_wallpapers_and_monitors_change_nothing(tmp_path):
    core = _service(tmp_path)
    RUNNING.add("steam")
    _set(core, _rule("a", target="/gone"), _rule("b", then="profile", target="gone"),
         _rule("c", then="playlist", target="gone"))
    assert core.shown() == "12"
    core.connected = []
    core._check_automation()
    assert core.shown() == "12"


def test_playlist_while_an_app_runs(tmp_path):
    core = _service(tmp_path)
    songs = core._playlists.create("p")
    songs.wallpaper_paths, songs.interval_minutes = [str(tmp_path / n) for n in "345"], 5
    RUNNING.add("steam")
    _set(core, _rule(then="playlist", target=songs.id, monitors=["B"]))
    assert core.shown() == "13"
    core._on_playlist_tick()
    assert core.shown() == "13"  # only after its five minutes
    core._playlist_last_tick[songs.id] -= 301
    core._on_playlist_tick()
    assert core.shown() == "14" and core.saved() == "12" and songs.monitor_assignments == []
    core._check_automation()
    assert core.shown() == "14"
    RUNNING.clear()
    core._check_automation()
    core._playlist_last_tick[songs.id] -= 301
    core._on_playlist_tick()
    assert core.shown() == "12"


def test_hidden_age_ratings_are_skipped(tmp_path):
    core = _service(tmp_path)
    state = library.LibraryState()
    state.set_hidden_ratings(["Mature"])
    state.set_ratings([str(tmp_path / n) for n in "36"], "Mature")
    songs = core._playlists.create("p")
    songs.wallpaper_paths, songs.interval_minutes = [str(tmp_path / n) for n in "345"], 5
    RUNNING.add("steam")
    _set(core, _rule(then="playlist", target=songs.id, monitors=["B"]))
    assert core.shown() == "14"
    for _ in range(4):
        core._playlist_last_tick[songs.id] -= 301
        core._on_playlist_tick()
        assert core.shown() in ("14", "15")
    # A rule for a hidden wallpaper leaves the next rule its turn.
    _set(core, _rule("a", target=str(tmp_path / "6"), monitors=["B"]),
         _rule("b", target=str(tmp_path / "5"), monitors=["B"]))
    assert core.shown() == "15"
    state.set_ratings([str(tmp_path / "6")], "")
    core._check_automation()
    assert core.shown() == "16"


def test_playlist_with_only_hidden_ratings_changes_nothing(tmp_path):
    core = _service(tmp_path)
    state = library.LibraryState()
    state.set_hidden_ratings(["Unrated"])
    songs = core._playlists.create("p")
    songs.wallpaper_paths, songs.interval_minutes = [str(tmp_path / "3")], 5
    songs.monitor_assignments = ["B"]
    before = core.shown()
    core._on_playlist_tick()
    assert core.shown() == before


def test_profile_while_an_app_runs(tmp_path):
    core = _service(tmp_path)
    saved = core._profile_store.create("p", {"A": str(tmp_path / "5"), "B": "/gone"}, {})
    RUNNING.add("steam")
    _set(core, _rule(then="profile", target=saved.id))
    assert core.shown() == "52" and core.saved() == "12"


def test_playlist_on_a_weekday_replaces_the_other_one(tmp_path):
    core = _service(tmp_path)
    old, new = core._playlists.create("old"), core._playlists.create("new")
    old.monitor_assignments = ["A", "B"]
    new.wallpaper_paths = [str(tmp_path / "5"), str(tmp_path / "6")]
    _set(core, _rule(when="weekday", days=[2], then="playlist", target=new.id, monitors=["A"]))
    assert core.saved() == "52"
    assert (old.monitor_assignments, new.monitor_assignments) == (["B"], ["A"])
    # What is chosen later that day stays, also after a restart of the service.
    core._monitor_manager.assign_wallpaper("A", str(tmp_path / "1"))
    core._check_automation()
    again = Service(tmp_path)
    again._check_automation(initial=True)
    assert again.shown() == "12"
    TODAY[0] += timedelta(7)
    again._playlists.load()
    again._check_automation()
    assert again.shown() == "52"


def test_at_login_the_first_rule_counts_most(tmp_path):
    core = _service(tmp_path)
    _set(core, _rule("a", when="login", target=str(tmp_path / "3"), monitors=["A"]),
         _rule("b", when="login", target=str(tmp_path / "4")))
    assert core.saved() == "12"  # not when it's added
    core._login_pending, core.connected = True, []
    core._check_automation(initial=True)
    assert core.saved() == "12"  # no monitor yet
    core.connected = ["A", "B"]
    core._check_automation()
    assert core.saved() == "34"
    core._monitor_manager.assign_wallpaper("A", str(tmp_path / "1"))
    core._check_automation()
    assert core.saved() == "14"


def test_with_the_engine(tmp_path):
    engine = _own_engine(tmp_path)
    core = _service(tmp_path, engine)
    options.save(str(tmp_path / "3"), "A", WallpaperOptions({"zoom": 150}))
    try:
        core._apply_all()
        engine.wait_for(lambda: engine.requests("status"))
        _set(core, _rule(target=str(tmp_path / "3"), monitors=["A"]), _rule("quiet", when="audio", app="", then="pause"))
        RUNNING.add("steam")
        core._check_automation()
        engine.wait_for(lambda: len(engine.requests("set-wallpaper")) == 1)
        request = engine.requests("set-wallpaper")[0]
        assert request["path"] == str(tmp_path / "3") and request["display"]["zoom"] == 150
        PLAYING.add("vlc")
        core._check_automation()
        assert core._pause_reasons == {"rule"} and core._runner.paused
        PLAYING.clear()
        CLOCK[0] += QUIET_SECONDS + 1
        core._check_automation()
        assert not core._pause_reasons and not core._runner.paused
        RUNNING.clear()
        core._check_automation()
        engine.wait_for(lambda: len(engine.requests("set-wallpaper")) == 2)
        assert engine.requests("set-wallpaper")[1]["path"] == str(tmp_path / "1") and engine.starts() == 1
    finally:
        core._runner.stop()


# --- the page ----------------------------------------------------------------


class Core:
    def __init__(self, *rules):
        self.rules, self.works = list(rules), True

    def GetRules(self):
        return json.dumps(self.rules)

    def SetRules(self, rules):
        if self.works:
            self.rules = json.loads(rules)
        return self.works

    def GetActiveRules(self):
        return ["b"]

    def GetPlaylists(self):
        return json.dumps([{"id": "p1", "name": "Calm", "interval_minutes": 5}, {"id": "p2", "name": "Still"}])

    def GetPlaylistStatus(self):
        return json.dumps({"global_interval_minutes": 0})

    def GetProfiles(self):
        return json.dumps([{"id": "f", "name": "Work"}])

    def GetMonitors(self):
        return ["A", "B"]


def test_list_of_rules(tmp_path, monkeypatch):
    (tmp_path / "project.json").write_text('{"title": "My Cat"}')
    core = Core(_rule("a", target=str(tmp_path), monitors=["A"]), _rule("b", then="playlist", target="p1"),
                _rule("c", when="weekday", days=[0], then="profile", target="gone"))
    box = AutomationBox(core)
    texts = [box.list.item(i).text() for i in range(3)]
    assert texts[0] == "While Steam is running: show “My Cat” on A"
    assert "“Calm”" in texts[1] and texts[1].endswith("active now") and "(deleted)" in texts[2]

    box.list.setCurrentRow(0)
    assert not box.buttons["Up"].isEnabled()
    box.buttons["Down"].click()
    assert [r["id"] for r in core.rules] == ["b", "a", "c"] and box.list.currentRow() == 1
    box.list.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert [r["enabled"] for r in core.rules] == [False, True, True]
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    box.list.setCurrentRow(2)
    box.buttons["Delete"].click()
    assert [r["id"] for r in core.rules] == ["b", "a"]

    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a))
    core.works = False
    box.list.setCurrentRow(1)
    box.buttons["Up"].click()
    assert said and [r["id"] for r in core.rules] == ["b", "a"]


def test_page_without_a_service():
    box = AutomationBox(None)
    assert box.list.count() == 0 and not any(b.isEnabled() for b in box.buttons.values())


def _dialog(rule=None):
    return RuleDialog(rule, {"p1": "Calm", "p2": "Still"}, {"p1"}, {"f": "Work"}, ["A", "B"])


def _pick(box, data):
    box.setCurrentIndex(box.findData(data))


def test_dialog_only_accepts_whole_rules():
    dialog = _dialog()
    ok = dialog.buttons.button(dialog.buttons.StandardButton.Ok)
    assert not ok.isEnabled()
    dialog.app.setEditText("steam")
    _pick(dialog.then, "playlist")
    assert ok.isEnabled() and "interval" not in dialog.note.text()
    _pick(dialog.playlist, "p2")
    assert "no interval" in dialog.note.text()
    dialog.monitors["A"].setChecked(False)
    assert dialog.rule().monitors == ("B",)
    dialog.monitors["B"].setChecked(False)
    assert not ok.isEnabled()
    dialog.monitors["A"].setChecked(True)
    dialog.monitors["B"].setChecked(True)
    assert dialog.rule().monitors == ()

    _pick(dialog.then, "pause")
    assert dialog.rule().then == "pause"
    _pick(dialog.when, "weekday")  # can't pause
    assert dialog.then.currentData() == "wallpaper" and not ok.isEnabled()
    dialog.days[5].setChecked(True)
    _pick(dialog.then, "profile")
    assert dialog.rule().days == (5,) and dialog.rule().target == "f"


@pytest.mark.parametrize("more", [
    {"monitors": ["GONE"], "then": "playlist", "target": "p2"}, {"when": "audio", "app": "", "then": "pause"},
    {"when": "weekday", "days": [0, 6], "then": "profile", "target": "f", "enabled": False},
])
def test_opening_a_rule_changes_nothing(more):
    rule = Rule.from_json(_rule(**more))
    assert _dialog(rule).rule() == rule


def test_choosing_a_wallpaper(tmp_path, monkeypatch):
    for name, rating in (("Blue Cat", "Everyone"), ("Red Dog", "Everyone"), ("Hidden", "Mature")):
        (tmp_path / "added" / name).mkdir(parents=True)
        (tmp_path / "added" / name / "project.json").write_text(json.dumps({"title": name, "contentrating": rating}))
    state = library.LibraryState()
    state.set_folders([tmp_path / "added"])
    state.set_hidden_ratings(["Mature"])
    monkeypatch.setattr(page, "DOWNLOAD_DIR", tmp_path / "none")
    dialog = WallpaperChooser()
    ok = dialog.buttons.button(dialog.buttons.StandardButton.Ok)
    assert [dialog.list.item(i).text() for i in range(dialog.list.count())] == ["Blue Cat", "Red Dog"]
    assert not ok.isEnabled()
    dialog.list.setCurrentRow(0)
    assert ok.isEnabled() and dialog.path().endswith("Blue Cat")
    dialog.search.setText("dog RED")
    assert dialog.path() == "" and dialog.list.item(0).isHidden() and not dialog.list.item(1).isHidden()
