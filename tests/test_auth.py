# tests/test_auth.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The server must not start with a secret everybody can guess."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

AUTH = Path(__file__).parent.parent / "platform" / "auth.py"


def _load(monkeypatch, secret):
    if secret is None:
        monkeypatch.delenv("JWT_SECRET", raising=False)
    else:
        monkeypatch.setenv("JWT_SECRET", secret)
    # The server's own packages aren't needed for this.
    before = sys.modules.get("jose")
    sys.modules["jose"] = SimpleNamespace(JWTError=ValueError, jwt=None)
    try:
        spec = importlib.util.spec_from_file_location("mural_server_auth", AUTH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if before is None:
            del sys.modules["jose"]
        else:
            sys.modules["jose"] = before


@pytest.mark.parametrize(
    "secret", [None, "", "   ", "change-me-in-production", "a1b2c3d4e5f6", "x" * 64, "abab" * 20]
)
def test_refuses_to_start(monkeypatch, secret):
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        _load(monkeypatch, secret)


def test_starts_with_a_random_secret(monkeypatch):
    secret = "0f9d4c1be37a5286" * 4
    assert _load(monkeypatch, secret)._SECRET == secret
