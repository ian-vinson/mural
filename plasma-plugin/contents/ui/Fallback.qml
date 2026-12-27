/*
 * plasma-plugin/contents/ui/Fallback.qml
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
 * The picture shown while no engine is running. In its own file because it
 * uses a part of Plasma that may change: if it can't be loaded, only the
 * picture is missing.
 */

import QtQuick
import QtQuick.Window
import org.kde.plasma.wallpapers.image as Wallpaper

Image {
    id: picture

    // A file, a wallpaper package, or empty for the theme's own wallpaper
    required property string image

    asynchronous: true
    fillMode: Image.PreserveAspectCrop
    source: proxy.modelImage

    Wallpaper.MediaProxy {
        id: proxy
        source: picture.image
        targetSize: Qt.size(picture.width * Screen.devicePixelRatio, picture.height * Screen.devicePixelRatio)
    }
}
