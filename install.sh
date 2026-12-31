#!/usr/bin/env bash
# install.sh — Manual install script for Mural
#
# Mural — Animated Wallpaper Platform for Linux
# Copyright (C) 2024  Mural Contributors
# GPL v3 — see LICENSE
#
# Usage:
#   ./install.sh
#
# Installs to ~/.local/bin with a self-contained venv at
# ~/.local/share/mural/venv — no sudo required.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
for arg in "$@"; do
  case "$arg" in
    --help|-h)
      echo "Usage: $0"
      echo "  Installs Mural to ~/.local/bin with a venv at ~/.local/share/mural/venv"
      exit 0 ;;
  esac
done

BIN_DIR="${HOME}/.local/bin"
VENV_DIR="${HOME}/.local/share/mural/venv"
PLASMA_PLUGIN_DIR="${HOME}/.local/share/plasma/wallpapers/com.mural.wallpaper"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"

WAYBAR_DIR="${HOME}/.local/share/mural/waybar"

echo "Installing Mural ..."

# ---------------------------------------------------------------------------
# Virtual environment
# ---------------------------------------------------------------------------
echo "[1/7] Creating virtual environment at ${VENV_DIR} ..."
mkdir -p "${HOME}/.local/share/mural"
python3 -m venv --system-site-packages "${VENV_DIR}"
VENV_PIP="${VENV_DIR}/bin/pip"
VENV_PYTHON="${VENV_DIR}/bin/python"

# ---------------------------------------------------------------------------
# Python dependencies
# ---------------------------------------------------------------------------
echo "[2/7] Installing Python dependencies into venv..."
"${VENV_PIP}" install --quiet --upgrade pip
"${VENV_PIP}" install --quiet -r "${SCRIPT_DIR}/requirements.txt"

# Add the project root to the venv's sys.path via a .pth file so the
# mural package is importable without a build step.
SITE_PACKAGES=$("${VENV_PYTHON}" -c "import site; print(site.getsitepackages()[0])")
echo "${SCRIPT_DIR}" > "${SITE_PACKAGES}/mural.pth"

# ---------------------------------------------------------------------------
# Entry point scripts
# ---------------------------------------------------------------------------
echo "[3/7] Installing entry point scripts to ${BIN_DIR} ..."
mkdir -p "${BIN_DIR}"

cat > "${BIN_DIR}/mural" << EOF
#!/usr/bin/env bash
exec "${VENV_PYTHON}" -m mural.main "\$@"
EOF
chmod +x "${BIN_DIR}/mural"

cat > "${BIN_DIR}/mural-core" << EOF
#!/usr/bin/env bash
exec "${VENV_PYTHON}" -m mural.core.service "\$@"
EOF
chmod +x "${BIN_DIR}/mural-core"

cat > "${BIN_DIR}/mural-cli" << EOF
#!/usr/bin/env bash
exec "${VENV_PYTHON}" -m mural.cli "\$@"
EOF
chmod +x "${BIN_DIR}/mural-cli"

# The desktop may not look for programs in ~/.local/bin.
"${SCRIPT_DIR}/scripts/desktop-files.sh" install "${HOME}/.local/share" "${BIN_DIR}/mural"
echo "     Added Mural to the app menu"

# ---------------------------------------------------------------------------
# Plasma wallpaper plugin
# ---------------------------------------------------------------------------
echo "[4/7] Installing Plasma wallpaper plugin..."
mkdir -p "${PLASMA_PLUGIN_DIR}"
cp -r "${SCRIPT_DIR}/plasma-plugin/." "${PLASMA_PLUGIN_DIR}/"
echo "     Installed to ${PLASMA_PLUGIN_DIR}"

# ---------------------------------------------------------------------------
# systemd user service
# ---------------------------------------------------------------------------
echo "[5/7] Installing systemd user service..."
mkdir -p "${SYSTEMD_USER_DIR}"
cp "${SCRIPT_DIR}/systemd/mural-core.service" "${SYSTEMD_USER_DIR}/"
systemctl --user daemon-reload
systemctl --user enable --now mural-core.service && \
  echo "     mural-core.service enabled and started" || \
  echo "     Warning: could not enable service — start manually with: systemctl --user start mural-core.service"

# ---------------------------------------------------------------------------
# Config directory
# ---------------------------------------------------------------------------
echo "[6/7] Creating config and data directories..."
mkdir -p "${HOME}/.config/mural"
mkdir -p "${HOME}/.local/share/mural/downloads"
mkdir -p "${HOME}/.cache/mural"

# ---------------------------------------------------------------------------
# Waybar module
# ---------------------------------------------------------------------------
echo "[7/7] Installing Waybar module to ${WAYBAR_DIR} ..."
mkdir -p "${WAYBAR_DIR}"
cp "${SCRIPT_DIR}/mural/waybar/mural-waybar.py" "${WAYBAR_DIR}/"
cp "${SCRIPT_DIR}/mural/waybar/mural-waybar.css" "${WAYBAR_DIR}/"
chmod +x "${WAYBAR_DIR}/mural-waybar.py"
echo "     Installed to ${WAYBAR_DIR}"
echo "     Add to your Waybar config: see mural/waybar/README.md"

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
echo ""
echo "Mural installed successfully."
echo ""
echo "Launch the GUI:          mural"
echo "Service status:          systemctl --user status mural-core.service"
echo "Service logs:            journalctl --user -u mural-core.service -f"
echo ""
echo "To uninstall:            ${SCRIPT_DIR}/uninstall.sh"
