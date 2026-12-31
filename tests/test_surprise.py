# tests/test_surprise.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Any wallpaper the library shows."""

from __future__ import annotations

import json
import time

from PySide6.QtTest import QTest

from mural.core.history import History
from mural.core.wallpapers import surprise


def test_nothing_recent_comes_again():
    all_ = [f"/w/{n}" for n in range(30)]
    recent = all_[:20]
    assert {surprise(all_, recent) for _ in range(300)} == set(all_[20:])


def test_a_small_library_prefers_what_was_longer_ago():
    recent = ["/w/a", "/w/b", "/w/c", "/w/d", "/w/a"]
    assert {surprise(["/w/a", "/w/b", "/w/c", "/w/d"], recent) for _ in range(100)} == {"/w/c", "/w/d"}
    assert surprise(["/w/a", "/w/b"], ["/w/a", "/w/b"]) == "/w/b"


def test_nothing_else_to_show():
    assert surprise(["/w/a"], ["/w/a"]) == "" == surprise([], [])
    assert surprise(["/w/a"], []) == "/w/a"


class _Core:
    def __init__(self):
        self.set = []

    def GetStatus(self):
        return {"running": True, "monitors": ["A", "B"], "engine": json.dumps({"path": "/bin/true"})}

    def GetMonitors(self):
        return ["A", "B"]

    def SetWallpaper(self, monitor, path, _scaling):
        self.set.append((monitor, path.rsplit("/", 1)[1]))
        return True

    def __getattr__(self, name):
        if not name[0].isupper():
            raise AttributeError(name)
        return lambda *_args: "{}" if name.endswith("Status") else "[]"


def test_only_what_the_library_shows_on_the_chosen_monitor(window, tmp_path):
    content = tmp_path / "steam/steamapps/workshop/content/431960"
    for number, rating, kind in (
        (1, "Everyone", "video"), (2, "Everyone", "video"), (3, "Everyone", "video"), (4, "Mature", "video"),
        (5, "Everyone", "scene"),
    ):
        folder = content / str(number)
        folder.mkdir(parents=True)
        (folder / "project.json").write_text(json.dumps(
            {"title": f"W{number}", "type": kind, "file": "x", "contentrating": rating}))
    (tmp_path / "library.json").write_text(json.dumps({"version": 1, "hidden_ratings": ["Mature"]}))
    History().remember({"A": "/x", "B": str(content / "1")})
    core = _Core()
    here = window(core)
    end = time.monotonic() + 5
    while here._library_tab._scanning and time.monotonic() < end:
        QTest.qWait(10)
    here._library_tab._set_type_filter("video")
    here._preview._monitor_combo.choose("B")
    here._library_tab._btn_surprise.click()
    here.surprise_action.trigger()
    # B had 1 before, 4 is hidden by its rating and 5 by the filter
    assert sorted(core.set) == [("B", "2"), ("B", "3")]
    here._library_tab._search.setText("nothing like this")
    here.surprise_action.trigger()
    assert len(core.set) == 2 and "no other wallpaper" in here.statusBar().currentMessage()
