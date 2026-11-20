"""
Flag phrases in a listing's description (FR-3.5, FR-3.6, NFR-8).

A few words in a description say more than most edits: an auction, a
withdrawal, a chain-free sale. has_changes() writes a snapshot when the
set of these phrases changes, and the email and the push name the phrase
that appeared. Any other description edit writes nothing.

A phrase counts as a whole word or words, in any case and with any
spacing between its words: "Sold at  Auction" has "sold at auction" and
"auction"; "reserved" does not have "reserve".

The phrases are a setting (flags.phrases in db/app_settings.py,
FR-10.4): FLAG_PHRASES is the default, and a run that reads the table
passes its FlagPhrases to the functions below. Both sides of a
comparison are read with the same phrases, so changing them writes no
snapshot by itself.
"""
import re
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, Iterable, List, Optional, Pattern, Tuple

FLAG_PHRASES = ("sold at auction", "auction", "reserve", "withdrawn", "no onward chain")

# A phrase is lower-case words of letters and digits, single-spaced, with
# a hyphen or an apostrophe inside a word: "no onward chain", "chain-free".
PHRASE_PATTERN = re.compile(r"^[a-z0-9]+(?:['-][a-z0-9]+)*(?: [a-z0-9]+(?:['-][a-z0-9]+)*)*$")
MAX_PHRASES = 20
MAX_PHRASE_LENGTH = 40


def normalise_phrase(phrase: str) -> str:
    """Lower case with single spaces: ' No  Onward Chain ' -> 'no onward chain'."""
    return " ".join(phrase.split()).lower()


def _pattern(phrase: str) -> Pattern:
    return re.compile(r"\b" + r"\s+".join(map(re.escape, phrase.split())) + r"\b", re.IGNORECASE)


@dataclass(frozen=True)
class FlagPhrases:
    """A set of flag phrases, in order: the order names the phrases in an
    email or a push. Two FlagPhrases are equal when their phrases are."""
    phrases: Tuple[str, ...] = FLAG_PHRASES
    _patterns: Dict[str, Pattern] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "phrases", tuple(self.phrases))
        object.__setattr__(self, "_patterns", {p: _pattern(p) for p in self.phrases})

    @classmethod
    def parse(cls, value) -> "FlagPhrases":
        """Phrases from a list of strings, normalised (normalise_phrase).
        Raises ValueError for anything else, a phrase PHRASE_PATTERN
        refuses, a repeated phrase, or more than MAX_PHRASES. An empty
        list is allowed: it turns the flag phrases off."""
        if not isinstance(value, (list, tuple)):
            raise ValueError("must be a list of phrases")
        if len(value) > MAX_PHRASES:
            raise ValueError(f"must be at most {MAX_PHRASES} phrases")
        phrases: List[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("each phrase must be text")
            phrase = normalise_phrase(item)
            if not phrase or len(phrase) > MAX_PHRASE_LENGTH or not PHRASE_PATTERN.match(phrase):
                raise ValueError(f"{item!r} is not a phrase: words of letters and digits, "
                                 f"at most {MAX_PHRASE_LENGTH} characters")
            if phrase in phrases:
                raise ValueError(f"{phrase!r} is given twice")
            phrases.append(phrase)
        return cls(tuple(phrases))

    def of(self, description: Optional[str]) -> FrozenSet[str]:
        """The phrases in a description; empty for none."""
        if not description:
            return frozenset()
        return frozenset(p for p, pattern in self._patterns.items() if pattern.search(description))

    def most_specific(self, phrases: Iterable[str]) -> List[str]:
        """The phrases in this set's order, without one that is part of
        another in the given ones: 'sold at auction' and 'auction' ->
        'sold at auction'."""
        chosen = set(phrases)
        return [
            p for p in self.phrases
            if p in chosen and not any(o != p and self._patterns[p].search(o) for o in chosen)
        ]

    def appeared(self, previous: Optional[str], current: Optional[str]) -> List[str]:
        return self.most_specific(self.of(current) - self.of(previous))

    def gone(self, previous: Optional[str], current: Optional[str]) -> List[str]:
        return self.most_specific(self.of(previous) - self.of(current))

    def changed(self, previous: Optional[str], current: Optional[str]) -> bool:
        if previous is None or current is None:
            return False
        return self.of(previous) != self.of(current)


DEFAULT_FLAGS = FlagPhrases()


def description_flags(description: Optional[str], flags: FlagPhrases = DEFAULT_FLAGS) -> FrozenSet[str]:
    """The flag phrases in a description; empty for none."""
    return flags.of(description)


def flags_appeared(previous: Optional[str], current: Optional[str],
                   flags: FlagPhrases = DEFAULT_FLAGS) -> List[str]:
    """The phrases in `current` that `previous` did not have, most
    specific only (FR-3.6)."""
    return flags.appeared(previous, current)


def flags_gone(previous: Optional[str], current: Optional[str],
               flags: FlagPhrases = DEFAULT_FLAGS) -> List[str]:
    """The phrases `previous` had and `current` no longer has."""
    return flags.gone(previous, current)


def flags_changed(previous: Optional[str], current: Optional[str],
                  flags: FlagPhrases = DEFAULT_FLAGS) -> bool:
    """FR-3.5: whether the set of phrases differs. Unknown on either side
    (no description stored, or none extracted) is no change, so a failed
    extraction cannot write a snapshot."""
    return flags.changed(previous, current)
