# Mural Waybar Module

Shows the current wallpaper name with a colored dot matching its dominant color.

## Installation

### Automatic (from Mural Settings)

Open the Mural GUI → Settings → Colours and Lights → Waybar → **Install module**.

### Manual

```bash
mkdir -p ~/.local/share/mural/waybar
cp mural/waybar/mural-waybar.py ~/.local/share/mural/waybar/
cp mural/waybar/mural-waybar.css ~/.local/share/mural/waybar/
chmod +x ~/.local/share/mural/waybar/mural-waybar.py
```

## Waybar configuration

Add to `~/.config/waybar/config`:

```json
"custom/mural": {
    "exec": "~/.local/share/mural/waybar/mural-waybar.py",
    "interval": 5,
    "format": "{}",
    "tooltip": true,
    "return-type": "json"
}
```

Then add `"custom/mural"` to your modules list (e.g. `"modules-right"`).

## CSS

Add to `~/.config/waybar/style.css`:

```css
#custom-mural {
    color: inherit;
    padding: 0 8px;
}
```

## How it works

1. When the wallpaper on your primary monitor changes, Mural writes its name and
   dominant colors to `~/.cache/mural/current_palette.json`.
2. The Waybar module reads this file every 5 seconds (configurable via `interval`).
3. The colored dot (⬤) is rendered in Pango markup using the dominant color.
4. The tooltip shows all palette swatches and the wallpaper path.

If the palette file does not exist the module shows nothing (empty text).
