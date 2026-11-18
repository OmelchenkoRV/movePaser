"""
Flag phrases in a listing's description (FR-3.5, FR-3.6, NFR-8).

A few words in a description say more than most edits: an auction, a
withdrawal, a chain-free sale. has_changes() writes a snapshot when the
set of these phrases changes, and the email and the push name the phrase
that appeared. Any other description edit writes nothing.

A phrase counts as a whole word or words, in any case and with any
spacing between its words: "Sold at  Auction" has "sold at auction" and
"auction"; "reserved" does not have "reserve".
"""
import re
from typing import FrozenSet, List, Optional

FLAG_PHRASES = ("sold at auction", "auction", "reserve", "withdrawn", "no onward chain")

_PATTERNS = {
    phrase: re.compile(r"\b" + r"\s+".join(map(re.escape, phrase.split())) + r"\b", re.IGNORECASE)
    for phrase in FLAG_PHRASES
}


def description_flags(description: Optional[str]) -> FrozenSet[str]:
    """The flag phrases in a description; empty for none."""
    if not description:
        return frozenset()
    return frozenset(phrase for phrase, pattern in _PATTERNS.items() if pattern.search(description))


def _most_specific(phrases) -> List[str]:
    """The phrases in FLAG_PHRASES order, without one that is part of
    another in the set: 'sold at auction' and 'auction' -> 'sold at
    auction'."""
    chosen = set(phrases)
    return [
        p for p in FLAG_PHRASES
        if p in chosen and not any(o != p and _PATTERNS[p].search(o) for o in chosen)
    ]


def flags_appeared(previous: Optional[str], current: Optional[str]) -> List[str]:
    """The phrases in `current` that `previous` did not have, most
    specific only (FR-3.6)."""
    return _most_specific(description_flags(current) - description_flags(previous))


def flags_gone(previous: Optional[str], current: Optional[str]) -> List[str]:
    """The phrases `previous` had and `current` no longer has."""
    return _most_specific(description_flags(previous) - description_flags(current))


def flags_changed(previous: Optional[str], current: Optional[str]) -> bool:
    """FR-3.5: whether the set of phrases differs. Unknown on either side
    (no description stored, or none extracted) is no change, so a failed
    extraction cannot write a snapshot."""
    if previous is None or current is None:
        return False
    return description_flags(previous) != description_flags(current)
