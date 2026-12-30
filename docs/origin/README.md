# Where features and fixes came from

| What | Source |
|---|---|
| Changing wallpapers over the engine's control socket | Our own design, see `docs/CONTROL_SOCKET.md` in our engine fork |
| Wallpaper behind Plasma's desktop icons | Our own work, from KDE's public documentation of wallpaper plugins, KWin scripting and Plasma scripting, and from experiments with Plasma 6.8 |
| First version of the Plasma plugin (24 June 2026) | Written with [wallpaper-engine-kde-plugin](https://github.com/catsout/wallpaper-engine-kde-plugin) by catsout as its reference. Our history shows no copied code but can't rule it out, so the credit stays |
| Test guard (`tests/private_env.py`) | Our own, from Python's documentation of audit events |
| Options for each monitor, and taking over the old file | Our own work |
| Types, order, conditions, labels and presets of author options | Our own work, from Wallpaper Engine's public documentation for authors and from the `project.json` files of installed wallpapers. Values a preset has but the documentation doesn't explain are left out |
| How conditions compare values | The published ECMAScript standard (loose and strict equality, truthiness) |
| Texts behind names like `ui_browse_properties_scheme_color` | Read from the user's own installation of Wallpaper Engine while Mural runs. Nothing of it is in this repository |
| Placement in the preview (`mural/utils/placement.py`) | The rules of our engine fork (`WallpaperState.cpp`) |
| Pausing for windows on Plasma | Our own work, from KDE's public KWin scripting documentation, tested with Plasma 6.8 |
| Favourites and hidden age ratings | Our own work. The ratings are the values of `contentrating` in the `project.json` files of installed wallpapers |
| Links that open the Workshop in Steam | Valve's public documentation of the Steam browser protocol |
| Presets of the user, copying and swapping monitors, mirroring on some | Our own work |
| Shortcuts of wallpapers, hidden icons | Our own design. The names `usershortcut` and `openUserShortcut` are from the public documentation of Wallpaper Engine |
| Automation rules | Our own design. That Wallpaper Engine has rules for running apps and for sound is known from its public documentation |
| Length of the server's secret | RFC 7518, section 3.2 |
