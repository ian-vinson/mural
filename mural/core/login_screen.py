# mural/core/login_screen.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The wallpaper as the login screen's background.

One picture is kept in ``/var/lib/mural``, where every login screen can read
it, and the login manager's own setting names that picture. Changing the
setting needs the administrator's password. The picture belongs to the user
afterwards, so newer ones don't.

Where the settings come from:

* Plasma Login Manager: its README and the settings its own page writes
* SDDM: ``man sddm.conf``, and ``theme.conf.user`` next to a theme's settings
* LightDM: the comments in the settings of its GTK and Slick greeters
* GDM has no setting for this.
"""

from __future__ import annotations

import configparser
import logging
import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from mural.config import CACHE_DIR
from mural.utils.thumbnail_gen import take_picture
from mural.utils.tools import ToolError

logger = logging.getLogger(__name__)

FOLDER = "var/lib/mural"
PICTURE = f"/{FOLDER}/login.jpg"
AS_ADMINISTRATOR = ("pkexec",)

# Puts everything back. It stays on the disk, and works from a text console too.
_UNDO = """\
#!/bin/sh
# Puts the login screen back as it was before Mural changed it.
# From a text console (Ctrl+Alt+F3): sudo sh /var/lib/mural/undo.sh
set -eu
state=$(dirname "$(readlink -f "$0")")
root=${state%/var/lib/mural}
[ -e "$state/changed" ] || { echo "There is nothing to undo."; exit 0; }
conf=$root$(cat "$state/changed")
if [ -e "$conf" ] && ! cmp -s "$conf" "$state/after"; then
    cp -p "$conf" "$conf.before-undo"
    echo "$conf has changed since then. A copy is in $conf.before-undo"
fi
if [ -e "$state/before" ]; then cp -p "$state/before" "$conf"; else rm -f "$conf"; fi
rm -f "$state/changed" "$state/before" "$state/after" "$state/login.jpg"
echo "The login screen is as it was before."
"""

# $1 the root folder, $2 the user, $3 the file to change, $4 its new content, $5 the undo script; the picture is stdin
_APPLY = """\
set -eu
umask 022
state=$1/var/lib/mural
mkdir -p "$state"
if [ -e "$state/changed" ] && [ "$(cat "$state/changed")" != "$3" ]; then sh "$state/undo.sh"; fi
cat > "$state/new.jpg"
[ -s "$state/new.jpg" ]
printf '%s' "$5" > "$state/undo.sh"
conf=$1$3
# The oldest state is the one to keep, unless somebody has changed the file since then.
if [ ! -e "$state/changed" ] || ! cmp -s "$conf" "$state/after"; then
    if [ -e "$conf" ]; then cp -p "$conf" "$state/before"; else rm -f "$state/before"; fi
fi
if [ -e "$conf" ]; then cp -p "$conf" "$conf.mural-new"; fi
mkdir -p "$(dirname "$conf")"
printf '%s' "$4" > "$conf.mural-new"
cp "$conf.mural-new" "$state/after"
printf '%s' "$3" > "$state/changed"
chown "$2" "$state/new.jpg"
mv "$state/new.jpg" "$state/login.jpg"
mv "$conf.mural-new" "$conf"
"""


@dataclass(frozen=True)
class LoginScreen:
    """The login manager in use, and what to change for a background."""

    name: str
    problem: str = ""  # why Mural can't change it
    conf: str = ""     # the file to change
    section: str = ""
    values: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Finding out which one it is
# ---------------------------------------------------------------------------

def detect(root: Path = Path("/")) -> LoginScreen:
    """Which login manager starts with the PC, and how to change its background."""
    name = _manager(root)
    if name == "plasmalogin":
        return LoginScreen(
            "Plasma Login Manager", conf="/etc/plasmalogin.conf", section="Greeter][Wallpaper][org.kde.image][General",
            values={"Image": f"file://{PICTURE}"},
        )
    if name == "sddm":
        return _sddm(root)
    if name == "lightdm":
        return _lightdm(root)
    if name in ("gdm", "gdm3"):
        return LoginScreen("GDM", "GDM, the login screen of GNOME, has no setting for its background. "
                                  "It can only be changed by replacing files of GNOME, and updates undo that.")
    if not name:
        return LoginScreen("", "Mural couldn't find out which program shows your login screen.")
    return LoginScreen(name, f"Your login screen comes from {name}, and Mural doesn't know how to change that one.")


def _manager(root: Path) -> str:
    try:
        return Path(os.readlink(root / "etc/systemd/system/display-manager.service")).name.removesuffix(".service")
    except OSError:
        pass
    try:  # Debian without systemd
        return Path((root / "etc/X11/default-display-manager").read_text(encoding="utf-8").strip()).name
    except OSError:
        return ""


def _settings(files: Sequence[Path]) -> configparser.ConfigParser:
    """All of these files, the last one wins."""
    found = configparser.ConfigParser(interpolation=None, strict=False)
    for file in files:
        try:
            found.read(file, encoding="utf-8")
        except (configparser.Error, UnicodeDecodeError) as exc:
            logger.warning("Can't read %s: %s", file, exc)
    return found


def _sddm(root: Path) -> LoginScreen:
    settings = _settings([
        *sorted((root / "usr/lib/sddm/sddm.conf.d").glob("*")), *sorted((root / "etc/sddm.conf.d").glob("*")),
        root / "etc/sddm.conf",
    ])
    theme = settings.get("Theme", "Current", fallback="")
    if not theme:
        return LoginScreen("SDDM", "SDDM uses its built-in look, which has no picture. Choose a theme for it first.")
    folder = f"{settings.get('Theme', 'ThemeDir', fallback='/usr/share/sddm/themes').rstrip('/')}/{theme}"
    here = root / folder.lstrip("/")
    about = _settings([here / "metadata.desktop"])
    name = about.get("SddmGreeterTheme", "ConfigFile", fallback="theme.conf")
    own = _settings([here / name])
    # configparser reads names in lower case, but themes don't
    match = re.search(r"^\s*(background)\s*=", _read(here / name), re.IGNORECASE | re.MULTILINE)
    if match is None:
        return LoginScreen("SDDM", f"SDDM's theme “{theme}” has no setting for a background picture.")
    section = next((s for s in own.sections() if own.has_option(s, "background")), "General")
    values = {match[1]: PICTURE}
    if own.has_option(section, "type"):  # Breeze can also show a plain colour
        values["type"] = "image"
    return LoginScreen("SDDM", conf=f"{folder}/{name}.user", section=section, values=values)


def _lightdm(root: Path) -> LoginScreen:
    settings = _settings([
        *sorted((root / "usr/share/lightdm/lightdm.conf.d").glob("*.conf")),
        *sorted((root / "etc/lightdm/lightdm.conf.d").glob("*.conf")), root / "etc/lightdm/lightdm.conf",
    ])
    greeter = ""
    for section in ("SeatDefaults", "Seat:*"):
        greeter = settings.get(section, "greeter-session", fallback=greeter)
    if not greeter:
        there = [name for name in ("lightdm-gtk-greeter", "slick-greeter")
                 if (root / f"usr/share/xgreeters/{name}.desktop").exists()]
        greeter = there[0] if len(there) == 1 else ""
    # A user's own background would cover this one.
    if "gtk-greeter" in greeter:
        return LoginScreen("LightDM", conf="/etc/lightdm/lightdm-gtk-greeter.conf", section="greeter",
                           values={"background": PICTURE, "user-background": "false"})
    if "slick-greeter" in greeter:
        return LoginScreen("LightDM", conf="/etc/lightdm/slick-greeter.conf", section="Greeter",
                           values={"background": PICTURE, "draw-user-backgrounds": "false"})
    return LoginScreen("LightDM", f"LightDM shows “{greeter or 'an unknown greeter'}”, and Mural doesn't know how to "
                                  "change that one. It knows the GTK and Slick greeters.")


# ---------------------------------------------------------------------------
# Changing it
# ---------------------------------------------------------------------------

def _read(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        return ""


def with_values(text: str, section: str, values: dict[str, str]) -> str:
    """*text* with *values* in *section*. Everything else stays as it is."""
    lines = text.splitlines()
    header = f"[{section}]"
    if header not in (line.strip() for line in lines):
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(header)
    start = next(i for i, line in enumerate(lines) if line.strip() == header) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    body = lines[start:end]
    for key, value in values.items():
        # KDE can add things like [$e] to a name.
        old = re.compile(rf"\s*{re.escape(key)}(\[[^\]]*\])*\s*=", re.IGNORECASE)
        at = next((i for i, line in enumerate(body) if old.match(line)), None)
        body = [line for line in body if not old.match(line)]
        body.insert(0 if at is None else min(at, len(body)), f"{key}={value}")
    return "\n".join([*lines[:start], *body, *lines[end:]]) + "\n"


def in_use(screen: LoginScreen, root: Path = Path("/")) -> bool:
    """Whether the login screen already shows Mural's picture."""
    if screen.problem or not (root / PICTURE.lstrip("/")).exists():
        return False
    text = _read(root / screen.conf.lstrip("/"))
    return bool(text) and with_values(text, screen.section, screen.values) == "\n".join(text.splitlines()) + "\n"


def can_undo(root: Path = Path("/")) -> bool:
    return (root / FOLDER / "changed").exists()


def set_background(
    picture: bytes, screen: LoginScreen, root: Path = Path("/"), administrator: Sequence[str] = AS_ADMINISTRATOR,
) -> None:
    """Show *picture* on the login screen. Asks for the password, unless only the picture is newer."""
    if screen.problem:
        raise ToolError(screen.problem)
    if update_picture(picture, screen, root):
        return
    # Plasma Login Manager uses whatever kind of wallpaper was chosen there.
    text = _read(root / screen.conf.lstrip("/"))
    if screen.conf == "/etc/plasmalogin.conf" and re.search(r"^WallpaperPluginId", text, re.MULTILINE):
        text = with_values(text, "Greeter", {"WallpaperPluginId": "org.kde.image"})
    text = with_values(text, screen.section, screen.values)
    _as_administrator(
        ["/bin/sh", "-c", _APPLY, "mural", str(root).rstrip("/"), str(os.getuid()), screen.conf, text, _UNDO],
        administrator, picture,
    )


def update_picture(picture: bytes, screen: LoginScreen, root: Path = Path("/")) -> bool:
    """Replace the picture, if the login screen already uses it. Never asks for a password."""
    if not in_use(screen, root):
        return False
    try:
        with (root / PICTURE.lstrip("/")).open("r+b") as file:
            file.write(picture)
            file.truncate()
    except OSError as exc:  # it belongs to another user
        logger.info("Can't replace the login picture: %s", exc)
        return False
    return True


def undo(root: Path = Path("/"), administrator: Sequence[str] = AS_ADMINISTRATOR) -> str:
    """Put the login screen back as it was. Returns what happened."""
    return _as_administrator(["/bin/sh", str(root / FOLDER / "undo.sh")], administrator)


def _as_administrator(command: list[str], administrator: Sequence[str], stdin: bytes = b"") -> str:
    try:
        done = subprocess.run(
            [*administrator, *command], input=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False,
        )
    except OSError as exc:
        raise ToolError(f"Mural can't ask for the password: {exc.strerror}") from exc
    said = done.stdout.decode(errors="replace").strip()
    if done.returncode in (126, 127) and administrator:
        raise ToolError("Nothing was changed, because no password was given.")
    if done.returncode:
        raise ToolError(f"The login screen couldn't be changed: {said[-300:] or done.returncode}")
    return said


def picture_of(wallpaper: str, engine: str, assets: str | None, size: tuple[int, int]) -> bytes:
    """What *wallpaper* looks like, as a JPEG file."""
    file = CACHE_DIR / "login.jpg"
    if not take_picture(engine, wallpaper, str(file), assets, size):
        raise ToolError("The engine couldn't take a picture of this wallpaper.")
    return file.read_bytes()
