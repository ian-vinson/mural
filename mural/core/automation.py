# mural/core/automation.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Rules that change the wallpaper by themselves.

There are two kinds:

* *While* an app runs or plays sound, something else is shown, or the
  wallpapers stand still. Afterwards everything is as it was. Of several such
  rules the first in the list counts, for each monitor.
* *Once* at login, or on the first occasion on a day of the week, the
  wallpaper changes and stays.

``~/.config/mural/automation.json``::

    {"version": 1, "rules": [...], "done": {"rule id": "2026-12-30"}}

A rule: ``{"id", "enabled", "when": "app|audio|weekday|login", "app": "steam",
"days": [0, 6], "then": "wallpaper|playlist|profile|pause", "target": "path or
id", "monitors": []}``. No monitors means all of them. Monday is 0.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Collection, Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

AUTOMATION_FILE = Path("~/.config/mural/automation.json").expanduser()
VERSION = 1

WHILE = ("app", "audio")
ONCE = ("login", "weekday")
THEN = ("wallpaper", "playlist", "profile", "pause")

# Silence this long is the end, not the gap between two songs.
QUIET_SECONDS = 10

_ENGINE = "linux-wallpaperengine"


@dataclass(frozen=True)
class Rule:
    """One rule, see the top of this file."""

    id: str
    when: str
    then: str
    enabled: bool = True
    app: str = ""
    days: tuple[int, ...] = ()
    target: str = ""
    monitors: tuple[str, ...] = ()

    @classmethod
    def from_json(cls, data: Any) -> Rule | None:
        """Read a rule; ``None`` if it makes no sense."""
        if not isinstance(data, dict):
            return None
        when, then = data.get("when"), data.get("then")
        app, target = str(data.get("app") or "").strip(), str(data.get("target") or "")
        days, monitors = data.get("days") or [], data.get("monitors") or []
        if not isinstance(days, list) or not isinstance(monitors, list):
            return None
        good_days = tuple(sorted({d for d in days if type(d) is int and 0 <= d <= 6}))
        if (
            when not in WHILE + ONCE
            or then not in THEN
            or (when == "app" and not app)
            or (when == "weekday" and not good_days)
            or (then == "pause" and when not in WHILE)
            or (then != "pause" and not target)
        ):
            return None
        return cls(
            id=str(data.get("id") or uuid.uuid4()), when=when, then=then,
            enabled=data.get("enabled", True) is not False,
            app=app if when in WHILE else "",
            days=good_days if when == "weekday" else (),
            target="" if then == "pause" else target,
            # A profile says itself what is on which monitor, and pausing is for all.
            monitors=tuple(map(str, monitors)) if then in ("wallpaper", "playlist") else (),
        )

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "days": list(self.days), "monitors": list(self.monitors)}


class RuleStore:
    """The rules, and which of them were done on which day."""

    def __init__(self) -> None:
        self.rules: list[Rule] = []
        self._done: dict[str, str] = {}
        self._readable = True

    def load(self) -> None:
        try:
            data = json.loads(AUTOMATION_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            logger.error("Can't read %s: %s", AUTOMATION_FILE, exc)
            self._readable = False
            return
        if not isinstance(data, dict) or data.get("version") != VERSION:
            self._readable = False
            return
        rules, done = data.get("rules"), data.get("done")
        self.rules = _rules(rules)
        self._readable = isinstance(rules, list) and len(self.rules) == len(rules)
        self._done = {str(k): str(v) for k, v in done.items()} if isinstance(done, dict) else {}

    def replace(self, rules: Any) -> bool:
        """Use *rules*, as in the file, from now on. All or nothing."""
        new = _rules(rules)
        if not isinstance(rules, list) or len(new) != len(rules) or len({r.id for r in new}) != len(new):
            return False
        old, before, done = {rule.id: rule for rule in self.rules}, self.rules, self._done
        self.rules = new
        # Changed rules count as new ones.
        self._done = {r.id: done[r.id] for r in new if r.id in done and old.get(r.id) == r}
        if not self._save():
            self.rules, self._done = before, done
            return False
        return True

    def for_today(self, today: date) -> list[Rule]:
        """The rules for this day of the week that weren't done yet."""
        return [
            r for r in self.rules
            if r.enabled and r.when == "weekday" and today.weekday() in r.days
            and self._done.get(r.id) != today.isoformat()
        ]

    def for_login(self) -> list[Rule]:
        return [r for r in self.rules if r.enabled and r.when == "login"]

    def set_done(self, rules: Iterable[Rule], today: date) -> None:
        self._done.update({r.id: today.isoformat() for r in rules})
        self._save()

    def _save(self) -> bool:
        data = {"version": VERSION, "rules": [r.to_json() for r in self.rules], "done": self._done}
        name = ""
        try:
            AUTOMATION_FILE.parent.mkdir(parents=True, exist_ok=True)
            if not self._readable:
                # Damaged, or from a newer Mural: writing would lose what's in it.
                with contextlib.suppress(FileNotFoundError):
                    shutil.copy2(AUTOMATION_FILE, AUTOMATION_FILE.with_suffix(".unreadable.json"))
                self._readable = True
            handle, name = tempfile.mkstemp(dir=AUTOMATION_FILE.parent, prefix=AUTOMATION_FILE.name)
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                json.dump(data, file, indent=2, ensure_ascii=False)
            os.replace(name, AUTOMATION_FILE)
        except OSError as exc:
            logger.error("Can't save %s: %s", AUTOMATION_FILE, exc)
            if name:
                with contextlib.suppress(OSError):
                    os.unlink(name)
            return False
        return True


def _rules(data: Any) -> list[Rule]:
    found = map(Rule.from_json, data) if isinstance(data, list) else ()
    return [rule for rule in found if rule is not None]


class Watch:
    """Finds out which rules hold at the moment."""

    def __init__(self) -> None:
        self._heard: dict[str, float] = {}

    def holding(
        self, rules: Iterable[Rule], apps: Collection[str], playing: Collection[str], now: float
    ) -> list[Rule]:
        """The rules that hold, in their order.

        Args:
            apps: Names of running programs, see :func:`running_apps`.
            playing: Names of what plays sound, see :func:`playing_apps`.
            now: Seconds on a clock that is never set back.
        """
        found, heard = [], {}
        for rule in rules:
            if not rule.enabled or rule.when not in WHILE:
                continue
            name = rule.app.casefold()
            if rule.when == "app":
                if name in apps:
                    found.append(rule)
                continue
            if name in playing if name else playing:
                heard[rule.id] = now
            elif now - self._heard.get(rule.id, float("-inf")) < QUIET_SECONDS:
                heard[rule.id] = self._heard[rule.id]
            if rule.id in heard:
                found.append(rule)
        self._heard = heard
        return found


def running_apps() -> set[str]:
    """Names of all running programs, in lower case."""
    import psutil  # noqa: PLC0415

    return {(p.info["name"] or "").casefold() for p in psutil.process_iter(["name"])} - {""}


def playing_apps() -> set[str]:
    """Names of the programs that play sound now, in lower case, without wallpapers."""
    try:
        answer = subprocess.run(
            ["pactl", "-f", "json", "list", "sink-inputs"],
            capture_output=True, text=True, timeout=2, check=True,
        )
        return names_of_players(json.loads(answer.stdout))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.debug("Could not ask what plays sound: %s", exc)
        return set()


def names_of_players(streams: Any) -> set[str]:
    """The names in an answer of ``pactl``: that of the program, and the one it shows."""
    names: set[str] = set()
    for stream in streams if isinstance(streams, list) else ():
        if not isinstance(stream, dict) or stream.get("corked") or stream.get("mute"):
            continue
        properties = stream.get("properties")
        if not isinstance(properties, Mapping):
            continue
        binary = os.path.basename(str(properties.get("application.process.binary") or ""))
        if binary == _ENGINE:
            continue
        names |= {binary.casefold(), str(properties.get("application.name") or "").casefold()}
    return names - {""}


def session_id() -> str:
    """Something that is different after every login."""
    try:
        answer = subprocess.run(
            ["systemctl", "--user", "show", "graphical-session.target",
             "--property=ActiveEnterTimestampMonotonic", "--value"],
            capture_output=True, text=True, timeout=5, check=True,
        )
        return answer.stdout.strip() or "0"
    except (OSError, subprocess.SubprocessError):
        return "0"


def is_new_session(folder: Path) -> bool:
    """Whether this is the first call since the login, remembered in *folder*.

    *folder* has to be one that is emptied when the PC starts.
    """
    file, now = folder / "session", session_id()
    try:
        if file.read_text(encoding="utf-8") == now:
            return False
    except OSError:
        pass
    try:
        folder.mkdir(parents=True, exist_ok=True)
        file.write_text(now, encoding="utf-8")
    except OSError as exc:
        # Better never than again after every restart of the service.
        logger.error("Can't remember the login: %s", exc)
        return False
    return True
