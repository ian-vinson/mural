# tests/test_icon.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The icon, the entry in the app menu, and removing both."""

from __future__ import annotations

import configparser
import os
import subprocess
from pathlib import Path

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize  # noqa: E402
from PySide6.QtWidgets import QApplication, QMainWindow  # noqa: E402

from mural.gui.icon import app_icon, desktop_name  # noqa: E402

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).parents[1]
SIZES = (16, 22, 24, 32, 48, 64, 128, 256, 512)


def _entry(path):
    file = configparser.ConfigParser(interpolation=None)
    file.optionxform = str
    file.read(path)
    return file["Desktop Entry"]


@pytest.mark.parametrize("size", SIZES)
def test_every_size_is_clean(size):
    image = Image.open(ROOT / f"mural/icons/hicolor/{size}x{size}/apps/mural.png")
    assert image.size == (size, size) and image.mode == "RGBA"
    alpha = image.getchannel("A")
    left, _, right, _ = alpha.getbbox()
    assert right - left >= size * 0.9, "the monitor fills it"
    # Nothing far away from the monitor, which is wider than high
    for area in ((0, 0, size, size // 16), (0, size - size // 16, size, size)):
        assert alpha.crop(area).getextrema()[1] == 0


def test_the_app_has_every_size():
    assert {size.width() for size in app_icon().availableSizes()} == set(SIZES)
    assert not app_icon().pixmap(QSize(22, 22)).isNull()


def test_the_desktop_finds_the_window_by_name(monkeypatch):
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    assert desktop_name() == "mural" == _entry(ROOT / "mural/mural.desktop")["Icon"]
    monkeypatch.setenv("FLATPAK_ID", "io.github.ian_vinson.Mural")
    assert desktop_name() == _entry(ROOT / "flatpak/mural.desktop")["Icon"]


def test_the_tray_shows_it():
    from mural.main import _build_tray

    from PySide6.QtGui import QAction

    window = QMainWindow()
    for name in ("next", "previous", "pause", "stop", "mute", "icons", "close", "quit"):
        setattr(window, f"{name}_action", QAction(name, window))
    tray = _build_tray(APP, window)
    same = app_icon().pixmap(22).toImage()
    assert tray.icon().pixmap(22).toImage() == same


def test_no_borrowed_icon_is_left():
    for path in [*ROOT.glob("mural/**/*.py"), *ROOT.glob("mural/**/*.desktop"), ROOT / "plasma-plugin/metadata.json"]:
        assert "video-display" not in path.read_text(encoding="utf-8"), path


@pytest.mark.parametrize("program", ["", "/home/a b/.local/bin/mural"])
def test_files_are_put_in_place_and_removed(tmp_path, program):
    share = tmp_path / "my share"
    other = share / "icons/hicolor/16x16/apps/other.png"
    other.parent.mkdir(parents=True)
    other.write_text("")
    script = ROOT / "scripts/desktop-files.sh"
    subprocess.run([script, "install", share, program], check=True)
    assert {path.parts[-3] for path in share.glob("icons/hicolor/*/apps/mural.png")} == {f"{n}x{n}" for n in SIZES}
    assert _entry(share / "applications/mural.desktop")["Exec"] == (f'"{program}"' if program else "mural")
    subprocess.run([script, "remove", share], check=True)
    assert [path for path in share.rglob("*") if path.is_file()] == [other]


def test_uninstalling_leaves_only_what_belongs_to_the_user(tmp_path):
    home, bin_ = tmp_path / "home", tmp_path / "bin"
    share = home / ".local/share"
    bin_.mkdir()
    (bin_ / "systemctl").write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/called\n')
    (bin_ / "systemctl").chmod(0o755)
    subprocess.run([ROOT / "scripts/desktop-files.sh", "install", share, str(home / ".local/bin/mural")], check=True)
    keep = [home / ".config/mural/settings.json", share / "mural/downloads/one", share / "applications/other.desktop"]
    installed = [
        home / ".config/systemd/user/mural-core.service", share / "mural/venv/bin/python",
        share / "plasma/wallpapers/com.mural.wallpaper/metadata.json", share / "kglobalaccel/mural-hotkeys.desktop",
        *(home / ".local/bin" / name for name in ("mural", "mural-core", "mural-cli")),
    ]
    for path in keep + installed:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    subprocess.run(
        [ROOT / "uninstall.sh"], check=True, capture_output=True,
        env={"HOME": str(home), "PATH": f"{bin_}:/usr/bin:/bin"},
    )
    assert sorted(path for path in home.rglob("*") if path.is_file()) == sorted(keep)
    assert "disable --now mural-core.service" in (tmp_path / "called").read_text()


def test_installing_puts_every_command_in_place():
    script = (ROOT / "install.sh").read_text()
    for command in ("mural", "mural-core", "mural-cli"):
        assert f'cat > "${{BIN_DIR}}/{command}" <<' in script
    assert 'desktop-files.sh" install' in script and "uninstall.sh" in script
