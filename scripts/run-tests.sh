#!/usr/bin/env bash
# Runs the tests with private folders and no D-Bus, so they can't touch the
# running Mural or its settings. Arguments go to pytest.
# -P, and pythonpath in pyproject.toml: our platform/ folder has the name of a
# module of Python, which has to be loaded first.
# Set PYTHON to use another Python than the first one on the path.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

private=$(mktemp -d "${TMPDIR:-/tmp}/mural-tests-XXXXXX")
trap 'rm -rf "$private"' EXIT
mkdir -m 700 "$private/home" "$private/run"

env -u XDG_CONFIG_HOME -u XDG_CACHE_HOME -u XDG_DATA_HOME -u XDG_STATE_HOME \
    -u WAYLAND_DISPLAY -u DISPLAY \
    HOME="$private/home" \
    XDG_RUNTIME_DIR="$private/run" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=$private/run/no-bus" \
    "${PYTHON:-python3}" -P -m pytest "$@"
