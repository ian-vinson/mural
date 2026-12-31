# tests/test_create_tab.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Tests for the Create tab and its editor."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

from mural.core import creations, options
from mural.gui import create_tab, creation_editor
from mural.gui.create_tab import CreateTab, ImportDialog
from mural.utils import creation, thumbnail_gen

ENGINE = {"commands": ["set-display"], "options": ["--display", "--window-title"]}


@pytest.fixture
def picture(tmp_path):
    file = tmp_path / "Hills.png"
    Image.new("RGB", (320, 180), (200, 60, 40)).save(file)
    return file


@pytest.fixture
def said(monkeypatch):
    """What dialogs say, instead of waiting for somebody. Answers come from ``said.answers``."""
    box = SimpleNamespace(texts=[], questions=[], answers=[])
    for module in (create_tab, creation_editor):
        monkeypatch.setattr(module, "say", lambda _p, title, text, *_a: box.texts.append((title, text)))

        def _ask(_parent, _title, text, *answers):
            box.questions.append((text, answers))
            answer = box.answers.pop(0)
            assert answer in answers
            return answer

        monkeypatch.setattr(module, "ask", _ask)
    return box


@pytest.fixture
def tab(said, monkeypatch, tmp_path):
    monkeypatch.setattr(options, "OPTIONS_FILE", tmp_path / "options.json")
    made = CreateTab()
    made.resize(1400, 800)
    made.editor.set_engine(ENGINE)
    made.show()
    made.refresh()
    yield made
    wait(lambda: made._job is None and made.editor._job is None)
    made.stop()
    made.hide()
    made.deleteLater()


def wait(what, seconds=5):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        QTest.qWait(10)
    assert what()


def ready(tab):
    wait(lambda: tab.editor._job is None)
    return tab.editor


def start(tab, picture):
    tab.make_from(picture)
    return ready(tab)


def saved(tab, picture, rating="Everyone", **texts):
    editor = start(tab, picture)
    editor.rating.setCurrentText(rating)
    for name, text in texts.items():
        getattr(editor, name).setText(text)
    editor.save_button.click()
    ready(tab)
    return editor._folder


def test_the_start_page_has_nothing_to_begin_with(tab):
    assert tab.start.nothing.isVisible() and tab.start.rows == []
    texts = [label.text() for label in tab.findChildren(QLabel) if "Effects" in label.text()]
    assert texts == ["Effects are coming later."]
    assert not [b for b in tab.findChildren(QPushButton) if "ffect" in b.text() or "ayer" in b.text()]


def test_the_age_rating_has_to_be_chosen(tab, picture):
    editor = start(tab, picture)
    assert editor.rating.currentIndex() == -1 and editor.rating.currentText() == ""
    assert editor.name.text() == "Hills" and editor.state.text() == "• not saved yet"
    assert not any(b.isEnabled() for b in (editor.save_button, editor.apply, editor.export))
    assert editor.hint.text() == "Choose an age rating to save it."
    editor.rating.setCurrentText("Mature")
    assert all(b.isEnabled() for b in (editor.save_button, editor.apply, editor.export))
    editor.name.setText("  ")
    assert not editor.save_button.isEnabled() and "name" in editor.hint.text()


def test_saving_and_changing_again(tab, picture):
    before = picture.read_bytes()
    changes = []
    tab.changed.connect(changes.append)
    editor = start(tab, picture)
    editor.creator.setText("Mira")
    editor.tags.setText("Nature, , Calm,Nature")
    editor.rating.setCurrentText("Everyone")
    editor.look.numbers["zoom"].box.setValue(130)
    editor.look.numbers["saturation"].box.setValue(0)
    editor.save_button.click()
    ready(tab)
    made = creation.read(editor._folder)
    assert (made.name, made.creator, made.tags) == ("Hills", "Mira", ["Nature", "Calm"])
    assert made.look == {"zoom": 130, "saturation": 0}
    assert picture.read_bytes() == before and changes == [str(editor._folder)]
    red, green, blue = Image.open(editor._folder / "thumbnail.jpg").getpixel((5, 5))
    assert max(red, green, blue) - min(red, green, blue) < 6  # the thumbnail has the colours of the look
    assert not editor.save_button.isEnabled() and not editor.is_changed() and editor.state.text() == ""
    assert not options.OPTIONS_FILE.exists()  # that's for what is chosen beside the Library

    picture.unlink()  # its own copy counts now
    editor.look.numbers["zoom"].box.setValue(100)
    QTest.qWait(80)
    assert editor.state.text() == "• changed"
    editor.save_button.click()
    ready(tab)
    assert creation.read(editor._folder).look == {"saturation": 0} and len(creations.all_made()) == 1
    editor.back.click()
    assert [row.name.text() for row in tab.start.rows] == ["Hills"]
    assert tab.start.rows[0].about.text() == "Picture · Everyone · changed today"
    tab.start.rows[0].buttons["Edit"].click()
    assert ready(tab).look.numbers["saturation"].value() == 0 and editor.tags.text() == "Nature, Calm"
    # Whoever made the last one probably makes the next
    editor.back.click()
    Image.new("RGB", (9, 9)).save(picture)
    assert start(tab, picture).creator.text() == "Mira"


def test_unsaved_changes_are_not_lost_by_accident(tab, picture, said):
    editor = start(tab, picture)
    said.answers = ["Keep Editing", "Discard"]
    editor.back.click()
    assert tab.is_editing and said.questions[0][1] == ("Discard", "Keep Editing")  # can't be saved yet
    editor.back.click()
    assert not tab.is_editing and creations.all_made() == []

    editor = start(tab, picture)
    editor.rating.setCurrentText("Everyone")
    said.answers = ["Save"]
    editor.back.click()
    wait(lambda: not tab.is_editing)
    assert len(tab.start.rows) == 1
    tab.start.rows[0].buttons["Edit"].click()
    ready(tab).back.click()  # nothing changed, so no question
    assert not tab.is_editing and len(said.questions) == 3


def test_the_preview_shows_the_look(tab, picture):
    editor = start(tab, picture)
    editor.set_monitors(["DP-1"], "DP-1")
    middle = editor.preview.rect().center()

    def colour():
        return editor.preview.grab().toImage().pixelColor(middle).getRgb()[:3]

    assert colour() == (200, 60, 40)
    editor.look.numbers["brightness"].box.setValue(50)
    QTest.qWait(80)
    assert colour() == (100, 30, 20)
    editor.look.numbers["brightness"].box.setValue(100)
    editor.preview.zoomed.emit(50.0)
    assert editor.look.look() == {"zoom": 50}
    left = editor.preview._screen_rect().topLeft().toPoint()
    left.setX(left.x() + 6)
    left.setY(left.y() + 6)
    editor.look._choose_display("border", "#0000ff", show=True)
    QTest.qWait(80)
    assert editor.preview.grab().toImage().pixelColor(left).name() == "#0000ff"


def test_only_what_makes_sense_is_offered(tab, picture, tmp_path, monkeypatch):
    editor = start(tab, picture)
    rows = editor.look._display_rows
    assert rows["volume"].isHidden() and rows["speed"].isHidden() and not rows["zoom"].isHidden()
    video = tmp_path / "waves.mp4"
    video.write_bytes(b"\0\0\0\x20ftypisom" + b"\0" * 100)
    monkeypatch.setattr(creation_editor.discovery, "find_lwe_binary", lambda: Path("/engine"))
    monkeypatch.setattr(thumbnail_gen, "can_hide", lambda _e: True)
    monkeypatch.setattr(thumbnail_gen, "whole_picture", lambda *_a, **_k: thumbnail_gen.Whole(Image.new("RGB", (90, 160), "navy"), (90, 160)))
    editor = start(tab, video)
    assert not rows["volume"].isHidden() and not rows["speed"].isHidden() and rows["audio-response"].isHidden()
    assert (editor.preview._picture.width(), editor.preview._picture.height()) == (90, 160)
    editor.rating.setCurrentText("Everyone")
    editor.look.numbers["speed"].box.setValue(50)
    editor.save_button.click()
    ready(tab)
    assert creation.read(editor._folder).look == {"speed": 50}


def test_a_video_needs_an_engine_and_says_so(tab, tmp_path, monkeypatch, said):
    video = tmp_path / "waves.mp4"
    video.write_bytes(b"\0\0\0\x20ftypisom" + b"\0" * 100)
    monkeypatch.setattr(creation_editor.discovery, "find_lwe_binary", lambda: None)
    tab.make_from(video)
    wait(lambda: not tab.is_editing)
    assert said.texts == [("Can't Use This", creation_editor.ENGINE_MISSING)]


def test_other_files_are_refused(tab, tmp_path, said):
    text = tmp_path / "notes.png"
    text.write_text("hello")
    tab.make_from(text)
    assert not tab.is_editing and "isn't a picture or video" in said.texts[0][1]


def test_duplicate_and_delete(tab, picture, said, monkeypatch, tmp_path):
    folder = saved(tab, picture)
    tab.editor.back.click()
    tab.start.rows[0].buttons["Duplicate"].click()
    wait(lambda: len(tab.start.rows) == 2)
    assert {row.name.text() for row in tab.start.rows} == {"Hills", "Hills (copy)"}

    moved = []
    monkeypatch.setattr(create_tab, "to_trash", lambda path: moved.append(path) or bool(path.rename(tmp_path / "bin")))
    tab._shown_on = lambda path: ["DP-1 Left"] if path == str(folder) else []
    button = next(row for row in tab.start.rows if row.found.folder == folder).buttons["Delete"]
    said.answers = ["Cancel", "Move to Trash"]
    button.click()
    assert moved == [] and folder.exists() and "DP-1 Left right now" in said.questions[0][0]
    button.click()
    assert moved == [folder] and [row.name.text() for row in tab.start.rows] == ["Hills (copy)"]
    assert picture.exists()

    monkeypatch.setattr(create_tab, "to_trash", lambda _path: False)
    said.answers = ["Move to Trash"]
    tab.start.rows[0].buttons["Delete"].click()
    assert said.texts[-1][0] == "Not Deleted" and len(tab.start.rows) == 1


def test_a_broken_one_can_only_be_looked_at_or_deleted(tab, picture):
    folder = saved(tab, picture)
    tab.editor.back.click()
    (folder / "Hills.png").unlink()
    tab.refresh()
    (row,) = tab.start.rows
    assert list(row.buttons) == ["Show in Folder", "Delete"]
    assert row.about.text() == "It can't be used. Hills.png is missing."


def test_export_and_import(tab, picture, said, monkeypatch, tmp_path):
    folder = saved(tab, picture, name="<b>Hills</b>")
    target = tmp_path / "Hills.mural"
    monkeypatch.setattr(creation_editor, "ask_where", lambda *_a: target)
    tab.editor.export.click()
    ready(tab)
    assert target.exists() and said.texts[-1][0] == "Exported"
    tab.editor.back.click()

    seen = []

    def _exec(dialog, answer):
        seen.append((dialog.text.toPlainText(), dialog.notes))
        dialog.deleteLater()
        return answer

    monkeypatch.setattr(ImportDialog, "exec", lambda self: _exec(self, QDialog.DialogCode.Rejected))
    tab.import_from(target)
    assert len(creations.all_made()) == 1
    assert "Name: <b>Hills</b>" in seen[0][0] and "Age rating: Everyone" in seen[0][0] and "Hills.png" in seen[0][0]
    assert "already" in seen[0][1][0]
    monkeypatch.setattr(ImportDialog, "exec", lambda self: _exec(self, QDialog.DialogCode.Accepted))
    tab._is_hidden = lambda rating: rating == "Everyone"
    tab.import_from(target)
    wait(lambda: len(tab.start.rows) == 2)
    assert "hides" in seen[1][1][1]
    assert all(label.textFormat() == Qt.TextFormat.PlainText for row in tab.start.rows for label in (row.name, row.about))
    assert folder.exists()

    target.write_bytes(b"nonsense")
    tab.import_from(target)
    assert said.texts[-1][0] == "Can't Import This" and "Nothing was added" in said.texts[-1][1]


def test_set_as_wallpaper_saves_first(tab, picture):
    wanted = []
    tab.apply_wanted.connect(lambda path, monitor: wanted.append((path, monitor)))
    editor = start(tab, picture)
    editor.set_monitors(["DP-1", "DP-2"], "DP-2")
    editor.rating.setCurrentText("Everyone")
    editor.apply.click()
    ready(tab)
    assert wanted == [(str(editor._folder), "DP-2")] and not editor.is_changed()


class _Run(QObject):
    ended = Signal()
    made: list = []

    def __init__(self, command):
        super().__init__()
        self.command, self.stopped = command, False
        self.made.append(self)

    def stop(self):
        self.stopped = True
        self.ended.emit()


def test_playing_takes_over_changes(tab, picture, monkeypatch):
    _Run.made = []
    sent = []

    class _Control:
        def __init__(self, path):
            self.path = path

        def request(self, cmd, **fields):
            sent.append((cmd, fields))
            if len(sent) == 1:
                raise ConnectionError("still starting")
            return {"ok": True}

    monkeypatch.setattr(creation_editor, "PreviewRun", _Run)
    monkeypatch.setattr(creation_editor, "EngineControl", _Control)
    monkeypatch.setattr(creation_editor.discovery, "find_lwe_binary", lambda: Path("/engine"))
    editor = start(tab, picture)
    editor.look.numbers["zoom"].box.setValue(150)
    editor.play.click()
    (run,) = _Run.made
    assert run.command[0] == "/engine" and run.command[-1] == str(picture) and "--window-title=Hills" in run.command
    assert json.loads(run.command[run.command.index("--display") + 1]) == {"zoom": 150}
    assert editor.play.text() == "■ Stop"
    editor.look.numbers["zoom"].box.setValue(160)
    wait(lambda: len(sent) >= 2)
    assert sent[-1] == ("set-display", {"screen": "default", "display": {"zoom": 160}})
    run.stop()  # its window was closed
    assert editor.play.text() == "▶ Play It" and editor._play is None
    editor.play.click()
    editor._close()
    assert _Run.made[1].stopped and editor.play.text() == "▶ Play It"


def test_closing_mural_asks(tab, picture, said):
    assert tab.may_leave()
    start(tab, picture)
    said.answers = ["Keep Editing", "Discard"]
    assert not tab.may_leave() and tab.may_leave()


def test_dates_and_sizes_are_words():
    from datetime import date, datetime
    day = datetime(2026, 12, 12, 10).timestamp()
    assert create_tab.when(day, date(2026, 12, 12)) == "today"
    assert create_tab.when(day, date(2026, 12, 13)) == "yesterday"
    assert create_tab.when(day, date(2026, 12, 31)) == "12 December"
    assert create_tab.when(day, date(2027, 1, 1)) == "12 December 2026"
    assert [create_tab.size_text(n) for n in (10, 5_000_000, 3 * 1024**3)] == ["1 KB", "4.8 MB", "3.0 GB"]


def test_a_long_name_does_not_push_the_buttons_out(tab, picture):
    saved(tab, picture, name="x" * 200)
    assert tab.editor.minimumSizeHint().width() < 1000
    tab.editor.back.click()
    QApplication.processEvents()
    assert tab.start.rows[0].minimumSizeHint().width() < 1000


# --- in the whole window --------------------------------------------------------


class _Core:
    """A helper with one wallpaper on each monitor."""

    def __init__(self, shown):
        self.shown, self.log = shown, []

    def GetMonitors(self):
        return list(self.shown)

    def GetCurrentWallpaper(self, monitor):
        return self.shown[monitor]

    def SetWallpaper(self, monitor, path, scaling):
        self.shown[monitor] = path
        self.log.append(("set", monitor, path, scaling))
        return True

    def ApplyOptions(self, monitor, path):
        self.log.append(("options", monitor, path))
        return True

    def GetPlaylistStatus(self, *_args):
        return "{}"

    def GetStatus(self):
        raise OSError("not in this test")

    def __getattr__(self, name):
        if not name[0].isupper():
            raise AttributeError(name)
        return lambda *_args: "[]" if name.startswith("Get") else True


def test_it_gets_into_the_library_and_onto_the_monitor(window, picture, said, monkeypatch, tmp_path):
    monkeypatch.setattr(options, "OPTIONS_FILE", tmp_path / "options.json")
    core = _Core({"DP-1": "", "DP-2": ""})
    here = window(core)
    here._preview._refresh_monitor_list()
    here._switch_tab(1)
    tab = here._create_tab
    editor = start(tab, picture)
    assert editor.monitor.monitors() == ["DP-1", "DP-2"]
    editor.monitor.choose("DP-2")
    editor.rating.setCurrentText("Everyone")
    editor.look.scaling.setCurrentIndex(1)
    editor.apply.click()
    ready(tab)
    path = str(editor._folder)
    assert core.log == [("set", "DP-2", path, "default")]
    known = here._library_tab._known
    wait(lambda: path in known)
    assert (known[path].name, known[path].type, known[path].rating) == ("Hills", "image", "Everyone")

    editor.name.setText("Later")  # what is on the monitor follows
    editor.save_button.click()
    ready(tab)
    assert core.log[-1] == ("options", "DP-2", path)
    wait(lambda: known[path].name == "Later")

    editor.back.click()
    monkeypatch.setattr(create_tab, "to_trash", lambda folder: bool(folder.rename(tmp_path / "bin")))
    said.answers = ["Move to Trash"]
    tab.start.rows[0].buttons["Delete"].click()
    assert "DP-2" in said.questions[-1][0]
    wait(lambda: path not in known)


def test_the_window_stays_open_for_unsaved_changes(window, picture, said):
    here = window(None)
    here.tray = None
    here.show()
    here._switch_tab(1)
    start(here._create_tab, picture)
    here._switch_tab(0)  # going to another page loses nothing
    assert said.questions == []
    said.answers = ["Keep Editing"]
    here.leave()
    assert not here._leaving and here._tabs.currentIndex() == 1
    said.answers = ["Discard"]
    assert here.close() and not here.isVisible()
