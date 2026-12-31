# tests/test_login_screen.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The login screen's background, in pretend system folders."""

from __future__ import annotations

import subprocess

import pytest

from mural.core import login_screen as login
from mural.utils.tools import ToolError

PLASMA = "[Autologin]\nSession=plasma\n"
SDDM_THEME = "[General]\ntype=color\ncolor=#1d99f3\nbackground=/usr/share/old.png\n"
GTK = "# LightDM\n[greeter]\n#background=\ntheme-name=Adwaita\nbackground = /old.png\n\n[monitor: DP-1]\nlaptop=true\n"


def _root(tmp_path, manager, files=()):
    units = tmp_path / "etc/systemd/system"
    units.mkdir(parents=True)
    if manager:
        (units / "display-manager.service").symlink_to(f"/usr/lib/systemd/system/{manager}.service")
    for name, content in dict(files).items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(content)
    return tmp_path


SYSTEMS = {
    "plasmalogin": ({"etc/plasmalogin.conf": PLASMA}, "etc/plasmalogin.conf",
                    PLASMA + "\n[Greeter][Wallpaper][org.kde.image][General]\nImage=file:///var/lib/mural/login.jpg\n"),
    "sddm": ({"usr/lib/sddm/sddm.conf.d/default.conf": "[Theme]\nCurrent=maldives\n",
              "etc/sddm.conf.d/kde.conf": "[Theme]\nCurrent=breeze\n",
              "usr/share/sddm/themes/breeze/theme.conf": SDDM_THEME},
             "usr/share/sddm/themes/breeze/theme.conf.user",
             "[General]\ntype=image\nbackground=/var/lib/mural/login.jpg\n"),
    "lightdm": ({"etc/lightdm/lightdm.conf": "[Seat:*]\ngreeter-session=lightdm-gtk-greeter\n",
                 "etc/lightdm/lightdm-gtk-greeter.conf": GTK}, "etc/lightdm/lightdm-gtk-greeter.conf",
                GTK.replace("background = /old.png\n", "background=/var/lib/mural/login.jpg\n")
                   .replace("[greeter]\n", "[greeter]\nuser-background=false\n")),
}


@pytest.mark.parametrize("manager", SYSTEMS)
def test_change_update_and_undo(tmp_path, manager):
    files, changed, expected = SYSTEMS[manager]
    root = _root(tmp_path, manager, files)
    before = (root / changed).read_text() if (root / changed).exists() else None
    screen = login.detect(root)
    assert not screen.problem and not login.in_use(screen, root) and not login.can_undo(root)
    assert not login.update_picture(b"none", screen, root)  # never without being asked

    login.set_background(b"first", screen, root, administrator=())
    assert (root / changed).read_text() == expected
    assert login.in_use(screen, root) and login.can_undo(root)
    picture = root / "var/lib/mural/login.jpg"
    assert picture.read_bytes() == b"first" and picture.stat().st_mode & 0o777 == 0o644

    # A newer picture needs no administrator.
    login.set_background(b"2nd", screen, root, administrator=("false",))
    assert picture.read_bytes() == b"2nd" and login.detect(root) == screen

    # The way out from a text console
    said = subprocess.run(["sh", str(root / "var/lib/mural/undo.sh")], capture_output=True, text=True, check=True)
    assert "as it was before" in said.stdout
    assert ((root / changed).read_text() if (root / changed).exists() else None) == before
    assert not login.in_use(screen, root) and not login.can_undo(root) and not picture.exists()


def test_undo_keeps_a_copy_of_later_changes(tmp_path):
    root = _root(tmp_path, "plasmalogin", {"etc/plasmalogin.conf": PLASMA})
    conf = root / "etc/plasmalogin.conf"
    login.set_background(b"x", login.detect(root), root, administrator=())
    conf.write_text(conf.read_text() + "[X11]\nServerPath=/usr/bin/X\n")
    assert "changed since then" in login.undo(root, administrator=())
    assert conf.read_text() == PLASMA
    assert "ServerPath" in (root / "etc/plasmalogin.conf.before-undo").read_text()


def test_another_picture_was_chosen_in_between(tmp_path):
    root = _root(tmp_path, "plasmalogin", {"etc/plasmalogin.conf": PLASMA})
    conf, screen = root / "etc/plasmalogin.conf", login.detect(root)
    login.set_background(b"x", screen, root, administrator=())
    other = conf.read_text().replace("/var/lib/mural/login.jpg", "/other.jpg")
    conf.write_text(other)
    assert not login.in_use(screen, root)
    login.set_background(b"y", screen, root, administrator=())
    login.undo(root, administrator=())
    assert conf.read_text() == other


def test_picture_of_somebody_else_keeps_the_oldest_state(tmp_path):
    root = _root(tmp_path, "plasmalogin", {"etc/plasmalogin.conf": PLASMA})
    screen = login.detect(root)
    login.set_background(b"x", screen, root, administrator=())
    (root / "var/lib/mural/login.jpg").chmod(0o444)
    login.set_background(b"y", screen, root, administrator=())
    assert (root / "var/lib/mural/login.jpg").read_bytes() == b"y"
    login.undo(root, administrator=())
    assert (root / "etc/plasmalogin.conf").read_text() == PLASMA


def test_changing_to_another_login_manager(tmp_path):
    files, changed, expected = SYSTEMS["sddm"]
    root = _root(tmp_path, "plasmalogin", {"etc/plasmalogin.conf": PLASMA, **files})
    login.set_background(b"x", login.detect(root), root, administrator=())
    link = root / "etc/systemd/system/display-manager.service"
    link.unlink()
    link.symlink_to("/usr/lib/systemd/system/sddm.service")
    login.set_background(b"y", login.detect(root), root, administrator=())
    assert (root / "etc/plasmalogin.conf").read_text() == PLASMA
    assert (root / changed).read_text() == expected


def test_plasma_with_another_kind_of_wallpaper(tmp_path):
    conf = "[Greeter]\nWallpaperPluginId=org.kde.color\n"
    root = _root(tmp_path, "plasmalogin", {"etc/plasmalogin.conf": conf})
    login.set_background(b"x", login.detect(root), root, administrator=())
    assert (root / "etc/plasmalogin.conf").read_text().startswith("[Greeter]\nWallpaperPluginId=org.kde.image\n")


def test_password_not_given(tmp_path):
    root = _root(tmp_path, "plasmalogin", {"etc/plasmalogin.conf": PLASMA})
    with pytest.raises(ToolError, match="no password"):
        login.set_background(b"x", login.detect(root), root, administrator=("sh", "-c", "exit 126"))
    assert (root / "etc/plasmalogin.conf").read_text() == PLASMA and not (root / "var").exists()


@pytest.mark.parametrize(("manager", "files", "says"), [
    ("", {}, "couldn't find out"),
    ("gdm", {}, "GNOME, has no setting"),
    ("greetd", {}, "comes from greetd"),
    ("sddm", {}, "built-in look"),
    ("sddm", {"etc/sddm.conf": "[Theme]\nCurrent=plain\n", "usr/share/sddm/themes/plain/theme.conf": "[General]\na=1\n"},
     "“plain” has no setting"),
    ("lightdm", {}, "unknown greeter"),
    ("lightdm", {"etc/lightdm/lightdm.conf": "[Seat:*]\ngreeter-session=lightdm-webkit2-greeter\n"}, "webkit2"),
])
def test_what_cannot_be_changed_says_why(tmp_path, manager, files, says):
    screen = login.detect(_root(tmp_path, manager, files))
    assert says in screen.problem
    with pytest.raises(ToolError):
        login.set_background(b"x", screen, tmp_path, administrator=())


def test_slick_greeter_is_found_without_a_setting(tmp_path):
    root = _root(tmp_path, "lightdm", {"usr/share/xgreeters/slick-greeter.desktop": ""})
    login.set_background(b"x", login.detect(root), root, administrator=())
    text = (root / "etc/lightdm/slick-greeter.conf").read_text()
    assert text.startswith("[Greeter]\n") and "\nbackground=/var/lib/mural/login.jpg\n" in f"\n{text}"
    login.undo(root, administrator=())
    assert not (root / "etc/lightdm/slick-greeter.conf").exists()
