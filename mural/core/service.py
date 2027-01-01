# mural/core/service.py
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

"""Mural Core session service.

Runs as a systemd user service (``mural-core.service``).  Owns the
linux-wallpaperengine subprocess lifetime, exposes a D-Bus interface for
the GUI to drive, and persists wallpaper assignments across GUI restarts.

D-Bus service name:  ``com.mural.Core``
D-Bus object path:   ``/com/mural/Core``

Start without systemd (for development):

    python -m mural.core.service [--debug]
"""

import argparse
import datetime
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from collections.abc import Callable, Iterable, Sequence
from typing import Any

# GLib must be imported before dasbus touches the event loop.
import gi
gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

from dasbus.connection import SessionMessageBus
from dasbus.error import DBusError
from dasbus.server.interface import dbus_interface
from dasbus.typing import Str, Bool, Double, Int, List, Dict, Variant

from mural.adapters.plasma_desktop import PlasmaDesktop, can_hide_icons
from mural.adapters.plasma_windows import PlasmaWindows, Windows
from mural.backend import quality, steam, transitions
from mural.backend.discovery import DiscoveryResult, discover, find_lwe_binary
from mural.backend.runner import RUNTIME_DIR, BackendRunner, WallpaperAssignment
from mural.config import config as _cfg, DOWNLOAD_DIR
from mural.core import automation, backup, login_screen, pausing, ratings, shortcuts, used, wallpapers
from mural.core.automation import Rule, RuleStore, Watch
from mural.core.history import History
from mural.core.theming import Theming
from mural.core.library import LibraryState, extra_folders
from mural.core import options
from mural.core.playlist import PlaylistStore, Smart
from mural.core.smart import Joiner
from mural.core.monitor_manager import MonitorManager
from mural.core.profiles import ProfileStore
from mural.utils.gpu_monitor import get_gpu_memory
from mural.detection import detect, DetectionResult

logger = logging.getLogger(__name__)

DBUS_SERVICE_NAME = "com.mural.Core"
DBUS_OBJECT_PATH = "/com/mural/Core"

# How often to look for monitors while the engine should run but doesn't.
_MONITOR_RETRY_SECONDS = 5
_AUTOMATION_SECONDS = 3
# How often to look for wallpapers Steam wasn't asked about lately.
_RATINGS_SECONDS = 3600
# How often new downloads are looked for while the app is closed
_JOIN_SECONDS = 5 * 60


# ---------------------------------------------------------------------------
# D-Bus interface specification
# ---------------------------------------------------------------------------

@dbus_interface(DBUS_SERVICE_NAME)
class IMuralCore:
    """D-Bus interface contract for the Mural Core service.

    This class is the authoritative specification used by dasbus to
    generate introspection XML and client proxies.  The implementation
    lives in :class:`MuralCoreService`.
    """

    def SetWallpaper(self, monitor: Str, path: Str, scaling: Str) -> Bool:
        """Apply a wallpaper to a named monitor with optional scaling mode."""
        ...

    def ApplyOptions(self, monitor: Str, path: Str) -> Bool:
        """Show the options saved for *path* on *monitor* now. Returns
        ``False`` if another wallpaper is there, so there's nothing to do."""
        ...

    def SetWallpaperOn(self, monitors: List[Str], path: Str) -> Bool:
        """Show *path* on all *monitors* at once, with the options saved for each."""
        ...

    def CopyMonitor(self, source: Str, target: Str) -> Bool:
        """Show on *target* what *source* shows, with the same options."""
        ...

    def SwapMonitors(self, first: Str, second: Str) -> Bool:
        """Exchange the wallpapers of two monitors, with their options and playlists."""
        ...

    def GetPictureSize(self, monitor: Str) -> List[Int]:
        """Width and height of the wallpaper's own picture on *monitor*, or
        an empty list if the engine doesn't know."""
        ...

    def MovePointer(
        self, monitor_x: Int, monitor_y: Int, x: Double, y: Double, left: Bool, right: Bool
    ) -> None:
        """Pass the mouse on to the wallpaper, for desktops that receive it
        instead of the engine. *monitor_x* and *monitor_y* are the monitor's top
        left corner; *x* and *y* go from 0 to 1 within it."""
        ...

    def GetCurrentWallpaper(self, monitor: Str) -> Str:
        """Return the active wallpaper path for *monitor*, or ``""``."""
        ...

    def GetMonitors(self) -> List[Str]:
        """Return the names of all connected monitors."""
        ...

    def DetectMonitors(self) -> List[Str]:
        """Look for monitors again and return the names of the connected ones."""
        ...

    def SetEnabled(self, enabled: Bool) -> None:
        """Pause (``False``) or resume (``True``) wallpaper rendering."""
        ...

    def TogglePause(self) -> Bool:
        """Toggle pause/resume; returns ``True`` if now paused, ``False`` if now running."""
        ...

    def SetStopped(self, stopped: Bool) -> None:
        """Close the wallpapers, which also frees their memory, or show them again."""
        ...

    def SetMuted(self, muted: Bool) -> None:
        """Turn the sound of all wallpapers off or on, and remember it."""
        ...

    def SetIconsHidden(self, hidden: Bool) -> Bool:
        """Hide or show the desktop icons. ``False`` if that isn't possible here."""
        ...

    def GetGpuMemory(self) -> Str:
        """Return JSON {total_mb, used_mb, free_mb, vendor} or ``'{}'`` if unavailable."""
        ...

    def NextWallpaper(self) -> Bool:
        """Apply the next wallpaper from the library to all monitors; returns True on success."""
        ...

    def RandomWallpaper(self) -> Bool:
        """Apply a random library wallpaper to all monitors; returns True on success."""
        ...

    def PreviousWallpaper(self, monitor: Str) -> Bool:
        """Go back on *monitor*, or wherever something changed last if it's empty."""
        ...

    def GetStatus(self) -> Dict[Str, Variant]:
        """Return a status snapshot dict (keys: running, pid, monitors, ...)."""
        ...

    def ApplySettings(self) -> None:
        """Re-read playback settings from disk and restart lwe."""
        ...

    def RestoreBackup(self, path: Str) -> Str:
        """Use what is in the backup at *path*. Returns JSON with "before", the file with what was, or "error"."""
        ...

    # ------------------------------------------------------------------
    # Playlist management
    # ------------------------------------------------------------------

    def GetPlaylistStatus(self) -> Str:
        """Return JSON: {timer_running, global_interval_minutes, playlists:[...]}."""
        ...

    def GetPlaylists(self) -> Str:
        """Return JSON array of all playlists (full data)."""
        ...

    def CreatePlaylist(self, name: Str) -> Str:
        """Create a new named playlist; returns the new playlist id."""
        ...

    def DeletePlaylist(self, playlist_id: Str) -> Bool:
        """Delete playlist *playlist_id*; returns ``True`` on success."""
        ...

    def SetPlaylistName(self, playlist_id: Str, name: Str) -> Bool:
        """Rename a playlist."""
        ...

    def AddToPlaylist(self, playlist_id: Str, wallpaper_path: Str) -> Bool:
        """Append *wallpaper_path* to playlist *playlist_id*."""
        ...

    def AddAllToPlaylist(self, playlist_id: Str, wallpaper_paths: List[Str]) -> int:
        """Append wallpapers that aren't in the playlist yet. Returns how many, or -1 without that playlist."""
        ...

    def UpdateSmartPlaylist(self, playlist_id: Str, smart: Str, wallpaper_paths: List[Str]) -> Bool:
        """Make the playlist a smart one with these wallpapers.

        *smart* is a JSON object with ``typed``, ``joins``, ``added`` and ``removed``. Empty for a normal playlist.
        """
        ...

    def SetPlaylistJoins(self, playlist_id: Str, joins: Bool) -> Bool:
        """Whether new wallpapers that match join a smart playlist by themselves."""
        ...

    def JoinNewWallpapers(self) -> int:
        """Look for new wallpapers for the smart playlists now. Returns how many joined."""
        ...

    def RemoveFromPlaylist(self, playlist_id: Str, index: int) -> Bool:
        """Remove the item at *index* from playlist *playlist_id*."""
        ...

    def ReorderPlaylist(self, playlist_id: Str, from_index: int, to_index: int) -> Bool:
        """Move item from *from_index* to *to_index* in playlist *playlist_id*."""
        ...

    def AssignPlaylistToMonitor(self, playlist_id: Str, monitor: Str) -> Bool:
        """Assign *monitor* to playlist *playlist_id*, removing it from any other."""
        ...

    def UnassignPlaylistFromMonitor(self, playlist_id: Str, monitor: Str) -> Bool:
        """Remove *monitor* from playlist *playlist_id*'s assignments."""
        ...

    def SetPlaylistShuffle(self, playlist_id: Str, shuffle: Bool) -> Bool:
        """Set shuffle mode for playlist *playlist_id*."""
        ...

    def SetPlaylistInterval(self, playlist_id: Str, interval_minutes: int) -> Bool:
        """Set per-playlist rotation interval (0 = use global setting)."""
        ...

    def SetPlaylistTransition(self, playlist_id: Str, effect: Str, milliseconds: int) -> Bool:
        """Set how the wallpapers of playlist *playlist_id* change (empty = as in the settings)."""
        ...

    def SetItemDuration(self, playlist_id: Str, index: int, minutes: int) -> Bool:
        """Set per-item duration override for item at *index* (0 = playlist default)."""
        ...

    # ------------------------------------------------------------------
    # Power and app-rule status
    # ------------------------------------------------------------------

    def GetPowerStatus(self) -> Str:
        """Return current power source: ``"ac"``, ``"battery"``, or ``"unknown"``."""
        ...

    def GetAppRuleStatus(self) -> Str:
        """Return ``"paused:<appname>"`` or ``"running"``."""
        ...

    def GetRules(self) -> Str:
        """The automation rules as JSON, see ``mural/core/automation.py``."""
        ...

    def SetRules(self, rules: Str) -> Bool:
        """Replace all rules. ``False`` if one makes no sense; then nothing changes."""
        ...

    def GetActiveRules(self) -> List[Str]:
        """Ids of the rules that hold now."""
        ...

    def GetScheduleStatus(self) -> Str:
        """Return the name of the currently active time-of-day slot, or ``"none"``."""
        ...

    def GetNowPlaying(self) -> Str:
        """Return current MPRIS media info as JSON string, or empty string if nothing is playing."""
        ...

    def GetActivities(self) -> Str:
        """Return JSON array [{id, name}] of KDE activities, or '[]' on non-Plasma desktops."""
        ...

    def GetThemeStatus(self) -> Str:
        """What the tools for colours and lights said the last time, as JSON {tool: {ok, text}}."""
        ...

    # ------------------------------------------------------------------
    # Monitor profiles
    # ------------------------------------------------------------------

    def GetProfiles(self) -> Str:
        """Return JSON array of all saved monitor profiles."""
        ...

    def SaveProfile(self, name: Str) -> Str:
        """Snapshot current monitor assignments as a named profile; returns profile id."""
        ...

    def LoadProfile(self, profile_id: Str) -> Bool:
        """Restore wallpaper assignments from a saved profile; returns True on success."""
        ...

    def DeleteProfile(self, profile_id: Str) -> Bool:
        """Delete a saved profile by id; returns True if it existed."""
        ...

    def RenameProfile(self, profile_id: Str, new_name: Str) -> Bool:
        """Rename an existing profile; returns True on success."""
        ...


# ---------------------------------------------------------------------------
# Service implementation
# ---------------------------------------------------------------------------

class MuralCoreService(IMuralCore):
    """Implementation of the Mural Core D-Bus service."""

    VERSION = "0.2.0-alpha"

    # Steam Workshop search roots for the library fallback.

    def __init__(
        self,
        detection: DetectionResult,
        discovery: DiscoveryResult,
        loop: GLib.MainLoop,
    ) -> None:
        self._detection = detection
        self._discovery = discovery
        self._loop = loop

        self._monitor_manager = MonitorManager(
            session=detection.session,
            desktop=detection.desktop,
        )
        self._runner: BackendRunner | None = None

        # Playlist state
        self._playlists = PlaylistStore()
        self._joiner = Joiner()
        self._playlists.load()

        # Profile state
        self._profile_store = ProfileStore()
        self._profile_store.load()
        self._tick_timer_id: int | None = None
        self._playlist_last_tick: dict[str, float] = {}      # playlist_id → epoch
        self._playlist_next_interval: dict[str, int] = {}    # playlist_id → effective minutes
        self._playlist_went_on: dict[str, str] = {}          # playlist_id → path it went on to

        # Pause state: multiple reasons can suspend lwe simultaneously.
        # lwe only runs when this set is empty.
        self._pause_reasons: set[str] = set()  # {"battery", "app"}
        self._battery_on: bool | None = None   # last known battery state
        self._app_pause_name: str = ""         # app name causing pause
        self._vram_at_stop = 0                 # MiB free when the wallpapers had to stop for others
        self._vram_freed: int | None = None    # MiB that stopping them gave back, once known
        self._battery_timer_id: int | None = None
        self._app_timer_id: int | None = None

        # Other programs that match the wallpaper, and the wallpapers they match: monitor → path
        self._matched: dict[str, str] | None = None

        # Automation
        self._init_automation()
        self._rules.load()

        # Time-of-day schedule state
        self._schedule_timer_id: int | None = None
        self._schedule_last_slot: str = ""

        # MPRIS now-playing state
        self._mpris_timer_id: int | None = None
        self._current_media_json: str = ""
        self._last_media_key: str = ""

        # Wallpaper behind the desktop icons, on Plasma Wayland only
        self._plasma_desktop: PlasmaDesktop | None = None
        self._plasma_windows: PlasmaWindows | None = None
        self._windows = Windows()

        self._monitor_update_id: int | None = None

        # D-Bus signal subscriptions (ScreenSaver + ActivityManager + sleep)
        self._gio_conn = None
        self._system_conn = None
        self._screensaver_sub_id: int | None = None
        self._activity_sub_id: int | None = None
        self._sleep_sub_id: int | None = None

        _cfg.load()
        self._theming = Theming(_cfg.get)
        self._history = History(lambda path: ratings.current().hides(path))
        if discovery.binary is not None:
            self._runner = self._create_runner(discovery.binary)

    def _create_runner(self, binary: Path) -> BackendRunner:
        return BackendRunner(
            binary_path=binary,
            assets_path=self._discovery.assets_path,
            on_unexpected_exit=self._on_lwe_exit,
            auto_restart=True,
            fps_limit=int(_cfg.get("fps_limit", 30)),
            mute_audio=bool(_cfg.get("mute_audio", False)),
            volume=int(_cfg.get("volume", 80)),
            no_automute=bool(_cfg.get("no_automute", False)),
            no_audio_processing=bool(_cfg.get("no_audio_processing", False)),
            fullscreen_pause=bool(_cfg.get("fullscreen_pause", True)),
            fullscreen_pause_only_active=bool(_cfg.get("fullscreen_pause_only_active", False)),
            fullscreen_ignore_appids=list(_cfg.get("fullscreen_ignore_appids", [])),
            disable_mouse=bool(_cfg.get("disable_mouse", False)),
            disable_parallax=bool(_cfg.get("disable_parallax", False)),
            disable_particles=bool(_cfg.get("disable_particles", False)),
            screen_span=bool(_cfg.get("screen_span", False)),
            clamping=str(_cfg.get("clamping", "clamp")),
            render_debug=bool(_cfg.get("render_debug", False)),
            render_debug_type=str(_cfg.get("render_debug_type", "full")),
            fade_transition=bool(_cfg.get("fade_transition", True)),
            fade_duration_ms=int(_cfg.get("fade_duration_ms", 400)),
            transition_mode=str(_cfg.get("transition_mode", "auto")),
            process_priority=str(_cfg.get("process_priority", "normal")),
            video_hwaccel=str(_cfg.get("video_hwaccel", "auto")),
            quality=quality.chosen(_cfg),
            on_running_changed=self._on_engine_running_changed,
            on_screens_changed=self._on_screens_changed,
            on_wallpaper_failed=self._on_wallpaper_failed,
            on_shortcut=self._on_shortcut,
            transition_for=self._transition_for,
        )

    # ------------------------------------------------------------------
    # Startup / shutdown
    # ------------------------------------------------------------------

    def initialise(self) -> None:
        """Kill orphans, detect monitors, apply saved wallpapers, start timers."""
        if self._runner:
            BackendRunner.kill_orphans()

        self._monitor_manager.detect()
        self._monitor_manager.load_assignments()

        # Prime pause conditions before starting lwe so we don't start
        # then immediately stop when on battery or a ruled app is running.
        self._check_battery_pause(initial=True)
        self._check_app_rule_pause(initial=True)

        self._start_plasma_desktop()
        # Before the engine starts, so that nothing else is seen first.
        self._login_pending = automation.is_new_session(RUNTIME_DIR)
        self._check_automation(initial=True)
        self._apply_all()
        if self._matched is None:
            self._matched = {}  # nothing to show yet, so the first wallpaper is a new one
        self._update_automation_timer()
        GLib.timeout_add_seconds(_MONITOR_RETRY_SECONDS, self._retry_without_monitors)
        self._update_tick_timer()

        self._battery_timer_id = GLib.timeout_add_seconds(60, self._on_battery_tick)
        self._app_timer_id = GLib.timeout_add_seconds(10, self._on_app_rule_tick)
        self._start_schedule_timer()
        self._mpris_timer_id = GLib.timeout_add_seconds(5, self._on_mpris_tick)
        self._subscribe_system_signals()
        GLib.timeout_add_seconds(30, self._refresh_ratings, False)
        GLib.timeout_add_seconds(_RATINGS_SECONDS, self._refresh_ratings, True)
        GLib.timeout_add_seconds(45, self._join_new, False)
        GLib.timeout_add_seconds(_JOIN_SECONDS, self._join_new, True)

    def shutdown(self) -> None:
        """Stop all timers and the lwe subprocess."""
        self._stop_tick_timer()
        if self._battery_timer_id is not None:
            GLib.source_remove(self._battery_timer_id)
            self._battery_timer_id = None
        if self._app_timer_id is not None:
            GLib.source_remove(self._app_timer_id)
            self._app_timer_id = None
        self._stop_schedule_timer()
        if self._automation_timer_id is not None:
            GLib.source_remove(self._automation_timer_id)
            self._automation_timer_id = None
        if self._mpris_timer_id is not None:
            GLib.source_remove(self._mpris_timer_id)
            self._mpris_timer_id = None
        self._unsubscribe_system_signals()
        if self._runner:
            # Unconditional: start() now debounces, so a burst can leave a
            # pending (not-yet-spawned) start scheduled with no process
            # running yet — is_running() alone would miss it and let it
            # fire after shutdown. stop() cancels any pending debounce and
            # is a cheap no-op when nothing is running.
            logger.info("Stopping lwe subprocess")
            self._runner.stop()
        if self._plasma_windows:
            self._plasma_windows.stop()
        if self._plasma_desktop:
            self._plasma_desktop.stop()

    # ------------------------------------------------------------------
    # Core D-Bus methods
    # ------------------------------------------------------------------

    def SetWallpaper(self, monitor: str, path: str, scaling: str = "default") -> bool:  # type: ignore[override]
        logger.info("SetWallpaper(%r, %r, scaling=%r)", monitor, path, scaling)

        if not self._runner:
            logger.error("SetWallpaper: lwe binary not found")
            return False

        if not Path(path).exists():
            logger.error("SetWallpaper: path does not exist: %s", path)
            return False

        self._release([monitor])
        self._monitor_manager.assign_wallpaper(monitor, path)
        self._choose_scaling(monitor, path, scaling)
        return self._apply_and_match(path, [monitor])

    def _apply_and_match(self, path: str, monitors: list[str]) -> bool:
        """Show the assignments, and match other colours to *path*, new on *monitors*."""
        for monitor in monitors:
            if self._matched:
                self._matched.pop(monitor, None)  # also if it's the same wallpaper again
        return self._apply_all()

    def _match_colours(self) -> None:
        """Let other programs follow the wallpapers that have changed, for whatever reason."""
        shown = {a.monitor_name: a.wallpaper for a in self._monitor_manager.active_assignments()}
        starting = self._matched is None
        before, self._matched = self._matched or {}, shown
        primary = self._monitor_manager.primary_monitor()
        main = primary.name if primary and primary.name in shown else next(iter(shown), "")
        self._history.remember(shown)
        new = {monitor: path for monitor, path in shown.items() if before.get(monitor) != path}
        if new and not starting:
            used.remember(new.values())
        for monitor, path in shown.items():
            if monitor in new:
                self._theming.changed(path, main_monitor=monitor == main, starting=starting)

    def _main_wallpaper(self) -> str:
        primary = self._monitor_manager.primary_monitor()
        return (primary and self._shown_on(primary.name)) or next(iter((self._matched or {}).values()), "")

    def GetThemeStatus(self) -> str:  # type: ignore[override]
        return json.dumps(self._theming.status())

    def _assign(self, monitor: str, path: str) -> None:
        self._monitor_manager.assign_wallpaper(monitor, path)
        self._monitor_manager.assign_scaling(
            monitor, options.scaling(path, monitor) if path else "default"
        )

    def _shown_on(self, monitor: str) -> str:
        assignment = self._monitor_manager.get_assignment(monitor)
        return assignment.wallpaper if assignment else ""

    def SetWallpaperOn(self, monitors: list[str], path: str) -> bool:  # type: ignore[override]
        logger.info("SetWallpaperOn(%r, %r)", monitors, path)
        if not self._runner or not monitors or not path or not Path(path).exists():
            return False
        self._release(monitors)
        for monitor in monitors:
            self._assign(monitor, path)
        return self._apply_and_match(path, monitors)

    def CopyMonitor(self, source: str, target: str) -> bool:  # type: ignore[override]
        logger.info("CopyMonitor(%r, %r)", source, target)
        path = self._shown_on(source)
        if not self._runner or not path or source == target:
            return False
        options.copy_to_monitor(path, source, target)
        self._release([target])
        self._assign(target, path)
        return self._apply_and_match(path, [target])

    def SwapMonitors(self, first: str, second: str) -> bool:  # type: ignore[override]
        logger.info("SwapMonitors(%r, %r)", first, second)
        on_first, on_second = self._shown_on(first), self._shown_on(second)
        if not self._runner or first == second or not (on_first or on_second):
            return False
        # Read both before writing: it can be the same wallpaper.
        moves = [
            (path, monitor, options.load(path, before))
            for path, before, monitor in ((on_first, first, second), (on_second, second, first))
            if path
        ]
        for path, monitor, chosen in moves:
            options.save(path, monitor, chosen)
        self._release([first, second])
        self._assign(first, on_second)
        self._assign(second, on_first)

        # Otherwise a playlist would soon undo it.
        other = {first: second, second: first}
        for playlist in self._playlists.all():
            playlist.monitor_assignments = [other.get(m, m) for m in playlist.monitor_assignments]
        self._playlists.save()
        return self._apply_and_match(on_second or on_first, [first, second])

    def _choose_scaling(self, monitor: str, path: str, scaling: str) -> None:
        """Remember a scaling chosen together with a wallpaper."""
        if scaling not in ("", "default"):
            chosen = options.load(path, monitor)
            if chosen.display.get("scaling") != scaling:
                chosen.display["scaling"] = scaling
                options.save(path, monitor, chosen)
        self._monitor_manager.assign_scaling(monitor, scaling or "default")

    def ApplyOptions(self, monitor: str, path: str) -> bool:  # type: ignore[override]
        assignment = self._monitor_manager.get_assignment(monitor)
        if (
            not self._runner
            or assignment is None
            or os.path.realpath(assignment.wallpaper) != os.path.realpath(path)
        ):
            return False
        scaling = options.load(path, monitor).display.get("scaling", "default")
        # Of a temporary wallpaper nothing is saved here.
        if assignment.scaling != scaling and monitor not in self._monitor_manager.temporary:
            self._monitor_manager.assign_scaling(monitor, scaling)
        for shown in self._monitor_manager.active_assignments():
            if shown.monitor_name == monitor:
                self._runner.set_scaling(monitor, scaling)
        self._runner.apply_options()
        return True

    def GetPictureSize(self, monitor: str) -> list[int]:  # type: ignore[override]
        return list((self._runner.picture_size(monitor) if self._runner else None) or ())

    def MovePointer(  # type: ignore[override]
        self, monitor_x: int, monitor_y: int, x: float, y: float, left: bool, right: bool
    ) -> None:
        if not self._runner:
            return
        for monitor in self._monitor_manager.monitors:
            if (monitor.x, monitor.y) == (monitor_x, monitor_y):
                self._runner.send_pointer(monitor.name, x, y, left, right)

    def GetCurrentWallpaper(self, monitor: str) -> str:  # type: ignore[override]
        assignment = self._monitor_manager.get_assignment(monitor)
        return assignment.wallpaper if assignment else ""

    def GetMonitors(self) -> list[str]:  # type: ignore[override]
        if not self._monitor_manager.monitors:
            self._monitor_manager.detect()
        return [m.name for m in self._monitor_manager.monitors]

    def DetectMonitors(self) -> list[str]:  # type: ignore[override]
        before = self._monitor_manager.monitors
        if self._monitor_manager.detect() != before:
            self._apply_all()
        return [m.name for m in self._monitor_manager.monitors]

    def SetEnabled(self, enabled: bool) -> None:  # type: ignore[override]
        logger.info("SetEnabled(%r)", enabled)
        if enabled:
            self._pause_reasons -= pausing.BY_USER
            self._apply_all()
        else:
            self._set_pause("manual", True, "pause")

    def TogglePause(self) -> bool:  # type: ignore[override]
        self.SetEnabled(bool(self._pause_reasons & pausing.BY_USER))
        return bool(self._pause_reasons)

    def _why_paused(self) -> dict[str, str]:
        """The reasons, each with the app it's about, if there is one."""
        apps = {
            "app": self._app_pause_name,
            "fullscreen": self._fullscreen_app() or "",
            "rule": next((rule.app for rule in self._active_rules if rule.then == "pause"), ""),
        }
        why = {}
        for reason in self._pause_reasons:
            app = apps.get(reason, "")
            why[reason] = app if pausing.is_game(app) else shortcuts.app_name(f"{app}.desktop") or app if app else ""
        return why

    def SetStopped(self, stopped: bool) -> None:  # type: ignore[override]
        self._set_pause("stopped", bool(stopped), "stop")

    def SetMuted(self, muted: bool) -> None:  # type: ignore[override]
        _cfg.change(mute_audio=bool(muted))
        self.ApplySettings()

    def SetIconsHidden(self, hidden: bool) -> bool:  # type: ignore[override]
        if not self._can_hide_icons():
            return False
        _cfg.change(hide_desktop_icons=bool(hidden))
        self._manage_plasma_desktops()
        return True

    def _can_hide_icons(self) -> bool:
        return (
            self._plasma_desktop is not None
            and bool(_cfg.get("plasma_desktop_integration", True))
            and can_hide_icons()
        )

    def _on_shortcut(self, monitor: str, name: str) -> None:
        """Called from the runner's threads: somebody clicked a place for a shortcut."""
        def _open() -> bool:
            path = self._shown_on(monitor)
            target = options.load(path, monitor).shortcuts.get(name, "") if path else ""
            logger.info("Shortcut %r on %s: %s", name, monitor, target.partition(":")[0] or "nothing chosen")
            if target:
                shortcuts.run(target)
            return False

        GLib.idle_add(_open)

    def GetGpuMemory(self) -> str:  # type: ignore[override]
        try:
            info = get_gpu_memory()
            if info is None:
                return "{}"
            return json.dumps({
                "total_mb": info.total_mb,
                "used_mb": info.used_mb,
                "free_mb": info.free_mb,
                "vendor": info.vendor,
            })
        except Exception:
            return "{}"

    def NextWallpaper(self) -> bool:  # type: ignore[override]
        return self._change_to(wallpapers.next_after)

    def RandomWallpaper(self) -> bool:  # type: ignore[override]
        return self._change_to(wallpapers.random_other)

    def PreviousWallpaper(self, monitor: str) -> bool:  # type: ignore[override]
        shown = {name: self._shown_on(name) for name in self.GetMonitors()}
        if monitor:
            monitors = [monitor] if monitor in shown else []
        else:
            monitors = self._history.last_changed(shown)
        done = False
        for name in monitors:
            path = self._history.go_back(name, shown[name]) if self._runner else ""
            if path:
                logger.info("Back to %s on %s", path, name)
                done = self.SetWallpaperOn([name], path) or done
        return done

    def _refresh_ratings(self, again: bool) -> bool:
        """Learn the age ratings of new wallpapers also while the app is closed."""
        def _ask() -> None:
            try:
                ratings.refresh(wallpapers.installed(self._library_folders(LibraryState())))
            except Exception:
                logger.exception("Can't refresh the age ratings")

        if _cfg.get("steam_ratings", True):
            threading.Thread(target=_ask, daemon=True, name="age-ratings").start()
        return again

    def _change_to(self, choose: Callable[[str, list[Path], wallpapers.Hidden], Path | None]) -> bool:
        """Show the wallpaper *choose* picks on all monitors."""
        monitors = self.GetMonitors()
        if not monitors:
            return False
        known = ratings.current()
        found = wallpapers.installed(self._library_folders(known.library))
        pick = choose(self.GetCurrentWallpaper(monitors[0]), found, known.hides)
        if pick is None:
            return False
        ok = False
        for monitor in monitors:
            ok = self.SetWallpaper(monitor, str(pick)) or ok
        return ok

    def GetStatus(self) -> dict[str, Any]:  # type: ignore[override]
        running = bool(self._runner and self._runner.is_running())
        pid = (self._runner.pid or 0) if self._runner else 0
        engine = self._runner.features().describe() if self._runner else {}
        if self._runner:
            engine["path"] = str(self._runner.binary)
        return {
            "running": GLib.Variant("b", running),
            "pid": GLib.Variant("i", pid),
            "switches_live": GLib.Variant("b", bool(running and self._runner.switches_live)),
            "paused": GLib.Variant("b", bool(self._pause_reasons)),
            "pause": GLib.Variant("s", json.dumps(self._why_paused())),
            # Also if the wallpapers go on then. Only Plasma tells it.
            "fullscreen": GLib.Variant("b", bool(self._windows.fullscreen)),
            "stopped_by_user": GLib.Variant("b", "stopped" in self._pause_reasons),
            "muted": GLib.Variant("b", bool(_cfg.get("mute_audio", False))),
            "icons_hidden": GLib.Variant(
                "b", self._can_hide_icons() and bool(_cfg.get("hide_desktop_icons", False))
            ),
            "can_hide_icons": GLib.Variant("b", self._can_hide_icons()),
            "paused_by_user": GLib.Variant("b", "manual" in self._pause_reasons),
            "engine": GLib.Variant("s", json.dumps(engine)),
            "problem": GLib.Variant("s", self._runner.problem if self._runner else ""),
            "monitors": GLib.Variant("as", self.GetMonitors()),
            "shown": GLib.Variant("s", json.dumps(self._on_each_monitor())),
            "desktop": GLib.Variant("s", self._detection.desktop),
            "session": GLib.Variant("s", self._detection.session),
            "version": GLib.Variant("s", self.VERSION),
        }

    def _on_each_monitor(self) -> dict[str, dict[str, Any]]:
        """What the window's map of the monitors says about each one."""
        primary = self._monitor_manager.primary_monitor()
        span = bool(_cfg.get("screen_span", False)) and primary is not None
        shown: dict[str, dict[str, Any]] = {}
        for monitor in self.GetMonitors():
            assignment = self._monitor_manager.get_assignment(primary.name if span else monitor)
            path = assignment.wallpaper if assignment else ""
            playlist = self._playlists.find_monitor_owner(primary.name if span else monitor)
            # A rule or activity can show something else for a while.
            shown[monitor] = {
                "wallpaper": path,
                "playlist": playlist.name if playlist and path in playlist.wallpaper_paths else "",
                "enabled": bool(assignment is None or assignment.enabled),
                "before": self._history.before(monitor, path),
            }
        return shown

    def ApplySettings(self) -> None:  # type: ignore[override]
        _cfg.load()
        fps_limit = int(_cfg.get("fps_limit", 30))
        mute_audio = bool(_cfg.get("mute_audio", False))
        volume = int(_cfg.get("volume", 80))
        no_automute = bool(_cfg.get("no_automute", False))
        no_audio_processing = bool(_cfg.get("no_audio_processing", False))
        on_app_fullscreen = str(_cfg.get("on_app_fullscreen", "pause"))
        fullscreen_pause = on_app_fullscreen != "keep"
        fullscreen_pause_only_active = bool(_cfg.get("fullscreen_pause_only_active", False))
        fullscreen_ignore_appids = list(_cfg.get("fullscreen_ignore_appids", []))
        disable_mouse = bool(_cfg.get("disable_mouse", False))
        disable_parallax = bool(_cfg.get("disable_parallax", False))
        disable_particles = bool(_cfg.get("disable_particles", False))
        screen_span = bool(_cfg.get("screen_span", False))
        clamping = str(_cfg.get("clamping", "clamp"))
        render_debug = bool(_cfg.get("render_debug", False))
        render_debug_type = str(_cfg.get("render_debug_type", "full"))
        logger.info(
            "ApplySettings: fps=%d mute=%s vol=%d fullscreen_pause=%s disable_mouse=%s"
            " disable_parallax=%s disable_particles=%s screen_span=%s clamping=%s"
            " render_debug=%s",
            fps_limit, mute_audio, volume, fullscreen_pause, disable_mouse,
            disable_parallax, disable_particles, screen_span, clamping, render_debug,
        )
        binary = find_lwe_binary()
        if binary is not None and self._runner is None:
            self._runner = self._create_runner(binary)
            self._apply_all()
        if self._runner:
            self._runner.update_playback(
                fps_limit, mute_audio, fullscreen_pause,
                disable_mouse=disable_mouse,
                disable_parallax=disable_parallax,
                volume=volume,
                no_automute=no_automute,
                no_audio_processing=no_audio_processing,
                fullscreen_pause_only_active=fullscreen_pause_only_active,
                fullscreen_ignore_appids=fullscreen_ignore_appids,
                disable_particles=disable_particles,
                screen_span=screen_span,
                clamping=clamping,
                render_debug=render_debug,
                render_debug_type=render_debug_type,
                fade_transition=bool(_cfg.get("fade_transition", True)),
                fade_duration_ms=int(_cfg.get("fade_duration_ms", 400)),
                transition_mode=str(_cfg.get("transition_mode", "auto")),
                process_priority=str(_cfg.get("process_priority", "normal")),
                video_hwaccel=str(_cfg.get("video_hwaccel", "auto")),
                quality=quality.chosen(_cfg),
            )
            if binary is not None:
                self._runner.use_engine(binary)
        self._theming.settings_changed(self._main_wallpaper())
        self._check_window_state_pause()
        self._manage_plasma_desktops()
        self._update_tick_timer()
        # Re-evaluate pause conditions and schedule with updated config.
        self._check_battery_pause()
        self._check_app_rule_pause()
        self._restart_schedule_timer()

    def RestoreBackup(self, path: str) -> str:  # type: ignore[override]
        try:
            before = backup.restore(backup.read(Path(path)))
        except backup.BackupError as exc:
            logger.warning("RestoreBackup: %s", exc)
            return json.dumps({"error": str(exc)})
        except Exception as exc:
            logger.exception("RestoreBackup")
            return json.dumps({"error": f"Mural made a mistake: {exc}"})
        logger.info("Restored a backup. What was before is in %s", before)
        self._read_everything_again()
        return json.dumps({"before": str(before)})

    def _read_everything_again(self) -> None:
        """All files have changed."""
        self._playlists = PlaylistStore()
        self._playlists.load()
        self._monitor_manager.load_assignments()
        self._rules = RuleStore()
        self._rules.load()
        self._active_rules = []
        self._forget_ended()
        self.ApplySettings()
        self._check_automation()
        self._update_automation_timer()
        self._apply_all()

    # ------------------------------------------------------------------
    # Playlist D-Bus — read
    # ------------------------------------------------------------------

    def GetPlaylistStatus(self) -> str:  # type: ignore[override]
        global_interval = int(_cfg.get("playlist_interval_minutes", 0))
        return json.dumps({
            "timer_running": self._tick_timer_id is not None,
            "global_interval_minutes": global_interval,
            "playlists": [pl.status_dict() for pl in self._playlists.all()],
        })

    def GetPlaylists(self) -> str:  # type: ignore[override]
        return json.dumps([pl.to_dict() for pl in self._playlists.all()])

    # ------------------------------------------------------------------
    # Playlist D-Bus — create / delete / rename
    # ------------------------------------------------------------------

    def CreatePlaylist(self, name: str) -> str:  # type: ignore[override]
        pl = self._playlists.create(name)
        logger.info("CreatePlaylist: %r → %s", name, pl.id)
        self._update_tick_timer()
        return pl.id

    def DeletePlaylist(self, playlist_id: str) -> bool:  # type: ignore[override]
        ok = self._playlists.delete(playlist_id)
        if ok:
            self._playlist_last_tick.pop(playlist_id, None)
            self._update_tick_timer()
            logger.info("DeletePlaylist: %s", playlist_id)
        return ok

    def SetPlaylistName(self, playlist_id: str, name: str) -> bool:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if not pl:
            return False
        pl.name = name
        self._playlists.save()
        return True

    # ------------------------------------------------------------------
    # Playlist D-Bus — wallpaper list mutations
    # ------------------------------------------------------------------

    def AddToPlaylist(self, playlist_id: str, wallpaper_path: str) -> bool:  # type: ignore[override]
        return self.AddAllToPlaylist(playlist_id, [wallpaper_path]) >= 0

    def AddAllToPlaylist(self, playlist_id: str, wallpaper_paths: list[str]) -> int:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if not pl:
            return -1
        there = set(pl.wallpaper_paths)
        new = [path for path in dict.fromkeys(wallpaper_paths) if path not in there]
        if new:
            pl.wallpaper_paths += new
            pl.item_durations += [0] * len(new)  # default: use playlist interval
            if pl.smart:
                pl.smart.remember(new, wanted=True)
            self._playlists.save()
            logger.info("Added %d wallpapers to the playlist %s", len(new), pl.name)
        self._update_tick_timer()
        return len(new)

    def UpdateSmartPlaylist(  # type: ignore[override]
        self, playlist_id: str, smart: str, wallpaper_paths: list[str]
    ) -> bool:
        pl = self._playlists.get(playlist_id)
        try:
            wanted = Smart.from_dict(json.loads(smart)) if smart else None
        except ValueError:
            return False
        if pl is None or (smart and wanted is None):
            return False
        hidden = ratings.current().hides
        pl.smart = wanted
        pl.replace(path for path in wallpaper_paths if wanted is None or not hidden(path))
        self._playlists.save()
        self._update_tick_timer()
        logger.info("Playlist %s: %s, %d wallpapers", pl.name, f"smart ({wanted.typed})" if wanted else "normal",
                    len(pl.wallpaper_paths))
        return True

    def SetPlaylistJoins(self, playlist_id: str, joins: bool) -> bool:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if pl is None or pl.smart is None:
            return False
        pl.smart.joins = joins
        self._playlists.save()
        if joins:
            self.JoinNewWallpapers()
        return True

    def JoinNewWallpapers(self) -> int:  # type: ignore[override]
        waiting = [pl for pl in self._playlists.all() if pl.smart and pl.smart.joins]
        if not waiting:
            return 0
        known = ratings.current()
        there = {path for pl in waiting for path in pl.wallpaper_paths}
        found = [
            str(path) for path in wallpapers.installed(self._library_folders(known.library))
            if str(path) in there or steam.is_complete(path)
        ]
        joined = left = 0
        for pl in waiting:
            new, gone = self._joiner.update(pl, found, known)
            if new or gone:
                logger.info("Playlist %s: %d joined, %d left", pl.name, new, gone)
            joined, left = joined + new, left + gone
        if joined or left:
            self._playlists.save()
            self._update_tick_timer()
        return joined

    def _join_new(self, again: bool) -> bool:
        """New downloads join the smart playlists also while the app is closed."""
        try:
            self.JoinNewWallpapers()
        except Exception:
            logger.exception("Can't look for new wallpapers for the playlists")
        return again

    def RemoveFromPlaylist(self, playlist_id: str, index: int) -> bool:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if not pl or not (0 <= index < len(pl.wallpaper_paths)):
            return False
        removed = pl.wallpaper_paths.pop(index)
        pl._sync_durations()
        if index < len(pl.item_durations):
            pl.item_durations.pop(index)
        pl.current_index = max(0, min(pl.current_index, len(pl.wallpaper_paths) - 1))
        if pl.smart:
            pl.smart.remember([removed], wanted=False)
        self._playlists.save()
        logger.info("RemoveFromPlaylist %s: index %d (%s)", pl.name, index, Path(removed).name)
        return True

    def ReorderPlaylist(self, playlist_id: str, from_index: int, to_index: int) -> bool:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if not pl:
            return False
        n = len(pl.wallpaper_paths)
        if not (0 <= from_index < n and 0 <= to_index < n):
            return False
        item = pl.wallpaper_paths.pop(from_index)
        pl.wallpaper_paths.insert(to_index, item)
        pl._sync_durations()
        dur = pl.item_durations.pop(from_index)
        pl.item_durations.insert(to_index, dur)
        pl.current_index = 0
        self._playlists.save()
        return True

    # ------------------------------------------------------------------
    # Playlist D-Bus — monitor assignments
    # ------------------------------------------------------------------

    def AssignPlaylistToMonitor(self, playlist_id: str, monitor: str) -> bool:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if not pl:
            return False
        # Remove this monitor from any other playlist first.
        for other in self._playlists.all():
            if other.id != playlist_id and monitor in other.monitor_assignments:
                other.monitor_assignments.remove(monitor)
        if monitor not in pl.monitor_assignments:
            pl.monitor_assignments.append(monitor)
        self._playlists.save()
        self._update_tick_timer()
        logger.info("AssignPlaylistToMonitor: %s → %s", monitor, pl.name)
        return True

    def UnassignPlaylistFromMonitor(self, playlist_id: str, monitor: str) -> bool:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if not pl or monitor not in pl.monitor_assignments:
            return False
        pl.monitor_assignments.remove(monitor)
        self._playlists.save()
        self._update_tick_timer()
        logger.info("UnassignPlaylistFromMonitor: %s ← %s", monitor, pl.name)
        return True

    # ------------------------------------------------------------------
    # Playlist D-Bus — settings
    # ------------------------------------------------------------------

    def SetPlaylistShuffle(self, playlist_id: str, shuffle: bool) -> bool:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if not pl:
            return False
        pl.shuffle = shuffle
        self._playlists.save()
        return True

    def SetPlaylistInterval(self, playlist_id: str, interval_minutes: int) -> bool:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if not pl:
            return False
        pl.interval_minutes = max(0, interval_minutes)
        self._playlists.save()
        self._update_tick_timer()
        return True

    def SetPlaylistTransition(self, playlist_id: str, effect: str, milliseconds: int) -> bool:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if not pl or not transitions.is_known(effect):
            return False
        pl.transition = effect
        pl.transition_ms = transitions.limited(milliseconds)
        self._playlists.save()
        return True

    def _transition_for(self, monitor: str, path: str, able: Sequence[str]) -> dict[str, Any] | None:
        """How the wallpaper at *path* appears on *monitor*, with one of the effects in *able*."""
        effect, milliseconds, pool = transitions.in_settings(_cfg)
        for pl in self._playlists.all():
            rules = any(r.then == "playlist" and r.target == pl.id for r in self._active_rules)
            if (
                pl.transition != transitions.AS_IN_SETTINGS
                and self._playlist_went_on.get(pl.id) == path
                and (monitor in pl.monitor_assignments or rules)
            ):
                effect, milliseconds = pl.transition, pl.transition_ms
                break
        return transitions.pick(effect, milliseconds, pool, able)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _apply_all(self) -> bool:
        """Build current assignments and (re)start lwe."""
        if not self._runner:
            return False
        if self._pause_reasons:
            if not self._runner.paused:
                return False  # battery or app rule has stopped the engine
            # Standing still, but the wallpaper can still be changed.
        else:
            self._runner.resume()

        self._monitor_manager.adopt_new_monitors()
        active = self._monitor_manager.active_assignments()
        self._manage_plasma_desktops()
        if not active:
            logger.info("No active wallpaper assignments — lwe not started")
            return True

        assignments = [
            WallpaperAssignment(monitor=a.monitor_name, wallpaper=a.wallpaper, scaling=a.scaling)
            for a in active
        ]
        try:
            self._runner.start(assignments)
            self._match_colours()
            return True
        except Exception as exc:
            logger.error("Failed to start lwe: %s", exc)
            return False

    def _start_plasma_desktop(self) -> None:
        if self._detection.desktop != "plasma" or self._detection.session != "wayland":
            return
        try:
            from gi.repository import Gio  # noqa: PLC0415
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self._plasma_desktop = PlasmaDesktop(bus, RUNTIME_DIR)
            self._manage_plasma_desktops()
            self._plasma_desktop.start()
            self._plasma_windows = PlasmaWindows(bus, RUNTIME_DIR, self._on_windows_changed)
            self._plasma_windows.start()
        except Exception as exc:
            logger.warning("Plasma desktop integration unavailable: %s", exc)

    def _manage_plasma_desktops(self) -> None:
        """Show the wallpaper behind the icons on every monitor that has one."""
        if not self._plasma_desktop:
            return
        names: set[str] = set()
        # Only the control socket brings the mouse to the wallpaper, so other
        # engines stay in front of the desktop, where they get it themselves.
        if (
            self._runner
            and bool(_cfg.get("plasma_desktop_integration", True))
            and self._runner.supports_control()
        ):
            names = {a.monitor_name for a in self._monitor_manager.active_assignments()}
        self._plasma_desktop.hide_icons(
            self._can_hide_icons() and bool(_cfg.get("hide_desktop_icons", False))
        )
        self._plasma_desktop.manage(
            (m.x, m.y) for m in self._monitor_manager.monitors if m.name in names
        )

    def _on_engine_running_changed(self, running: bool) -> None:
        """Called from the runner's threads."""
        def _update() -> bool:
            # Things may have changed again before the main loop got here.
            if self._plasma_desktop:
                self._plasma_desktop.set_engine_running(
                    running and bool(self._runner and self._runner.is_running())
                )
            return False

        GLib.idle_add(_update)

    def _on_wallpaper_failed(self, monitor: str, failed: str, kept: str) -> None:
        """Called from the runner's threads. Don't try the broken one again after a reboot."""
        def _restore() -> bool:
            assignment = self._monitor_manager.get_assignment(monitor)
            self._history.forget(monitor, failed)
            if self._monitor_manager.temporary.get(monitor) == failed:
                self._release([monitor])
            elif assignment is not None and assignment.wallpaper == failed:
                self._monitor_manager.assign_wallpaper(monitor, kept)
            self._match_colours()
            return False

        GLib.idle_add(_restore)

    def _on_screens_changed(self, connected: dict[str, Any]) -> None:
        """Called from the runner's threads with the monitors the engine sees."""
        def _schedule() -> bool:
            # Several changes arrive together, and KDE needs a moment as well.
            if self._monitor_update_id is not None:
                GLib.source_remove(self._monitor_update_id)
            self._monitor_update_id = GLib.timeout_add(500, _update)
            return False

        def _update() -> bool:
            self._monitor_update_id = None
            known = {(m.name, m.x, m.y) for m in self._monitor_manager.monitors}
            now = {(name, area["x"], area["y"]) for name, area in connected.items()}
            if now and now != known:
                logger.info("Monitors changed: %s", ", ".join(sorted(connected)))
                self._monitor_manager.detect()
                self._apply_all()
            return False

        GLib.idle_add(_schedule)

    def _retry_without_monitors(self) -> bool:
        """Start again once a monitor is back.

        The engine can't run without one, for example when the PC wakes up
        before its monitors do, and is only restarted a few times.
        """
        if (
            self._runner
            and not self._pause_reasons
            and self._monitor_manager.active_assignments()
            and not self._runner.is_running()
        ):
            before = {m.name for m in self._monitor_manager.monitors}
            now = {m.name for m in self._monitor_manager.detect()}
            if now - before:
                logger.info("Monitors are back: %s", ", ".join(sorted(now - before)))
                self._apply_all()
        return True  # keep checking

    def _on_lwe_exit(self, returncode: int) -> None:
        logger.warning("lwe exited unexpectedly (returncode=%d); auto-restart handled by runner",
                       returncode)

    def _on_mpris_tick(self) -> bool:
        """Poll MPRIS every 5 seconds and update cached media info."""
        try:
            from mural.utils.mpris import get_current_media
            media = get_current_media()

            if media and media.playing:
                import json as _json
                new_json = _json.dumps({
                    "title": media.title,
                    "artist": media.artist,
                    "album": media.album,
                    "art_url": media.art_url,
                })
                new_key = f"{media.title}|{media.artist}"
            else:
                new_json = ""
                new_key = ""

            if new_key != self._last_media_key:
                old_key = self._last_media_key
                self._current_media_json = new_json
                self._last_media_key = new_key
                if new_key:
                    logger.info("MPRIS: now playing %r by %r", media.title, media.artist)  # type: ignore[union-attr]
                elif old_key:
                    logger.info("MPRIS: playback stopped")
                if media and media.playing and bool(_cfg.get("mpris_to_wallpaper", False)):
                    props = {
                        "mediametadata_title": media.title,
                        "mediametadata_artist": media.artist,
                        "mediametadata_album": media.album,
                    }
                    if self._runner:
                        self._runner.set_extra_props(props)
        except Exception as exc:
            logger.debug("MPRIS tick error: %s", exc)
        return True

    def GetNowPlaying(self) -> str:  # type: ignore[override]
        return self._current_media_json

    def GetActivities(self) -> str:  # type: ignore[override]
        """Return JSON array [{id, name}] of KDE activities, or '[]'."""
        if self._detection.desktop != "plasma":
            return "[]"
        try:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib as _GLib  # noqa: PLC0415

            conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            res = conn.call_sync(
                "org.kde.ActivityManager",
                "/ActivityManager/Activities",
                "org.kde.ActivityManager.Activities",
                "ListActivities",
                None,
                _GLib.VariantType.new("(as)"),
                Gio.DBusCallFlags.NONE,
                2000,
                None,
            )
            ids: list[str] = list(res.get_child_value(0).unpack())
            activities: list[dict] = []
            for act_id in ids:
                try:
                    name_res = conn.call_sync(
                        "org.kde.ActivityManager",
                        "/ActivityManager/Activities",
                        "org.kde.ActivityManager.Activities",
                        "ActivityName",
                        _GLib.Variant("(s)", (act_id,)),
                        _GLib.VariantType.new("(s)"),
                        Gio.DBusCallFlags.NONE,
                        2000,
                        None,
                    )
                    name = str(name_res.get_child_value(0).unpack())
                except Exception:
                    name = act_id
                activities.append({"id": act_id, "name": name})
            return json.dumps(activities)
        except Exception as exc:
            logger.debug("GetActivities error: %s", exc)
            return "[]"

    # ------------------------------------------------------------------
    # D-Bus system signal subscriptions (ScreenSaver + ActivityManager)
    # ------------------------------------------------------------------

    def _subscribe_system_signals(self) -> None:
        """Subscribe to org.freedesktop.ScreenSaver::ActiveChanged and
        (on Plasma) org.kde.ActivityManager.Activities::CurrentActivityChanged."""
        try:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio  # noqa: PLC0415

            self._gio_conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)

            self._screensaver_sub_id = self._gio_conn.signal_subscribe(
                "org.freedesktop.ScreenSaver",
                "org.freedesktop.ScreenSaver",
                "ActiveChanged",
                "/org/freedesktop/ScreenSaver",
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_screensaver_active_changed,
                None,
            )
            logger.info("Subscribed to org.freedesktop.ScreenSaver::ActiveChanged")

            if self._detection.desktop == "plasma":
                self._activity_sub_id = self._gio_conn.signal_subscribe(
                    None,
                    "org.kde.ActivityManager.Activities",
                    "CurrentActivityChanged",
                    None,
                    None,
                    Gio.DBusSignalFlags.NONE,
                    self._on_activity_changed,
                    None,
                )
                logger.info("Subscribed to ActivityManager::CurrentActivityChanged")

            try:
                self._system_conn = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
                self._sleep_sub_id = self._system_conn.signal_subscribe(
                    "org.freedesktop.login1",
                    "org.freedesktop.login1.Manager",
                    "PrepareForSleep",
                    "/org/freedesktop/login1",
                    None,
                    Gio.DBusSignalFlags.NONE,
                    self._on_prepare_for_sleep,
                    None,
                )
                logger.info("Subscribed to login1::PrepareForSleep")
            except Exception as exc:
                logger.debug("PrepareForSleep subscription failed: %s", exc)
        except Exception as exc:
            logger.debug("_subscribe_system_signals failed: %s", exc)

    def _unsubscribe_system_signals(self) -> None:
        try:
            if self._gio_conn is not None:
                if self._screensaver_sub_id is not None:
                    self._gio_conn.signal_unsubscribe(self._screensaver_sub_id)
                    self._screensaver_sub_id = None
                if self._activity_sub_id is not None:
                    self._gio_conn.signal_unsubscribe(self._activity_sub_id)
                    self._activity_sub_id = None
            if self._system_conn is not None and self._sleep_sub_id is not None:
                self._system_conn.signal_unsubscribe(self._sleep_sub_id)
                self._sleep_sub_id = None
        except Exception as exc:
            logger.debug("_unsubscribe_system_signals: %s", exc)

    def _on_screensaver_active_changed(
        self, connection, sender, object_path, interface_name, signal_name, parameters, user_data
    ) -> None:
        try:
            active = bool(parameters.get_child_value(0).unpack())
        except Exception:
            return
        if active and bool(_cfg.get("auto_sddm_update", False)):
            threading.Thread(target=self._update_login_picture, daemon=True, name="login-picture").start()

    def _update_login_picture(self) -> None:
        """Take a new picture for the login screen, if it shows one from Mural. Never asks for a password."""
        try:
            screen = login_screen.detect()
            wallpaper = self._main_wallpaper()
            if not self._runner or not wallpaper or not login_screen.in_use(screen):
                return
            primary = self._monitor_manager.primary_monitor()
            size = (primary.width, primary.height) if primary and primary.width else (1920, 1080)
            assets = self._discovery.assets_path
            picture = login_screen.picture_of(wallpaper, str(self._runner.binary), str(assets) if assets else None, size)
            if login_screen.update_picture(picture, screen):
                logger.info("The login screen has a new picture")
        except Exception as exc:
            logger.warning("The login screen has no new picture: %s", exc)

    def _on_activity_changed(
        self, connection, sender, object_path, interface_name, signal_name, parameters, user_data
    ) -> None:
        try:
            new_id = str(parameters.get_child_value(0).unpack())
        except Exception:
            return
        if not bool(_cfg.get("activity_sync_enabled", False)):
            return
        logger.info("KDE activity changed → %s", new_id)
        self._apply_activity_wallpaper(new_id)

    def _apply_activity_wallpaper(self, activity_id: str) -> None:
        """Switch wallpaper to the one assigned to *activity_id* in config."""
        _cfg.load()
        wallpapers: dict = dict(_cfg.get("activity_wallpapers", {}))
        path = wallpapers.get(activity_id, "")
        if not path or not Path(path).exists() or ratings.current().hides(path):
            logger.debug("Activity %s: no wallpaper configured, file missing or hidden", activity_id)
            return
        monitors = self.GetMonitors()
        for monitor in monitors:
            self._monitor_manager.assign_wallpaper(monitor, path)
        if monitors:
            self._apply_all()
            logger.info("Activity %s: applied %s", activity_id, Path(path).name)

    # ------------------------------------------------------------------
    # Power / app-rule pause management
    # ------------------------------------------------------------------

    def _on_prepare_for_sleep(
        self, connection, sender, path, iface, signal, params, user_data
    ) -> None:
        try:
            going_to_sleep = bool(params.get_child_value(0).unpack())
        except Exception:
            return
        on_sleep = str(_cfg.get("on_display_sleep", "stop"))
        if going_to_sleep:
            if on_sleep == "stop":
                self._pause_reasons.add("sleep")
                if self._runner:
                    self._runner.stop()
                    logger.info("Display sleep: stopped lwe to free memory")
        else:
            if "sleep" in self._pause_reasons:
                self._pause_reasons.discard("sleep")
                if not self._pause_reasons:
                    self._apply_all()
                    logger.info("Display wake: resumed lwe")

    def _detect_window_state(self) -> tuple[bool, bool]:
        """Return (is_focused, is_maximized).

        KWin tells it on Plasma, xdotool on X11. (False, False) when neither
        is available.
        """
        if self._plasma_windows:
            return self._windows.focused, self._windows.maximized

        import subprocess as _sp
        is_focused = False
        is_maximized = False
        try:
            r = _sp.run(["xdotool", "getactivewindow"], capture_output=True, timeout=1)
            is_focused = r.returncode == 0 and bool(r.stdout.strip())
        except (FileNotFoundError, _sp.TimeoutExpired):
            pass

        # Maximized: check _NET_WM_STATE via xprop + xdotool
        try:
            r = _sp.run(
                ["bash", "-c",
                 "xprop -id $(xdotool getactivewindow) _NET_WM_STATE 2>/dev/null"],
                capture_output=True, timeout=2,
            )
            if r.returncode == 0:
                state = r.stdout.decode()
                if "_NET_WM_STATE_MAXIMIZED_VERT" in state and "_NET_WM_STATE_MAXIMIZED_HORZ" in state:
                    is_maximized = True
        except (FileNotFoundError, _sp.TimeoutExpired):
            pass

        return is_focused, is_maximized

    def _check_window_state_pause(self) -> None:
        """Pause or go on depending on what windows there are."""
        on_focused = str(_cfg.get("on_app_focused", "keep"))
        on_maximized = str(_cfg.get("on_app_maximized", "keep"))
        focused = maximized = False
        if on_focused != "keep" or on_maximized != "keep":
            try:
                focused, maximized = self._detect_window_state()
            except Exception as exc:
                logger.debug("_detect_window_state error: %s", exc)
                return
        self._set_pause("focus", focused and on_focused != "keep", on_focused)
        self._set_pause("maximize", maximized and on_maximized != "keep", on_maximized)

        # Elsewhere the engine looks for fullscreen windows itself.
        on_fullscreen = str(_cfg.get("on_app_fullscreen", "pause"))
        self._set_pause("fullscreen", self._fullscreen_app() is not None and on_fullscreen != "keep", on_fullscreen)

    def _fullscreen_app(self) -> str | None:
        """The fullscreen app the wallpapers pause for. Only Plasma tells it."""
        return self._windows.fullscreen_app(
            bool(_cfg.get("fullscreen_pause_only_active", False)),
            [
                name for app in _cfg.get("fullscreen_ignore_appids", [])
                for name in (str(app), f"steam_app_{app}")
            ],
        )

    def _set_pause(self, reason: str, wanted: bool, how: str) -> None:
        """Add or remove one reason for the wallpapers to stand still."""
        if wanted == (reason in self._pause_reasons):
            return
        logger.info("Pause because of %s: %s", reason, how if wanted else "over")
        if wanted:
            self._pause_reasons.add(reason)
            self._stand_still(how)
        else:
            self._pause_reasons.discard(reason)
            if not self._pause_reasons:
                self._apply_all()

    def _on_windows_changed(self, windows: Windows) -> None:
        self._windows = windows
        self._check_window_state_pause()

    def _stand_still(self, how: str) -> None:
        """Pause the wallpapers, or stop the engine if *how* is ``"stop"``."""
        # Also if nothing runs yet: an engine may be about to start.
        if self._runner:
            if how == "stop":
                self._runner.stop()
            else:
                self._runner.pause()

    def _check_battery_pause(self, initial: bool = False) -> None:
        """Detect battery state and add/remove "battery" from _pause_reasons."""
        import psutil
        battery = psutil.sensors_battery()
        on_battery = battery is not None and not battery.power_plugged
        if on_battery == self._battery_on:
            return  # no transition
        self._battery_on = on_battery
        if on_battery and bool(_cfg.get("pause_on_battery", True)):
            self._pause_reasons.add("battery")
            if not initial:
                logger.info("Battery: pausing lwe")
                self._stand_still("pause")
        else:
            self._pause_reasons.discard("battery")
            if not initial:
                logger.info("Battery: resuming lwe")
                self._apply_all()

    def _check_app_rule_pause(self, initial: bool = False) -> None:
        """Check running processes against pause_app_list; update _pause_reasons."""
        import psutil
        app_list = [
            a.lower().strip()
            for a in _cfg.get("pause_app_list", [])
            if a.strip()
        ]
        if not app_list:
            was = "app" in self._pause_reasons
            self._app_pause_name = ""
            self._pause_reasons.discard("app")
            if was and not initial:
                logger.info("AppRule: resuming (no rules configured)")
                self._apply_all()
            return

        found: str | None = None
        for proc in psutil.process_iter(["name"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name in app_list:
                    found = proc.info.get("name") or name
                    break
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        if found:
            if "app" not in self._pause_reasons:
                self._app_pause_name = found
                self._pause_reasons.add("app")
                if not initial:
                    logger.info("AppRule: pausing for %s", found)
                    self._stand_still("pause")
        else:
            was = "app" in self._pause_reasons
            self._app_pause_name = ""
            self._pause_reasons.discard("app")
            if was and not initial:
                logger.info("AppRule: resuming")
                self._apply_all()

    def _on_battery_tick(self) -> bool:
        self._check_battery_pause()
        self._check_vram_pause()
        return True

    def _check_vram_pause(self) -> None:
        """Stop the wallpapers while graphics memory is low, if that is wanted."""
        if not bool(_cfg.get("pause_on_vram_exhausted", False)):
            self._set_pause("vram", False, "stop")
            return
        memory = get_gpu_memory()
        if memory is None:
            return
        needed = int(_cfg.get("vram_threshold_mb", 256))
        if "vram" not in self._pause_reasons:
            self._vram_at_stop, self._vram_freed = memory.free_mb, None
            self._set_pause("vram", memory.free_mb < needed, "stop")
            return
        if self._vram_freed is None:
            self._vram_freed = max(0, memory.free_mb - self._vram_at_stop)
        # Without counting what the wallpapers gave back, or they would come and go forever.
        self._set_pause("vram", memory.free_mb - self._vram_freed < needed, "stop")

    def _on_app_rule_tick(self) -> bool:
        self._check_app_rule_pause()
        self._check_window_state_pause()
        return True

    # ------------------------------------------------------------------
    # New D-Bus methods — power / app-rule / per-item duration
    # ------------------------------------------------------------------

    def GetPowerStatus(self) -> str:  # type: ignore[override]
        import psutil
        battery = psutil.sensors_battery()
        if battery is None:
            return "unknown"
        return "battery" if not battery.power_plugged else "ac"

    def GetAppRuleStatus(self) -> str:  # type: ignore[override]
        if self._app_pause_name:
            return f"paused:{self._app_pause_name}"
        return "running"

    def SetItemDuration(self, playlist_id: str, index: int, minutes: int) -> bool:  # type: ignore[override]
        pl = self._playlists.get(playlist_id)
        if not pl or not (0 <= index < len(pl.wallpaper_paths)):
            return False
        pl._sync_durations()
        pl.item_durations[index] = max(0, minutes)
        self._playlists.save()
        return True

    def GetScheduleStatus(self) -> str:  # type: ignore[override]
        return self._schedule_last_slot or "none"

    # ------------------------------------------------------------------
    # Time-of-day schedule
    # ------------------------------------------------------------------

    def _start_schedule_timer(self) -> None:
        """Start the 60-second schedule timer if scheduling is configured and enabled."""
        if not bool(_cfg.get("time_schedule_enabled", False)):
            return
        schedule = _cfg.get("time_schedule", [])
        if not any(e.get("path") for e in schedule if isinstance(e, dict)):
            return
        # Immediately apply whichever slot should be active right now.
        self._check_schedule_now(initial=True)
        if self._schedule_timer_id is None:
            self._schedule_timer_id = GLib.timeout_add_seconds(60, self._on_schedule_tick)
            logger.info("Schedule timer started")

    def _stop_schedule_timer(self) -> None:
        if self._schedule_timer_id is not None:
            GLib.source_remove(self._schedule_timer_id)
            self._schedule_timer_id = None
            logger.info("Schedule timer stopped")

    def _restart_schedule_timer(self) -> None:
        self._stop_schedule_timer()
        self._schedule_last_slot = ""  # reset so the slot re-fires on next start
        self._start_schedule_timer()

    def _on_schedule_tick(self) -> bool:
        self._check_schedule_now(initial=False)
        return True  # keep timer alive

    def _check_schedule_now(self, initial: bool = False) -> None:
        """Determine the currently active time slot and apply it if it changed."""
        if not bool(_cfg.get("time_schedule_enabled", False)):
            return
        schedule = _cfg.get("time_schedule", [])
        if not schedule:
            return

        now = datetime.datetime.now()
        current_minutes = now.hour * 60 + now.minute

        # Find the slot with the latest start time that has already passed today.
        active_entry: dict | None = None
        best_minutes = -1
        for entry in schedule:
            if not isinstance(entry, dict) or not entry.get("path"):
                continue
            try:
                h, m = map(int, entry.get("time", "00:00").split(":"))
            except (ValueError, AttributeError):
                continue
            slot_minutes = h * 60 + m
            if slot_minutes <= current_minutes and slot_minutes > best_minutes:
                best_minutes = slot_minutes
                active_entry = entry

        # Day wraparound: no slot has fired yet today — use the latest slot from "yesterday".
        if active_entry is None:
            best_minutes = -1
            for entry in schedule:
                if not isinstance(entry, dict) or not entry.get("path"):
                    continue
                try:
                    h, m = map(int, entry.get("time", "00:00").split(":"))
                except (ValueError, AttributeError):
                    continue
                slot_minutes = h * 60 + m
                if slot_minutes > best_minutes:
                    best_minutes = slot_minutes
                    active_entry = entry

        if active_entry is None:
            return

        slot_name = active_entry.get("slot", "")
        path = active_entry.get("path", "")

        # Don't re-fire the same slot every tick.
        if slot_name == self._schedule_last_slot and not initial:
            return

        self._schedule_last_slot = slot_name
        if path and Path(path).exists() and not ratings.current().hides(path):
            monitors = self.GetMonitors()
            for monitor in monitors:
                self._monitor_manager.assign_wallpaper(monitor, path)
                logger.info(
                    "Schedule slot %r → %s on %s",
                    slot_name, Path(path).name, monitor,
                )
            if monitors:
                self._apply_all()

    # ------------------------------------------------------------------
    # Automation
    # ------------------------------------------------------------------

    def _init_automation(self) -> None:
        self._rules = RuleStore()
        self._watch = Watch()
        self._active_rules: list[Rule] = []
        # Rule and monitor where somebody chose something else meanwhile.
        self._released: set[tuple[str, str]] = set()
        self._rule_playlist: dict[str, str] = {}  # rule → what its playlist shows
        self._login_pending = False
        self._automation_timer_id: int | None = None

    def GetRules(self) -> str:  # type: ignore[override]
        return json.dumps([rule.to_json() for rule in self._rules.rules])

    def SetRules(self, rules: str) -> bool:  # type: ignore[override]
        try:
            ok = self._rules.replace(json.loads(rules))
        except ValueError:
            ok = False
        if not ok:
            logger.warning("SetRules: refused")
            return False
        # A changed rule starts afresh.
        self._active_rules = [rule for rule in self._active_rules if rule in self._rules.rules]
        self._forget_ended()
        self._check_automation()
        self._update_automation_timer()
        return True

    def GetActiveRules(self) -> list[str]:  # type: ignore[override]
        return [rule.id for rule in self._active_rules]

    def _update_automation_timer(self) -> None:
        wanted = any(rule.enabled for rule in self._rules.rules)
        if wanted and self._automation_timer_id is None:
            self._automation_timer_id = GLib.timeout_add_seconds(
                _AUTOMATION_SECONDS, self._on_automation_tick
            )
        elif not wanted and self._automation_timer_id is not None:
            GLib.source_remove(self._automation_timer_id)
            self._automation_timer_id = None

    def _on_automation_tick(self) -> bool:
        try:
            self._check_automation()
        except Exception:
            logger.exception("Automation failed")
        return True  # keep checking

    def _check_automation(self, initial: bool = False) -> None:
        """Do what the rules say now. With *initial*, the engine isn't started yet."""
        monitors = self.GetMonitors()
        if not monitors:
            return  # asked again later
        before = {m: self._shown_on(m) for m in monitors}
        self._do_once()

        wanted = {rule.when for rule in self._rules.rules if rule.enabled}
        active = self._watch.holding(
            self._rules.rules,
            automation.running_apps() if "app" in wanted else (),
            automation.playing_apps() if "audio" in wanted else (),
            time.monotonic(),
        )
        if active != self._active_rules:
            for rule in active:
                if rule not in self._active_rules:
                    logger.info("Rule begins: %s %s → %s", rule.when, rule.app, rule.then)
            for rule in self._active_rules:
                if rule not in active:
                    logger.info("Rule is over: %s %s → %s", rule.when, rule.app, rule.then)
            self._active_rules = active
            self._forget_ended()
            self._update_tick_timer()
        self._show_active_rules()

        changed = [m for m in monitors if self._shown_on(m) != before[m]]
        if changed and not initial:
            self._apply_and_match(self._shown_on(changed[0]), changed)
        pause = any(rule.then == "pause" for rule in active)
        if not initial:
            self._set_pause("rule", pause, "pause")
        elif pause:
            self._pause_reasons.add("rule")

    def _forget_ended(self) -> None:
        ids = {rule.id for rule in self._active_rules}
        self._released = {pair for pair in self._released if pair[0] in ids}
        self._rule_playlist = {k: v for k, v in self._rule_playlist.items() if k in ids}

    def _show_active_rules(self) -> None:
        """Show what the active rules want instead of the saved wallpapers."""
        shown: dict[str, str] = {}
        taken: set[str] = set()
        hidden = ratings.current().hides
        for rule in self._active_rules:
            if rule.then == "pause":
                continue
            for monitor, path in self._wanted_by(rule).items():
                if monitor in taken or not Path(path).exists() or hidden(path):
                    continue
                taken.add(monitor)
                if (rule.id, monitor) not in self._released:
                    shown[monitor] = path
        self._monitor_manager.show_temporarily(shown)

    def _wanted_by(self, rule: Rule) -> dict[str, str]:
        """Which wallpaper *rule* wants on which monitor."""
        if rule.then == "profile":
            profile = self._profile_store.get(rule.target)
            return dict(profile.assignments) if profile else {}
        path = rule.target
        if rule.then == "playlist":
            if rule.id not in self._rule_playlist:
                self._rule_playlist[rule.id] = self._begin_playlist(rule.target)
            path = self._rule_playlist[rule.id]
        return {m: path for m in rule.monitors or self.GetMonitors()} if path else {}

    def _begin_playlist(self, playlist_id: str) -> str:
        """The wallpaper a playlist shows at first; its time starts now."""
        playlist = self._playlists.get(playlist_id)
        path = playlist.current_wallpaper(ratings.current().hides) if playlist else None
        if not path:
            logger.warning("Automation: playlist %s is gone, empty or hidden", playlist_id)
            return ""
        self._playlist_last_tick[playlist_id] = time.time()
        return path

    def _do_once(self) -> None:
        """Do what is due at login or on this day of the week."""
        today = datetime.date.today()
        due = self._rules.for_login() if self._login_pending else []
        self._login_pending = False
        for_today = self._rules.for_today(today)
        due = [rule for rule in self._rules.rules if rule in due or rule in for_today]
        # The first in the list counts most, so it comes last.
        for rule in reversed(due):
            logger.info("Rule for %s → %s", rule.when, rule.then)
            hidden = ratings.current().hides
            wanted = {m: p for m, p in self._wanted_by(rule).items() if Path(p).exists() and not hidden(p)}
            # Another playlist would soon change it again.
            for playlist in self._playlists.all():
                playlist.monitor_assignments = [
                    m for m in playlist.monitor_assignments if m not in wanted
                ]
            playlist = self._playlists.get(rule.target) if rule.then == "playlist" else None
            if playlist:
                playlist.monitor_assignments += list(wanted)
            self._playlists.save()
            self._rule_playlist.pop(rule.id, None)
            for monitor, path in wanted.items():
                self._monitor_manager.assign_wallpaper(monitor, path)
                self._monitor_manager.assign_scaling(monitor, options.scaling(path, monitor))
        if for_today:
            self._rules.set_done(for_today, today)
        if due:
            self._update_tick_timer()

    def _release(self, monitors: Iterable[str]) -> None:
        """Somebody chose a wallpaper: that counts more than the rules that hold now."""
        self._pause_reasons.discard("stopped")
        monitors = set(monitors)
        self._released |= {(rule.id, m) for rule in self._active_rules for m in monitors}
        self._monitor_manager.show_temporarily(
            {m: p for m, p in self._monitor_manager.temporary.items() if m not in monitors}
        )

    # ------------------------------------------------------------------
    # Playlist tick timer
    # ------------------------------------------------------------------

    def _timer_needed(self) -> bool:
        """Return True if the tick timer should be running."""
        global_interval = int(_cfg.get("playlist_interval_minutes", 0))
        if global_interval > 0:
            return True
        for pl in self._playlists.all():
            used = pl.monitor_assignments or any(r.target == pl.id for r in self._active_rules)
            if pl.interval_minutes > 0 and used and pl.wallpaper_paths:
                return True
        return False

    def _update_tick_timer(self) -> None:
        """Start or stop the 60-second tick timer based on current state."""
        needed = self._timer_needed()
        if needed and self._tick_timer_id is None:
            self._tick_timer_id = GLib.timeout_add_seconds(60, self._on_playlist_tick)
            logger.info("Playlist tick timer started (60s granularity)")
        elif not needed and self._tick_timer_id is not None:
            self._stop_tick_timer()

    def _stop_tick_timer(self) -> None:
        if self._tick_timer_id is not None:
            GLib.source_remove(self._tick_timer_id)
            self._tick_timer_id = None
            logger.info("Playlist tick timer stopped")

    def _on_playlist_tick(self) -> bool:
        """60-second callback: advance playlists whose interval has elapsed."""
        now = time.time()
        global_interval = int(_cfg.get("playlist_interval_minutes", 0))
        applied_any = False

        for pl in self._playlists.all():
            rules = [r for r in self._active_rules if r.then == "playlist" and r.target == pl.id]
            if not (pl.monitor_assignments or rules) or not pl.wallpaper_paths:
                continue

            effective_minutes = pl.interval_minutes or global_interval
            if effective_minutes <= 0:
                continue

            last = self._playlist_last_tick.get(pl.id, 0.0)
            next_dur = self._playlist_next_interval.get(pl.id, effective_minutes)
            if now - last < next_dur * 60:
                continue

            # Time to advance this playlist.
            wp_path, item_dur = pl.next_item(ratings.current().hides)
            if wp_path is None:
                logger.warning("Playlist %r: no wallpaper that exists and isn't hidden", pl.name)
                continue

            self._playlist_last_tick[pl.id] = now
            # Record effective duration for next tick interval.
            eff_next = item_dur if item_dur > 0 else effective_minutes
            self._playlist_next_interval[pl.id] = eff_next
            self._playlist_went_on[pl.id] = wp_path
            self._playlists.save()

            for monitor in pl.monitor_assignments:
                self._monitor_manager.assign_wallpaper(monitor, wp_path)
                logger.info("Playlist %r → %s: %s", pl.name, monitor, Path(wp_path).name)
            self._rule_playlist.update({rule.id: wp_path for rule in rules})
            self._show_active_rules()

            applied_any = True

        if applied_any:
            self._apply_all()

        return True  # keep the GLib timer alive

    # ------------------------------------------------------------------
    # Monitor profile D-Bus methods
    # ------------------------------------------------------------------

    def GetProfiles(self) -> str:  # type: ignore[override]
        return json.dumps([
            {
                "id": p.id,
                "name": p.name,
                "assignments": p.assignments,
                "scaling": p.scaling,
                "created_at": p.created_at,
            }
            for p in self._profile_store.all()
        ])

    def SaveProfile(self, name: str) -> str:  # type: ignore[override]
        assignments = {
            a.monitor_name: a.wallpaper
            for a in self._monitor_manager.active_assignments()
        }
        scaling = {
            a.monitor_name: a.scaling
            for a in self._monitor_manager.active_assignments()
        }
        profile = self._profile_store.create(name, assignments, scaling)
        logger.info("SaveProfile: %r → %s", name, profile.id)
        return profile.id

    def LoadProfile(self, profile_id: str) -> bool:  # type: ignore[override]
        profile = self._profile_store.get(profile_id)
        if not profile:
            logger.warning("LoadProfile: profile %s not found", profile_id[:8])
            return False
        self._release(profile.assignments)
        for monitor, path in profile.assignments.items():
            if Path(path).exists():
                self._monitor_manager.assign_wallpaper(monitor, path)
                self._choose_scaling(monitor, path, profile.scaling.get(monitor, "default"))
        self._apply_all()
        logger.info("LoadProfile: loaded %r (%s)", profile.name, profile_id[:8])
        return True

    def DeleteProfile(self, profile_id: str) -> bool:  # type: ignore[override]
        ok = self._profile_store.delete(profile_id)
        if ok:
            logger.info("DeleteProfile: %s", profile_id[:8])
        return ok

    def RenameProfile(self, profile_id: str, new_name: str) -> bool:  # type: ignore[override]
        profile = self._profile_store.get(profile_id)
        if not profile:
            return False
        profile.name = new_name
        self._profile_store.save(self._profile_store.all())
        logger.info("RenameProfile: %s → %r", profile_id[:8], new_name)
        return True

    def _library_folders(self, library: LibraryState) -> list[Path]:
        """Where wallpapers are: Steam's Workshop, downloads and added folders."""
        return [*steam.workshop_folders(), DOWNLOAD_DIR, *extra_folders(library)]


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Bus registration and main loop
# ---------------------------------------------------------------------------

def _register_signal_handlers(loop: GLib.MainLoop, service: MuralCoreService) -> None:
    def _handle_signal(sig: int, _frame: Any) -> None:
        logger.info("Received signal %d — shutting down", sig)
        service.shutdown()
        loop.quit()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)


def run_service(debug: bool = False) -> int:
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger.info("Mural Core Service starting (debug=%s)", debug)

    detection = detect()
    discovery = discover()

    if not discovery.binary_found:
        logger.error("linux-wallpaperengine is not installed — service will start but cannot render wallpapers.")

    loop = GLib.MainLoop()
    service = MuralCoreService(detection=detection, discovery=discovery, loop=loop)

    try:
        bus = SessionMessageBus()
        bus.publish_object(DBUS_OBJECT_PATH, service)
        bus.register_service(DBUS_SERVICE_NAME)
        logger.info("D-Bus service registered: name=%s path=%s", DBUS_SERVICE_NAME, DBUS_OBJECT_PATH)
    except DBusError as exc:
        logger.error("Failed to register D-Bus service: %s", exc)
        return 1

    _register_signal_handlers(loop, service)
    service.initialise()

    logger.info("Mural Core Service ready — entering main loop")
    try:
        loop.run()
    except KeyboardInterrupt:
        service.shutdown()

    logger.info("Mural Core Service stopped")
    return 0


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="mural-core",
        description="Mural Core animated wallpaper session service",
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug-level logging")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    sys.exit(run_service(debug=args.debug))


if __name__ == "__main__":
    main()
