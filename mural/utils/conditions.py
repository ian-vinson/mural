# mural/utils/conditions.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Decides which options of a wallpaper make sense right now.

Authors write conditions as small JavaScript expressions, like
``rain.value && mode.value != 2``. This understands comparisons, ``&&``,
``||``, ``!``, brackets, lists and ``includes``, and runs nothing.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

logger = logging.getLogger(__name__)

_TOKEN = re.compile(
    r"""\s*(?:
        (?P<number>\d+\.?\d*|\.\d+)
      | (?P<text>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
      | (?P<name>[A-Za-z_$][\w$]*)
      | (?P<sign>===|!==|==|!=|<=|>=|&&|\|\||[!<>()\[\],.+-])
    )""",
    re.VERBOSE,
)
_WORDS = {"true": True, "false": False, "null": None, "undefined": None}
# A condition comes from a stranger: no expression needs more than this.
_MAX_LENGTH = 4000
_MAX_DEPTH = 60


class _Unclear(Exception):
    """This isn't an expression we understand."""


def holds(condition: str, values: Mapping[str, Any]) -> bool:
    """Whether *condition* is true for *values*.

    Values are bool, float or str, as :meth:`WallpaperProperty.typed` returns
    them. An option whose condition can't be understood is shown.
    """
    if not condition.strip():
        return True
    try:
        parser = _Parser(_split(condition), values)
        result = parser.either()
        if parser.left():
            raise _Unclear(f"unexpected {parser.peek()[1]}")
        return _truth(result)
    except _Unclear as exc:
        logger.debug("Showing an option, its condition %r isn't clear: %s", condition, exc)
        return True


@lru_cache(maxsize=2048)
def _split(condition: str) -> tuple[tuple[str, str], ...]:
    if len(condition) > _MAX_LENGTH:
        raise _Unclear("too long")
    tokens = []
    text = condition.strip().rstrip(";").rstrip()
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if not match or match.lastgroup is None:
            raise _Unclear(f"unknown character {text[position]!r}")
        tokens.append((match.lastgroup, match.group(match.lastgroup)))
        position = match.end()
    return tuple(tokens)


class _Parser:
    def __init__(self, tokens: tuple[tuple[str, str], ...], values: Mapping[str, Any]) -> None:
        self._tokens = tokens
        self._values = values
        self._next = 0
        self._depth = 0

    def left(self) -> bool:
        return self._next < len(self._tokens)

    def peek(self) -> tuple[str, str]:
        return self._tokens[self._next] if self.left() else ("end", "the end")

    def _take(self, *signs: str) -> str | None:
        kind, text = self.peek()
        if kind == "sign" and text in signs:
            self._next += 1
            return text
        return None

    def _need(self, sign: str) -> None:
        if not self._take(sign):
            raise _Unclear(f"{sign} expected instead of {self.peek()[1]}")

    # Both sides are always read, so a mistake is found wherever it is.
    def either(self) -> Any:
        result = self._both()
        while self._take("||"):
            other = self._both()
            result = result if _truth(result) else other
        return result

    def _both(self) -> Any:
        result = self._equal()
        while self._take("&&"):
            other = self._equal()
            result = other if _truth(result) else result
        return result

    def _equal(self) -> Any:
        result = self._ordered()
        while sign := self._take("===", "!==", "==", "!="):
            other = self._ordered()
            same = _identical(result, other) if len(sign) == 3 else _equal(result, other)
            result = same if sign[0] == "=" else not same
        return result

    def _ordered(self) -> Any:
        result = self._opposite()
        while sign := self._take("<=", ">=", "<", ">"):
            other = self._opposite()
            if isinstance(result, str) and isinstance(other, str):
                a, b = result, other
            else:
                a, b = _number(result), _number(other)
            result = {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[sign]
        return result

    def _opposite(self) -> Any:
        self._depth += 1
        if self._depth > _MAX_DEPTH:
            raise _Unclear("too many levels")
        try:
            if self._take("!"):
                return not _truth(self._opposite())
            if self._take("-"):
                return -_number(self._opposite())
            if self._take("+"):
                return _number(self._opposite())
            return self._member(self._single())
        finally:
            self._depth -= 1

    def _member(self, value: Any) -> Any:
        while self._take("."):
            kind, name = self.peek()
            self._next += 1
            if kind != "name" or name != "includes" or not isinstance(value, (list, str)):
                raise _Unclear(f"unknown .{name}")
            self._need("(")
            wanted = self.either()
            self._need(")")
            if isinstance(value, str):
                value = _text(wanted) in value
            else:
                value = any(_identical(item, wanted) for item in value)
        return value

    def _single(self) -> Any:
        if self._take("("):
            value = self.either()
            self._need(")")
            return value
        if self._take("["):
            items = []
            while not self._take("]"):
                items.append(self.either())
                if not self._take(","):
                    self._need("]")
                    break
            return items
        kind, text = self.peek()
        self._next += 1
        if kind == "number":
            return float(text)
        if kind == "text":
            return re.sub(r"\\(.)", r"\1", text[1:-1])
        if kind != "name":
            raise _Unclear(f"unexpected {text}")
        if text in _WORDS:
            return _WORDS[text]
        if text not in self._values:
            raise _Unclear(f"there's no option {text}")
        self._need(".")
        if self.peek() != ("name", "value"):
            raise _Unclear(f"unknown {text}.{self.peek()[1]}")
        self._next += 1
        return self._values[text]


# How JavaScript compares values of different types (ECMAScript, "Abstract
# Operations"): with "==", texts and booleans count as numbers.


def _truth(value: Any) -> bool:
    return True if isinstance(value, list) else bool(value) and value == value


def _number(value: Any) -> float:
    if isinstance(value, str):
        text = value.strip()
        try:
            return float(text) if text else 0.0
        except ValueError:
            return float("nan")
    return float(value) if isinstance(value, (bool, int, float)) else float("nan")


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _identical(a: Any, b: Any) -> bool:
    if isinstance(a, bool) != isinstance(b, bool) or isinstance(a, str) != isinstance(b, str):
        return False
    return bool(a == b)


def _equal(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is b
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    return _number(a) == _number(b)
