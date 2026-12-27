# platform/auth.py — JWT authentication helpers
# MIT License

from __future__ import annotations
import os
from typing import Any

from jose import JWTError, jwt

_ALGORITHM = "HS256"
_MIN_SECRET_BYTES = 32  # RFC 7518, 3.2: at least as long as the hash


def _read_secret() -> str:
    """Return ``JWT_SECRET``. Whoever knows it can log in as anybody.

    Raises:
        RuntimeError: It isn't set or too easy to guess, so the server must not start.
    """
    secret = os.environ.get("JWT_SECRET", "").strip()
    if len(secret.encode()) < _MIN_SECRET_BYTES or len(set(secret)) < 10:
        raise RuntimeError(
            "Set the environment variable JWT_SECRET to a random text, for example one from: "
            "python3 -c 'import secrets; print(secrets.token_hex(32))'"
        )
    return secret


_SECRET = _read_secret()


def create_token(user_id: str) -> str:
    """Return a signed JWT for *user_id*."""
    return jwt.encode({"sub": user_id}, _SECRET, algorithm=_ALGORITHM)


def verify_token(token: str) -> str | None:
    """Return the user_id encoded in *token*, or ``None`` if invalid."""
    try:
        payload: dict[str, Any] = jwt.decode(token, _SECRET, algorithms=[_ALGORITHM])
        return payload.get("sub")
    except JWTError:
        return None
