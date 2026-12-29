"""The closed heads of a question: one choice per question each, over classes the program decoder's coordinates name.

The stock reading (engine/program/stock.py) offers every class at its uniform share; the Decisions API's answers take
their place (engine/program/closed.py api_closed). No vocabulary of any trade or language is kept here.
"""
from __future__ import annotations

from engine.llm import NONE
from engine.program.names import (A_CODE, A_COMPANY, A_COUNT, A_DATE, A_LIST, A_MONEY, A_NAME, A_NUMBER, A_PERCENT, A_PERSON, A_PLACE, A_QUANTITY, AGGREGATES, CALC_OPS, COMPARISONS, DIRECTIONS, FORMS, RANK_ENTITIES, ROW_OPS, SIZES, SLOT_AGGREGATE, SLOT_ANSWER_TYPE, SLOT_BLANK, SLOT_CALC_OP, SLOT_COMPARISON, SLOT_CONDITIONS, SLOT_DIRECTION, SLOT_ENTITY, SLOT_FORM, SLOT_ROW_OP, SLOT_SIZE)

MAX_CONDITIONS = 6
# What a question asks for, as finely as it says: what a program can state is coarse (engine/program/names.py:coarse_type), and the head's classes add up to that.
ANSWER_READINGS = (A_NUMBER, A_MONEY, A_QUANTITY, A_COUNT, A_PERCENT, A_DATE, A_NAME, A_PERSON, A_COMPANY, A_CODE, A_PLACE, A_LIST)

# One choice per question. A head with NONE may stay silent; the rest always say something.
CLOSED_HEADS: dict[str, tuple[str, ...]] = {
    SLOT_FORM: FORMS,
    SLOT_AGGREGATE: (NONE, *AGGREGATES),
    SLOT_DIRECTION: (NONE, *DIRECTIONS),
    SLOT_SIZE: SIZES,
    SLOT_ENTITY: (NONE, *RANK_ENTITIES),
    SLOT_COMPARISON: (NONE, *COMPARISONS),
    SLOT_ROW_OP: (NONE, *ROW_OPS),
    SLOT_CALC_OP: (NONE, *CALC_OPS),
    SLOT_ANSWER_TYPE: ANSWER_READINGS,
    SLOT_BLANK: (NONE, "blank", "filled", "number"),
    SLOT_CONDITIONS: tuple(str(count) for count in range(MAX_CONDITIONS + 1)),
}


__all__ = ["ANSWER_READINGS", "CLOSED_HEADS", "MAX_CONDITIONS", "NONE"]
