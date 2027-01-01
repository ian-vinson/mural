# Mural

Animated wallpapers for the Linux desktop. Mural plays video, scene, web and picture wallpapers on every monitor, keeps them running after you close the window, and matches the rest of your desktop to them.

It uses the Wallpaper Engine wallpapers you already have through Steam, and you can make your own without Steam.

![Library](assets/screenshots/1.png)

![Create](assets/screenshots/2.png)

![Playlist](assets/screenshots/3.png)

![Settings](assets/screenshots/4.png)

![Settings](assets/screenshots/5.png)

## Status

| | |
|---|---|
| Version | 0.2.0, not released as a package yet |
| Tested on | CachyOS, KDE Plasma 6 on Wayland, two monitors, AMD graphics |
| App | Python 3.11 or newer, PySide6. Tests run on 3.11, 3.13 and 3.14 |
| Engine | [Our fork](https://github.com/ian-vinson/linux-wallpaperengine) of linux-wallpaperengine |
| Licence | GPL-3.0 |

Mural isn't made by, or connected with, the makers of Wallpaper Engine.

## What it does

### Wallpapers
- Scenes, videos, web pages and pictures, with a different one on each monitor, the same on several, or one across all of them
- Options for every wallpaper, saved for each monitor: size, position, zoom, flip, speed (not for web pages), volume, brightness, contrast, saturation, hue and border colour
- The author's own options, including conditions, files, folders, shortcuts and Workshop presets
- Your own presets, and copying or swapping what two monitors show
- 27 transitions between wallpapers, or one picked at random. They are read from your Wallpaper Engine; without it, wallpapers fade
- Desktop icons, widgets and the right-click menu stay usable on Plasma
- Previous Wallpaper and Surprise Me

### Library
- Finds Workshop wallpapers on every drive Steam uses, and notices new ones while it's open
- Search by name, tag, creator or Workshop number; sort by arrival, name or last use
- Filters for type, tag, favourites and age rating. The stricter of the wallpaper's and Steam's rating counts, and you can set your own
- Clear thumbnails, and a true preview of the wallpaper in its own shape
- Select several wallpapers at once

### Create
- Make a wallpaper from your own picture or video, and share it as one `.mural` file
- Works without Steam or Wallpaper Engine
- Nothing inside a `.mural` file is ever run. The format is described in [docs/CREATIONS.md](docs/CREATIONS.md)

### Playlists and automation
- Playlists for each monitor, with shuffle, timing and their own transition
- Smart playlists: type "Car", choose from what was found, and matching new downloads join by themselves
- Suggested playlists from the wallpapers you have
- Rules that change or pause wallpapers while an app runs or plays sound, at login, or on days of the week
- Wallpapers by time of day or KDE Activity, and saved monitor profiles

### Pausing
Mural can pause or stop for fullscreen apps, maximized or focused windows, chosen apps, battery power, low graphics memory and sleep. It tells you why it's paused. Maximized and focused windows are only noticed on Plasma. In our tests, paused wallpapers used less than 1% of one processor core.

### Matching your desktop
- pywal, matugen, Waybar, Hyprland borders and OpenRGB
- The login screen's background, with a way to undo it
- The current palette in `~/.cache/mural/current_palette.json`
- `mural-cli` for scripts and keyboard shortcuts

### Backup
One file with everything you set up, and a way to restore it. It doesn't contain wallpapers or passwords. To keep a wallpaper you made, export it as a `.mural` file.

## Desktops

| Desktop | State |
|---|---|
| KDE Plasma 6, Wayland | Supported |
| KDE Plasma 6, X11 | Some code exists. Not tested recently |
| Hyprland, Sway and other wlroots desktops | Some code exists. Not tested as a daily desktop |
| XFCE | Some code exists. Not tested |
| GNOME | Not supported yet |

## Install from source

There is no AUR package, AppImage or Flathub release yet. These steps are for Arch-based systems.

### 1. Build the engine

Mural needs its own engine for live changes, transitions, display options and quality settings. The `linux-wallpaperengine-git` package in the AUR is the original project, and with it these features are missing.

```bash
sudo pacman -S --needed git base-devel cmake lz4 ffmpeg mpv glfw glew freeglut glm sdl2-compat \
    libpulse wayland-protocols harfbuzz fontconfig freetype2 nss nspr at-spi2-core \
    libcups libxcomposite libxdamage xorg-xrandr

git clone --recurse-submodules https://github.com/ian-vinson/linux-wallpaperengine.git
cd linux-wallpaperengine
cmake -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j$(nproc)
```

The build downloads the browser part used for web wallpapers, which is large. The finished program is `build/output/linux-wallpaperengine`. Keep the whole `output` folder together.

### 2. Install Mural

```bash
sudo pacman -S --needed python python-gobject
git clone https://github.com/ian-vinson/mural.git
cd mural
./install.sh
```

This installs into your home folder, so keep the cloned `mural` folder: the app runs from it.

### 3. First start

1. Open Mural from the app menu.
2. In **Settings > Advanced**, choose the engine you built.
3. Follow the welcome guide. You can open it again from the Help menu.

### Steam wallpapers

For Workshop wallpapers you need your own copy of Wallpaper Engine installed through Steam. Most scenes load its files at run time. Mural opens the Workshop in Steam, where you subscribe; it doesn't download wallpapers itself.

### Remove it

```bash
./uninstall.sh
```

Your settings stay in `~/.config/mural`, and the wallpapers you made in `~/.local/share/mural`.

## Command line

```
mural-cli set MONITOR PATH [--scaling default|stretch|fit|fill]
mural-cli get [MONITOR]
mural-cli next | random
mural-cli previous [MONITOR]
mural-cli pause | resume | toggle
mural-cli stop [toggle] | start
mural-cli mute [toggle|on|off]
mural-cli icons [toggle|hide|show]
mural-cli status | monitors | now-playing
mural-cli palette [--monitor MONITOR]
mural-cli profile list | save NAME | load ID | delete ID
mural-cli login-background [--undo]
mural-cli hyprland-sync [--inactive]
mural-cli openrgb-sync [--source dominant|secondary|tertiary]
mural-cli create check FOLDER
```

Keys for Hyprland, for example:

```
bind = $mod, W, exec, mural-cli random
bind = $mod SHIFT, W, exec, mural-cli next
bind = $mod ALT, W, exec, mural-cli toggle
```

On Plasma, Mural's Settings can install global shortcuts.

## Waybar

`install.sh` installs the module. If it's missing, install it in **Settings > Colours and Lights**. Then add this to `~/.config/waybar/config`:

```json
"custom/mural": {
    "exec": "~/.local/share/mural/waybar/mural-waybar.py",
    "interval": 5,
    "return-type": "json"
}
```

## How it works

```
Mural window  <── D-Bus ──>  mural-core service  <── socket ──>  engine
                                     │
                                     └── KDE Plasma: icons, windows, monitors
```

- **The window** is where you choose things. Closing it doesn't stop the wallpapers.
- **The service** (`mural-core.service`) runs in your session. It decides what is shown, when it changes and when it pauses.
- **The engine** draws. It takes changes while it runs, and only restarts when it has to.

## How close it is to Wallpaper Engine

We compared 82 wallpapers with the real program, chosen to cover as many features as possible. 75 looked right, 7 had a minor flaw, and none were wrong or crashed. Six of the 82 had no usable recording of the real program to compare with. This was done on one PC, so yours may differ.

## Known problems

- Changing to or from a web wallpaper restarts the engine. If another web page stays on screen, the wallpapers are gone for about half a second, or longer next to a heavy scene.
- If the engine or the desktop's compositor (KWin) crashes, web wallpapers lose what they saved since the engine started.
- A wallpaper that needs more than 8 seconds to load leaves the screen without one until it's ready.
- While a 3D scene reloads for a new resolution, the other monitor stands still for a moment.
- One web wallpaper we know of stays empty: 1081733658. Another, 1748506393, turns almost white while music plays.
- One effect each of two scenes, 2186389461 and 3300031038, logs a shader error.
- Shadows and volumetric light always use the best level. Soft shadows (PCSS) and ambient occlusion (SSAO) are missing.
- Dark wallpapers can make RGB lights almost black.
- Not tested: real RGB lights, a screen reader, and changing the real login screen.

Compatibility details are in [LWE_ISSUES_TRACKER.txt](LWE_ISSUES_TRACKER.txt).

## Reporting a problem

Mural writes to the system journal, not to a file of its own. Soon after the problem, run:

```bash
journalctl --user -u mural-core.service --since "1 hour ago" --no-pager > ~/mural-log.txt
coredumpctl list
```

Open an issue with the log, the wallpaper's Workshop number, your desktop and your graphics card. Check the log first: it contains paths from your home folder.

## Planned

- Packages for Mural and its engine
- Changing web wallpapers without restarting the engine
- Wider testing on Hyprland and other desktops
- Mural Community, for sharing wallpapers. The tab is there, but it isn't open yet and contacts no server

## Help out

Useful right now: testing on other desktops and graphics cards, and reports about wallpapers that look wrong. Start with [DEVGUIDE.txt](DEVGUIDE.txt).

## Credits

- [Almamu](https://github.com/Almamu/linux-wallpaperengine) and everyone who contributed to linux-wallpaperengine, which our engine is built on
- The authors of pull requests we adapted, listed in the engine's `docs/origin/README.md`
- NeXx42, for the position, contrast, saturation and border colour features we ported
- [catsout](https://github.com/catsout/wallpaper-engine-kde-plugin), whose KDE plugin was the reference for the first version of ours
- The makers of [pywal](https://github.com/dylanaraps/pywal), [matugen](https://github.com/InioX/matugen), [OpenRGB](https://gitlab.com/CalcProgrammer1/OpenRGB) and KDE Plasma

Everything else we added to the engine is our own work, from file formats, public documentation and watching the real program run. Where features came from is written down in `docs/origin/README.md` of both repositories.

## Licence

Mural is under the GNU General Public License v3.0, see [LICENSE](LICENSE). The Community server code in `platform/` is under MIT, see [platform/LICENSE](platform/LICENSE).
