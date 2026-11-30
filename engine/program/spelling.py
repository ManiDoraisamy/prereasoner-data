"""A misspelt word and the words it may mean: one edit away, two from a long word, the first letter kept.

The one rule for a near spelling, read by the own-data word index (engine/program/index.py: a question's word against
a table's words) and by the cell-side bridge (engine/entities.py: an uploaded cell against the knowledgebase's city
names). It reads characters only, in any script; no word is listed.
"""
from __future__ import annotations

from collections.abc import Iterable

SHORTEST = 5        # a shorter word has no misspelling: one edit of four letters is another word as often as a slip
LONG = 8            # from this length a word may hold two edits


def edits_allowed(word: str) -> int:
    """How many edits a misspelling of ``word`` may hold: none for a short word or a number, one, two from a long word."""
    if len(word) < SHORTEST or word.isdigit():
        return 0
    return 2 if len(word) >= LONG else 1


def within(a: str, b: str, most: int) -> int | None:
    """The edit distance between two words, a swap of neighbours counting one, or None past most."""
    previous2, previous = None, list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            cost = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (x != y))
            if previous2 is not None and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, previous2[j - 2] + 1)
            current.append(cost)
        if min(current) > most:
            return None
        previous2, previous = previous, current
    return previous[-1] if previous[-1] <= most else None


LETTER_SLOTS = 32   # a word's letters are counted in this many slots (a letter's slot is its code point modulo it)


def letter_counts(word: str) -> bytes:
    """How many of each letter a word holds, one byte a slot. One edit moves the counts by at most two (a letter taken
    away and another put in; a swap of neighbours moves none), so two words within ``most`` edits differ by at most
    ``2 * most`` over their slots: a held word past that is not compared letter by letter."""
    counts = [0] * LETTER_SLOTS
    for letter in word:
        slot = ord(letter) % LETTER_SLOTS
        counts[slot] = min(counts[slot] + 1, 255)
    return bytes(counts)


def near_spellings(word: str, held: Iterable[str], most: int) -> list[tuple[int, str]]:
    """(edits, held word) of each of ``held`` that begins as ``word`` does and stands within ``most`` edits of it."""
    found = []
    for other in held:
        if other[:1] == word[:1]:
            distance = within(word, other, most)
            if distance is not None:
                found.append((distance, other))
    return found


__all__ = ["LETTER_SLOTS", "LONG", "SHORTEST", "edits_allowed", "letter_counts", "near_spellings", "within"]
