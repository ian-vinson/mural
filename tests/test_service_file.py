# tests/test_service_file.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The systemd service that shows the wallpapers."""

from __future__ import annotations

import configparser
from pathlib import Path

from mural.backend import runner


def _service():
    unit = configparser.ConfigParser(strict=False, interpolation=None)
    unit.optionxform = str
    unit.read(Path(__file__).parents[1] / "systemd/mural-core.service")
    return unit["Service"]


def test_pages_can_save_before_their_browser_ends():
    """systemd ended the engine and its browser together, and what pages had stored was lost."""
    assert _service()["KillMode"] == "mixed"


def test_there_is_time_to_end_an_engine_that_hangs():
    assert float(_service()["TimeoutStopSec"]) > 2 * runner._SIGTERM_TIMEOUT
