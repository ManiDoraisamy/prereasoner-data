"""Pure, deterministic currency intent: the currency phrases of a question, and the names a rate column goes by."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Sequence

_CURRENCY_ALIASES = {
    "USD": (r"usd", r"u\.?\s*s\.?\s+dollars?", r"united\s+states\s+dollars?"),
    "EUR": (r"eur", r"euros?"),
    "GBP": (r"gbp", r"pounds?\s+sterling", r"british\s+pounds?"),
}
_ALIAS_PATTERN = "|".join(alias for aliases in _CURRENCY_ALIASES.values() for alias in aliases)
_CURRENCY_TARGET = re.compile(
    r"\b(?P<direction>in|into|to)\s+(?:the\s+)?(?P<target>" + _ALIAS_PATTERN
    + r"|[A-Za-z]{3})\b",
    re.I,
)
_EXPLICIT_CONVERSION = re.compile(
    r"\b(?:convert|converted|converting|conversion|express(?:ed)?|denominat(?:e|ed)|report(?:ed)?)\b",
    re.I,
)
_COUNT = re.compile(r"\b(?:count|number\s+of|how\s+many)\b", re.I)
_AGGREGATE_VALUE = re.compile(
    r"\b(?:total|sum|average|avg|mean|minimum|min|maximum|max|revenue|sales|turnover|"
    r"spend(?:ing)?|amount|cost|price|value)\b",
    re.I,
)
# ISO 4217 deliberately uses three-letter identifiers, several of which are also ordinary words.
# Lowercase planner tokens lose the user's original casing, so these require an uppercase spelling.
_AMBIGUOUS_ISO_WORDS = frozenset({
    "ALL", "BAM", "BOB", "COP", "CUP", "GEL", "KID", "MAD", "MOP", "PEN",
    "RON", "SOS", "TOP", "TRY",
})


# What the sheet says of a column's amounts that are in no one currency known here (engine/program/closed.py CURRENCY_ANSWERS):
# each line gives its own, another is named, or none.
CURRENCY_OWN, CURRENCY_OTHER, CURRENCY_UNSAID = "own", "other", "unsaid"


class CurrencyIntentKind(str, Enum):
    OUTPUT = "output_currency"
    FILTER = "row_filter"


@dataclass(frozen=True)
class CurrencyIntent:
    target: str
    kind: CurrencyIntentKind
    phrase: str
    rule: str
    explicit: bool
    negated: bool = False


def currency_alias_code(value: str) -> str | None:
    """The code a named currency spells ("usd", "US dollars", "euros", "British pounds"), else None.

    It reads no reference data, so the chat image, which carries this module alone, can use it."""
    text = " ".join(str(value).split())
    for code, aliases in _CURRENCY_ALIASES.items():
        if any(re.fullmatch(alias, text, re.I) for alias in aliases):
            return code
    return None


def currency_alias_codes(text: str) -> frozenset[str]:
    """Every code a named currency in ``text`` spells."""
    return frozenset(code for code, aliases in _CURRENCY_ALIASES.items()
                     if any(re.search(r"\b(?:" + alias + r")\b", str(text), re.I) for alias in aliases))


def _code(value: str) -> str | None:
    text = " ".join(str(value).split())
    alias = currency_alias_code(text)
    if alias is not None:
        return alias
    from engine.enrichment.value_types import ISO4217_CODES
    # Many ISO codes are ordinary English words (ALL, COP, GEL, MAD, PEN, TOP, TRY).
    # Generic codes therefore require their conventional uppercase spelling; named aliases above
    # remain case-insensitive.
    target = text.upper()
    if target in ISO4217_CODES and (text == target or target not in _AMBIGUOUS_ISO_WORDS):
        return target
    return None


def currency_intent(question: str | Sequence[str]) -> CurrencyIntent | None:
    """Classify a directional currency phrase as output units or a row filter.

    This is intentionally syntax-only. Whether an output request needs conversion, is already in
    the target currency, or merely annotates an otherwise unitless measure is decided from the
    chosen program and what the sheet says of its amounts by the registered currency calculation
    specification.
    """
    text = " ".join(question.split()) if isinstance(question, str) else " ".join(
        str(token) for token in question
    )
    matches = tuple(_CURRENCY_TARGET.finditer(text))
    if not matches:
        return None
    match = matches[-1]
    target = _code(match.group("target"))
    if target is None:
        return None
    explicit = bool(_EXPLICIT_CONVERSION.search(text)) or match.group("direction").lower() in {"to", "into"}
    negated = bool(re.search(r"\b(?:not|never)\s*$", text[:match.start()], re.I))
    if explicit:
        return CurrencyIntent(target, CurrencyIntentKind.OUTPUT, match.group(0),
                              "explicit-conversion", True)
    if negated:
        return CurrencyIntent(target, CurrencyIntentKind.FILTER, match.group(0),
                              "negated-row-selection", False, True)
    if _COUNT.search(text):
        return CurrencyIntent(target, CurrencyIntentKind.FILTER, match.group(0),
                              "non-scalable-count", False)
    if _AGGREGATE_VALUE.search(text):
        return CurrencyIntent(target, CurrencyIntentKind.OUTPUT, match.group(0),
                              "aggregate-output-unit", False)
    return CurrencyIntent(target, CurrencyIntentKind.FILTER, match.group(0),
                          "row-selection", False)


def names_a_currency(question: str) -> bool:
    """Whether a question may name a currency: by the phrases ``currency_intent`` reads, or by a sign or a code in capitals
    (engine/enrichment/value_types.py writes_a_currency). It decides only that the closed question is asked which currency,
    if any, the answer is wanted in (engine/program/answer.py convert_target)."""
    from engine.enrichment.value_types import writes_a_currency
    return currency_intent(question) is not None or writes_a_currency(question)


def currency_conversion_target(question: str | Sequence[str]) -> str | None:
    """Return the explicitly requested output currency, or ``None``.

    A directional phrase is required. This avoids treating a source currency in
    ``convert USD to EUR`` as the target and avoids silently interpreting ambiguous
    ``dollars`` as USD.
    """
    intent = currency_intent(question)
    return intent.target if intent is not None and intent.kind == CurrencyIntentKind.OUTPUT else None


def currency_rate_attribute(target: str) -> str:
    """Canonical direct-rate column required to express a conversion target."""
    code = str(target).strip().upper()
    from engine.enrichment.value_types import ISO4217_CODES
    if code not in ISO4217_CODES:
        raise ValueError(f"unsupported currency target: {target!r}")
    return f"rate_to_{code.lower()}"


def currency_rate_target(column_name: str) -> str | None:
    """Return the target named by a canonical ``rate_to_<iso-code>`` column."""
    match = re.fullmatch(r"rate_to_([a-z]{3})", str(column_name).strip().lower())
    if match is None:
        return None
    target = match.group(1).upper()
    from engine.enrichment.value_types import ISO4217_CODES
    return target if target in ISO4217_CODES else None
