# mural/backend/runner.py
#
# Mural — Animated Wallpaper Platform for Linux
# Copyright (C) 2024  Mural Contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Subprocess wrapper for linux-wallpaperengine.

Manages the lifetime of the ``linux-wallpaperengine`` (lwe) process:
start, stop, restart on crash, and orphan cleanup on service restart.

A single lwe process handles all monitors in one invocation:

    linux-wallpaperengine \\
        --screen-root DP-3   --bg /path/to/wallpaper1 \\
        --screen-root HDMI-1 --bg /path/to/wallpaper2

``BackendRunner`` owns that process and exposes a simple interface for
the Core Service to drive it.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

import psutil

from mural.backend.control import EngineControl
from mural.backend.features import EngineFeatures
from mural.backend.quality import OPTIONS as QUALITY_OPTIONS
from mural.core import options
from mural.utils import creation
from mural.utils.properties import parse_properties, read_project, resolve

logger = logging.getLogger(__name__)

# Monitor, wallpaper and the effects the engine has. Answers with what to ask the engine for
TransitionChooser = Callable[[str, str, Sequence[str]], "dict[str, Any] | None"]

_LWE_PROCESS_NAME = "linux-wallpaperengine"
_SIGTERM_TIMEOUT = 3.0  # seconds to wait after SIGTERM before SIGKILL

# Trailing-edge debounce window for start(). Repro (#35): 5 back-to-back
# SetWallpaper calls arrived ~35-40ms apart and each one killed the
# previous call's lwe instance before it could render a first frame --
# pure black screen for the whole burst. A single, isolated switch's own
# spawn overhead alone measured 150-950ms, so 200ms comfortably absorbs a
# rapid-click burst without adding perceptible lag to a deliberate switch.
_DEBOUNCE_SECONDS = 0.2

# lwe's live property-reload path: written before sending SIGUSR1, read only
# on that signal — never consulted at startup, so it's harmless to always
# pass --properties-file even when nothing has been pushed to it yet.
_PROPERTIES_FILE = Path("~/.config/mural/live_properties.json").expanduser()

# How long a new engine may take to draw its first frame before the old one is
# stopped anyway, and how long loading one wallpaper may take.
_FADE_SECONDS = 0.5
_READY_TIMEOUT = 8.0
# How often a new engine is told what changed while it was loading.
_TELL_ATTEMPTS = 3

# What the engine's --render-debug takes, apart from single objects.
RENDER_DEBUG_TYPES = ("base-only", "no-solid-final", "pass-log")

# Options that set-playback can change while the engine runs.
_PLAYBACK_OPTIONS = frozenset({"--fps", "--volume", "--silent"})

# Settings for video decoding, and what the engine's --hwdec calls them.
DECODERS = {"nvdec": "nvdec-copy", "vaapi": "vaapi-copy", "disabled": "no"}

_LOAD_TIMEOUT = 20.0

# Records the PID of the lwe process this user's Mural instance most
# recently launched. XDG_RUNTIME_DIR (tmpfs, cleared on logout/reboot) so a
# stale file can only ever point at a PID from the current login session —
# never one recycled across a reboot. Used by kill_orphans() (#49) to find
# a leftover process from a crashed previous mural-core instance precisely,
# instead of guessing from the process table.
RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "mural"
_PID_FILE = RUNTIME_DIR / "lwe.pid"


def _is_mural_lwe_process(cmdline: list[str]) -> bool:
    """Return True if *cmdline* carries Mural's own --properties-file
    marker (#49).

    Every lwe process Mural launches is invoked with
    ``--properties-file <_PROPERTIES_FILE>`` (see ``_build_command``) — a
    flag/value no other program would plausibly pass. This distinguishes
    "an lwe process THIS Mural install launched" from "any process that
    happens to be named linux-wallpaperengine", which matters because a
    separately installed copy (e.g. a KDE Plasma wallpaper plugin bundling
    its own lwe binary) or an unrelated dev/test instance can coexist on
    the same machine under the same user.
    """
    marker = str(_PROPERTIES_FILE)
    return marker in cmdline


def _in_group(pid: int, leader: int) -> bool:
    """Whether *pid* is the engine *leader* or one of its helper processes.

    Web wallpapers have helpers with the same command line as the engine. They
    have a process group of their own, but the engine is still their ancestor.
    """
    if pid == leader:
        return True
    try:
        if os.getpgid(pid) == leader:
            return True
        return any(parent.pid == leader for parent in psutil.Process(pid).parents())
    except (OSError, psutil.Error):
        return False


def _title(wallpaper: str) -> str:
    """The wallpaper's name for people to read."""
    return str(read_project(wallpaper).get("title") or Path(wallpaper).name)


def _reason(error: str) -> str:
    """What the engine's error means, for people to read."""
    lower = error.lower()
    if "project.json" in lower:
        return "Its project.json is missing or damaged."
    if any(text in lower for text in ("no such file", "cannot find", "not found", "does not exist")):
        return "One of its files is missing."
    if "json" in lower or "parse" in lower:
        return "One of its files is damaged."
    return f"The engine says: {error.strip().rstrip('.')}." if error.strip() else ""


def _why_not(wallpaper: str) -> str:
    """Why this wallpaper can't work, if that's clear without trying. Empty if it may."""
    if not Path(wallpaper).exists():
        return "It was deleted or moved."
    if (Path(wallpaper) / creation.FILE).is_file() and not (Path(wallpaper) / "project.json").exists():
        try:
            creation.read(wallpaper)
        except creation.CreationError as exc:
            return " ".join(exc.mistakes)
    missing = resolve(wallpaper).missing
    if missing:
        return (
            f"It's a preset for another wallpaper, number {missing} in the Steam Workshop. "
            "Subscribe to that one as well."
        )
    return ""


def _pages(paths: Iterable[str]) -> frozenset[str]:
    """The web pages among these wallpapers, by what the engine keeps their data under."""
    found = set()
    for path in paths:
        project = read_project(path)
        if str(project.get("type", "")).lower() == "web":
            found.add(str(project.get("workshopid") or Path(path).resolve()))
    return frozenset(found)


def _read_pid_file() -> int | None:
    try:
        return int(_PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _write_pid_file(pid: int) -> None:
    try:
        _PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        _PID_FILE.write_text(str(pid), encoding="utf-8")
    except OSError:
        logger.debug("Failed to write lwe pid file", exc_info=True)


def _remove_pid_file() -> None:
    try:
        _PID_FILE.unlink(missing_ok=True)
    except OSError:
        logger.debug("Failed to remove lwe pid file", exc_info=True)

# KWin holds the last rendered frame buffer briefly after lwe exits, causing
# the old frame to bleed through during an overlap/crossfade transition.
# On KDE we use a sequential (kill-then-start) strategy instead.
_IS_KDE = (
    "plasma" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    or bool(os.environ.get("KDE_FULL_SESSION"))
)


def _pipe_reader(pipe, level: int, prefix: str, keep: deque[str] | None = None) -> None:
    """Continuously drain *pipe* line-by-line, logging each line at
    *level*. Runs until EOF (child closed the fd, normally on exit).

    Draining unconditionally — not just after exit — is required: an OS
    pipe has a fixed buffer (64KB default), and if nothing reads it, the
    child's next write() blocks forever once it fills. That silently
    freezes lwe with no crash and no exit code (#61).
    """
    try:
        for raw_line in iter(pipe.readline, b""):
            line = raw_line.decode("utf-8", errors="replace").rstrip()
            if line:
                logger.log(level, "%s: %s", prefix, line)
                if keep is not None:
                    keep.append(line)
    except (ValueError, OSError):
        pass
    finally:
        try:
            pipe.close()
        except OSError:
            pass


def _kill_process(process: "subprocess.Popen[bytes]") -> None:
    """Terminate *process*'s process group; escalate to SIGKILL after timeout."""
    if process.poll() is not None:
        return
    pid = process.pid
    try:
        pgid = os.getpgid(pid)
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=_SIGTERM_TIMEOUT)
    except subprocess.TimeoutExpired:
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


@dataclass(eq=False)
class _Engine:
    """An engine that was replaced, but may still be on screen."""

    process: "subprocess.Popen[bytes]"
    control: EngineControl | None
    readers: "tuple[threading.Thread | None, ...]"
    pages: frozenset[str] = frozenset()


@dataclass
class WallpaperAssignment:
    """A single monitor-to-wallpaper mapping for lwe.

    Attributes:
        monitor: Output name as reported by the display server,
            e.g. ``"DP-3"`` or ``"HDMI-A-2"``.
        wallpaper: Absolute path to a wallpaper directory or file,
            or a Wallpaper Engine workshop ID string.
    """

    monitor: str
    wallpaper: str
    scaling: str = "default"


@dataclass(frozen=True)
class _Shown:
    """What the engine has to show on one monitor."""

    path: str
    display: dict[str, Any] = field(default_factory=dict)
    properties: dict[str, str] = field(default_factory=dict)


def _property_changes(shown: _Shown, wanted: _Shown) -> dict[str, str]:
    """What to send so that the wallpaper has the *wanted* properties."""
    changes = {
        key: value
        for key, value in wanted.properties.items()
        if shown.properties.get(key) != value
    }
    removed = shown.properties.keys() - wanted.properties.keys()
    if removed:
        for option in parse_properties(wanted.path):
            if option.key in removed and option.has_value:
                changes[option.key] = option.value
    return changes


class BackendRunner:
    """Manages the linux-wallpaperengine subprocess lifecycle.

    One ``BackendRunner`` instance corresponds to one lwe process that
    may serve multiple monitors simultaneously.  The runner spawns a
    background monitor thread that detects unexpected process exits and
    triggers an optional callback so the Core Service can decide whether
    to restart.

    Args:
        binary_path: Absolute path to the ``linux-wallpaperengine`` binary.
        assets_path: Path to the Wallpaper Engine assets directory
            (``steamapps/common/wallpaper_engine``).  May be ``None``
            when only non-scene wallpapers are used.
        on_unexpected_exit: Optional callback invoked from the monitor
            thread when lwe exits without being asked to.  Receives the
            process return code as its sole argument.
        auto_restart: If ``True``, automatically restart lwe when it
            exits unexpectedly.  The callback (if any) is still called.
        max_restarts: Maximum consecutive automatic restarts before
            giving up.  Resets to zero after a successful run of at
            least ``restart_grace_seconds``.
        restart_grace_seconds: Seconds a process must run before its
            restart counter is considered reset.
        on_running_changed: Optional callback, called from a background
            thread with ``True`` once the engine is drawing and ``False``
            once it stopped.
    """

    def __init__(
        self,
        binary_path: Path | str,
        assets_path: Path | str | None = None,
        on_unexpected_exit: Callable[[int], None] | None = None,
        auto_restart: bool = True,
        max_restarts: int = 5,
        restart_grace_seconds: float = 10.0,
        fps_limit: int = 30,
        mute_audio: bool = False,
        volume: int = 100,
        no_automute: bool = False,
        no_audio_processing: bool = False,
        fullscreen_pause: bool = True,
        fullscreen_pause_only_active: bool = False,
        fullscreen_ignore_appids: list[str] | None = None,
        disable_mouse: bool = False,
        disable_parallax: bool = False,
        disable_particles: bool = False,
        screen_span: bool = False,
        clamping: str = "clamp",
        render_debug: bool = False,
        render_debug_type: str = "full",
        fade_transition: bool = True,
        fade_duration_ms: int = 400,
        transition_mode: str = "auto",
        process_priority: str = "normal",
        video_hwaccel: str = "auto",
        quality: Mapping[str, str] | None = None,
        on_running_changed: Callable[[bool], None] | None = None,
        on_screens_changed: Callable[[dict], None] | None = None,
        on_wallpaper_failed: Callable[[str, str, str], None] | None = None,
        on_shortcut: Callable[[str, str], None] | None = None,
        transition_for: TransitionChooser | None = None,
    ) -> None:
        self._on_running_changed = on_running_changed
        self._on_screens_changed = on_screens_changed
        self._on_wallpaper_failed = on_wallpaper_failed
        self._on_shortcut = on_shortcut
        self._transition_for = transition_for
        self._binary = Path(binary_path)
        self._assets = Path(assets_path) if assets_path else None
        self._on_unexpected_exit = on_unexpected_exit
        self._auto_restart = auto_restart
        self._max_restarts = max_restarts
        self._restart_grace = restart_grace_seconds
        self._fps_limit = fps_limit
        self._mute_audio = mute_audio
        self._volume = volume
        self._no_automute = no_automute
        self._no_audio_processing = no_audio_processing
        self._fullscreen_pause = fullscreen_pause
        self._fullscreen_pause_only_active = fullscreen_pause_only_active
        self._fullscreen_ignore_appids: list[str] = fullscreen_ignore_appids or []
        self._disable_mouse = disable_mouse
        self._disable_parallax = disable_parallax
        self._disable_particles = disable_particles
        self._screen_span = screen_span
        self._clamping = clamping
        self._render_debug = render_debug
        self._render_debug_type = render_debug_type
        self._fade_transition = fade_transition
        self._fade_duration_ms = fade_duration_ms
        self._transition_mode = transition_mode
        self._process_priority = process_priority
        self._video_hwaccel = video_hwaccel
        self._quality = dict(quality or {})

        self._process: subprocess.Popen[bytes] | None = None
        self._assignments: list[WallpaperAssignment] = []
        self._extra_props: dict[str, str] = {}
        self._monitor_thread: threading.Thread | None = None
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._restart_count = 0
        self._start_time: float = 0.0
        self._lock = threading.Lock()
        self._intentional_stop: bool = False

        # Debounce state for start() — see _DEBOUNCE_SECONDS.
        self._debounce_timer: threading.Timer | None = None
        self._debounce_generation: int = 0

        # Control socket of the running engine, None if it has none.
        self._control: EngineControl | None = None
        self._features: tuple[tuple[str, float], EngineFeatures] | None = None
        self._paused = False
        # The engine still loads. It is told what changed meanwhile once it answers.
        self._starting = False
        self._told: dict[str, Any] = {}  # the playback settings the engine knows
        self._crashed: "subprocess.Popen[bytes] | None" = None  # starts again in a moment
        self._problem = ""
        self._launch_count = 0
        self._shown_options: dict[str, _Shown] = {}
        self._options_lock = threading.Lock()
        self._options_changed = False
        self._options_busy = False
        self._errors: deque[str] = deque(maxlen=20)
        self._retire_thread: threading.Thread | None = None
        self._retiring: list[_Engine] = []
        self._retiring_lock = threading.Lock()
        self._shown_pages: frozenset[str] = frozenset()
        # Engines with web pages, until they have ended and written the data of their pages.
        self._with_pages: list[_Engine] = []
        self._replacements = 0
        self._drawn: "subprocess.Popen[bytes] | None" = None  # the last one that was seen to draw
        self._pending_assignments: list[WallpaperAssignment] | None = None

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def _effective_transition_mode(self) -> str:
        """Resolve ``"auto"`` to the compositor-appropriate mode."""
        if self._transition_mode == "auto":
            return "sequential" if _IS_KDE else "overlap"
        return self._transition_mode

    def start(self, assignments: list[WallpaperAssignment]) -> None:
        """Schedule lwe to (re)start with the given monitor-wallpaper
        assignments, after a trailing-edge debounce window (see
        ``_DEBOUNCE_SECONDS``).

        If another call to ``start()`` arrives before the window elapses,
        the window resets and only the assignments from the LAST call are
        ever applied — this is what keeps a rapid burst of calls (fast
        clicking, or NextWallpaper/RandomWallpaper looping over several
        monitors) from killing-and-respawning lwe once per call, which
        previously interrupted each new instance before it could render a
        first frame (issue #35).

        Once the window elapses undisturbed, the actual transition runs
        exactly as before:

        * ``"sequential"`` (default on KDE/KWin): kill old process first,
          wait for the compositor to release the surface, then start the
          new one.  Avoids the frame-buffer bleed-through that KWin causes
          when two lwe processes overlap.
        * An engine with a control socket changes wallpapers while it
          runs. When it has to be restarted anyway, the old one stays until
          the new one draws, whatever the mode is.
        * ``"overlap"`` (default on other compositors): spawn new process
          first, then retire the old one after a short gap so there is no
          rendering hole between the two wallpapers.

        Args:
            assignments: One or more :class:`WallpaperAssignment` items.

        Raises:
            FileNotFoundError: If the lwe binary does not exist.
            ValueError: If ``assignments`` is empty.
        """
        if not assignments:
            raise ValueError("At least one WallpaperAssignment is required")
        if not self._binary.exists():
            raise FileNotFoundError(f"lwe binary not found: {self._binary}")

        with self._lock:
            self._schedule(assignments)

    def _schedule(self, assignments: list[WallpaperAssignment]) -> None:
        """The part of start() that needs the lock."""
        self._pending_assignments = list(assignments)
        self._debounce_generation += 1
        generation = self._debounce_generation
        if self._debounce_timer is not None:
            self._debounce_timer.cancel()
        timer = threading.Timer(
            _DEBOUNCE_SECONDS, self._fire_debounced_start, args=(generation,)
        )
        timer.daemon = True
        self._debounce_timer = timer
        timer.start()

    def _fire_debounced_start(self, generation: int) -> None:
        """Run the actual kill-old/spawn-new transition for the most
        recent assignments passed to ``start()``.

        Called from a ``threading.Timer`` once ``_DEBOUNCE_SECONDS`` has
        elapsed with no newer ``start()`` call. *generation* is checked
        against ``self._debounce_generation`` under the same lock that
        would otherwise decide old_process/spawn — this is what makes the
        check-and-act atomic against a concurrent ``stop()``/``restart()``
        (both bump the generation before touching the process), so a
        cancelled burst can never sneak a respawn in after an explicit
        stop.
        """
        mode = self._effective_transition_mode()
        old_process: subprocess.Popen[bytes] | None = None

        with self._lock:
            if generation != self._debounce_generation:
                return  # superseded by a newer start(), or cancelled by stop()/restart()
            self._debounce_timer = None
            assignments = self._pending_assignments
            self._pending_assignments = None
            if assignments is None:
                return

            if self._process and self._process.poll() is None:
                old_process = self._process
                if self._loads_already(assignments) or self._switch_live(assignments):
                    return
                if self._engine_has_control():
                    mode = "handover"
            assignments = self._usable(assignments)
            if not assignments:
                return
            self._assignments = assignments
            self._stop_event.clear()

            if old_process is None:
                # First launch: clean up leftover orphans, then spawn.
                self._intentional_stop = False
                self.kill_orphans()
                self._start_process()
                return

            if mode == "sequential":
                # Flag intentional stop so the monitor thread does not attempt
                # an auto-restart when it sees old_process die.  Also clear
                # self._process so the monitor thread exits cleanly on process
                # death (its check: ``self._process is not process``).
                self._intentional_stop = True
                self._process = None
            elif mode == "handover":
                self._replace_process()
                return
            else:
                # Overlap: spawn new lwe first while old is still running.
                self._intentional_stop = False
                self._start_process(spare={old_process.pid})

        # ------------------------------------------------------------------
        # Outside the lock — run the rest of the transition.
        # ------------------------------------------------------------------
        if mode == "sequential":
            # KDE/KWin sequential: kill old FIRST, then start new.
            # KWin can be slow releasing the Wayland surface, hence 2 s timeout.
            if old_process.poll() is None:
                old_process.send_signal(signal.SIGTERM)
                try:
                    old_process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    old_process.kill()
                    old_process.wait()

            # When fade_transition is active, the overlay already covers the
            # gap — no extra sleep needed.  Without fade, wait for KWin to
            # complete its compositor repaint cycle before starting new lwe.
            if not self._fade_transition:
                time.sleep(0.3)

            with self._lock:
                if generation != self._debounce_generation:
                    return  # stopped or changed again meanwhile
                self._intentional_stop = False
                self._stop_event.clear()
                self._start_process()

            logger.debug(
                "Sequential transition: new lwe started (old pid=%d)", old_process.pid
            )
        else:
            # Overlap transition (non-KDE compositors).
            if not self._fade_transition:
                # No fade overlay: give the new process 600 ms to initialize
                # and claim the Wayland surface before pulling the old one away.
                time.sleep(0.6)
            # When fade is active, SetWallpaper is called at peak opacity
            # (full black) — any surface flicker is invisible, kill immediately.

            # SIGTERM → 1 s wait → SIGKILL: lets lwe clean up its Wayland
            # surface registration gracefully before dying.
            if old_process.poll() is None:
                old_process.send_signal(signal.SIGTERM)
                try:
                    old_process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    old_process.kill()
                    old_process.wait()

            # Give the compositor 100 ms to release the surface and composite
            # a clean frame before the new process takes over.
            time.sleep(0.1)
            logger.debug(
                "Overlap transition: retired old lwe (pid=%d)", old_process.pid
            )

    # ------------------------------------------------------------------
    # Changing wallpapers without a gap (called with _lock held)
    # ------------------------------------------------------------------

    def features(self) -> EngineFeatures:
        """What the installed engine can do. Asks it again when it was replaced."""
        try:
            key = (str(self._binary), self._binary.stat().st_mtime)
        except OSError:
            return EngineFeatures()
        if self._features is None or self._features[0] != key:
            self._features = (key, EngineFeatures.ask(self._binary))
        return self._features[1]

    def _engine_has_control(self) -> bool:
        """Whether this engine knows ``--control-socket``."""
        return self.features().allows("--control-socket")

    def _loads_already(self, assignments: list[WallpaperAssignment]) -> bool:
        """Whether an engine that is starting will show *assignments* anyway."""
        if not self._starting:
            return False
        usable = [a for a in assignments if not _why_not(a.wallpaper)]
        if {a.monitor: a.wallpaper for a in usable} != {a.monitor: a.wallpaper for a in self._assignments}:
            return False
        self._assignments = usable  # other options are told once it answers
        return True

    def _switch_live(self, assignments: list[WallpaperAssignment]) -> bool:
        """Show *assignments* on the running engine.

        Returns:
            False if the engine has to be restarted for this.
        """
        if self._control is None or self._screen_span:
            return False

        try:
            shown = self._control.request("status")["screens"]
            assignments = [a for a in assignments if a.monitor in shown or not _why_not(a.wallpaper)]
            if {a.monitor for a in assignments} != set(shown):
                return False

            previous = {a.monitor: a for a in self._assignments}
            current: list[WallpaperAssignment] = []

            for assignment in assignments:
                old = previous.get(assignment.monitor)
                wanted = self._wallpaper_options(assignment)
                showing = self._shown_options.get(assignment.monitor)
                if old and showing and (
                    showing == wanted
                    or (showing.path == wanted.path and self._change_options(assignment.monitor, wanted))
                ):
                    current.append(assignment)
                    continue

                why_not = _why_not(assignment.wallpaper)
                if why_not and old:
                    self._report_failure(assignment, old, why_not)
                    current.append(old)
                    continue

                how: dict[str, Any] = (
                    {"display": wanted.display} if self._has_display()
                    else {"scaling": wanted.display.get("scaling", "default")}
                )
                able = self.features().transitions
                if old and able and self._transition_for:
                    transition = self._transition_for(assignment.monitor, assignment.wallpaper, able)
                    if transition:
                        how["transition"] = transition
                answer = self._control.request(
                    "set-wallpaper",
                    timeout=_LOAD_TIMEOUT,
                    screen=assignment.monitor,
                    path=wanted.path,
                    properties=wanted.properties,
                    **how,
                )
                if answer.get("ok"):
                    logger.info("Now showing %s on %s", assignment.wallpaper, assignment.monitor)
                    self._shown_options[assignment.monitor] = wanted
                    self._problem = ""
                    current.append(assignment)
                elif answer.get("code") == "screens-off":
                    # Nothing to see now. This is asked again once one is back.
                    logger.info("Every monitor is off, changing the wallpaper later")
                    if old:
                        current.append(old)
                elif answer.get("code") == "load-failed" and old:
                    # A restart would fail too, and show nothing at all.
                    logger.error("%s: %s", assignment.wallpaper, answer.get("error"))
                    self._report_failure(assignment, old, _reason(str(answer.get("error", ""))))
                    current.append(old)
                else:
                    logger.info("Restarting the engine: %s", answer.get("error"))
                    return False
        except (OSError, KeyError, TypeError) as exc:
            logger.warning("Control socket failed, restarting the engine: %s", exc)
            return False

        self._assignments = current
        return True

    def _report_failure(
        self, assignment: WallpaperAssignment, kept: WallpaperAssignment, reason: str
    ) -> None:
        if self._on_wallpaper_failed:
            self._on_wallpaper_failed(assignment.monitor, assignment.wallpaper, kept.wallpaper)
        self._problem = (
            f"{_title(assignment.wallpaper)} can't be shown on {assignment.monitor}. "
            f"{reason} The previous wallpaper stays."
        ).replace("  ", " ")
        logger.error(self._problem)

    def _usable(self, assignments: list[WallpaperAssignment]) -> list[WallpaperAssignment]:
        """Leave out what can't be loaded: the engine doesn't start with it."""
        problems = {
            assignment.monitor: (
                f"{_title(assignment.wallpaper)} can't be shown on {assignment.monitor}. {why_not}"
            )
            for assignment in assignments
            if (why_not := _why_not(assignment.wallpaper))
        }
        self._problem = " ".join(problems.values())
        for problem in problems.values():
            logger.error(problem)
        return [a for a in assignments if a.monitor not in problems]

    # ------------------------------------------------------------------
    # Changing options
    # ------------------------------------------------------------------

    def _has_display(self) -> bool:
        return "set-display" in self.features().commands

    def apply_options(self) -> None:
        """Show what is saved in :mod:`mural.core.options` now.

        Returns right away. Loading a new picture takes a moment, and while a
        slider is moved, only the latest values count.
        """
        with self._options_lock:
            self._options_changed = True
            if self._options_busy:
                return
            self._options_busy = True
        threading.Thread(target=self._apply_options, name="lwe-options", daemon=True).start()

    def _apply_options(self) -> None:
        while True:
            with self._options_lock:
                if not self._options_changed:
                    self._options_busy = False
                    return
                self._options_changed = False
            try:
                self._apply_options_once()
            except Exception:
                logger.exception("Could not change the options")

    def _apply_options_once(self) -> None:
        with self._lock:
            if not self._alive() or self._debounce_timer is not None:
                return  # they are read when it starts
            if self._starting:
                return  # this is called again once it answers
            wanted = {a.monitor: self._wallpaper_options(a) for a in self._assignments}
            if wanted == self._shown_options:
                return
            if self._control is not None and not self._screen_span:
                if all(
                    self._change_options(monitor, options_)
                    for monitor, options_ in wanted.items()
                ):
                    return
            elif self._signal_properties(wanted):
                return
            # Still with the lock, or this could undo a wallpaper chosen right now.
            self._schedule(self._assignments)

    def _change_options(self, monitor: str, wanted: _Shown) -> bool:
        """Change the options of the wallpaper that's on *monitor* already.

        Returns:
            False if it has to be loaded again for this.
        """
        shown = self._shown_options.get(monitor)
        if shown is None or shown.path != wanted.path:
            return False
        if shown.display != wanted.display:
            if not self._has_display():
                return False
            if not self._ask("set-display", screen=monitor, display=wanted.display):
                return False
            shown = replace(shown, display=wanted.display)
            self._shown_options[monitor] = shown
        changes = _property_changes(shown, wanted)
        if changes and not self._ask(
            "set-properties", timeout=_LOAD_TIMEOUT, screen=monitor, properties=changes
        ):
            return False
        self._shown_options[monitor] = wanted
        return True

    def _signal_properties(self, wanted: dict[str, _Shown]) -> bool:
        """The same for engines without a socket: they read a file on a signal."""
        # An engine that doesn't expect this signal would be ended by it.
        if not self.features().allows("--properties-file") or self._process is None:
            return False
        if any(
            monitor not in self._shown_options
            or replace(self._shown_options[monitor], properties=shown.properties) != shown
            for monitor, shown in wanted.items()
        ):
            return False
        changes = {
            monitor: _property_changes(self._shown_options[monitor], shown)
            for monitor, shown in wanted.items()
        }
        if self._screen_span and len(self._assignments) > 1:
            # One wallpaper for all, named after the first in --screen-span.
            first = self._assignments[0].monitor
            changes = {f"span:{first}": changes[first]}
        try:
            _PROPERTIES_FILE.parent.mkdir(parents=True, exist_ok=True)
            _PROPERTIES_FILE.write_text(json.dumps(changes), encoding="utf-8")
            os.kill(self._process.pid, signal.SIGUSR1)
        except OSError as exc:
            logger.warning("Could not change properties: %s", exc)
            return False
        self._shown_options = wanted
        return True

    def picture_size(self, monitor: str) -> tuple[int, int] | None:
        """Size of the wallpaper's own picture on *monitor*, if the engine knows it."""
        control = self._control
        if control is None:
            return None
        try:
            size = control.request("status", timeout=1.0)["sizes"][monitor]
            return int(size["width"]), int(size["height"])
        except (OSError, KeyError, TypeError, ValueError):
            return None

    @property
    def binary(self) -> Path:
        """The engine in use."""
        return self._binary

    def set_scaling(self, monitor: str, scaling: str) -> None:
        """Change what was asked for together with the wallpaper of *monitor*."""
        with self._lock:
            for assignment in (*self._assignments, *(self._pending_assignments or ())):
                if assignment.monitor == monitor:
                    assignment.scaling = scaling

    def use_engine(self, binary: Path) -> None:
        """Use another engine from now on."""
        if binary == self._binary:
            return
        logger.info("Changing the engine to %s", binary)
        self._binary = binary
        if self.is_running():
            self.restart()

    def _replace_process(self) -> None:
        """Start a new engine, and stop the old one once the new one draws."""
        old = _Engine(
            self._process, self._control, (self._stdout_thread, self._stderr_thread), self._shown_pages
        ) if self._process is not None else None
        with self._retiring_lock:
            if old is not None:
                self._retiring.append(old)
                if old.pages:
                    self._with_pages.append(old)
            self._replacements += 1
            number = self._replacements
        self._intentional_stop = False
        self._stop_event.clear()
        self._end_pages(_pages(self._wallpaper_options(a).path for a in self._assignments))
        with self._retiring_lock:
            on_screen = list(self._retiring)
        self._start_process(spare={engine.process.pid for engine in on_screen})
        new_process, new_control = self._process, self._control

        if old is None:
            return
        # Changed again before this one was seen: the one before it still is.
        unseen = [old] if len(on_screen) > 1 and self._drawn is not old.process else []

        def _retire() -> None:
            self._end(unseen)
            if new_control is not None and new_process is not None:
                if new_control.wait_ready(_READY_TIMEOUT, lambda: new_process.poll() is not None):
                    self._drawn = new_process
                # The desktop fades new windows in, and what's behind shows through until then.
                time.sleep(_FADE_SECONDS)
            if number == self._replacements or self._drawn is new_process:
                self._end(on_screen)
            # Otherwise there's a newer engine, which ends them once it draws.

        self._retire_thread = threading.Thread(target=_retire, name="lwe-retire", daemon=True)
        self._retire_thread.start()

    def _end_pages(self, pages: frozenset[str]) -> None:
        """Stop the engines that show one of *pages*, before a new one shows it as well.

        An engine reads the data of a page when it starts, and writes it when it
        ends. If both ran at once, the new one would start with old data, and
        write over the new data later. There's no wallpaper until it draws.
        """
        with self._retiring_lock:
            self._with_pages = [e for e in self._with_pages if e.process.poll() is None]
            engines = [e for e in self._with_pages if e.pages & pages]
        if not engines:
            return
        if any(engine.process is self._process for engine in engines):
            self._process = None  # so nobody takes this for a crash
        self._end(engines)
        for engine in engines:
            # Another thread may have been ending it already.
            try:
                engine.process.wait(timeout=_SIGTERM_TIMEOUT + 1.0)
            except subprocess.TimeoutExpired:
                logger.warning("The engine doesn't end, its pages lose their data (pid=%d)", engine.process.pid)

    def _end(self, engines: "list[_Engine]") -> None:
        """Stop engines that were replaced."""
        for engine in engines:
            with self._retiring_lock:
                if engine not in self._retiring:
                    continue
                self._retiring.remove(engine)
            _kill_process(engine.process)
            if engine.control is not None:
                engine.control.close()
            for reader in engine.readers:
                if reader and reader.is_alive():
                    reader.join(timeout=1.0)
            logger.info("Retired the previous engine (pid=%d)", engine.process.pid)

    def _follow_start(
        self, process: "subprocess.Popen[bytes]", control: EngineControl | None
    ) -> None:
        """Tell a new engine what changed while it was loading, and others that it's there."""
        def _gone() -> bool:
            return process.poll() is not None or self._process is not process

        if control is None:
            time.sleep(1.0)
            if not _gone():
                self._announce(True)
            return
        ready = control.wait_ready(_READY_TIMEOUT, _gone)
        if not ready:
            if not _gone():
                self._announce(True)
            # Big wallpapers take longer. Once it answers, there may be no picture
            # for another reason: all monitors are off.
            control.wait_answer(_gone)
            control.wait_ready(_READY_TIMEOUT, _gone)
        for _ in range(_TELL_ATTEMPTS):
            with self._lock:
                if _gone():
                    return
                if self._tell_playback():
                    self._starting = False
                    break
            time.sleep(0.5)
        else:
            logger.warning("The new engine doesn't take the playback settings")
            with self._lock:
                if _gone():
                    return
                self._starting = False
        self.apply_options()
        if ready:
            self._announce(True)

    def _playback(self) -> dict[str, Any]:
        return {"fps": self._fps_limit, "volume": self._volume, "muted": self._mute_audio}

    def _tell_playback(self) -> bool:
        """Tell the engine the playback settings it doesn't know yet."""
        if not self._has_playback():
            return True  # they are on its command line, a change restarts it
        wanted = {**self._playback(), "paused": self._paused}
        if wanted == self._told:
            return True
        fields = {} if self._playback().items() <= self._told.items() else self._playback()
        if self._told.get("paused") != self._paused:
            fields["paused"] = self._paused
        return self._set_playback(**fields)

    def _set_playback(self, **fields: Any) -> bool:
        if not self._ask("set-playback", **fields):
            return False
        self._told.update(fields)
        return True

    def _announce(self, running: bool) -> None:
        if self._on_running_changed:
            try:
                self._on_running_changed(running)
            except Exception:
                logger.exception("on_running_changed callback raised")

    def send_pointer(self, monitor: str, x: float, y: float, left: bool, right: bool) -> None:
        """Pass the pointer on to the wallpaper. *x* and *y* go from 0 to 1."""
        control = self._control
        if control is not None:
            control.pointer(monitor, x, y, left, right)

    def supports_control(self) -> bool:
        """Whether the installed engine can be controlled while it's running."""
        with self._lock:
            return self._engine_has_control()

    @property
    def problem(self) -> str:
        """What went wrong with the last change, for people to read. Empty if nothing."""
        return self._problem

    @property
    def switches_live(self) -> bool:
        """Whether changing the wallpaper leaves no gap on screen."""
        return self._control is not None

    def _cancel_pending_debounce(self) -> None:
        """Invalidate and cancel any pending debounced start(). Needs the lock.

        Bumps the generation counter first so that even if
        the timer has already begun running ``_fire_debounced_start`` and
        ``timer.cancel()`` is a no-op, its own generation check will still
        see the bump and abort — see ``_fire_debounced_start``.
        """
        self._debounce_generation += 1
        self._pending_assignments = None
        timer = self._debounce_timer
        self._debounce_timer = None
        if timer is not None:
            timer.cancel()

    def stop(self) -> None:
        """Stop the lwe process gracefully and join the monitor thread."""
        with self._lock:
            self._cancel_pending_debounce()
            self._paused = False
            self._intentional_stop = True
            self._stop_event.set()
            self._stop_process()
            self._restart_count = 0

        if self._monitor_thread and self._monitor_thread.is_alive():
            self._monitor_thread.join(timeout=5.0)
        if self._retire_thread and self._retire_thread.is_alive():
            self._retire_thread.join(timeout=_SIGTERM_TIMEOUT + 2.0)
        self._end(list(self._retiring))

    def _has_playback(self) -> bool:
        return "set-playback" in self.features().commands

    def _ask(self, cmd: str, timeout: float = 3.0, **fields: Any) -> bool:
        """Send a request to the running engine. False if that didn't work."""
        if self._control is None:
            return False
        try:
            answer = self._control.request(cmd, timeout=timeout, **fields)
        except OSError as exc:
            logger.warning("The engine didn't answer to %s: %s", cmd, exc)
            return False
        if not answer.get("ok"):
            logger.warning("The engine can't do %s: %s", cmd, answer.get("error"))
            return False
        return True

    @property
    def paused(self) -> bool:
        """Whether the wallpapers stand still. False if they are gone."""
        return self._paused

    def pause(self) -> None:
        """Stop everything that moves or makes a sound.

        The picture stays, if the engine can do that. Otherwise it is stopped.
        """
        with self._lock:
            # About to start for the first time, or again after a crash.
            waiting = self._debounce_timer is not None or (
                self._crashed is not None and self._process is self._crashed
            )
            if (self._alive() or waiting) and self._has_playback():
                self._paused = True
                if not self._alive() or self._starting or self._set_playback(paused=True):
                    return  # an engine that is still starting is told once it answers
        self.stop()

    def resume(self) -> None:
        """Go on after :meth:`pause`."""
        with self._lock:
            if not self._paused:
                return
            self._paused = False
            if not self._alive() or self._starting or self._set_playback(paused=False):
                return
        self.restart()  # or it would stand still for good

    def set_extra_props(self, props: dict[str, str]) -> None:
        """Change properties on top of the saved ones, for all wallpapers."""
        self._extra_props = {key: str(value) for key, value in props.items()}
        self.apply_options()

    def restart(self) -> None:
        """Restart lwe with the current assignments."""
        with self._lock:
            pending = self._pending_assignments if self._debounce_timer is not None else None
            self._cancel_pending_debounce()
            if pending:
                # This start takes the place of the one that was about to happen.
                self._assignments = self._usable(pending) or self._assignments
            if self._process and self._process.poll() is None and self._engine_has_control():
                self._replace_process()
                return
            self._intentional_stop = True
            self._stop_process()
            self._stop_event.clear()
            self._intentional_stop = False
            self._start_process()

    def update_playback(
        self,
        fps_limit: int,
        mute_audio: bool,
        fullscreen_pause: bool,
        disable_mouse: bool = False,
        disable_parallax: bool = False,
        volume: int = 100,
        no_automute: bool = False,
        no_audio_processing: bool = False,
        fullscreen_pause_only_active: bool = False,
        fullscreen_ignore_appids: list[str] | None = None,
        disable_particles: bool = False,
        screen_span: bool = False,
        clamping: str = "clamp",
        render_debug: bool = False,
        render_debug_type: str = "full",
        fade_transition: bool = True,
        fade_duration_ms: int = 400,
        transition_mode: str = "auto",
        process_priority: str = "normal",
        video_hwaccel: str = "auto",
        quality: Mapping[str, str] | None = None,
    ) -> None:
        """Update playback settings. Restarts the engine only if it has to."""
        with self._lock:
            before = self._launch_settings()
            self._fps_limit = fps_limit
            self._mute_audio = mute_audio
            self._volume = volume
            self._no_automute = no_automute
            self._no_audio_processing = no_audio_processing
            self._fullscreen_pause = fullscreen_pause
            self._fullscreen_pause_only_active = fullscreen_pause_only_active
            self._fullscreen_ignore_appids = fullscreen_ignore_appids or []
            self._disable_mouse = disable_mouse
            self._disable_parallax = disable_parallax
            self._disable_particles = disable_particles
            self._screen_span = screen_span
            self._clamping = clamping
            self._render_debug = render_debug
            self._render_debug_type = render_debug_type
            self._fade_transition = fade_transition
            self._fade_duration_ms = fade_duration_ms
            self._transition_mode = transition_mode
            self._process_priority = process_priority
            self._video_hwaccel = video_hwaccel
            self._quality = dict(quality or {})
            if not self._alive():
                return
            if self._launch_settings() == before and self._has_playback():
                if self._starting or self._set_playback(**self._playback()):
                    return  # an engine that is still starting is told once it answers
        self.restart()

    def _launch_settings(self) -> tuple[str, list[str]]:
        """Everything that only a new process can change."""
        kept: list[str] = []
        keep = True
        for argument in self._build_command(self._assignments, self._shown_options):
            if argument.startswith("--"):
                keep = argument not in _PLAYBACK_OPTIONS
            if keep:
                kept.append(argument)
        return self._process_priority, kept

    def is_running(self) -> bool:
        """Return ``True`` if lwe is currently running."""
        with self._lock:
            return self._alive()

    def _alive(self) -> bool:
        """Like is_running(), with the lock already held."""
        return self._process is not None and self._process.poll() is None

    @property
    def pid(self) -> int | None:
        """PID of the running lwe process, or ``None``."""
        if self._process:
            return self._process.pid
        return None

    # ------------------------------------------------------------------
    # Process lifecycle (called with _lock held)
    # ------------------------------------------------------------------

    def _build_command(
        self, assignments: list[WallpaperAssignment], shown: Mapping[str, _Shown] | None = None
    ) -> list[str]:
        """Build the lwe CLI command for the given assignments.

        Args:
            shown: Their options by monitor, if they have been read already.
        """
        shown = shown or {}
        cmd: list[str] = [str(self._binary)]

        cmd += ["--properties-file", str(_PROPERTIES_FILE)]

        if self._control is not None:
            cmd += ["--control-socket", str(self._control.path)]

        if self._assets:
            cmd += ["--assets-dir", str(self._assets)]

        # 0 is no limit, which older engines don't know: they stay at their 30.
        if self._fps_limit > 0 or self._has_playback():
            cmd += ["--fps", str(self._fps_limit)]

        decoder = DECODERS.get(self._video_hwaccel)
        if decoder and self.features().allows("--hwdec", decoder):
            cmd += ["--hwdec", decoder]

        for setting, option in QUALITY_OPTIONS.items():
            value = self._quality.get(setting)
            if value and self.features().allows(option, value):
                cmd += [option, value]

        # Audio
        # lwe's --volume scale is 0-128 (128 = full volume), not 0-100.
        # Always pass --volume explicitly so lwe never falls back to its
        # own quiet internal default (~15).
        if self._mute_audio:
            cmd.append("--silent")
        else:
            lwe_volume = int(self._volume * 128 / 100)
            cmd += ["--volume", str(lwe_volume)]
        if self._no_automute:
            cmd.append("--noautomute")
        if self._no_audio_processing:
            cmd.append("--no-audio-processing")

        # Fullscreen pause
        if self._fullscreen_pause:
            if self._fullscreen_pause_only_active:
                cmd.append("--fullscreen-pause-only-active")
            for appid in self._fullscreen_ignore_appids:
                if appid.strip():
                    cmd += ["--fullscreen-pause-ignore-appid", appid.strip()]
        else:
            cmd.append("--no-fullscreen-pause")

        if self._disable_mouse:
            cmd.append("--disable-mouse")
        if self._disable_parallax:
            cmd.append("--disable-parallax")
        if self._disable_particles:
            cmd.append("--disable-particles")
        if self._clamping and self._clamping != "clamp":
            cmd += ["--clamp", self._clamping]
        if self._render_debug and self._render_debug_type in RENDER_DEBUG_TYPES:
            cmd += ["--render-debug", self._render_debug_type]

        # Screen assignments: one wallpaper across all monitors, or one for each.
        if self._screen_span and len(assignments) > 1:
            cmd += ["--screen-span", ",".join(a.monitor for a in assignments)]
            cmd += self._screen_command(assignments[0], shown.get(assignments[0].monitor))
        else:
            for assignment in assignments:
                cmd += ["--screen-root", assignment.monitor]
                cmd += self._screen_command(assignment, shown.get(assignment.monitor))

        return self.features().filter(cmd)

    def _screen_command(self, assignment: WallpaperAssignment, shown: _Shown | None) -> list[str]:
        """What to show on the screen named just before."""
        shown = shown or self._wallpaper_options(assignment)
        features = self.features()
        command: list[str] = []
        if features.allows("--display"):
            if shown.display:
                command += ["--display", json.dumps(shown.display)]
        else:
            scaling = str(shown.display.get("scaling", "default"))
            if scaling != "default" and (
                not features.options or features.allows("--scaling", scaling) or "--scaling" not in features.choices
            ):
                command += ["--scaling", scaling]
        command += ["--bg", shown.path]
        if features.allows("--screen-properties"):
            if shown.properties:
                command += ["--screen-properties", json.dumps(shown.properties)]
        else:
            # For all screens: this engine can't start with different ones.
            for key, value in shown.properties.items():
                command += ["--set-property", f"{key}={value}"]
        return command

    def _wallpaper_options(self, assignment: WallpaperAssignment) -> _Shown:
        """What was chosen for this wallpaper on this monitor."""
        chosen = options.load(assignment.wallpaper, assignment.monitor)
        project = resolve(assignment.wallpaper)
        display = {**project.display, **chosen.display}
        if "scaling" not in display and assignment.scaling not in ("", "default"):
            display["scaling"] = assignment.scaling
        return _Shown(
            project.path,
            display,
            {**project.properties, **chosen.properties, **self._extra_props},
        )

    def _start_process(self, spare: Collection[int] = ()) -> None:
        """Spawn the lwe subprocess in its own process group.

        Args:
            spare: Engines that stay, with their helpers. All others are stopped.
        """
        self._control = None
        if self._engine_has_control():
            # A new path every time: during a handover both engines are running.
            self._launch_count += 1
            RUNTIME_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._control = EngineControl(
                RUNTIME_DIR / f"engine-{os.getpid()}-{self._launch_count}.sock"
            )
        self._starting = self._control is not None
        self._told = {**self._playback(), "paused": False}
        # Read only once: they may change any time, and then the engine has to be told.
        self._shown_options = {
            a.monitor: self._wallpaper_options(a) for a in self._assignments
        }
        cmd = self._build_command(self._assignments, self._shown_options)
        self._shown_pages = _pages(shown.path for shown in self._shown_options.values())
        self._errors.clear()
        logger.info("Starting lwe: %s", " ".join(cmd))

        # Explicitly forward display-server variables into the child env.
        # mural-core may be started as a systemd user service before the
        # session manager has run `import-environment`, so these vars may
        # not be present in os.environ even though they exist in the
        # graphical session.  Copying os.environ and re-asserting the
        # specific vars makes the intent clear and ensures lwe can reach
        # the display server regardless of how mural-core was launched.
        env = os.environ.copy()
        for var in (
            "WAYLAND_DISPLAY",
            "DISPLAY",
            "XDG_RUNTIME_DIR",
            "DBUS_SESSION_BUS_ADDRESS",
            "XDG_SESSION_TYPE",
        ):
            if var in os.environ:
                env[var] = os.environ[var]
            else:
                logger.debug("lwe env: %s is not set", var)

        # lwe requires XDG_SESSION_TYPE to select its display backend.
        # logind/PAM sets it to "unspecified" for user sessions that
        # aren't full graphical logins, which lwe rejects.  Override it
        # with the actual session type inferred from display variables.
        if env.get("XDG_SESSION_TYPE") not in ("wayland", "x11", "mir"):
            if env.get("WAYLAND_DISPLAY"):
                env["XDG_SESSION_TYPE"] = "wayland"
                logger.debug("lwe env: inferred XDG_SESSION_TYPE=wayland from WAYLAND_DISPLAY")
            elif env.get("DISPLAY"):
                env["XDG_SESSION_TYPE"] = "x11"
                logger.debug("lwe env: inferred XDG_SESSION_TYPE=x11 from DISPLAY")

        # Hard guard: kill any lwe process THIS Mural install owns (#49:
        # scoped to processes carrying our own --properties-file marker,
        # never a bare name match — otherwise this would also kill an
        # unrelated lwe install used by another tool, or someone else's
        # dev/test instance). Catches processes that slipped past stop()
        # or the orphan cleanup, preventing multiple simultaneous lwe
        # instances.
        current_uid = os.getuid()
        for proc in psutil.process_iter(["pid", "name", "uids", "cmdline"]):
            try:
                name = proc.info.get("name") or ""
                cmdline = proc.info.get("cmdline") or []
                uids = proc.info.get("uids")
                is_lwe = name == _LWE_PROCESS_NAME or any(
                    _LWE_PROCESS_NAME in str(arg) for arg in cmdline
                )
                if not is_lwe:
                    continue
                if not (uids and uids.real == current_uid):
                    continue
                if not _is_mural_lwe_process(cmdline):
                    continue  # not ours — e.g. a different lwe install/tool
                if any(_in_group(proc.pid, pid) for pid in spare):
                    continue  # still on screen until the new one draws
                logger.warning("Pre-spawn guard: killing lwe (pid=%d)", proc.pid)
                try:
                    pgid = os.getpgid(proc.pid)
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    try:
                        proc.kill()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                try:
                    proc.wait(timeout=2.0)
                except psutil.TimeoutExpired:
                    pass
                if self._process is not None and proc.pid == self._process.pid:
                    self._join_pipe_readers()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        _priority_nice = {"normal": 0, "below_normal": 5, "idle": 10}
        _nice = _priority_nice.get(self._process_priority, 0)

        def _preexec() -> None:
            os.setsid()
            if _nice:
                try:
                    os.nice(_nice)
                except OSError:
                    pass

        self._process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            preexec_fn=_preexec,
            env=env,
        )
        self._start_time = time.monotonic()
        logger.info("lwe started (pid=%d)", self._process.pid)
        _write_pid_file(self._process.pid)

        self._stdout_thread = threading.Thread(
            target=_pipe_reader,
            args=(self._process.stdout, logging.DEBUG, "lwe stdout"),
            name="lwe-stdout-reader",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=_pipe_reader,
            args=(self._process.stderr, logging.WARNING, "lwe stderr", self._errors),
            name="lwe-stderr-reader",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

        self._monitor_thread = threading.Thread(
            target=self._monitor_process,
            name="lwe-monitor",
            daemon=True,
        )
        self._monitor_thread.start()

        threading.Thread(
            target=self._follow_start,
            args=(self._process, self._control),
            name="lwe-ready",
            daemon=True,
        ).start()

        if self._on_screens_changed and self._control is not None:
            threading.Thread(
                target=self._listen_for_screens,
                args=(self._process, self._control, self._on_screens_changed, self._on_shortcut),
                name="lwe-screens",
                daemon=True,
            ).start()

    @staticmethod
    def _listen_for_screens(
        process: "subprocess.Popen[bytes]",
        control: EngineControl,
        on_screens: Callable[[dict], None],
        on_shortcut: Callable[[str, str], None] | None,
    ) -> None:
        # However long it loads: nobody else would notice another monitor.
        if control.wait_answer(lambda: process.poll() is not None):
            control.listen(on_screens, on_shortcut)

    def _forget_control(self) -> None:
        """The engine is gone: drop its socket and tell whoever listens."""
        if self._control is not None:
            self._control.close()
            self._control = None
        self._announce(False)

    def _join_pipe_readers(self) -> None:
        """Join the stdout/stderr reader threads with a short timeout.

        Called once the process they were draining is confirmed dead, so a
        retiring process's log lines can't interleave with the next
        process's startup.
        """
        for t in (self._stdout_thread, self._stderr_thread):
            if t and t.is_alive():
                t.join(timeout=1.0)

    def _stop_process(self) -> None:
        """Send SIGTERM to the process group; escalate to SIGKILL after timeout."""
        if not self._process:
            return
        if self._process.poll() is not None:
            self._process = None
            self._forget_control()
            _remove_pid_file()
            self._join_pipe_readers()
            return

        pid = self._process.pid
        try:
            pgid = os.getpgid(pid)
            logger.debug("Sending SIGTERM to process group %d", pgid)
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pass

        try:
            self._process.wait(timeout=_SIGTERM_TIMEOUT)
            logger.debug("lwe exited cleanly after SIGTERM")
        except subprocess.TimeoutExpired:
            logger.warning("lwe did not exit after SIGTERM; sending SIGKILL")
            try:
                pgid = os.getpgid(pid)
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self._process.wait()

        self._process = None
        self._forget_control()
        _remove_pid_file()
        self._join_pipe_readers()

    # ------------------------------------------------------------------
    # Background monitor thread
    # ------------------------------------------------------------------

    def _monitor_process(self) -> None:
        """Watch the lwe process and handle unexpected exits.

        Runs in a daemon thread.  Exits when the stop event is set or
        the process exits after ``stop()`` was called.
        """
        process = self._process
        if not process:
            return

        returncode = process.wait()

        # If self._process has been replaced (overlap transition), this
        # monitor was watching the retired process — exit without restarting.
        if self._process is not process:
            return

        # Intentional stop (stop()/start()/restart() killed lwe) or clean
        # exit (lwe exits 0 on SIGTERM) — no auto-restart in either case.
        if self._intentional_stop or returncode == 0:
            self._intentional_stop = False
            return

        if self._stop_event.is_set():
            return

        logger.warning("lwe exited unexpectedly (returncode=%d)", returncode)
        self._forget_control()

        if self._on_unexpected_exit:
            try:
                self._on_unexpected_exit(returncode)
            except Exception:
                logger.exception("on_unexpected_exit callback raised")

        uptime = time.monotonic() - self._start_time
        if uptime >= self._restart_grace:
            self._restart_count = 0

        if self._auto_restart and self._restart_count < self._max_restarts:
            self._restart_count += 1
            backoff = min(2 ** (self._restart_count - 1), 30)
            logger.info(
                "Auto-restarting lwe in %.0fs (attempt %d/%d)",
                backoff,
                self._restart_count,
                self._max_restarts,
            )
            self._crashed = process
            # Interruptible sleep: stop()/start() sets _stop_event to wake us early.
            self._stop_event.wait(timeout=backoff)
            with self._lock:
                # Someone else may have started an engine in the meantime.
                if not self._stop_event.is_set() and self._process is process:
                    self._start_process()
        else:
            logger.error(
                "lwe exited and will not be restarted (max_restarts=%d reached or auto_restart=False)",
                self._max_restarts,
            )
            names = " and ".join(dict.fromkeys(_title(a.wallpaper) for a in self._assignments))
            self._problem = (
                f"The engine keeps stopping with {names}. "
                f"{_reason(self._errors[-1] if self._errors else '')} Try another wallpaper."
            ).replace("  ", " ")

    # ------------------------------------------------------------------
    # Orphan cleanup
    # ------------------------------------------------------------------

    @staticmethod
    def kill_orphans(exclude_pid: int | None = None) -> int:
        """Kill a leftover lwe process launched by a previous, crashed
        Mural instance for this user (#49).

        Tries the surgical path first: read the recorded PID file (see
        ``_PID_FILE``); if it names a PID that is still alive, owned by
        this user, AND whose cmdline still carries Mural's own
        ``--properties-file`` marker (guards against the PID having been
        reused by an unrelated process since), kill only that one
        process. Falls back to a broader sweep — still scoped to this
        user's own processes carrying the same marker, never a bare name
        match — only if the pid file is missing, stale, or doesn't match.
        This never kills a process just because it happens to be *named*
        ``linux-wallpaperengine``: a separately installed copy used by a
        different tool, or someone else's dev/test instance, is left
        alone either way.

        Args:
            exclude_pid: PID to skip (used when an old process is being
                retired via overlap transition and must stay alive briefly).

        Returns:
            Number of orphaned processes killed.
        """
        current_uid = os.getuid()

        pid_from_file = _read_pid_file()
        if pid_from_file is not None and pid_from_file != exclude_pid:
            try:
                proc = psutil.Process(pid_from_file)
                if proc.uids().real == current_uid and _is_mural_lwe_process(proc.cmdline()):
                    logger.warning(
                        "Killing orphaned lwe process from pid file (pid=%d)", pid_from_file
                    )
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except psutil.TimeoutExpired:
                        proc.kill()
                    _remove_pid_file()
                    return 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            # Pid file named something dead, someone else's process, or a
            # PID since reused by an unrelated process — don't trust it.
            _remove_pid_file()

        killed = 0
        for proc in psutil.process_iter(["pid", "name", "uids", "cmdline"]):
            try:
                name = proc.info.get("name") or ""
                cmdline = proc.info.get("cmdline") or []
                uids = proc.info.get("uids")
                is_lwe = name == _LWE_PROCESS_NAME or any(
                    _LWE_PROCESS_NAME in str(arg) for arg in cmdline
                )
                if not is_lwe:
                    continue
                if not (uids and uids.real == current_uid):
                    continue
                if not _is_mural_lwe_process(cmdline):
                    continue  # not ours — e.g. a different lwe install/tool
                if exclude_pid is not None and proc.pid == exclude_pid:
                    continue
                logger.warning(
                    "Killing orphaned lwe process (pid=%d)", proc.pid
                )
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except psutil.TimeoutExpired:
                    proc.kill()
                killed += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        if killed:
            logger.info("Killed %d orphaned lwe process(es)", killed)
        return killed

    # ------------------------------------------------------------------
    # Context manager support
    # ------------------------------------------------------------------

    def __enter__(self) -> "BackendRunner":
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()

    def __repr__(self) -> str:
        state = "running" if self.is_running() else "stopped"
        return f"<BackendRunner binary={self._binary.name!r} state={state} pid={self.pid}>"
