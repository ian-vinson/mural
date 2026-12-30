/*
 * plasma-plugin/contents/ui/main.qml
 *
 * Mural — Animated Wallpaper Platform for Linux
 * Copyright (C) 2024  Mural Contributors
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program.  If not, see <https://www.gnu.org/licenses/>.
 */

/*
 * A window into the engine.
 *
 * The engine draws the wallpaper on its own surface. Plasma's desktop is
 * opaque and in the same layer, so one always hides the other: either the
 * icons are missing or the wallpaper is. This plugin makes the desktop
 * transparent, and Mural keeps it in front of the engine
 * (mural/adapters/plasma_desktop.py), so icons, widgets and the context menu
 * work with the wallpaper behind them.
 *
 * Plasma then gets the mouse instead of the engine, so it's passed on to the
 * Core Service. While no engine is running, the previous picture is shown.
 *
 * Credit: the first version of this plugin (June 2026) was written with
 * wallpaper-engine-kde-plugin by catsout and contributors as its reference:
 * https://github.com/catsout/wallpaper-engine-kde-plugin
 */

import QtQuick
import QtQuick.Window
import org.kde.plasma.plasmoid
import org.kde.plasma.workspace.dbus as DBus

WallpaperItem {
    id: root

    // Plasma's own window type, which QML's Window type doesn't accept
    readonly property var desktopWindow: Window.window
    readonly property bool engineRunning: engine.registered
    readonly property string fallbackImage: configuration.FallbackImage ?? ""

    // The Core Service owns this name exactly while the engine is drawing.
    DBus.DBusServiceWatcher {
        id: engine
        busType: DBus.BusType.Session
        watchedService: "com.mural.Engine"
    }

    // ---------------------------------------------------------------------
    // Transparent desktop
    // ---------------------------------------------------------------------

    onDesktopWindowChanged: makeTransparent()
    Component.onCompleted: makeTransparent()

    function makeTransparent(): void {
        const window = desktopWindow;
        if (!window || window.color.a === 0) {
            return;
        }
        const alreadyShown = window.visible;
        window.color = "transparent";
        if (alreadyShown) {
            // Whether a window can be transparent is decided when it's
            // created, so this one has to be created again.
            reopen.start();
        }
    }

    Timer {
        id: reopen
        interval: 0
        onTriggered: {
            root.desktopWindow.close();
            root.desktopWindow.show();
        }
    }

    // ---------------------------------------------------------------------
    // Hidden icons
    // ---------------------------------------------------------------------

    // The Core Service owns this name while the icons are hidden.
    DBus.DBusServiceWatcher {
        id: hiddenIcons
        busType: DBus.BusType.Session
        watchedService: "com.mural.HiddenIcons"
        onRegisteredChanged: iconFinder.tries = 0
    }

    // What draws the icons, in Plasma's folder view
    property Item icons: null

    Timer {
        id: iconFinder
        property int tries: 0
        // Plasma may still be loading them.
        interval: 500
        repeat: true
        triggeredOnStart: true
        running: hiddenIcons.registered && !root.icons && tries < 20
        onTriggered: {
            ++tries;
            for (let item = root.parent; item && !root.icons; item = item.parent) {
                root.icons = item.folderViewLayer ?? null;
            }
        }
    }

    Binding {
        target: root.icons
        when: hiddenIcons.registered && root.icons !== null
        property: "visible"
        value: false
    }

    // ---------------------------------------------------------------------
    // What to show without an engine
    // ---------------------------------------------------------------------

    Rectangle {
        anchors.fill: parent
        color: "black"
        visible: !root.engineRunning

        Loader {
            id: fallback
            anchors.fill: parent
            active: !root.engineRunning
            Component.onCompleted: setSource("Fallback.qml", { image: Qt.binding(() => root.fallbackImage) })
        }
    }

    // ---------------------------------------------------------------------
    // Mouse
    //
    // Handlers in front of everything see the mouse first. They only watch:
    // neither of them takes the event away from icons, widgets or the menu.
    // ---------------------------------------------------------------------

    Item {
        parent: root.desktopWindow?.contentItem ?? root
        anchors.fill: parent
        z: 1000000

        HoverHandler {
            id: hover
            enabled: root.engineRunning
            onPointChanged: pointerTimer.request()
        }

        PointHandler {
            id: press
            enabled: root.engineRunning
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            onActiveChanged: pointerTimer.send()
        }
    }

    Timer {
        id: pointerTimer

        property bool pending: false

        // More often than the engine draws would be wasted.
        interval: 33

        function request(): void {
            if (running) {
                pending = true;
            } else {
                send();
            }
        }

        function send(): void {
            pending = false;
            if (!root.engineRunning || root.width <= 0 || root.height <= 0) {
                return;
            }
            const position = press.active ? press.point.position : hover.point.position;
            const buttons = press.active ? press.point.pressedButtons : Qt.NoButton;
            DBus.SessionBus.asyncCall({
                service: "com.mural.Core",
                path: "/com/mural/Core",
                iface: "com.mural.Core",
                member: "MovePointer",
                arguments: [
                    // Not Screen.name, which can be another monitor's here
                    new DBus.int32(root.desktopWindow.x),
                    new DBus.int32(root.desktopWindow.y),
                    new DBus.double(position.x / root.width),
                    new DBus.double(position.y / root.height),
                    new DBus.bool((buttons & Qt.LeftButton) !== 0),
                    new DBus.bool((buttons & Qt.RightButton) !== 0)
                ],
                signature: "(iiddbb)"
            });
            restart();
        }

        onTriggered: {
            if (pending) {
                send();
            }
        }
    }
}
