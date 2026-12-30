# tests/test_closing.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Closing Mural while something is still running."""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest


@pytest.mark.parametrize(("seconds", "said"), [(30, "Not waiting for Slow"), (0, "")])
def test_closing_with_a_busy_thread(seconds, said):
    program = textwrap.dedent(f"""
        import logging, sys, time
        from PySide6.QtCore import QCoreApplication, QTimer
        from mural.gui.workers import Worker, leave
        logging.basicConfig(level=logging.INFO)
        class Slow(Worker):
            def run(self):
                time.sleep({seconds})
        app = QCoreApplication([])
        slow = Slow()
        slow.start()
        QTimer.singleShot(50, app.quit)
        app.exec()
        sys.exit(leave(3))
    """)
    done = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, timeout=20, check=False)
    assert done.returncode == 3, done.stderr
    assert said in done.stderr and "Destroyed" not in done.stderr
