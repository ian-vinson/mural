# Changelog

All notable changes to Mural are documented here.

---

## [Unreleased]

### Added
- "Suggested for you" in the Playlist tab: up to eight playlists that could be made of the installed wallpapers
- Smart playlists: type a word such as "Car", and Mural finds the wallpapers by name, tags and description, with related words from a list you can change. New downloads that match join by themselves
- The Create tab: make wallpapers from your own pictures and videos, with a live preview, and share them as one
  `.mural` file. It works without Steam and Wallpaper Engine. `mural-cli create check` explains mistakes in a folder
  made by hand, and `docs/CREATIONS.md` describes the format.
- A backup of everything that was set up, in one file, and a way back to it. It says what will change before it does. It
  has no wallpapers and no passwords.
- Several wallpapers can be selected in the library, with Ctrl, Shift and Ctrl+A or from the keyboard, to make them all
  favourites, add them to a playlist or give them an age rating.
- "Surprise Me" sets any of the wallpapers the library shows now, and none the monitor had recently.
- Mural says why the wallpapers stand still, for example "Paused: fullscreen game, on battery", and offers to resume
  only when that helps.
- "Previous Wallpaper" goes back through the last 20 of each monitor: in the window, the tray, as a KDE shortcut and
  with `mural-cli previous`.
- An icon of its own, and an entry in the app menu. `uninstall.sh` removes Mural again and keeps your settings.
- Options for every wallpaper: size, alignment, position, zoom, flip, speed, volume, mute, reaction to sound,
  brightness, contrast, saturation, hue and border colour. Drag the picture in the preview to move it, scroll to
  zoom, or use the arrow keys.
- The author's options for scenes, videos and web pages, with every documented type, conditions, readable names
  and group headings.
- Workshop presets, with the preset's values as defaults.
- Pausing for fullscreen, maximized and focused windows on KDE Plasma.
- Choosing the engine in Settings.
- A message that says why a wallpaper can't be shown.
- An empty library says what is missing (Steam, Wallpaper Engine or wallpapers) and what to do.
- A bar across the window when the engine is missing, to install it, choose it or look again.
- Fixed: double-clicking a wallpaper said "Applied" even if it couldn't be shown.
- Wallpaper Engine and Workshop wallpapers on other drives are found, wherever Steam keeps its games.
- Settings on eight pages with plainer words, a search, and a dot on pages with changes that aren't saved.
- Fixed: saving the settings forgot the wallpapers of KDE Activities, and which monitors are turned off if the
  service wasn't running or a monitor wasn't connected.
- A welcome guide on the first start that checks what is needed. Open it again from the Help menu or Settings.
- The wallpaper as the login screen's background, with Plasma Login Manager, SDDM and LightDM's GTK and Slick greeters.
  It can be undone, also from a text console. Before, Mural only knew SDDM, and taking the picture always failed.
- Matching matugen and Hyprland's window borders to the wallpaper, in Settings.
- Settings show what pywal, matugen, OpenRGB and Hyprland did, or why they couldn't.
- Fixed: OpenRGB lights and Hyprland borders never changed, and Mural didn't say so.
- Fixed: colours didn't follow wallpapers changed by a playlist, profile or activity, and Waybar only followed the
  Export button.
- "Pause when graphics memory runs low" works with AMD cards. The wallpapers no longer come and go while a game needs
  the memory.
- "Next Wallpaper", "Close Mural" (the wallpapers keep running) and "Stop Wallpapers and Quit" in the menus of the
  window and the tray icon. Before, File > Quit only hid the window.
- Age ratings also come from Steam, and the stricter of the author's two ratings counts. "Set Age Rating" in the
  right-click menu chooses one yourself, also for several wallpapers (Ctrl+click, Shift+click or Ctrl+A). The details
  say where a rating comes from. Settings can turn off asking Steam.
- Clear thumbnails: of an animated preview, the clearest picture instead of the first, which is often black. Without a
  usable preview the engine draws the wallpaper, without a window or sound, and not while something is fullscreen.
  "Make New Thumbnail" in the right-click menu asks for one. This needs an engine with `--window-hidden`.
- The library can be sorted by arrival on this PC (newest first), name or last use, and has a Refresh button.
- New, updated and removed Workshop wallpapers are noticed while Mural is open, when Steam is done with them. New ones
  are marked until you select them, and a line says so if a filter or age rating hides them.
- Fixed: refreshing the library built all of it again and lost the place and the selection.
- The window opens large enough for six wallpapers in a row, but never larger than the screen, and remembers its size.
- Next to a monitor's name stands where it is: Top, Bottom, Left, Right or a combination, wherever you choose one.
- While nothing is selected, a map of the monitors shows what is on each one, with its playlist and whether it's paused
  or stopped. Click a monitor for the options of its wallpaper; "Now Showing" or Alt+Left leads back.
- Fixed: Mural could crash when clicking quickly from one wallpaper to the next.
- Fixed: changing away from a web wallpaper crashed the old engine, which left the screen black for a moment and lost
  what the page had saved. The old wallpaper now stays until the new one has drawn.
- A web page that stays on one monitor while the engine is replaced, for example because the other monitor gets a web
  page, no longer loses what it saved. The wallpapers are gone for about half a second then, or longer if the other one
  takes long to load.
- Fixed: playlists, automation, the schedule and KDE Activities showed wallpapers whose age rating is hidden.
- Moving between wallpapers with the arrow keys; Enter shows one, Space selects it.
- The window tells in words whether wallpapers are running, stopped or paused.
- Fixed: on a light desktop, parts of the window were dark and some texts nearly invisible. Colours now follow the
  desktop, also while Mural is open.
- Fixed: cut off texts with a large font, and blurred thumbnails on scaled screens.
- Fixed: the Tab key got stuck in the tables of the Settings, and many buttons had no name for screen readers.
- Favourites: click the star on a wallpaper, and show only those with the button above the library.
- Choosing which age ratings the library shows. Wallpapers without a rating have their own entry.
- Opening a wallpaper's page, or the whole Workshop, in Steam, to subscribe or unsubscribe there.
- Removing added folders from the library again.
- Your own presets: save all options of a wallpaper under a name and load them on any monitor.
- Showing a wallpaper on several monitors at once, mirrored on some of them if you like.
- Copying or swapping what two monitors show, with options.
- Automation, in Settings: show a wallpaper, playlist or profile, or pause, while an app runs or plays sound, and
  change it at login or on days of the week.
- Wallpapers with places for shortcuts: choose which app, file, website or music control each one opens.
- Commands, menu entries and keyboard shortcuts to stop and mute wallpapers and to hide the desktop icons (Plasma).
- Fixed: KDE never offered Mural's keyboard shortcuts. Install them again in Settings.
- Fixed: choosing a wallpaper for a time of day or an activity only offered 200 of them, many twice.
- CI: tests, ruff and a package build.

### Changed
- The details panel and the Now Showing map show the wallpaper itself, sharp and in its own shape. Until that picture is ready, the creator's preview is shown whole and marked as such
- The search also finds tags, creators, Workshop numbers and links to the Workshop. The details show the Workshop number,
  which used to be shown as the author. Playlists show names instead of numbers.
- The Platform tab is now called Community and says that it isn't open yet. Mural contacts no server for it. The tabs
  are Library, Create, Playlist, Community and Settings, with Ctrl+1 to Ctrl+5.
- The settings only show tools for colours and lights that are installed or switched on. "Show all tools" shows the rest.
- The options of a wallpaper begin with size, speed and volume. Everything else is under "More", which stays open if
  it was left open and has a mark if something in it was changed.
- "Next" and "random" skip wallpapers whose age rating is hidden in the library.
- Options are saved for each monitor, also when several show the same wallpaper. They moved to
  `~/.config/mural/wallpaper_options.json`; the old file stays as it was.
- Double-clicking a wallpaper uses the monitor chosen in the panel instead of always the first one.

### Fixed
- A game or another reason to pause that came just before the wallpapers started, for example while the computer starts or
  after an update, was forgotten: Mural said "Paused", and the wallpapers went on.
- A pause, a monitor that is connected and changed options are no longer lost if a big wallpaper takes longer than eight
  seconds to start, and changing the volume meanwhile no longer starts it all over again.
- A wallpaper is no longer lost if a setting that restarts the engine is changed right after choosing it.
- The position preview shows scenes with the size "Automatic" as the monitor does: filling the screen, without bars
- "Preview" shows a wallpaper with the position, zoom and colours chosen for it.
- Tags and descriptions of a wallpaper were read as HTML in its details.
- A playlist showed a wallpaper twice when it was added again, until it was opened anew.
- `mural-cli resume` didn't undo a pause made in the window, and the window didn't undo `mural-cli pause`.
- `install.sh` left out `mural-cli`, which the keyboard shortcuts need.
- Web wallpapers lost what they had stored when Mural's service stopped, for example at logout.
- The same at logout on systems that end D-Bus first.
- After a crash, web wallpapers left a folder of about 6 MB in `/tmp`. The next start removes it now. This needs Mural's
  own engine.
- "Next" showed the same wallpaper again every other time, because Steam's folder was listed twice.
- Folders added to the library were forgotten when Mural was closed.
- Closing Mural while it waited for a server ended it with a crash.
- The library had empty space below its last row, and its rows touched each other.
- Filtering a large library froze the window for seconds, because every picture was loaded again.
- Dropdown options saved the place in the list instead of the value.
- An engine without live options was ended by the signal meant to update them.
- A deleted wallpaper on one monitor kept the others from starting.
- Changing options after filtering the library used cards that were already deleted.

### Removed
- The "Ping-pong" and "Video loop default" settings. They never did anything.
- Looking for the engine in `~/Downloads`.
- Modules nothing used: `wallpaper_manager`, `playlist_manager`, `playlist_store`, `autostart`, `formats` and the
  second client for the platform. Matugen was never connected, so it's no longer promised.

### Security
- The platform server doesn't start without a real `JWT_SECRET`.

---

## [0.2.0] — 2026-06-26

### Added

**Transitions & Stability**
- Fade overlay transition: configurable black crossfade between wallpapers (`fade_overlay.py`).
- KDE sequential transition mode: eliminates Wayland surface scan-line artifacts on KWin.
- Transition mode setting in Settings → Playback: Auto / Sequential / Overlap.

**lwe Flag Coverage (full flag set now wired)**
- Volume slider 0–100 replacing the mute-only checkbox.
- No-automute option: keep audio when other apps play.
- No-audio-processing: disable audio-reactive features.
- Screen span: single wallpaper stretched across all monitors.
- Disable particles flag.
- Texture clamping mode: clamp / border / repeat.
- Granular fullscreen pause: per-monitor only mode, or ignore by app ID.
- Render debug mode (Ctrl+Shift+D developer toggle).
- Video loop mode per wallpaper: loop / no-loop / ping-pong.
- Per-wallpaper animation speed via property detection (⚡ Playback Rate label in Properties panel).
- Video hardware acceleration: Auto / NVDEC / VAAPI / Disabled.
- Process priority: Normal / Below normal / Idle (nice values).

**Pause Conditions**
- Focus/maximize pause: configurable keep/pause/stop per condition.
- Display sleep detection: stops lwe on monitor sleep via logind.
- VRAM exhaustion pause: monitors nvidia-smi / rocm-smi, configurable threshold.

**Monitoring & Integration**
- GPU memory live display in Settings → Performance.
- MPRIS now-playing: album art, title, artist in preview panel.
- OpenRGB sync: dominant palette color sent to all RGB devices on wallpaper change.
- Matugen integration: Material You theming applied on wallpaper change.
- Hyprland IPC color sync: border colors follow wallpaper palette.
- Waybar module: colored dot + wallpaper name.

**Profiles & Management**
- Multi-monitor profiles: save / load / delete named assignment sets.
- Time-of-day scheduling: four configurable wallpaper slots.
- Mass image import to playlists (folder picker + drag-and-drop from file manager).

**Infrastructure**
- `mural-cli`: full command-line interface for scripting and keybinds.
- KDE global hotkeys installer (`mural/hotkeys/`).
- SDDM lock screen screenshot on session lock (optional pkexec copy to theme dir).
- Screensaver mode: KDE screensaver `.desktop` entry installer.
- AUR PKGBUILD + `.SRCINFO` for `mural-git`.
- `pyproject.toml` packaging with hatchling.

**Library & Preview**
- Per-wallpaper scaling persistence in `~/.config/mural/wallpaper_properties.json`; ↔ indicator
  on library cards when a non-default scaling override is saved.
- Monitor resolution display (`W×H`) next to the monitor dropdown.
- PKG version compatibility detection: amber ⚠ badge on library cards and warning label in the
  preview panel for wallpapers using PKGV > 0008 scene package format.
- `usershortcut`, `separator`, `label`, and `group` property types skipped gracefully (debug log).
- Conditional properties (those with a WE `condition` field) marked with a `*` suffix and tooltip
  showing the condition expression; rendered in grey to distinguish from always-active properties.
- Version string in the window title bar (`Mural 0.2.0`).
- Help → About Mural dialog: version, rendering backend, license.

**Session Lock (SDDM)**
- Subscribes to `org.freedesktop.ScreenSaver::ActiveChanged`; captures the live wallpaper to
  `~/.local/share/mural/sddm_lock.jpg` and optionally copies it into the active SDDM theme
  directory via `pkexec` when `auto_sddm_update` is enabled.

**KDE Activities**
- D-Bus method `GetActivities() → str` (JSON array of `{id, name}` objects).
- Per-activity wallpaper assignment that switches on `CurrentActivityChanged`.

### Fixed
- Steam symlink deduplication: `~/.steam/steam → ~/.local/share/Steam` no longer produces
  duplicate library entries.
- Library grid reflow: card grid now correctly recalculates column count on window resize and
  un-maximize (was reading widget width instead of viewport width).
- lwe process accumulation: hard psutil guard + intentional-stop flag prevent orphan processes.
- KWin scan-line artifacts on wallpaper switch (sequential transition mode).
- `--scaling` flag argument order: now placed between `--screen-root` and `--bg` as lwe requires;
  previously the flag was appended after `--bg` and silently ignored.
- D-Bus service Python 3.14 + dasbus annotation incompatibility.
- `gi` (PyGObject) venv access requires `--system-site-packages`; documented in PKGBUILD.
- `clicked.disconnect()` RuntimeWarning on palette swatch re-connection (already guarded).
- Preview lwe stderr no longer floods the terminal: GLFW Wayland position warning and GLEW
  initialisation messages suppressed via daemon drain thread.

### Changed
- Speed slider removed from the preview panel; speed control is now the wallpaper's own
  Playback Rate property in the Properties panel, highlighted with ⚡ when detected.
- Version bumped to `0.2.0` in `mural/__init__.py`, `pyproject.toml`,
  `mural/core/service.py`, and `mural/main.py`.

---

## [0.1.0-alpha] — 2026-06-24

### Added

- Initial alpha release.
- `mural-core` D-Bus service managing linux-wallpaperengine (lwe) subprocess lifetime.
- GUI: Library tab (Steam Workshop + local), Platform tab (placeholder), Playlist editor,
  Settings tab.
- Per-monitor wallpaper assignment with scaling modes.
- Playlist auto-rotate with per-playlist shuffle, interval, and per-item duration overrides.
- Time-of-day schedule (four configurable slots).
- Battery pause, fullscreen detection pause, per-app process pause.
- pywal integration (primary-monitor or any-change trigger).
- MPRIS now-playing widget in preview panel; optional media metadata → lwe property passthrough.
- OpenRGB RGB sync: extracts dominant/secondary/tertiary/average palette color on wallpaper change.
- KDE Screensaver `.desktop` installer; manual SDDM background screenshot helper.
- `--screensaver` CLI flag: runs current wallpaper as a fullscreen lwe window for screensaver use.
- systemd user service autostart enable/disable from Settings.
