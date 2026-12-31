# mural/core/smart.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Finds the wallpapers that belong to a word, for smart playlists.

Only words count: those in the name, the tags and the description, and the lists of
related ones in ``themes.txt``. Nothing leaves this PC and nobody looks at pictures.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mural.utils import saved
from mural.utils.properties import read_project
from mural.utils.workshop import wallpaper_key

if TYPE_CHECKING:
    from mural.core.playlist import Playlist
    from mural.core.ratings import Ratings

logger = logging.getLogger(__name__)

THEMES_FILE = Path(__file__).with_name("themes.txt")
# The user's own words, by theme: {"Cars": {"added": [], "removed": []}}
WORDS_FILE = Path("~/.config/mural/theme-words.json").expanduser()
VERSION = 1

SUGGESTIONS = 8
SMALLEST_SUGGESTION = 5
# A playlist of a third of everything says little.
_LARGEST_PART = 1 / 3
# Two suggestions are too similar if so much of the smaller one is in the other.
_SAME = 0.6


# --- words ------------------------------------------------------------------------

_KANJI = "\u2e80-\u2fdf\u3005-\u3007\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_KATAKANA = "\u30a1-\u30fa\u30fc-\u30fe"
_KANA = f"\u3041-\u309f{_KATAKANA}"
_HANGUL = "\u1100-\u11ff\u3130-\u318f\uac00-\ud7af"
# Everything whose words are apart from each other. A Chinese character beside one doesn't belong to it.
_LETTERS = f"[^\\W\\d_{_KANJI}{_KANA}{_HANGUL}]"
_HUMP = re.compile(r"(?<=[a-z])(?=[A-Z])")
_MARKUP = re.compile(r"\[/?[a-z*0-9]+(?:=[^\]]*)?\]", re.IGNORECASE)
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


def plain(text: str) -> str:
    """Without capitals, accents and different ways to write the same character."""
    letters = []
    for char in unicodedata.normalize("NFKC", text).casefold():
        if "\u00c0" <= char < "\u0250":
            char = unicodedata.normalize("NFKD", char)[0]
        letters.append(char)
    return "".join(letters)


def _pattern(word: str) -> str:
    """Finds *word*, but not as a part of another one."""
    word = plain(word).strip()
    parts = [re.escape(part) for part in re.split(r"[\W_]+", word) if part]
    if not parts:
        return ""
    found = r"[\W_]*".join(parts)
    if re.fullmatch(f"[{_KATAKANA}]+", word):  # カー is in スカート, too
        return f"(?<![{_KATAKANA}]){found}(?![{_KATAKANA}])"
    first, last = word[0], word[-1]
    before = f"(?<!{_LETTERS})" if re.match(_LETTERS, first) else r"(?<!\d)" if first.isdigit() else ""
    if re.match(_LETTERS, last):
        plural = "(?:'?s|es)?" if len(word) > 2 and last.isascii() else ""
        after = f"{plural}(?!{_LETTERS})"
    else:
        after = rf"(?!\d|{_LETTERS})" if last.isdigit() else ""
    return before + found + after


def _any_of(words: Iterable[str]) -> re.Pattern[str] | None:
    patterns = filter(None, map(_pattern, sorted(set(words), key=len, reverse=True)))
    whole = "|".join(patterns)
    return re.compile(whole) if whole else None


# --- themes -----------------------------------------------------------------------


@dataclass(frozen=True)
class Theme:
    """A list of words that belong together, see ``themes.txt``."""

    name: str
    called: tuple[str, ...] = ()
    words: tuple[str, ...] = ()
    unsure: tuple[str, ...] = ()
    never: tuple[str, ...] = ()
    inside: tuple[str, ...] = ()
    suggest: bool = True
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()

    @cached_property
    def _sure(self) -> re.Pattern[str] | None:
        return _any_of({*self.words, *self.added} - set(self.removed))

    @cached_property
    def _unsure(self) -> re.Pattern[str] | None:
        return _any_of(set(self.unsure) - set(self.removed) - set(self.added))

    @cached_property
    def _never(self) -> re.Pattern[str] | None:
        return _any_of(set(self.never) - set(self.added))

    def in_text(self, text: str) -> tuple[list[str], list[str]]:
        """The words of this theme in *text*, and those that only count together with another one."""
        if self._never is not None:
            text = self._never.sub("\n", text)
        return tuple(
            list(dict.fromkeys(found[0] for found in pattern.finditer(text))) if pattern else []
            for pattern in (self._sure, self._unsure))


_KEYS = {"called", "words", "unsure", "never", "in", "suggest"}


def parse(text: str) -> list[Theme]:
    """The themes in *text*. Raises ``ValueError`` with the line that is wrong."""
    found: list[dict[str, Any]] = []
    key = ""
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith("["):
            found.append({"name": line.strip().strip("[]").strip()})
            key = ""
            continue
        if not line[0].isspace():
            key, colon, line = line.partition(":")
            if not colon or key not in _KEYS or not found:
                raise ValueError(f"line {number} is neither a [Theme] nor one of {', '.join(sorted(_KEYS))}")
        elif not key:
            raise ValueError(f"line {number} belongs to nothing")
        found[-1].setdefault(key, []).extend(word.strip() for word in line.split(",") if word.strip())
    return [
        Theme(one["name"], *(tuple(one.get(key, ())) for key in ("called", "words", "unsure", "never", "in")),
              one.get("suggest") != ["no"])
        for one in found
    ]


@lru_cache(maxsize=1)
def _built_in() -> tuple[Theme, ...]:
    return tuple(parse(THEMES_FILE.read_text(encoding="utf-8")))


def _own_words() -> dict[str, dict[str, tuple[str, ...]]]:
    return {
        name: {key: tuple(w for w in one.get(key) or () if isinstance(w, str)) for key in ("added", "removed")}
        for name, one in saved.read(WORDS_FILE, VERSION).items() if isinstance(one, dict)
    }


_known: tuple[Any, list[Theme]] | None = None


def themes() -> list[Theme]:
    """All themes, with what the user added and removed."""
    global _known
    try:
        stat = WORDS_FILE.stat()
        state = (str(WORDS_FILE), stat.st_mtime_ns, stat.st_size, stat.st_ino)
    except OSError:
        state = (str(WORDS_FILE),)
    if _known is None or _known[0] != state:
        own = _own_words()
        made = [
            Theme(t.name, t.called, t.words, t.unsure, t.never, t.inside, t.suggest, **own.pop(t.name, {}))
            for t in _built_in()
        ]
        made += [Theme(name, **words) for name, words in own.items()]
        _known = (state, made)
    return _known[1]


def theme_called(word: str) -> Theme | None:
    """The theme somebody means who types *word*."""
    wanted = _same_word(word)
    if not wanted:
        return None
    everything = themes()
    for names in (lambda t: (t.name,), lambda t: t.called):
        for theme in everything:
            if wanted in map(_same_word, names(theme)):
                return theme
    return None


def _same_word(word: str) -> str:
    """The same for "Car" and "cars"."""
    word = " ".join(re.split(r"[\W_]+", plain(word))).strip()
    return word[:-1] if len(word) > 3 and word.isascii() and word.endswith("s") and not word.endswith("ss") else word


def save_words(name: str, added: Iterable[str], removed: Iterable[str]) -> None:
    """Remember the user's own words of a theme. A new name makes a new theme. Raises ``OSError``."""
    items = {theme: {key: list(words) for key, words in one.items()} for theme, one in _own_words().items()}
    items[name] = {"added": sorted(set(added)), "removed": sorted(set(removed))}
    if not any(items[name].values()):
        del items[name]
    saved.write(WORDS_FILE, VERSION, items)


# --- wallpapers -------------------------------------------------------------------

NAME, TAG, DESCRIPTION = "in the name", "as a tag", "in the description"


@dataclass(frozen=True)
class Described:
    """What is written about a wallpaper."""

    path: str
    title: str
    tags: tuple[str, ...] = ()
    description: str = ""

    @cached_property
    def places(self) -> tuple[tuple[str, str], ...]:
        """Each text to look in, and what it is. The best comes first."""
        return (
            (NAME, plain(self.title)),
            (TAG, "\n".join(map(plain, self.tags))),
            (DESCRIPTION, plain(_LINK.sub(" ", _MARKUP.sub(" ", self.description)))),
        )

    @cached_property
    def apart(self) -> str:
        """The name with "NeonCar" as two words, or nothing if it has no such word."""
        apart = _HUMP.sub(" ", self.title)
        return "" if apart == self.title else plain(apart)


_described: dict[str, tuple[Any, Described]] = {}


def describe(path: str) -> Described:
    """What is written about the wallpaper at *path*. Only read again if it changed."""
    file = Path(path)
    source = file / "project.json" if file.is_dir() else file
    try:
        stat = source.stat()
        state = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        state = None
    before = _described.get(path)
    if before is not None and state is not None and before[0] == state:
        return before[1]
    project = read_project(file) if file.is_dir() else {}
    tags = project.get("tags")
    made = Described(
        path, str(project.get("title") or file.stem),
        tuple(map(str, tags)) if isinstance(tags, list) else (), str(project.get("description") or ""),
    )
    _described[path] = (state, made)
    return made


# --- looking ----------------------------------------------------------------------


@dataclass(frozen=True)
class Match:
    """A wallpaper that belongs to what was typed.

    Attributes:
        reason: In words, for example ``“Porsche” in the name (Cars)``.
        is_sure: ``False`` if only the description says so. Those often mention other wallpapers.
    """

    path: str
    title: str
    reason: str
    is_sure: bool = True


@dataclass(frozen=True)
class Search:
    """What was typed, and everything that is looked for because of it."""

    typed: str
    # One of the outer ones has to be there, with all of its inner ones.
    ways: tuple[tuple[tuple[Theme, ...], ...], ...] = field(default=(), repr=False)

    def match(self, wallpaper: Described) -> Match | None:
        for way in self.ways:
            reasons = [_reason(themes_, wallpaper) for themes_ in way]
            if reasons and all(reasons):
                return Match(
                    wallpaper.path, wallpaper.title, ", ".join(dict.fromkeys(reason for reason, _ in reasons)),
                    all(sure for _, sure in reasons))
        return None

    def matches(self, wallpapers: Iterable[Described], hidden: Callable[[str], bool] = lambda _path: False) -> list[Match]:
        """Those of *wallpapers* that belong to it and aren't *hidden*, the surest first."""
        found = [match for one in wallpapers if (match := self.match(one)) and not hidden(match.path)]
        return sorted(found, key=lambda match: (not match.is_sure, plain(match.title), match.path))


def _reason(group: Sequence[Theme], wallpaper: Described, places: int = 3) -> tuple[str, bool] | None:
    """The best reason why *wallpaper* belongs to one of the themes, and whether that is sure."""
    unsure: list[list[tuple[str, str]]] = [[] for _ in group]
    for place, text in wallpaper.places[:places]:
        for theme, maybe in zip(group, unsure, strict=True):
            sure, others = theme.in_text(text)
            if sure:
                return _in_words([(sure[0], place)], theme), place != DESCRIPTION
            if place == NAME and wallpaper.apart:
                # "YessirSupra" can be a name, but "CorgiPuppy" is a dog.
                others = list(dict.fromkeys([*others, *(word for words in theme.in_text(wallpaper.apart) for word in words)]))
            known = {word for word, _ in maybe}
            maybe += [(word, place) for word in others if word not in known]
            # Long descriptions have two such words by chance.
            if len(maybe) > 1 and maybe[0][1] != DESCRIPTION:
                return _in_words(maybe[:2], theme), place != DESCRIPTION
    return None


def _in_words(found: Sequence[tuple[str, str]], theme: Theme) -> str:
    if len({place for _, place in found}) == 1:
        text = " and ".join(f"“{word}”" for word, _ in found) + f" {found[0][1]}"
    else:
        text = " and ".join(f"“{word}” {place}" for word, place in found)
    return f"{text} ({theme.name})" if theme.name else text


def search(typed: str) -> Search:
    """What to look for if somebody types this. A comma means "or"."""
    ways: list[tuple[tuple[Theme, ...], ...]] = []
    for one in re.split(r"[,;、，]", typed):
        one = one.strip()
        if not one:
            continue
        ways.append((_group(one),))
        words = one.split()
        if len(words) > 1 and theme_called(one) is None:
            ways.append(tuple(_group(word) for word in words))
    return Search(typed.strip(), tuple(ways))


def _group(word: str) -> tuple[Theme, ...]:
    """The word itself, its theme and the themes in that one."""
    theme = theme_called(word)
    # Whoever types "FPS" means games, not every text with "60 FPS": a list of ours knows better.
    ours = theme is not None and any(theme.name == one.name for one in _built_in())
    itself = () if ours else (Theme("", words=(word, _same_word(word))),)
    return (*itself, *([theme, *parts_of(theme)] if theme is not None else ()))


def parts_of(theme: Theme) -> list[Theme]:
    return [one for one in themes() if theme.name in one.inside]


# --- suggestions ------------------------------------------------------------------


@dataclass(frozen=True)
class Suggestion:
    """A playlist Mural offers."""

    name: str
    matches: tuple[Match, ...]


def suggestions(
    wallpapers: Sequence[Described], hidden: Callable[[str], bool], there: Iterable[Iterable[str]] = (),
) -> list[Suggestion]:
    """Up to eight playlists that could be made of *wallpapers*, the largest first.

    Args:
        hidden: Whether a wallpaper isn't shown because of its age rating.
        there: The wallpapers of each playlist there is already. Nothing similar is offered.
    """
    shown = [one for one in wallpapers if not hidden(one.path)]
    offers = []
    for theme in themes():
        if theme.suggest:
            group = (theme, *parts_of(theme))
            # Without the descriptions: those are never sure, and take most of the time.
            found = tuple(
                Match(one.path, one.title, reason[0]) for one in shown if (reason := _reason(group, one, places=2)))
            if SMALLEST_SUGGESTION <= len(found) <= max(SMALLEST_SUGGESTION, len(shown) * _LARGEST_PART):
                offers.append(Suggestion(theme.name, found))
    offers.sort(key=lambda offer: (-len(offer.matches), offer.name))
    taken = [set(paths) for paths in there]
    chosen: list[Suggestion] = []
    for offer in offers:
        paths = {match.path for match in offer.matches}
        if any(len(paths & other) > _SAME * min(len(paths), len(other)) for other in taken if other):
            continue
        taken.append(paths)
        chosen.append(offer)
        if len(chosen) == SUGGESTIONS:
            break
    return chosen


# --- new wallpapers ---------------------------------------------------------------


class Joiner:
    """Puts new wallpapers in the smart playlists they match."""

    def __init__(self) -> None:
        # What didn't match, by what was looked for
        self._others: dict[str, tuple[Any, set[Described]]] = {}

    def update(self, playlist: Playlist, wallpapers: Iterable[str], ratings: Ratings) -> tuple[int, int]:
        """How many joined, and how many left as the age rating filter hides them now."""
        smart = playlist.smart
        if smart is None or not smart.joins:
            return 0, 0
        there = {wallpaper_key(path) for path in playlist.wallpaper_paths}
        unwanted, by_hand = ({wallpaper_key(path) for path in paths} for paths in (smart.removed, smart.added))
        state = themes()
        before, others = self._others.get(smart.typed, (None, set()))
        if before is not state:
            others = set()
        self._others[smart.typed] = state, others
        look, new = search(smart.typed), []
        for path in wallpapers:
            key = wallpaper_key(path)
            if key in there or key in unwanted:
                continue
            if key not in by_hand:
                one = describe(path)
                if one in others:
                    continue
                match = look.match(one)
                if match is None or not match.is_sure:
                    others.add(one)
                    continue
            if not ratings.hides(path):
                new.append(path)
        stay = [path for path in playlist.wallpaper_paths if not ratings.hides(path)]
        left = len(playlist.wallpaper_paths) - len(stay)
        if new or left:
            playlist.replace([*stay, *new])
        return len(new), left
