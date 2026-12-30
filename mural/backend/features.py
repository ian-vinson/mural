# mural/backend/features.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""What the installed engine can do.

Mural's own engine describes itself with ``--capabilities``. Of any other
engine only the options in its ``--help`` are known, and nothing is assumed
beyond them.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_OPTION = re.compile(r"--[a-z][a-z-]*")

# Without these there is no wallpaper, so they are always passed on.
_ESSENTIAL = frozenset({"--screen-root", "--bg"})


# Looked for in the help, because engines refuse to start with an unknown one.
_DECODERS = ("auto", "nvdec-copy", "vaapi-copy", "no")


@dataclass(frozen=True)
class EngineFeatures:
    """Options, commands and version of one engine. Empty if unknown."""

    name: str = ""
    version: str = ""
    options: frozenset[str] = frozenset()
    commands: frozenset[str] = frozenset()
    events: frozenset[str] = frozenset()
    choices: dict[str, list[str]] = field(default_factory=dict)
    transitions: tuple[str, ...] = ()

    @classmethod
    def ask(cls, binary: Path) -> EngineFeatures:
        """Ask the engine at *binary*."""
        try:
            described = json.loads(_run(binary, "--capabilities", stderr=False))
            features = cls(
                name=str(described["name"]),
                version=str(described["version"]),
                options=frozenset(map(str, described["options"])),
                commands=frozenset(map(str, described["commands"])),
                events=frozenset(map(str, described.get("events", ()))),
                choices={
                    str(option): [str(value) for value in values]
                    for option, values in described.get("choices", {}).items()
                },
                transitions=tuple(map(str, described.get("transitions", ()))),
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            text = _run(binary, "--help")
            features = cls(
                options=frozenset(_OPTION.findall(text)),
                choices={"--hwdec": [value for value in _DECODERS if value in text]},
            )
        logger.info(
            "Engine: %s %s, %d options, commands: %s",
            features.name or "unknown", features.version, len(features.options),
            ", ".join(sorted(features.commands)) or "none",
        )
        return features

    def allows(self, option: str, value: str | None = None) -> bool:
        """Whether the engine has *option*, and takes *value* if it lists its choices."""
        if option not in self.options:
            return False
        return value is None or option not in self.choices or value in self.choices[option]

    def filter(self, arguments: Iterable[str]) -> list[str]:
        """Leave out options the engine doesn't have, with their values.

        Some engines don't start with an option they don't know. If nothing is
        known about the engine, everything stays.
        """
        if not self.options:
            return list(arguments)
        kept: list[str] = []
        keep = True
        for argument in arguments:
            if argument.startswith("--"):
                keep = argument in _ESSENTIAL or argument in self.options
                if not keep:
                    logger.warning("The engine doesn't have %s, leaving it out", argument)
            if keep:
                kept.append(argument)
        return kept

    def describe(self) -> dict[str, Any]:
        """For the app, as plain data."""
        return {
            "name": self.name,
            "version": self.version,
            "options": sorted(self.options),
            "commands": sorted(self.commands),
            "events": sorted(self.events),
            "choices": self.choices,
            "transitions": list(self.transitions),
        }


def engine_problem(binary: Path) -> str:
    """Why *binary* can't be used as the engine, for people to read. Empty if it can."""
    if not binary.exists():
        return "This file doesn't exist."
    if not binary.is_file() or not os.access(binary, os.X_OK):
        return "This isn't a program that can be started."
    if "--screen-root" not in EngineFeatures.ask(binary).options:
        return "This program isn't a wallpaper engine that Mural can use."
    return ""


def _run(binary: Path, option: str, stderr: bool = True) -> str:
    try:
        result = subprocess.run(
            [str(binary), option], stdin=subprocess.DEVNULL, capture_output=True, timeout=5
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (result.stdout + (result.stderr if stderr else b"")).decode("utf-8", "replace")
