# tests/test_windows.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""When the wallpapers stand still because of other windows."""

from __future__ import annotations

import pytest

from mural.adapters.plasma_windows import Windows


def test_what_kwin_reports():
    text = '{"fullscreen":[{"app":"steam_app_570","active":true}],"focused":true,"maximized":false}'
    assert Windows.from_json(text) == Windows((("steam_app_570", True),), True, False)
    for wrong in ("", "[]", "{}", '{"fullscreen":[1],"focused":true,"maximized":true}'):
        with pytest.raises((ValueError, KeyError, TypeError)):
            Windows.from_json(wrong)


@pytest.mark.parametrize(
    ("windows", "only_active", "ignored", "expected"),
    [
        ((), False, [], None),
        ((("mpv", False),), False, [], "mpv"),
        ((("mpv", False),), True, [], None),
        ((("mpv", True),), True, [], "mpv"),
        ((("mpv", True),), False, ["MPV "], None),
        ((("mpv", True), ("game", False)), False, ["mpv"], "game"),
        ((("steam_app_1570", True),), False, ["570", "steam_app_570"], "steam_app_1570"),
    ],
)
def test_fullscreen(windows, only_active, ignored, expected):
    assert Windows(windows).fullscreen_app(only_active, ignored) == expected
