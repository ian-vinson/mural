# mural/adapters/plasma_desktop.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Puts the engine's wallpaper behind Plasma's desktop icons (Wayland).

The engine and Plasma's desktop are both in KWin's lowest layer, where the one
in front hides the other. Two things fix that:

* Our Plasma wallpaper plugin makes the desktop transparent.
* A small KWin script keeps the desktop in front of the engine.

Desktops go back to their previous wallpaper plugin when Mural stops managing
their monitor. All calls are synchronous but cheap, and failures are only
logged: the wallpaper itself never depends on this.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)

PLUGIN_ID = "com.mural.wallpaper"
_MIN_PLUGIN_VERSION = (0, 2)

# Owned while the engine is drawing. The plugin watches it.
ENGINE_BUS_NAME = "com.mural.Engine"

_KWIN_SCRIPT_NAME = "mural-desktop-order"
_TIMEOUT_MS = 5000

_KWIN_SCRIPT = """
function isEngine(w) {
    return w.resourceClass == "linux-wallpaperengine" && w.layer === 0;
}
function keepDesktopInFront() {
    // A copy, because raising a window changes the original
    const order = [...workspace.stackingOrder];
    const engineAt = {};
    for (let i = 0; i < order.length; ++i) {
        if (isEngine(order[i]) && order[i].output)
            engineAt[order[i].output.name] = i;
    }
    // Only when it's really behind: raising changes the order again.
    for (let i = 0; i < order.length; ++i) {
        const w = order[i];
        if (w.desktopWindow && w.output && engineAt[w.output.name] > i)
            workspace.raiseWindow(w);
    }
}
workspace.windowAdded.connect(keepDesktopInFront);
workspace.windowActivated.connect(keepDesktopInFront);
keepDesktopInFront();
"""

# Undoes the above when the desktop is opaque again.
_KWIN_RELEASE_SCRIPT = """
function raiseEngine(w) {
    if (w.resourceClass == "linux-wallpaperengine" && w.layer === 0)
        workspace.raiseWindow(w);
}
workspace.windowAdded.connect(raiseEngine);
[...workspace.stackingOrder].forEach(raiseEngine);
"""

# %s: list of [x, y], the top left corner of every monitor Mural manages.
_PLASMA_SCRIPT = """
const managed = %s;
const id = "com.mural.wallpaper";
for (const d of desktops()) {
    if (d.screen < 0)
        continue;
    const g = screenGeometry(d.screen);
    const wanted = managed.some(m => m[0] === g.x && m[1] === g.y);
    if (wanted && d.wallpaperPlugin !== id) {
        const previous = d.wallpaperPlugin;
        d.currentConfigGroup = ["Wallpaper", previous, "General"];
        const image = previous === "org.kde.image" ? String(d.readConfig("Image", "")) : "";
        d.currentConfigGroup = ["Wallpaper", id, "General"];
        d.writeConfig("PreviousPlugin", previous);
        d.writeConfig("FallbackImage", image);
        d.wallpaperPlugin = id;
        print("+" + d.screen);
    } else if (!wanted && d.wallpaperPlugin === id) {
        d.currentConfigGroup = ["Wallpaper", id, "General"];
        d.wallpaperPlugin = String(d.readConfig("PreviousPlugin", "")) || "org.kde.image";
        print("-" + d.screen);
    }
}
"""


def plugin_installed() -> bool:
    """Whether a version of the plugin that can be transparent is installed."""
    data_home = Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser()
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    for base in (data_home, *map(Path, data_dirs)):
        metadata = base / "plasma/wallpapers" / PLUGIN_ID / "metadata.json"
        try:
            version = json.loads(metadata.read_text(encoding="utf-8"))["KPlugin"]["Version"]
            # Plasma uses the first one it finds, so only that one counts.
            return tuple(int(part) for part in version.split(".")[:2]) >= _MIN_PLUGIN_VERSION
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError):
            return False
    return False


def plasma_script(corners: Iterable[tuple[int, int]]) -> str:
    """Return the script that makes Mural own exactly the given monitors."""
    return _PLASMA_SCRIPT % json.dumps([list(corner) for corner in corners])


class PlasmaDesktop:
    """Applies the integration, and reapplies it when Plasma or KWin restarts."""

    def __init__(self, connection: Any, script_dir: Path) -> None:
        self._bus = connection
        self._script_file = script_dir / f"{_KWIN_SCRIPT_NAME}.js"
        self._corners: list[tuple[int, int]] | None = None
        self._watches: list[int] = []
        self._owns_engine_name = False
        self._desktop_in_front = False

    def start(self) -> None:
        """Begin watching Plasma and KWin; both may start after Mural."""
        from gi.repository import Gio  # noqa: PLC0415

        def _watch(name: str, appeared: Callable[[], None]) -> None:
            self._watches.append(Gio.bus_watch_name_on_connection(
                self._bus, name, Gio.BusNameWatcherFlags.NONE,
                lambda *_: appeared(), None,
            ))

        _watch("org.kde.plasmashell", self._apply_plugin)
        _watch("org.kde.KWin", self._load_kwin_script)

    def stop(self) -> None:
        """Stop watching. The desktop stays ours and shows the fallback picture."""
        from gi.repository import Gio  # noqa: PLC0415

        for watch in self._watches:
            Gio.bus_unwatch_name(watch)
        self._watches.clear()
        self.set_engine_running(False)
        self._unload_kwin_script()

    def manage(self, corners: Iterable[tuple[int, int]]) -> None:
        """Take over the monitors at *corners* and give back all others."""
        wanted = sorted(corners)
        if wanted != self._corners:
            self._corners = wanted
            self._apply_plugin()
            self._load_kwin_script()

    def set_engine_running(self, running: bool) -> None:
        """Tell the plugin whether there's a wallpaper to look through to."""
        if running == self._owns_engine_name:
            return
        try:
            if running:
                self._call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                           "org.freedesktop.DBus", "RequestName", "(su)", (ENGINE_BUS_NAME, 4))
            else:
                self._call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                           "org.freedesktop.DBus", "ReleaseName", "(s)", (ENGINE_BUS_NAME,))
            self._owns_engine_name = running
        except Exception as exc:
            logger.warning("[plasma] Could not update %s: %s", ENGINE_BUS_NAME, exc)

    # ------------------------------------------------------------------

    def _apply_plugin(self) -> None:
        if self._corners is None:
            return
        if self._corners and not plugin_installed():
            logger.warning(
                "[plasma] The Mural wallpaper plugin is missing or too old: "
                "desktop icons and right-click won't work with a wallpaper running"
            )
            return
        try:
            changed = self._call(
                "org.kde.plasmashell", "/PlasmaShell", "org.kde.PlasmaShell",
                "evaluateScript", "(s)", (plasma_script(self._corners),),
            )
            if changed and changed[0].strip():
                logger.info("[plasma] Desktops changed: %s", changed[0].split())
        except Exception as exc:
            logger.info("[plasma] Plasma isn't ready for the desktop plugin: %s", exc)

    def _load_kwin_script(self) -> None:
        if self._corners and plugin_installed():
            if self._run_kwin_script(_KWIN_SCRIPT):
                self._desktop_in_front = True
                logger.info("[plasma] Keeping the desktop in front of the wallpaper")
        elif self._desktop_in_front:
            # Without the transparent plugin the desktop would hide the wallpaper.
            # Stays loaded, because KWin may run it only after this returns.
            self._run_kwin_script(_KWIN_RELEASE_SCRIPT)
            self._desktop_in_front = False

    def _run_kwin_script(self, source: str) -> bool:
        """Run *source* in KWin instead of the script that's loaded now."""
        try:
            self._script_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._script_file.write_text(source, encoding="utf-8")
            self._unload_kwin_script()
            script_id = self._kwin("loadScript", "(ss)", (str(self._script_file), _KWIN_SCRIPT_NAME))[0]
            self._call("org.kde.KWin", f"/Scripting/Script{script_id}", "org.kde.kwin.Script", "run")
            return True
        except Exception as exc:
            logger.warning("[plasma] Could not run the KWin script: %s", exc)
            return False

    def _unload_kwin_script(self) -> None:
        try:
            self._kwin("unloadScript", "(s)", (_KWIN_SCRIPT_NAME,))
        except Exception as exc:
            logger.debug("[plasma] Could not unload the KWin script: %s", exc)

    def _kwin(self, method: str, signature: str, args: tuple) -> tuple:
        return self._call("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", method, signature, args)

    def _call(
        self, name: str, path: str, interface: str, method: str,
        signature: str = "", args: tuple = (),
    ) -> tuple:
        from gi.repository import Gio, GLib  # noqa: PLC0415

        reply = self._bus.call_sync(
            name, path, interface, method,
            GLib.Variant(signature, args) if signature else None,
            None, Gio.DBusCallFlags.NO_AUTO_START, _TIMEOUT_MS, None,
        )
        return reply.unpack()
