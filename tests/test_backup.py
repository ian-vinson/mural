# tests/test_backup.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""One file with everything that was set up, and back."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from mural import config
from mural.backend import steam
from mural.core import automation, backup, library, monitor_manager, options, playlist, profiles, smart
from mural.core.backup import BackupError
from mural.core.options import WallpaperOptions
from mural.gui import backup_box
from mural.gui.backup_box import BackupBox

NAMES = ("settings", "monitors", "playlists", "library", "wallpaper_options", "profiles", "automation")


class Pc:
    """A pretend PC with a home folder, Steam and wallpapers."""

    def __init__(self, folder: Path, monkeypatch, steam_folder: str = ".local/share/Steam"):
        self.home, self._patch = folder, monkeypatch
        self.workshop = folder / steam_folder / "steamapps/workshop/content/431960"
        self.config = folder / ".config/mural"
        self.steam = folder / steam_folder

    def use(self):
        """Mural runs on this one from now on."""
        for folder in (self.workshop, self.config):
            folder.mkdir(parents=True, exist_ok=True)
        file = {name: self.config / f"{name}.json" for name in NAMES}
        self._patch.setenv("HOME", str(self.home))
        for module, name, what in (
            (config, "SETTINGS_FILE", "settings"), (monitor_manager, "_MONITORS_JSON", "monitors"),
            (playlist, "PLAYLISTS_FILE", "playlists"), (library, "LIBRARY_FILE", "library"),
            (options, "OPTIONS_FILE", "wallpaper_options"), (profiles, "PROFILES_FILE", "profiles"),
            (automation, "AUTOMATION_FILE", "automation"),
        ):
            self._patch.setattr(module, name, file[what])
        self._patch.setattr(options, "_OLD_FILE", self.home / "old.json")
        self._patch.setattr(steam, "ROOTS", (str(self.steam),))
        self._patch.setattr(backup, "BEFORE_FOLDER", self.home / ".local/share/mural/backups")
        self._patch.setattr(backup, "CREATIONS_FOLDER", self.home / ".local/share/mural/creations")
        return self

    def wallpaper(self, number: int, title: str, **options_of_author) -> str:
        folder = self.workshop / str(number)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "project.json").write_text(json.dumps(
            {"title": title, "type": "web", "general": {"properties": options_of_author}}))
        return str(folder)

    def save(self, name: str, data) -> None:
        (self.config / f"{name}.json").write_text(json.dumps(data))

    def saved(self, name: str):
        return json.loads((self.config / f"{name}.json").read_text())

    def everything(self) -> dict[str, bytes]:
        return {file.name: file.read_bytes() for file in self.config.iterdir()}


@pytest.fixture
def pc(tmp_path, monkeypatch):
    return Pc(tmp_path / "home/ann", monkeypatch).use()


def _fill(pc: Pc) -> tuple[str, str]:
    one, two = pc.wallpaper(1001, "Quiet Hills"), pc.wallpaper(1002, "Blue Hour")
    own = str(pc.home / "Pictures/own.png")
    pc.save("settings", {"fps_limit": 60, "mute_audio": True, "engine_path": f"{pc.home}/engine", "newer": [1]})
    pc.save("monitors", {"DP-1": {"wallpaper": one, "enabled": True, "scaling": "fit"}})
    pc.save("playlists", [{"id": "p", "name": "Calm", "wallpaper_paths": [one, two, own], "item_durations": [0, 5, 0]}])
    pc.save("library", {"version": 1, "favourites": [two], "ratings": {one: "Mature"}, "hidden_ratings": ["Mature"],
                        "folders": [f"{pc.home}/Pictures"], "sort": "name"})
    options.save(one, "DP-1", WallpaperOptions({"zoom": 120.0}, {"speed": "3"}, {"button": f"open:{pc.home}/Pictures"}))
    options.save_preset(one, "Slow", WallpaperOptions({"speed": 50.0}))
    pc.save("profiles", [{"id": "x", "name": "Work", "assignments": {"DP-1": two}, "scaling": {}}])
    pc.save("automation", {"version": 1, "done": {}, "rules": [
        {"id": "r", "when": "login", "then": "wallpaper", "target": two, "monitors": ["DP-1"]}]})
    return one, two


def _make(pc: Pc) -> Path:
    file = pc.home / "mine.mural-backup"
    backup.write(file, backup.current())
    return file


# --- there and back -------------------------------------------------------------


def test_back_on_the_same_pc(pc):
    _fill(pc)
    before, file = {name: pc.saved(name) for name in NAMES}, _make(pc)
    assert backup.compare(backup.read(file)) == [], "nothing has changed"
    for name in NAMES:
        (pc.config / f"{name}.json").unlink()
    backup.restore(backup.read(file))
    after = {name: pc.saved(name) for name in NAMES}
    assert before["settings"].pop("engine_path") and after["settings"].pop("engine_path") == ""
    assert after == before


def test_another_home_and_another_steam_folder(pc, tmp_path, monkeypatch):
    one, two = _fill(pc)
    text = _make(pc).read_text()
    other = Pc(tmp_path / "home/ben", monkeypatch, "Games/Steam").use()
    here = other.wallpaper(1001, "Quiet Hills")
    other.save("settings", {"engine_path": "/opt/engine"})
    (other.home / "from-ann").write_text(text)
    chosen = backup.read(other.home / "from-ann")
    # What isn't here keeps its number, so it's there again once it's installed.
    gone = two.replace("/ann/", "/ben/")
    assert backup.missing(chosen) == [gone, f"{other.home}/Pictures/own.png"]
    backup.restore(chosen)
    assert other.saved("monitors")["DP-1"]["wallpaper"] == here
    assert other.saved("playlists")[0]["wallpaper_paths"] == [here, gone, f"{other.home}/Pictures/own.png"]
    assert other.saved("library")["ratings"] == {here: "Mature"}
    assert options.load(here, "DP-1") == WallpaperOptions(
        {"zoom": 120.0}, {"speed": "3"}, {"button": f"open:{other.home}/Pictures"})
    assert list(options.presets(here)) == ["Slow"]
    assert other.saved("settings")["engine_path"] == "/opt/engine", "a backup doesn't choose a program"
    assert "/ann" not in "".join(content.decode() for content in other.everything().values())


def test_going_back_to_before(pc):
    _fill(pc)
    file = _make(pc)
    pc.save("playlists", [{"id": "q", "name": "New", "wallpaper_paths": []}])
    pc.save("settings", {"fps_limit": 24, "engine_path": "/opt/engine"})
    before = backup.restore(backup.read(file))
    assert pc.saved("playlists")[0]["name"] == "Calm" and pc.saved("settings")["fps_limit"] == 60
    backup.restore(backup.read(before))
    assert pc.saved("playlists")[0]["name"] == "New"
    assert pc.saved("settings") == {"fps_limit": 24, "engine_path": "/opt/engine"}


def test_a_new_pc_without_anything(pc):
    file = _make(pc)
    _fill(pc)
    backup.restore(backup.read(file))
    assert pc.saved("playlists") == [] and not options.is_customised(str(pc.workshop / "1001"))
    assert not automation.RuleStore().rules


# --- what is in it --------------------------------------------------------------


def test_no_wallpapers_and_no_passwords(pc):
    weather = pc.wallpaper(
        1003, "Weather", a={"type": "textinput", "text": "API key", "value": ""},
        city={"type": "textinput", "text": "City", "value": ""},
        feed={"type": "textinput", "text": "Address", "value": ""})
    (pc.workshop / "1003/picture.png").write_bytes(b"PICTURE" * 1000)
    typed = {"a": "s3cret-1", "city": "Oslo", "feed": "https://x.example/?token=s3cret-2", "weather_token": "s3cret-3"}
    options.save(weather, "DP-1", WallpaperOptions({}, dict(typed)))
    options.save_preset(weather, "Mine", WallpaperOptions({}, dict(typed)))
    (pc.home / ".local/share/mural/creations/a").mkdir(parents=True)
    (pc.home / ".local/share/mural/creations/a/mural.json").write_text('{"name": "My Garden"}')
    file = _make(pc)
    text = file.read_text()
    assert "s3cret" not in text and "PICTURE" not in text and "Oslo" in text
    made = backup.read(file)
    assert made.left_out == [("Weather", "a"), ("Weather", "feed"), ("Weather", "weather_token")]
    assert made.creations == ["My Garden"]
    said = "\n".join(backup_box.not_in_it(made))
    assert "Export each of them" in said and "My Garden" in said and "a of Weather" in said and "s3cret" not in said
    assert os.stat(file).st_mode & 0o077 == 0
    # Those that are here stay here.
    options.save(weather, "DP-1", WallpaperOptions({}, {**typed, "city": "Rome"}))
    before = backup.restore(made)
    assert options.load(weather, "DP-1").properties == typed
    assert "s3cret" not in before.read_text()


def test_what_changes_is_said_in_words(pc):
    one, two = _fill(pc)
    file = _make(pc)
    pc.save("settings", {"fps_limit": 30, "engine_path": "/x"})
    pc.save("monitors", {"DP-1": {"wallpaper": two}, "DP-2": {"wallpaper": one, "enabled": False}})
    pc.save("playlists", [{"id": "p", "name": "Calm", "wallpaper_paths": [one]}, {"id": "q", "name": "New"}])
    pc.save("library", {"version": 1, "favourites": [one, two]})
    options.save(one, "DP-1", WallpaperOptions())
    pc.save("automation", {"version": 1, "rules": []})
    (pc.home / "Pictures").mkdir()
    changes = {change.title: change.lines for change in backup.compare(backup.read(file))}
    assert changes == {
        "Settings": ["Fps limit: 30 → 60", "Mute audio: off → on", "Newer: … → …"],
        "Monitors": ["DP-1: Blue Hour → Quiet Hills", "DP-2: Quiet Hills (turned off) → nothing"],
        "Playlists": ["“Calm” changes", "“New” is removed"],
        "Favourites, age ratings and folders": [
            "Favourites: 0 added, 1 removed", "Folders: 1 added, 0 removed", "Your age rating of 1 wallpaper changes",
            "Hidden age ratings: none → Mature", "The order of the library changes"],
        "Wallpaper options and presets": ["The options of 1 wallpaper change: Quiet Hills"],
        "Automation": ["0 rules → 1 rule"],
    }


# --- damaged ones ---------------------------------------------------------------


def _signed(data: dict, **changes) -> str:
    """With a check that fits, as if it had been made like this."""
    data = {**data, **changes}
    data["check"] = backup._check({key: data[key] for key in ("files", "creations", "left_out", "home")})
    return json.dumps(data)


@pytest.mark.parametrize(("damage", "says"), [
    (lambda text: text[:len(text) // 2], "damaged"),
    (lambda text: text.replace("Calm", "Loud"), "damaged"),
    (lambda text: "", "damaged"),
    (lambda text: "[" * 100_000, "damaged"),
    (lambda text: '{"title": "something else"}', "no backup"),
    (lambda text: "[]", "no backup"),
    (lambda text: text.replace('"version": 1', '"version": 2', 1), "newer"),
    (lambda text: _signed(json.loads(text), files={}), "damaged"),
    (lambda text: _signed(json.loads(text), files={**json.loads(text)["files"], "playlists": [{"id": 5}]}), "Playlists"),
    (lambda text: _signed(json.loads(text), files={**json.loads(text)["files"], "settings": {"fps_limit": "x"}}), "Settings"),
    (lambda text: _signed(json.loads(text), files={**json.loads(text)["files"], "monitors": {"DP-1": 3}}), "Monitors"),
])
def test_damaged_files_change_nothing(pc, damage, says):
    _fill(pc)
    file = _make(pc)
    file.write_text(damage(file.read_text()))
    before = pc.everything()
    with pytest.raises(BackupError, match=says):
        backup.read(file)
    assert pc.everything() == before


def test_a_picture_is_no_backup(pc):
    (pc.home / "a.png").write_bytes(bytes(range(256)))
    with pytest.raises(BackupError, match="damaged, or no backup"):
        backup.read(pc.home / "a.png")
    with pytest.raises(BackupError, match="can't be read"):
        backup.read(pc.home / "gone")


def test_all_or_nothing(pc, monkeypatch):
    """The disk is full after the third file."""
    _fill(pc)
    file = _make(pc)
    pc.save("settings", {"fps_limit": 24})
    pc.save("playlists", [])
    (pc.config / "profiles.json").unlink()
    chosen, before, replace, done = backup.read(file), pc.everything(), os.replace, []

    def full(source, target):
        if Path(target).parent == pc.config:
            done.append(target)
            if len(done) == 4:
                raise OSError(28, "No space left on device")
        replace(source, target)

    monkeypatch.setattr(backup.os, "replace", full)
    with pytest.raises(BackupError, match="Nothing was changed"):
        backup.restore(chosen)
    assert len(done) == 4 and pc.everything() == before


def test_a_damaged_file_here(pc):
    _fill(pc)
    file = _make(pc)
    (pc.config / "playlists.json").write_text("{ damaged")
    with pytest.raises(BackupError, match="playlists.json can't be read"):
        backup.current()
    backup.restore(backup.read(file))  # which is what somebody would do about it
    assert pc.saved("playlists")[0]["name"] == "Calm"
    kept = list((pc.home / ".local/share/mural/backups").glob("playlists-*.damaged"))
    assert kept and kept[0].read_text() == "{ damaged"


def test_smart_playlists_and_their_words(pc):
    one, two = _fill(pc)
    wanted = {"typed": "Car", "joins": True, "added": [one], "removed": [two]}
    pc.save("playlists", [{"id": "p", "name": "Cars", "wallpaper_paths": [one], "smart": wanted}])
    smart.save_words("Cars", ["trabant"], [])
    file = _make(pc)
    pc.save("playlists", [])
    smart.save_words("Cars", [], ["porsche"])
    assert "The words of 1 theme change: Cars" in [line for part in backup.compare(backup.read(file)) for line in part.lines]
    backup.restore(backup.read(file))
    assert pc.saved("playlists")[0]["smart"] == wanted and smart.theme_called("car").added == ("trabant",)


def test_a_backup_from_before_there_were_words(pc):
    _fill(pc)
    file = _make(pc)
    data = json.loads(file.read_text())
    del data["files"]["words"]
    data["check"] = backup._check({key: data[key] for key in ("files", "creations", "left_out", "home")})
    file.write_text(json.dumps(data))
    assert backup.compare(backup.read(file)) == []


# --- the helper and the window --------------------------------------------------


def test_the_helper_uses_it_at_once(pc, tmp_path):
    from tests.test_monitors import _started
    one, two = _fill(pc)
    pc.save("monitors", {"A": {"wallpaper": one}, "B": {"wallpaper": two}})
    file = _make(pc)
    core, engine = _started(tmp_path, two, two)
    core._monitor_manager._config_path = pc.config / "monitors.json"
    core.ApplySettings = lambda: None
    try:
        answer = json.loads(core.RestoreBackup(str(file)))
        assert Path(answer["before"]).is_file()
        engine.wait_for(lambda: engine.requests("set-wallpaper"))
        assert [(r["screen"], r["path"]) for r in engine.requests("set-wallpaper")] == [("A", one)]
        assert core.shown() == {"A": one, "B": two} and engine.starts() == 1
        assert json.loads(core.GetPlaylists())[0]["name"] == "Calm"
        assert json.loads(core.GetRules())[0]["id"] == "r"
        file.write_text("damaged")
        assert "damaged" in json.loads(core.RestoreBackup(str(file)))["error"]
        assert json.loads(core.GetPlaylists())[0]["name"] == "Calm"
    finally:
        core._runner.stop()


@pytest.fixture
def box(pc, monkeypatch):
    said = []
    monkeypatch.setattr(backup_box, "_say", lambda _parent, _icon, title, text: said.append((title, text)))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(pc.home / "b"), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(pc.home / "b.mural-backup"), ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    box = BackupBox()
    box.said, box.flushed, box.done = said, [], []
    box.about_to_read.connect(lambda: box.flushed.append(1))
    box.restored.connect(lambda: box.done.append(1))
    return box


def test_the_window(pc, box, monkeypatch):
    _fill(pc)
    box.make.click()
    assert box.said.pop()[0] == "Backup Saved" and box.flushed
    made = (pc.home / "b.mural-backup").read_bytes()
    box.make.click()  # doesn't replace it without asking
    assert not box.said and (pc.home / "b.mural-backup").read_bytes() == made
    box.restore.click()
    assert box.said.pop()[0] == "Nothing to Restore"
    pc.save("playlists", [])
    shown, answer = [], [QDialog.DialogCode.Rejected]
    monkeypatch.setattr(backup_box.RestoreDialog, "exec", lambda dialog: shown.append(dialog.text.toPlainText()) or answer[0])
    box.restore.click()
    assert "“Calm” is added" in shown[0] and pc.saved("playlists") == [] and not box.done
    answer[0] = QDialog.DialogCode.Accepted
    box.restore.click()
    assert pc.saved("playlists")[0]["name"] == "Calm" and box.done
    assert "before-restoring-" in box.said.pop()[1]
    (pc.home / "b.mural-backup").write_text("x")
    box.restore.click()
    assert "Nothing was changed" in box.said.pop()[1]


def test_the_helper_does_it_if_it_runs(pc, box, monkeypatch):
    _fill(pc)
    box.make.click()
    pc.save("playlists", [])
    asked = []
    monkeypatch.setattr(backup_box.RestoreDialog, "exec", lambda _dialog: QDialog.DialogCode.Accepted)
    box.core = type("Core", (), {"RestoreBackup": lambda _self, path: asked.append(path) or '{"error": "No space"}'})()
    box.restore.click()
    assert asked == [str(pc.home / "b.mural-backup")]
    assert box.said.pop() == ("Not Restored", "No space") and not box.done and pc.saved("playlists") == []


def test_the_whole_window_shows_what_was_restored(window, monkeypatch, tmp_path):
    from mural.gui import settings_tab
    here = window(None)
    monkeypatch.setattr(settings_tab, "_systemctl_user", lambda *_: True)
    (tmp_path / "library.json").write_text(json.dumps({"version": 1, "hidden_ratings": ["Mature"], "sort": "name"}))
    (tmp_path / "settings.json").write_text(json.dumps({"fps_limit": 75}))
    here._settings_tab._volume_slider.setValue(3)  # not saved
    here._settings_tab.backup.restored.emit()
    assert here._settings_tab._fps_spin.value() == 75 and here._settings_tab._volume_slider.value() == 80
    assert here._library_tab._btn_sort.text() == "Sort: Name"
    assert not here._library_tab._rating_boxes["Mature"].isChecked()
    assert not here._settings_tab._changed_pages
