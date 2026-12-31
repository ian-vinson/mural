# tests/conftest.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What holds for all tests."""

from __future__ import annotations

import pytest

from mural.core import ratings


@pytest.fixture(autouse=True)
def _no_questions_to_steam(monkeypatch, tmp_path_factory):
    """Tests never reach the internet, and start without earlier answers."""
    def _offline(_numbers):
        raise OSError("no internet in tests")

    monkeypatch.setattr(ratings, "ask_steam", _offline)
    monkeypatch.setattr(ratings, "STEAM_FILE", tmp_path_factory.mktemp("steam") / "steam-ratings.json")
