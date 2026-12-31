#!/usr/bin/env bash
# scripts/desktop-files.sh — Mural's icon and its entry in the app menu
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE
#
#   desktop-files.sh install FOLDER [PROGRAM]   FOLDER is a share folder, like ~/.local/share
#   desktop-files.sh remove FOLDER
#
# PROGRAM is written into the entry, for places the desktop doesn't look for programs.
# The desktop knows Mural's window by the name "mural", so both files need that name.

set -euo pipefail

MURAL="$(cd "$(dirname "${BASH_SOURCE[0]}")/../mural" && pwd)"
SHARE="${2:?}"

case "$1" in
  install)
    for icon in "$MURAL"/icons/hicolor/*/apps/mural.png; do
      size="$(basename "$(dirname "$(dirname "$icon")")")"
      install -Dm644 "$icon" "$SHARE/icons/hicolor/$size/apps/mural.png"
    done
    install -Dm644 "$MURAL/mural.desktop" "$SHARE/applications/mural.desktop"
    if [ -n "${3:-}" ]; then
      # Quotes, because the folder may have a space
      program="$(printf %s "$3" | sed 's/[&|\\]/\\&/g')"
      sed -i "s|^Exec=mural\$|Exec=\"$program\"|" "$SHARE/applications/mural.desktop"
    fi ;;
  remove)
    rm -f "$SHARE"/icons/hicolor/*/apps/mural.png "$SHARE/applications/mural.desktop" ;;
  *)
    echo "Use install or remove." >&2
    exit 2 ;;
esac

# A changed date tells the desktop to look at the icons again.
[ ! -d "$SHARE/icons/hicolor" ] || touch "$SHARE/icons/hicolor"
