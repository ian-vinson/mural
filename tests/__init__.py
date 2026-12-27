"""Mural's tests. Importing this makes sure they can't touch the real desktop."""

from tests import private_env

private_env.check()
private_env.watch()
