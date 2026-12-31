# tests/test_look.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Colours, sizes, the keyboard, closing Mural and the tray."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor, QPalette, QPixmap  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton,
    QApplication,
    QCheckBox,
    QLabel,
    QTableWidget,
    QWidget,
)

import mural.gui  # noqa: E402
from mural import main  # noqa: E402
from mural.backend import steam  # noqa: E402
from mural.core import library  # noqa: E402
from mural.gui import look, settings_tab  # noqa: E402
from mural.gui.library_tab import LibraryTab  # noqa: E402
from mural.gui.mainwindow import MainWindow  # noqa: E402
from mural.gui.platform_tab import PlatformTab  # noqa: E402
from mural.gui.wallpaper_card import CardKeys, WallpaperCard, WallpaperInfo  # noqa: E402

APP = QApplication.instance() or QApplication([])

# Breeze Light and Breeze Dark: window, text
LIGHT, DARK = ("#eff0f1", "#232629"), ("#202326", "#fcfcfc")


def _palette(window, text):
    palette = QPalette(QColor(window))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(text))
    return palette


@pytest.fixture
def desktop():
    """Change the desktop's colours, and put them back afterwards."""
    palette, font = APP.palette(), APP.font()
    yield lambda colours: APP.setPalette(_palette(*colours))
    APP.setPalette(palette)
    APP.setFont(font)


class _Core:
    def __init__(self, status=None, fails=()):
        self.called, self.fails = [], fails
        self.status = {"running": True, "paused": False, "stopped_by_user": False, "muted": False} | (status or {})

    def GetStatus(self):
        if "GetStatus" in self.fails:
            raise RuntimeError("gone")
        return {**self.status, "monitors": ["DP-1"], "engine": json.dumps({"path": "/bin/true"})}

    def GetMonitors(self):
        return ["DP-1"]

    def GetPlaylistStatus(self):
        return "{}"

    def __getattr__(self, name):
        if not name[0].isupper():
            raise AttributeError(name)

        def call(*args):
            if name in self.fails:
                raise RuntimeError("no")
            self.called.append((name, *args))
            return "[]" if name.startswith("Get") else False
        return call


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_FILE", tmp_path / "library.json")
    monkeypatch.setattr(settings_tab, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(settings_tab, "_SETTINGS_JSON", tmp_path / "settings.json")
    monkeypatch.setattr(steam, "ROOTS", (str(tmp_path / "steam"),))
    monkeypatch.setattr(LibraryTab, "_start_thumbnail_generation", lambda self: None)
    monkeypatch.setattr(PlatformTab, "_load_page", lambda self, **_: None)  # no network
    made = []

    def make(core=None):
        made.append(MainWindow(core_proxy=core or _Core()))
        return made[-1]

    yield make
    for each in made:
        end = time.monotonic() + 5
        while each._library_tab._scanning and time.monotonic() < end:
            QTest.qWait(10)
        each._status_timer.stop()
        each.hide()


# --- colours ------------------------------------------------------------------


def _contrast(one, other):
    def light(colour):
        parts = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in colour.getRgbF()[:3])
        return sum(share * part for share, part in zip((0.2126, 0.7152, 0.0722), parts, strict=True))
    low, high = sorted((light(one), light(other)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("colours", [LIGHT, DARK])
def test_small_text_is_readable(desktop, colours):
    desktop(colours)
    for tone in ("plain", "muted", "good", "warning", "bad"):
        assert _contrast(look.colour(tone), QColor(colours[0])) >= 4.5, tone


def test_labels_follow_the_desktop_while_mural_is_open(desktop, window):
    desktop(LIGHT)
    status = window()
    status.show()
    QTest.qWait(30)
    label = status._service_status
    assert look.colour("good").name() in label.styleSheet()
    before = label.sizeHint().height()
    desktop(DARK)
    font = APP.font()
    font.setPointSize(font.pointSize() * 2)
    APP.setFont(font)
    # the window waits until all changes have arrived, which takes longer on a busy computer
    end = time.monotonic() + 5
    while not ("#4cd07d" in label.styleSheet() and label.sizeHint().height() > before * 1.5) and time.monotonic() < end:
        QTest.qWait(10)
    assert look.colour("good").name() == "#4cd07d" and "#4cd07d" in label.styleSheet()
    assert label.sizeHint().height() > before * 1.5


def test_no_colour_is_fixed_outside_of_look():
    """A fixed colour of text or background suits a light or a dark desktop, never both."""
    found = []
    for file in Path(mural.gui.__file__).parent.glob("*.py"):
        if file.name not in ("look.py", "notices.py", "fade_overlay.py"):
            found += [
                f"{file.name}: {line.strip()}" for line in file.read_text().splitlines()
                if re.search(r"(?<!-)\b(color|background)\s*:\s*(#|rgb)", line)
            ]
    assert not found


# --- sizes --------------------------------------------------------------------


def test_cards_grow_with_the_font(desktop):
    card = WallpaperCard(WallpaperInfo("A", "/a", "video"))
    before = card.height()
    font = APP.font()
    font.setPointSize(24)
    APP.setFont(font)
    assert WallpaperCard(WallpaperInfo("A", "/a", "video")).height() > before
    assert look.grown(100) > 100


def test_pictures_are_sharp_on_scaled_screens(monkeypatch):
    monkeypatch.setattr(QApplication, "devicePixelRatio", lambda self: 1.5)
    card = WallpaperCard(WallpaperInfo("A", "/a", "video"))
    card.set_thumbnail(QPixmap(1920, 1080))
    assert card.thumbnail.width() >= 300 and card.thumbnail.devicePixelRatio() == 1.5


# --- keyboard -----------------------------------------------------------------


def _cards(count, columns=3):
    area = QWidget()
    keys, cards = CardKeys(area), []
    for i in range(count):
        card = WallpaperCard(WallpaperInfo(str(i), f"/{i}", "video"), area)
        card.move(i % columns * 210, i // columns * 200)
        keys.add(card)
        cards.append(card)
    area.show()
    area.activateWindow()
    assert QTest.qWaitForWindowActive(area)
    cards[0].setFocus(Qt.FocusReason.TabFocusReason)
    return area, cards


@pytest.mark.parametrize(("start", "key", "end"), [
    (0, "Right", 1), (0, "Left", 0), (0, "Up", 0), (1, "Down", 4), (4, "Up", 1), (2, "Right", 3),
    (5, "Down", 6), (6, "Down", 6), (3, "Home", 0), (0, "End", 6), (6, "Right", 6), (0, "PageDown", 6), (6, "PageUp", 0),
])
def test_arrow_keys(start, key, end):
    area, cards = _cards(7)
    cards[start].setFocus(Qt.FocusReason.TabFocusReason)
    chosen = []
    for card in cards:
        card.selected.connect(lambda info: chosen.append(info.name))
    QTest.keyClick(cards[start], getattr(Qt.Key, f"Key_{key}"))
    assert area.focusWidget() is cards[end]
    # Tab gets to one card only, the one where the keyboard was.
    assert [c for c in cards if c.focusPolicy() & Qt.FocusPolicy.TabFocus] == [cards[end]]
    QTest.qWait(200)
    assert chosen == [str(end)]


def test_enter_applies_and_space_selects():
    _area, (card, *_) = _cards(2)
    done = []
    card.selected.connect(lambda _: done.append("selected"))
    card.apply_requested.connect(lambda _: done.append("applied"))
    QTest.keyClick(card, Qt.Key.Key_Space)
    assert done == ["selected"]
    QTest.keyClick(card, Qt.Key.Key_Return)
    assert done == ["selected", "selected", "applied"]


def test_keyboard_is_only_marked_for_those_who_use_it():
    _area, cards = _cards(2)
    assert cards[0]._keyboard_here
    QTest.mouseClick(cards[1], Qt.MouseButton.LeftButton, pos=QPoint(20, 130))
    assert cards[1].hasFocus() and not cards[1]._keyboard_here and not cards[0]._keyboard_here


def test_everything_has_a_name_and_tab_never_gets_stuck(window):
    here = window()
    for table in here.findChildren(QTableWidget):
        assert not table.tabKeyNavigation()
    nameless = [
        type(w).__name__ for w in here.findChildren(QAbstractButton)
        if w.focusPolicy() & Qt.FocusPolicy.TabFocus and not w.accessibleName()
        and not re.search("[A-Za-z]{2}", w.text() + w.toolTip())
        and w not in here._preview._swatches  # named with their colour when they get one
    ]
    assert not nameless
    boxes = here._settings_tab._monitor_table.findChildren(QCheckBox)
    assert [box.accessibleName() for box in boxes] == ["DP-1 enabled"]


def test_naming_the_settings_keeps_them_usable(window):
    """Asking a label for its buddy once made the entries of the transitions' menu unusable."""
    tab = window()._settings_tab
    assert tab._transition_picker.choice()[0]
    assert tab._fps_spin.accessibleName() == "FPS limit"


# --- closing and the tray -----------------------------------------------------


@pytest.fixture
def quits(monkeypatch):
    said = []
    monkeypatch.setattr(QApplication, "quit", lambda *_: said.append("quit"))
    messages = []
    monkeypatch.setattr(main.QSystemTrayIcon, "isVisible", lambda self: True)
    monkeypatch.setattr(main.QSystemTrayIcon, "showMessage", lambda self, _title, text, _icon: messages.append(text))
    return SimpleNamespace(said=said, messages=messages)


def _in_tray(window):
    main._build_tray(APP, window)
    return window


def test_closing_the_window_keeps_mural_in_the_tray(window, quits):
    here = _in_tray(window())
    here.show()
    assert not here.close() and not here.isVisible() and not quits.said


def test_close_mural_leaves_the_wallpapers(window, quits):
    core = _Core()
    here = _in_tray(window(core))
    here.show()
    here.close_action.trigger()
    assert quits.said == ["quit"] and not [c for c in core.called if c[0].startswith("Set")]
    assert here.close()  # Qt asks every window before it quits


def test_stop_and_quit(window, quits):
    core = _Core()
    _in_tray(window(core)).quit_action.trigger()
    assert ("SetStopped", True) in core.called and quits.said == ["quit"]


@pytest.mark.parametrize(("fails", "said"), [(("SetStopped",), []), (("SetStopped", "GetStatus"), ["quit"])])
def test_stop_and_quit_when_stopping_fails(window, quits, fails, said):
    _in_tray(window(_Core(fails=fails))).quit_action.trigger()
    assert quits.said == said and len(quits.messages) == (not said)


def test_tray_menu(window):
    here = window()
    tray = main._build_tray(APP, here)
    texts = [a.text().replace("&", "") for a in tray.contextMenu().actions() if a.text()]
    assert texts == [
        "Open Mural", "Next Wallpaper", "Pause Wallpapers", "Stop Wallpapers", "Mute Wallpapers",
        "Hide Desktop Icons", "Close Mural", "Stop Wallpapers and Quit",
    ]


def test_next_wallpaper_says_when_there_is_none(window, quits):
    core = _Core()
    _in_tray(window(core)).next_action.trigger()
    assert ("NextWallpaper",) in core.called and quits.messages == ["There is no other wallpaper to show"]


@pytest.mark.parametrize(("status", "text"), [
    ({}, "Wallpapers running"), ({"paused": True}, "Wallpapers paused"),
    ({"paused": True, "stopped_by_user": True}, "Wallpapers stopped"), ({"running": False}, "No wallpaper is running"),
])
def test_status_is_written_out(window, status, text):
    assert window(_Core(status))._service_status.text() == f"● {text}"


def test_status_without_the_helper(window):
    here = window(_Core(fails=("GetStatus",)))
    assert here._service_status.text() == "● Mural's helper isn't running" and not here.next_action.isEnabled()


def test_no_old_words_in_the_window(window):
    here = window()
    texts = [w.text() for kind in (QLabel, QAbstractButton) for w in here.findChildren(kind)]
    texts += [a.text() for menu in here.menuBar().actions() for a in menu.menu().actions()]
    assert not [t for t in texts if re.search(r"Core Service|\blwe\b|later release", t)]
