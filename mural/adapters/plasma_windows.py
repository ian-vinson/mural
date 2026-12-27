# mural/adapters/plasma_windows.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Tells whether a window is fullscreen, maximized or in use on Plasma.

KWin doesn't offer the protocol the engine uses for this on other desktops.
A small KWin script reports it instead, only when something changes.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mural.adapters.kwin import KWinScript

logger = logging.getLogger(__name__)

_PATH = "/com/mural/Windows"
_INTERFACE = "com.mural.Windows"
_XML = f"""
<node><interface name="{_INTERFACE}">
  <method name="Changed"><arg type="s" direction="in"/></method>
</interface></node>
"""

# %s: the bus name to report to.
_SCRIPT = """
const target = "%s";
const own = ["linux-wallpaperengine", "mural"];
let last = "";
function shown(w) {
    return (w.normalWindow || w.dialog) && !w.minimized && !own.includes(String(w.resourceClass))
        && (w.desktops.length === 0 || w.desktops.some(d => d.id === workspace.currentDesktop.id))
        && (w.activities.length === 0 || w.activities.includes(workspace.currentActivity));
}
function maximized(w) {
    const area = workspace.clientArea(KWin.MaximizeArea, w), at = w.frameGeometry;
    return !w.fullScreen && at.width >= area.width && at.height >= area.height;
}
function report() {
    const state = {fullscreen: [], focused: false, maximized: false};
    for (const w of workspace.windowList()) {
        if (!shown(w))
            continue;
        if (w.fullScreen)
            state.fullscreen.push({app: String(w.resourceClass), active: w.active});
        state.focused = state.focused || w.active;
        state.maximized = state.maximized || maximized(w);
    }
    const text = JSON.stringify(state);
    if (text !== last) {
        last = text;
        callDBus(target, "/com/mural/Windows", "com.mural.Windows", "Changed", text);
    }
}
function watch(w) {
    for (const change of [w.fullScreenChanged, w.minimizedChanged, w.desktopsChanged,
                          w.activitiesChanged, w.frameGeometryChanged]) {
        if (change)
            change.connect(report);
    }
    report();
}
workspace.windowList().forEach(watch);
workspace.windowAdded.connect(watch);
for (const change of [workspace.windowRemoved, workspace.windowActivated,
                      workspace.currentDesktopChanged, workspace.currentActivityChanged])
    change.connect(report);
report();
"""


@dataclass(frozen=True)
class Windows:
    """What matters about all windows that can be seen.

    Attributes:
        fullscreen: App and whether it's in use, for each fullscreen window.
        focused: Some window is in use, and not just the desktop.
        maximized: Some window is maximized.
    """

    fullscreen: tuple[tuple[str, bool], ...] = ()
    focused: bool = False
    maximized: bool = False

    @classmethod
    def from_json(cls, text: str) -> Windows:
        data = json.loads(text)
        return cls(
            tuple((str(w["app"]), bool(w["active"])) for w in data["fullscreen"]),
            bool(data["focused"]), bool(data["maximized"]),
        )

    def fullscreen_app(self, only_active: bool, ignored: Iterable[str]) -> str | None:
        """The fullscreen app to pause for, or None."""
        ignore = {app.strip().lower() for app in ignored}
        for app, active in self.fullscreen:
            if app.lower() not in ignore and (active or not only_active):
                return app
        return None


class PlasmaWindows:
    """Watches the windows, also after KWin restarted.

    Args:
        connection: The session bus.
        script_dir: A private folder for the script.
        on_changed: Called with the new state.
    """

    def __init__(
        self, connection: Any, script_dir: Path, on_changed: Callable[[Windows], None]
    ) -> None:
        self._bus = connection
        self._script = KWinScript(connection, script_dir, "mural-windows")
        self._on_changed = on_changed
        self._object = self._watch = 0

    def start(self) -> None:
        from gi.repository import Gio  # noqa: PLC0415

        interface = Gio.DBusNodeInfo.new_for_xml(_XML).interfaces[0]
        self._object = self._bus.register_object(_PATH, interface, self._on_call, None, None)
        self._watch = Gio.bus_watch_name_on_connection(
            self._bus, "org.kde.KWin", Gio.BusNameWatcherFlags.NONE,
            lambda *_: self._script.run(_SCRIPT % self._bus.get_unique_name()),
            # Whatever was fullscreen is gone with KWin.
            lambda *_: self._on_changed(Windows()),
        )

    def stop(self) -> None:
        from gi.repository import Gio  # noqa: PLC0415

        if self._watch:
            Gio.bus_unwatch_name(self._watch)
            self._script.unload()
        if self._object:
            self._bus.unregister_object(self._object)
        self._object = self._watch = 0

    def _on_call(self, _bus, _sender, _path, _interface, _method, arguments, invocation) -> None:  # noqa: ANN001
        invocation.return_value(None)
        try:
            windows = Windows.from_json(arguments.unpack()[0])
        except (ValueError, KeyError, TypeError) as exc:
            logger.warning("[plasma] KWin reported something strange: %s", exc)
            return
        self._on_changed(windows)
