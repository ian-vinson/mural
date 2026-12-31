#!/usr/bin/env bash
# uninstall.sh — Remove what install.sh installed
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE
#
# Settings, playlists and downloads stay. Where they are is said at the end.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SHARE_DIR="${HOME}/.local/share"
BIN_DIR="${HOME}/.local/bin"

echo "Removing Mural ..."
systemctl --user disable --now mural-core.service 2>/dev/null || true
rm -f "${HOME}/.config/systemd/user/mural-core.service"
systemctl --user daemon-reload 2>/dev/null || true

"${SCRIPT_DIR}/scripts/desktop-files.sh" remove "${SHARE_DIR}"
rm -f "${SHARE_DIR}/kglobalaccel/mural-hotkeys.desktop"
rm -f "${BIN_DIR}/mural" "${BIN_DIR}/mural-core" "${BIN_DIR}/mural-cli"
rm -rf "${SHARE_DIR}/plasma/wallpapers/com.mural.wallpaper"
rm -rf "${SHARE_DIR}/mural/venv" "${SHARE_DIR}/mural/waybar"

echo "Mural is removed. These are still there, in case you come back:"
echo "  Settings and playlists:  ${HOME}/.config/mural"
echo "  Downloads:               ${SHARE_DIR}/mural"
