# tests/test_private_env.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The guard that keeps tests away from the real desktop.

The attempts here use made-up "real" folders, so nothing is at risk if the
guard is broken.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import private_env

_PROJECT = Path(__file__).parent.parent


def _private(tmp_path: Path) -> dict[str, str]:
    return {
        "HOME": str(tmp_path / "home"),
        "XDG_RUNTIME_DIR": str(tmp_path / "run"),
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={tmp_path}/run/bus",
    }


def test_private_environment_is_accepted(tmp_path):
    assert private_env.problems(_private(tmp_path)) == []


@pytest.mark.parametrize("name, value", [
    ("HOME", str(private_env.REAL_HOME)),
    ("HOME", ""),
    ("XDG_CONFIG_HOME", str(private_env.REAL_HOME / ".config")),
    ("XDG_CACHE_HOME", str(private_env.REAL_HOME / ".cache/x")),
    ("XDG_DATA_HOME", str(private_env.REAL_HOME / ".local/share")),
    ("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"),
    ("XDG_RUNTIME_DIR", ""),
    ("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus"),
    ("DBUS_SESSION_BUS_ADDRESS", ""),
])
def test_real_folder_is_refused(tmp_path, name, value):
    found = private_env.problems({**_private(tmp_path), name: value})
    assert any(problem.startswith(name) for problem in found)


def test_link_to_a_real_folder_is_refused(tmp_path):
    real = tmp_path / "real/.config"
    real.mkdir(parents=True)
    (tmp_path / "link").symlink_to(real)
    env = {**_private(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "link")}
    assert private_env.problems(env, tmp_path / "real", (real,))


def test_suite_refuses_to_start_with_the_real_home(tmp_path):
    env = {**os.environ, **_private(tmp_path), "HOME": str(private_env.REAL_HOME)}
    result = subprocess.run(
        [sys.executable, "-c", "import tests; print('started')"],
        cwd=_PROJECT, env=env, capture_output=True, text=True,
    )
    assert result.returncode == private_env.EXIT_CODE
    assert "started" not in result.stdout
    assert "HOME is" in result.stderr


@pytest.mark.parametrize("attempt", [
    "(real / 'lwe.pid').write_text('1')",
    "(real / 'lwe.pid').unlink()",
    "(real / 'mural').mkdir()",
    "os.replace(other, real / 'x')",
    "os.listdir(real)",
    "socket.socket(socket.AF_UNIX).connect(str(real / 'bus'))",
    "socket.socket(socket.AF_UNIX).bind(str(real / 'new.sock'))",
])
def test_attempt_ends_the_program_even_if_errors_are_caught(tmp_path, attempt):
    real = tmp_path / "real"
    real.mkdir()
    (real / "lwe.pid").write_text("303505")
    (tmp_path / "other").write_text("x")
    code = f"""
import os, socket
from pathlib import Path
from tests import private_env
real, other = Path({str(real)!r}), Path({str(tmp_path / "other")!r})
private_env.watch((real,), ())
try:
    {attempt}
except BaseException:
    pass
print("continued")
"""
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=_PROJECT, capture_output=True, text=True,
    )
    assert result.returncode == private_env.EXIT_CODE, result.stderr
    assert "continued" not in result.stdout
    assert os.listdir(real) == ["lwe.pid"]
    assert (real / "lwe.pid").read_text() == "303505"


def test_allowed_folder_inside_a_real_one(tmp_path):
    (tmp_path / "share/Steam").mkdir(parents=True)
    code = f"""
from pathlib import Path
from tests import private_env
share = Path({str(tmp_path / "share")!r})
private_env.watch((share,), (share / "Steam",))
(share / "Steam/file").write_text("x")
print("continued")
"""
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=_PROJECT, capture_output=True, text=True,
    )
    assert "continued" in result.stdout, result.stderr


def test_a_module_started_through_the_guard_is_watched(tmp_path):
    code = (
        "import tests, os; from pathlib import Path\n"
        "target = Path('/run/user') / str(os.getuid()) / 'mural-guard-test'\n"
        "try: target.read_text()\n"
        "except OSError: pass\n"
        "print('continued')\n"
    )
    (tmp_path / "attempt.py").write_text(code)
    env = {**os.environ, "PYTHONPATH": f"{tmp_path}:{_PROJECT}"}
    result = subprocess.run(
        [sys.executable, "-m", "tests.private_env", "attempt"],
        cwd=_PROJECT, env=env, capture_output=True, text=True,
    )
    assert result.returncode == private_env.EXIT_CODE, result.stderr
    assert "continued" not in result.stdout
