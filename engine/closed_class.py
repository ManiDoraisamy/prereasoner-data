"""The comparison, degree and exclusion words the typed planner's question roles read (engine/sql_expansion.py,
engine/sql_rank.py), and the demonyms of the countries whose name a demonym does not begin (engine/sql_schema.py).

Negation and exclusion cues carry a constraint, so a query that drops one must still be caught (EXCLUSION_CUES).
"""
from __future__ import annotations

import re

# Degree words: "the most expensive event", "the least popular workshop", "more expensive than 4000".
DEGREE_MODIFIERS = frozenset({"most", "least", "more", "less"})


# The words for what is of a country that its name does not begin (a regular one, "Australian" or "Kenyan", the value
# index derives itself: sql_schema.SchemaGraph.value_index): "French singers" are of 'France'.
COUNTRY_DEMONYMS = {
    "Belgium": "Belgian", "Brazil": "Brazilian", "Canada": "Canadian", "Chile": "Chilean", "China": "Chinese",
    "Czech Republic": "Czech", "Denmark": "Danish", "Egypt": "Egyptian", "Finland": "Finnish", "France": "French",
    "Germany": "German", "Greece": "Greek", "Hungary": "Hungarian", "Iceland": "Icelandic", "Iran": "Iranian",
    "Iraq": "Iraqi", "Ireland": "Irish", "Israel": "Israeli", "Italy": "Italian", "Japan": "Japanese",
    "Mexico": "Mexican", "Netherlands": "Dutch", "Norway": "Norwegian", "Pakistan": "Pakistani", "Peru": "Peruvian",
    "Philippines": "Filipino", "Poland": "Polish", "Portugal": "Portuguese", "Scotland": "Scottish",
    "Spain": "Spanish", "Sweden": "Swedish", "Switzerland": "Swiss", "Thailand": "Thai", "Turkey": "Turkish",
    "Ukraine": "Ukrainian", "Vietnam": "Vietnamese", "Wales": "Welsh",
}

# Comparatives and the operator each makes with the number after "than"; the measure some describe. The quantity
# comparatives compare a count or an amount ("more than 3 models"). sql_expansion.comparative_operator reads both.
QUANTITY_COMPARATIVES = {"more": ">", "less": "<", "fewer": "<"}
COMPARATIVES = {
    "greater": ">", "higher": ">", "bigger": ">", "larger": ">", "older": ">", "heavier": ">", "taller": ">",
    "longer": ">", "later": ">", "lower": "<", "smaller": "<", "younger": "<", "lighter": "<", "shorter": "<",
    "cheaper": "<", "earlier": "<",
}

# Negation and exclusion cues. Compose's exclusion detector reads this pattern, and a semantic search never
# answers a question that uses one: similarity and word matching cannot express 'without a trench coat'. A negated
# comparative is a bound, not an exclusion: "weighing no less than 3000 and no more than 4000" is between them
# (Spider DEV 153, 2026-10-10: it asked for an exclusion, and a set difference was served), and so is any comparative
# the comparison parser reads ("not older than 35" was refused for a missing exclusion while "not higher than 35"
# passed: a second list missed half of them, review of 2026-10-10). "Never" excludes as "not" does: "artists that have
# produced a song in English but have never received a rating higher than 8" was answered by the songs rated over 8
# (held-out Spider train 48, 2026-10-18).
_BOUND = r'(?!\s+(?:' + '|'.join(sorted({**QUANTITY_COMPARATIVES, **COMPARATIVES})) + r')\s+than\b)'
EXCLUSION_CUES = re.compile(r'exclud\w*|without|\bno\b' + _BOUND + r'|\bnot\b' + _BOUND
                            + r'|\bnever\b|ignoring|not counting', re.I)
