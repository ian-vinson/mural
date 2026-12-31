# tests/conftest.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What holds for all tests."""

from __future__ import annotations

import pytest

from mural.core import ratings, used
from mural.gui import arrivals, window_size


@pytest.fixture(autouse=True)
def _own_notes(monkeypatch, tmp_path_factory):
    """Tests start without notes about earlier wallpapers."""
    folder = tmp_path_factory.mktemp("notes")
    monkeypatch.setattr(arrivals, "ARRIVALS_FILE", folder / "arrivals.json")
    monkeypatch.setattr(used, "USED_FILE", folder / "used.json")
    monkeypatch.setattr(window_size, "WINDOW_FILE", folder / "window.json")


@pytest.fixture(autouse=True)
def _no_questions_to_steam(monkeypatch, tmp_path_factory):
    """Tests never reach the internet, and start without earlier answers."""
    def _offline(_numbers):
        raise OSError("no internet in tests")

    monkeypatch.setattr(ratings, "ask_steam", _offline)
    monkeypatch.setattr(ratings, "STEAM_FILE", tmp_path_factory.mktemp("steam") / "steam-ratings.json")
