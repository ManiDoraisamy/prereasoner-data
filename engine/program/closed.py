"""The closed questions: the ONE owner of what the Decisions API (engine/llm.py decide) is asked about a question and how
its probabilities come back into the engine. The API writes no text, no SQL and no program: every question is a closed
choice among options this module built from the sheet and the stock reading, and every answer is a probability per option.

Two records, both over the same description of the sheet (``sheet_state``: each table's tab, line count, and per column
its header, kind and three example cells; on a workbook of several tabs, the tab in view):

  reading record   one question per decoder slot the stock reading scored (form, aggregate, answer type, direction,
                   table, measure, key, shown, filter, value, line, section, quantifier, neighbour, comparison, blank,
                   calc_op, entity), its options exactly the coordinates the reading wrote for that slot plus the closed
                   lists only the API reads, so each probability maps back onto a coordinate the decoder reads; and the
                   added questions for what no slot offers: a number written as a word, a period written in words (on a
                   workbook with days, or with a column of year numbers), a day written with its month as a word and how a
                   date is restricted to it, a year compared with a column of year numbers, how many cell values are
                   named, and whether a line's figure is a percent of a rate. A second call asks which set of the value
                   question's likeliest values the question names. The said call, over the question alone, asks which
                   of its own words answer a versus when one figure is above the other and which when below. The order
                   call, over the question alone, asks whether it takes lines by where they stand in a table: the
                   first ones or the last.
  choice record    one question over the candidates that ran (at most CHOOSE_K, decoder order): each one's read-as
                   sentence and a preview of the answer it returns, and none.

``fused_reading`` turns the reading record's answers into the decoder's reading: on every slot the API answered, the
option's term W * (log p - log 1/n) replaces the stock score (the value slot is read against none: W * (log p - log
p(none))); an added question's option joins the reading only when the API holds it likelier than none. ``choose_answer``
is the decision: a candidate's probability is summed over the listed candidates that return the same answer; the
likeliest answer is always given, with its mark: the fitted formula's probability that it is right
(engine/program/mark.py, over the reading call's and the choice call's probabilities) under its three cuts. Very likely
wrong (ERRED), it is never asked back for (owner, 2026-11-21: "never ask back unless the question is wrong"), it is
retried (engine/retry.py) and, when the retry cannot answer, served marked as such.

W is the CLEF path's own, fixed before the Decisions measurement (decisions-probe-20261118), picked on Enron.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import combinations

from engine.named.names import CLOSED_HEADS, NONE
from engine.named.reader import NamedReading
from engine.program.catalog import KIND_FAMILY, KIND_TABLE, Catalog
from engine.program.decoder import NAMED_VALUES_MOST, table_reach
from engine.program.index import WORD, index_of
from engine.program.language import PERIOD_FIRST, PERIOD_LAST, SECTION, Col, PeriodSpan, Program, columns_of, peers_name, period_from_name, tables_of
from engine.program.names import (SLOT_VALUE, LE, GE, SLOT_SETTLED, SLOT_BOUNDS, EACH_BOUND, OVER, ANYWHERE, STARTS, ENDS, SLOT_CONTAINS, SLOT_CALC_OP, SLOT_SIZE, STATED_BY_SIZE, BETWEEN, DEVIATION, EVERY_COLUMN, FIRST, GT, LAST, LT, MEDIAN, PERCENT_OP, RUN, SLOT_AGGREGATE, SLOT_COMPARISON, SAID_ABOVE, SAID_BELOW, SLOT_ANSWER_TYPE, SLOT_LISTING, SLOT_MEASURE, SLOT_NAMED, MANY_NAMED, SLOT_NTH, SLOT_NUMBER, SLOT_ORDER, SLOT_PEERS, SLOT_PERIOD, SLOT_PLACES, SLOT_UNIT,
                                  SLOT_ROW_OP, SLOT_SAID, SLOT_SHOWN, coarse_type, contains_parts, coordinate, SLOT_TIE, TIE_DOWN, TIE_UP)
from engine.program.names import (AVG, COUNT, EITHER_OR, GRAIN_WEEKDAY, KEPT_OVERALL, KEPT_REPEATED, KEPT_SINGLE, LENGTH_CHARACTERS, LENGTH_WORDS, MAX, MIN, PLACE_HELD, SLOT_EITHER, SLOT_GRAIN,
                                  SLOT_GROUPS, SLOT_LENGTH, SLOT_OWN, SLOT_PLACE, SUM)
from engine.program.names import (CHANGE_SHARE, EXTENT_DAYS, GRAIN_MONTH, GRAIN_YEAR, PAIRS_COUNTED, PAIRS_EACH, PAIRS_RANKED, SLOT_CHANGE, SLOT_EXTENT, SLOT_PAIRS,
                                  SLOT_PER)
from engine.program.names import PERCENTILE_LEVELS, RELATION_CORRELATION, SLOT_PERCENTILE, SLOT_RELATION
from engine.program.names import HIGHEST, LOWEST, SLOT_TAKEN
from engine.program.names import PRODUCT_LINES, PRODUCT_WEIGHTED, SLOT_PRODUCT
from engine.program.names import GRAIN_HOUR, HOURS_BEFORE, HOURS_FROM, SLOT_HOUR_BEFORE, SLOT_HOUR_FROM
from engine.program.names import BOTH_AND, BOTH_WITHOUT, SLOT_BOTH
from engine.program.names import MULTIPLES, SLOT_MULTIPLE
from engine.program.names import DEVIATION_COUNTS, SLOT_DEVIATIONS
from engine.program.names import SLOT_WITHIN, WITHIN_SHARE
from engine.program.names import APART_FIGURE, APART_LINES, SLOT_APART
from engine.program.names import GAP_DIFFERENCE, GAP_RATIO, SLOT_GAP
from engine.program.names import SLOT_TAKEN_BY
from engine.program.names import SHEET_BLANKS, SHEET_COLUMNS, SLOT_SHEET
from engine.program.output import ordinal
from engine.program.scoring import Reading
from engine.program.semantics import fold, number_text
from engine.program.words import WRITTEN_YEAR, YEARS_FROM, written_days
from engine.sheet.compiler import key_values
from engine.sheet.names import AXIS_PERIOD, AXIS_SEQUENCE, P_DAY, P_MONTH, P_QUARTER, P_RANGE, P_WEEKDAY, P_YEAR, V_NUMBER

W = 2.0                    # an API probability's weight on the decoder's reading
CHOOSE_K = 50              # candidates the choice offers
P_FLOOR = 1e-4             # a probability is read no smaller than this
SCORE_DIGITS = 4
ANSWERED, WARNED, ERRED = "answered", "warned", "erred"

# ------------------------------------------------------------------------------------------- the sheet's description
EXAMPLES, CELL_CHARS, MAX_COLUMNS = 3, 30, 60
TITLE_CHARS = 160          # a table's title in the scale call, its unit with it ("Fiscal Years 2020 to 2024 ($000)"), clipped
FAMILY_TABS_NAMED = 3      # a family table merging more tabs is named by its first and last
FAMILY_TABS_LISTED = 12
# The one rule for which of a workbook's tabs a question asks about: the reading and the choice are told it (sheet_state),
# and the retry (engine/retry.py SYSTEM). Until 2026-12-25 it spoke of a question that names no tab alone, so one that
# writes a column of another tab was answered from a column of like meaning on the open one: "What is the total amount?"
# with Orders open added up its Revenue, and the only Amount stands on Q1/Q2.
TAB_IN_VIEW_CONVENTION = ("A question asks about the tab it names, or the only tab that has the column it names (a word for "
                          "the calculation, as total, average or count, names no column). Any other question that tables "
                          "on several tabs could answer alike asks about the tab in view.")


def sheet_state(catalog: Catalog, question: str, active_sheet: str | None = None) -> dict:
    """STATE of both records: the question and each table's tab, line count and columns (id, header, kind, three example
    cells). A family table is named by all the tabs it merges, as the engine's read-as names it. A workbook whose data
    tables sit on two tabs or more also names the tab in view (the client's active sheet when it is one of them, else the
    tab of the first data table) and which tab a question asks about (TAB_IN_VIEW_CONVENTION); a workbook on one tab
    is described without them. The request carries the tab in view (engine/prepared.py RequestDatabase.active_sheet)."""
    tables = []
    for table in catalog.tables:
        columns = []
        for position, column in enumerate(table.columns[:MAX_COLUMNS]):
            seen: list[str] = []
            for text in table.texts[position]:
                if text and text not in seen:
                    seen.append(text[:CELL_CHARS])
                if len(seen) >= EXAMPLES:
                    break
            columns.append({"id": f"{table.id}.{position}", "header": column.name, "kind": getattr(column, "kind", ""), "examples": seen})
        entry = {"table": table.id, "tab": table.tab, "lines": len(table.lines), "columns": columns}
        tabs = list(dict.fromkeys(line.tab for line in table.lines)) if table.kind == KIND_FAMILY else []
        if len(tabs) > 1:
            entry["tab"] = " + ".join(tabs) if len(tabs) <= FAMILY_TABS_NAMED else f"{tabs[0]} to {tabs[-1]} ({len(tabs)} tabs)"
            entry["merges tabs"] = tabs[:FAMILY_TABS_LISTED]
        tables.append(entry)
    state = {"question": question, "workbook": tables}
    data = [table for table in catalog.tables if table.kind in (KIND_TABLE, KIND_FAMILY) and table.lines]
    tabs = list(dict.fromkeys(line.tab for table in data for line in table.lines))
    if len(tabs) < 2:
        return state
    return {**state, "tab in view": active_sheet if active_sheet in tabs else data[0].tab, "convention": TAB_IN_VIEW_CONVENTION}


# ------------------------------------------------------------------------------------------------- the reading record
FIELDS = {
    "form": "What kind of answer does the question ask for? show = values or rows read from the sheet; agg = one number "
            "aggregated over the kept rows; rank = the top or bottom row, group or column; calc = a difference, sum or ratio of two numbers.",
    "aggregate": "Which aggregate does the question compute over the kept rows, if any?",
    "answer_type": "What type of thing is the answer?",
    "direction": "If the question ranks or orders, which end does it want?",
    "table": "Which table of the workbook holds the answer?",
    "measure": "Which column holds the numbers the question adds up, averages, counts distinct, or ranks by? none if no number column is computed.",
    "key": "Which column names the things the answer lists, groups by or ranks? none if the answer names no such things.",
    "shown": "Which column's values does the answer show? none if the answer shows no column's values.",
    "filter": "Which column does the question restrict to some rows (by a value, a number, a date or a period)? none if it keeps every row.",
    "value": "Which cell value does the question's restriction refer to? none if it names no cell value.",
    "line": "Which printed line (a total, subtotal or labelled line) does the question read? none if it reads no printed line.",
    "section": "Which section or band of the sheet does the question restrict to? none if none.",
    "quantifier": "If the question asks a yes or no, what does it ask of the kept rows? any = some row meets it; no = no row "
                  "does; every = every row it names also meets one more condition; versus = a number against a stated "
                  "number; is = the top row's value (the oldest one, the most common one) is a stated value or compares with a stated number. none if it does not ask a yes or no.",
    "neighbour": "Does the question read the line just below or just above the line it names (the next one, the one "
                 "after, the following one; the previous one, the one before, the preceding one)? after = the line "
                 "below it; before = the line above it. none if it reads the line it names itself.",
}
CONDITION_FIELDS = {
    "comparison": "Does the question restrict rows by comparing, or by excluding the value it names? != = every row "
                  "other than the named value (not, except, excluding, besides, non-); > = above a number or after a "
                  "date (more than, over, after, later than); < = below or before (less than, under, before, earlier "
                  "than); >= = at least; <= = at most. none if it only names values to keep.",
    "blank": "Does the question keep rows by whether a column has anything in it, without naming a value? filled = rows "
             "where the column has something (used a code, has a note, assigned, with a date); blank = rows where it "
             "has nothing (missing, without, unassigned, no date); number = rows where a mixed column holds a number. "
             "none if it names the values it keeps or keeps every row.",
    "calc_op": "If the answer is a calculation between two figures of the sheet, which one? - = the difference between "
               "them (change, gap, how much more, net of); / = one divided by the other (a ratio, a share, percent of, "
               "rate per); + = the two added together. none if the answer is one figure, read or aggregated.",
    "entity": "If the question asks for the top or bottom one, of what? line = a single row (the largest order, the "
              "oldest ticket); group = the rows that share a key, added or counted together (the customer with the "
              "most orders, the region with the highest total); peer = one column among columns of the same kind (which "
              "month was highest). none if it asks for no top or bottom one.",
}
READ_FIELDS = {**FIELDS, **CONDITION_FIELDS}
WITH_NONE = {"measure", "key", "shown", "filter", "value", "line", "section", "direction", "aggregate", "quantifier", "neighbour", *CONDITION_FIELDS}
# The closed lists only the API reads, each offered whole after every option the stock reading scored: a condition's
# comparison, filled or blank, the calculation and the entity ranked; the yes-or-no form, its quantifier and answer type;
# the neighbouring line and the quantifier same; the breakdown form; and every form.
CONDITION_OPTIONS = {"comparison": ("!=", ">", "<", ">=", "<="), "blank": ("filled", "blank", "number"),
                     "calc_op": ("-", "/", "+"), "entity": ("line", "group", "peer")}
ADDED_OPTIONS = ({"form": ("check",), "quantifier": ("any", "no", "every", "versus", "is"), "answer_type": ("yes_no",)},
                 {"neighbour": ("after", "before"), "quantifier": ("same",)},
                 {"form": ("breakdown",)},
                 {"form": ("show", "agg", "rank", "calc")})
FORM_INSTRUCTION = (FIELDS["form"][:-1] + "; check = a yes or no: whether any, no or every kept row meets a condition, or "
                    "whether a number is above, below or equal to a stated number.")[:-1] + (
                    "; breakdown = a figure (a total, an average, a lowest or highest, or a count) for each group of the key "
                    "column, one row per group (per, by, for each, split by, broken down by).")
QUANTIFIER_INSTRUCTION = FIELDS["quantifier"].replace(
    "versus = a number against a stated number;", "versus = a number against a stated number or another number of the sheet;").replace(
    " none if it does not ask", " same = the top one by one measure (the highest, the most) is also the top one by another. none if it does not ask")
OPTION_CHARS = 160         # an option names a cell value or a printed line by its text, clipped
OPTIONS_MOST = 80          # options of every slot but the value slot
VALUE_OPTIONS_MOST = 160
OFFERED_SCORE = -50.0      # an option the stock reading did not score sorts after every one it did
SIZE_STEP = 0.01           # per distinct text of its column (per place, for a line), an offered value sorts this much later
VALUES_PER_COLUMN = 20     # the stock reading's values kept per column, best first
EXPAND_VALUES = 30         # every distinct text of a column holding at most this many is offered as a value
FILTER_SCORE_BOUND = 40.0
LINES_PER_TABLE = 60


def _clipped(text: str) -> str:
    return text if len(text) <= OPTION_CHARS else text[:OPTION_CHARS] + "..."


def _describe(slot: str, rest: str, columns: Mapping[str, dict]) -> str:
    """How an option reads: a column by id and header, a value by its column's header and its text, a line or section by
    its label and table. Every column of the workbook is named, past the MAX_COLUMNS of a wide table that STATE lists
    too: an option "column t0.122" said nothing, and the API read "air carrier fatalities" as the one air safety
    fatalities column it could see (2026-11-29)."""
    if slot in {"measure", "key", "shown", "filter"}:
        column = columns.get(rest)
        if column and "section" in column:
            return column["section"]
        return f"column {rest}: {column['header']}" if column else f"column {rest}"
    if slot == "value" and "=" in rest:
        target, value = rest.split("=", 1)
        column = columns.get(target)
        return f"{column['header'] if column else target} = {_clipped(value)!r}"
    if slot in {"line", "section"} and "=" in rest:
        table, label = rest.split("=", 1)
        return f"{slot} {_clipped(label)!r} on {table}"
    return rest


def _section_columns(catalog: Catalog) -> dict[str, dict]:
    """{a table's section as a column id -> how it reads as an option}, for each table whose lines stand under sections.
    The section behaves as a text column an answer may show or group by (language.SECTION), and no header names it: the
    option says what it is, with its first headings. Without it the shown and key questions never offered the section,
    and a coordinate no one scored read above every column the API had answered against ("which state spent more" was
    answered with the section's heading, 2026-11-28)."""
    out = {}
    for table in catalog.tables:
        seen = list(dict.fromkeys(text for text in table.section_texts if text))
        if seen:
            shown = ", ".join(repr(_clipped(text)) for text in seen[:EXAMPLES]) + (", ..." if len(seen) > EXAMPLES else "")
            out[f"{table.id}.{SECTION}"] = {"section": f"the heading each row of {table.id} stands under ({shown})"}
    return out


def _offered_values(catalog: Catalog) -> list[tuple[str, int]]:
    """Every distinct cell text of each column holding two to EXPAND_VALUES distinct texts, or one text beside blanks (a
    mark: "Yes", "x"), as "<table>.<position>=<text>" with how many distinct texts its column holds. A value worded unlike
    the question can still be read; the stock reading proposes values only by likeness to the question's words."""
    out = []
    for table in catalog.tables:
        for position in range(len(table.columns)):
            texts, blank = [], False
            for text in table.texts[position]:
                if not text:
                    blank = True
                elif text not in texts:
                    texts.append(text)
                    if len(texts) > EXPAND_VALUES:
                        break
            if 1 < len(texts) <= EXPAND_VALUES or (len(texts) == 1 and blank):
                out.extend((f"{table.id}.{position}={text}", len(texts)) for text in texts)
    return out


def _slot_options(named: NamedReading, catalog: Catalog) -> dict[str, dict[str, float]]:
    """Each slot's options, slot -> {coordinate without its slot: the order it is offered in, higher first}."""
    by_slot: dict[str, dict[str, float]] = {}
    for name, score in named.reading.scores.items():
        slot, rest = name.split(":", 1)
        if slot in READ_FIELDS and (slot not in CONDITION_OPTIONS or rest in CONDITION_OPTIONS[slot]):
            by_slot.setdefault(slot, {})[rest] = score
    for options in (CONDITION_OPTIONS, *ADDED_OPTIONS):
        for slot, values in options.items():
            for value in values:
                by_slot.setdefault(slot, {}).setdefault(value, OFFERED_SCORE)
    for rest in _section_columns(catalog):     # a table's section, as a column the answer may show or group by
        for slot in ("shown", "key"):
            by_slot.setdefault(slot, {}).setdefault(rest, 0.0)
    held = by_slot.setdefault("line", {})
    for table in catalog.tables:       # each table's printed lines, then its labelled data lines, in sheet order
        printed = [label for label in index_of(table).printed_labels if label]
        labelled = [label for label in dict.fromkeys(table.label_folds) if label and label not in printed]
        if len(labelled) > LINES_PER_TABLE:     # a record table's labels are its rows, not lines a question names
            labelled = []
        for at, label in enumerate((printed + labelled)[:LINES_PER_TABLE]):
            held.setdefault(f"{table.id}={label}", OFFERED_SCORE - SIZE_STEP * at)
    if "value" in by_slot:             # a word matching a thousand names keeps VALUES_PER_COLUMN of one column
        counts: dict[str, int] = {}
        kept = {}
        for rest in sorted(by_slot["value"], key=lambda rest: (-by_slot["value"][rest], rest)):
            column = rest.split("=", 1)[0]
            if counts.get(column, 0) < VALUES_PER_COLUMN:
                counts[column] = counts.get(column, 0) + 1
                kept[rest] = by_slot["value"][rest]
        by_slot["value"] = kept
    values, filters = by_slot.setdefault("value", {}), by_slot.get("filter", {})
    for rest, size in _offered_values(catalog):     # those of the likelier filter columns first, fewer texts first
        column_score = max(-FILTER_SCORE_BOUND, min(FILTER_SCORE_BOUND, filters.get(rest.split("=", 1)[0], -FILTER_SCORE_BOUND)))
        values.setdefault(rest, OFFERED_SCORE + column_score - SIZE_STEP * size)
    return by_slot


def _one_value_each(questions: dict, options: dict) -> None:
    """Every value option on the coordinate a program reads ("value:<column>=<the value folded>",
    engine/program/language.py condition_coordinates), each value offered once: the better-ranked option stays, worded
    with the sheet's own spelling where one is offered."""
    mapping = options.get("value")
    if not mapping:
        return
    criteria = questions["value"]["criteria"]
    kept, texts, order = set(), {}, []
    for option, name in mapping.items():
        column, _, value = name.split(":", 1)[1].partition("=")
        canonical = f"value:{column}={fold(value)}"
        if canonical not in kept:
            kept.add(canonical)
            order.append(canonical)
            texts[canonical] = criteria[option]
        elif value != fold(value):
            texts[canonical] = criteria[option]
    merged = {f"o{at:02d}": texts[canonical] for at, canonical in enumerate(order)}
    if NONE in criteria:
        merged[NONE] = criteria[NONE]
    options["value"] = {f"o{at:02d}": canonical for at, canonical in enumerate(order)}
    questions["value"] = {**questions["value"], "criteria": merged}


# ---------------------------------------------------------------------------------------------- the added questions
STATED_NUMBERS = (*range(0, 21), 0.25, 0.5, 0.75)     # the whole numbers, and the fractions a share is compared with
STATED_NUMBER_QUESTION = ("Which number does the question write as a word rather than in digits: how many it asks to list, or a "
                          "number it compares a count, an amount or a share with (a fraction as a decimal)? none if it writes "
                          "no number as a word.")
STATED_PERIOD_QUESTION = ("Which period does the question restrict a date to, beyond the years and dates it writes in digits: a month, "
                          "a quarter, a range between two years or two dates, or everything before or after one? none if it "
                          "names no such period, or only a year or a date already written in digits.")
RUN_FIRST_QUESTION = ("Where the question restricts a date to a run of months it names by its first and last month (from "
                      "January through June of 2025), which month does the run begin with? none if it names no such run.")
RUN_LAST_QUESTION = ("Where the question restricts a date to a run of months it names by its first and last month (from "
                     "January through June of 2025), which month does the run end with? none if it names no such run.")
PERIODS_STATED_MOST = 2
WRITTEN_DAY_QUESTION = ("Which calendar days does the question write with the month as a word (July 10, 2026; 4 Aug 2026)? "
                        "none if it writes no day that way.")
DATE_RELATION_QUESTION = ("How does the question restrict a date to the day or month it names? on = on that day or within that month; "
                          "before = earlier, the named one not included; until = up to it, the named one included; from = from it on, the "
                          "named one included; after = later, the named one not included; between = from the first named to the second, "
                          "both included. none if it restricts no date that way.")
DATE_RELATIONS = ("on", "before", "until", "from", "after", "between")
DAY_NUMBERS_MOST = 4
# the whole numbers from 1 to 31 the question writes in digits; the word reader drops a number a comma follows ("July 10, 2026")
DAY_NUMBER = re.compile(r"(?<![\d.,/:-])(\d{1,2})(?![\d/:-]|[.,]\d)")
YEAR_QUESTION = ("Does the question compare a column of plain year numbers with a year it writes, as earlier or later than "
                 "that year (built after 1940, listed before 1974, since 2010)? Which year? none if it only names the "
                 "year its rows belong to (in 2021, of fiscal year 2024, the 2023 figures), or compares no such column "
                 "with a year.")
YEAR_COLUMN_SHARE = 0.8    # a column of year numbers: at least this share of its numbers are whole numbers 1000 to 2999
YEARS_ASKED_MOST = PERIODS_STATED_MOST + 2
VALUE_COUNT_QUESTION = ("How many different values shown in the sheet's cells does the question name as the lines to keep, count "
                        "or compare? Count each value once. none if it names no cell value.")
VALUE_COUNTS = ("1", "2", "3", "4 or more")
ROW_FORMULA_QUESTION = ("Does the answer compute a figure on each line of a table from two of its columns, before the lines are "
                        "added, averaged, counted or ranked? Pick the formula, a and b being the figures the two columns hold "
                        "on one line. none if each line's figure is one column's own figure.")
# Options in symbols only; the three formulas over 100 read the engine's percent operator (PercentOf).
ROW_FORMULAS = ("a × b", "a − b", "a + b", "a ÷ b", "a × b ÷ 100", "a − a × b ÷ 100", "a + a × b ÷ 100")
PERCENT_FORMULAS = ROW_FORMULAS[4:]
VALUE_SET_QUESTION = ("Which cell values does the question keep, count or compare the lines by? Choose the option that holds "
                      "every value the question names among these and no other. none if it names none of them.")
VALUE_SET_FLOOR = 0.005


def _stated_periods(scores: Mapping[str, float], kind: str) -> list[PeriodSpan]:
    return [span for span in (period_from_name(name.split(":", 1)[1]) for name, score in scores.items()
                              if name.startswith(f"{SLOT_PERIOD}:") and score > 0) if span.kind == kind]


def _has_days(catalog: Catalog) -> bool:
    return any(any(days) for table in catalog.tables for days in table.days)


def _has_written_days(catalog: Catalog) -> bool:
    """A column of some other kind than numbers holds a day: a column of salaries from 20,000 to 60,000 reads as serial
    days (semantics.cell_day) and is no column of dates to ask a day of the week of."""
    return any(any(days) for table in catalog.tables for column, days in zip(table.table.columns, table.days) if column.kind != V_NUMBER)


def stated_number_question(questions: dict) -> dict[str, str]:
    """A number the question writes as a word: the word reader reads only digits (engine/program/words.py), so "which
    three states" keeps no count and a rank of three is never built. Options: the whole numbers 0 to 20, as digits, on the
    decoder's own number coordinates; and the fractions a share is compared with ("more than half"), as decimals.
    Returns {option: coordinate}."""
    mapping = {f"o{at:02d}": coordinate(SLOT_NUMBER, number_text(n)) for at, n in enumerate(STATED_NUMBERS)}
    criteria = {option: name.split(":", 1)[1] for option, name in mapping.items()}
    criteria[NONE] = "no number is written as a word"
    questions["stated_number"] = {"instructions": STATED_NUMBER_QUESTION, "criteria": criteria}
    return mapping


def stated_period_question(questions: dict, scores: Mapping[str, float], catalog: Catalog, question: str = "", asked: AskedOn | None = None) -> dict[str, str]:
    """A period the question writes in words. The word reader reads days, months and years written in digits; a month's
    name, a quarter, "between", "before" and "since" are read by nothing, though the language holds each (PeriodSpan)
    and the decoder builds a date condition from any positive period coordinate. Options from the years and days the
    question writes in digits: each year's months and quarters, everything before, through, from and after each year or
    day, the range between two of them, the ten years and, ending in 00, the hundred years that a year written with
    letters glued on begins ("the 1970s", "the 1800's": words.YEARS_FROM), and (with none stated) each month of any
    year. Asked of a workbook holding a
    column of days or a column of year numbers (a span of whole years tests those, InYears). With a year written, the
    month a run of months begins with and the month it ends with are asked beside it (RUN_FIRST_QUESTION,
    RUN_LAST_QUESTION): the period question takes one choice, and "from January through June of 2025" names two months
    (composed_period_scores joins them). asked: the day the question says it is asked on, where it writes one
    (asked_on). With no other year or day written, a month or a quarter is then one of a year it counts from that day
    ("in November last year") or one of those nearest to it (AskedOn.months), offered beside the month of any year.
    Returns {option: coordinate}."""
    if not _has_days(catalog) and not any(index_of(table).year_columns for table in catalog.tables):
        return {}
    stated = sorted((name for name, score in scores.items() if name.startswith(f"{SLOT_PERIOD}:") and score > 0), key=lambda name: (-scores[name], name))
    spans = [period_from_name(name.split(":", 1)[1]) for name in stated]
    years = sorted({span.start[:4] for span in spans if span.kind == P_YEAR and span.start})[:PERIODS_STATED_MOST]
    days = sorted({span.start for span in spans if span.kind == P_DAY and span.start})[:PERIODS_STATED_MOST]
    decades = {match.group(1) for match in YEARS_FROM.finditer(question.lower())}
    options: list[tuple[str, str]] = []

    def ranged(first: str, last: str, words: str) -> None:
        options.append((PeriodSpan(P_RANGE, first, last).name, words))

    near = asked.months() if asked is not None and not years and not days else []
    if years or near:
        named = [f"{year}-{month:02d}" for year in years for month in range(1, 13)] or [name for name, _ in near if period_from_name(name).kind == P_MONTH]
        months = {f"r{at:02d}": name for at, name in enumerate(named)}
        for key, instructions in (("run_first", RUN_FIRST_QUESTION), ("run_last", RUN_LAST_QUESTION)):
            questions[key] = {"instructions": instructions, "criteria": {**months, NONE: "no such run"}}
    for year in years:
        y = int(year)
        options += [(f"{year}-{month:02d}", f"{year}-{month:02d}") for month in range(1, 13)]
        options += [(f"{year}-q{quarter}", f"{year}-Q{quarter}") for quarter in range(1, 5)]
        ranged(PERIOD_FIRST, f"{y - 1:04d}-12-31", f"before {year}, {year} not included")
        ranged(PERIOD_FIRST, f"{year}-12-31", f"up to {year}, {year} included")
        ranged(f"{year}-01-01", PERIOD_LAST, f"from {year} on, {year} included")
        ranged(f"{y + 1:04d}-01-01", PERIOD_LAST, f"after {year}, {year} not included")
        if year in decades:     # "the 1970s" names the ten years 1970 begins; "the 1800s" maybe the hundred 1800 begins
            ranged(f"{year}-01-01", f"{y + 9:04d}-12-31", f"the ten years {year} to {y + 9}, both included")
            if y % 100 == 0:
                ranged(f"{year}-01-01", f"{y + 99:04d}-12-31", f"the hundred years {year} to {y + 99}, both included")
    if len(years) == 2:
        ranged(f"{years[0]}-01-01", f"{years[1]}-12-31", f"{years[0]} to {years[1]}, both included")
    for day in days:
        d = dt.date.fromisoformat(day)
        ranged(PERIOD_FIRST, (d - dt.timedelta(days=1)).isoformat(), f"before {day}, that day not included")
        ranged(PERIOD_FIRST, day, f"up to {day}, that day included")
        ranged(day, PERIOD_LAST, f"from {day} on, that day included")
        ranged((d + dt.timedelta(days=1)).isoformat(), PERIOD_LAST, f"after {day}, that day not included")
    if len(days) == 2:
        ranged(days[0], days[1], f"{days[0]} to {days[1]}, both included")
    options += near
    if not years and not days and (asked is None or asked.near):
        options += [(f"m{month:02d}", f"month {month:02d} of any year") for month in range(1, 13)]
    if not options:
        return {}
    mapping = {f"o{at:02d}": coordinate(SLOT_PERIOD, name) for at, (name, _) in enumerate(options)}
    criteria = {f"o{at:02d}": words for at, (_, words) in enumerate(options)}
    criteria[NONE] = "no such period"
    questions["stated_period"] = {"instructions": STATED_PERIOD_QUESTION, "criteria": criteria}
    return mapping


def written_day_questions(questions: dict, question: str, scores: Mapping[str, float], catalog: Catalog, asked: AskedOn | None = None) -> dict[str, str]:
    """A day the question writes with its month as a word ("before July 10, 2026"): which day, and how the question
    restricts a date to it. The day's options are every month of each year the question writes in digits with each whole
    number from 1 to 31 its text writes in digits, as ISO days; the relation's options are DATE_RELATIONS. Asked when the
    workbook holds a column of days and the question writes a year and such a number. With a year and no such number,
    the relation alone is asked where the period question is: the months it names in words are then the named periods
    ("from January through June of 2025" is the range between two of them, composed_period_scores). asked: the day the
    question says it is asked on; with no year or day written beside it, a day's year is one the question counts from
    that day or one that puts it nearest, the last such day up to it or the first after it (AskedOn.days_of). Returns
    {option: ISO day}."""
    if not _has_days(catalog):
        return {}
    years = sorted({int(span.start[:4]) for span in _stated_periods(scores, P_YEAR) if span.start})[:PERIODS_STATED_MOST]
    numbers = _day_numbers(question)
    near = asked.days_of(numbers) if asked is not None and not years and not _stated_periods(scores, P_DAY) else []
    named = bool(years) or (asked is not None and bool(asked.months()) and not _stated_periods(scores, P_DAY))
    if named and not (numbers and (years or near)) and "stated_period" in questions:
        questions["date_relation"] = {"instructions": DATE_RELATION_QUESTION, "criteria": {**{r: r for r in DATE_RELATIONS}, NONE: "no date is restricted that way"}}
    if not numbers or not (years or near):
        return {}
    days = list(near)
    for year in years:
        for month in range(1, 13):
            for day in numbers:
                try:
                    days.append(dt.date(year, month, day).isoformat())
                except ValueError:     # no 30th of February
                    continue
    mapping = {f"d{at:03d}": day for at, day in enumerate(days)}
    questions["written_day"] = {"instructions": WRITTEN_DAY_QUESTION, "criteria": {**mapping, NONE: "no day is written with its month as a word"}}
    questions["date_relation"] = {"instructions": DATE_RELATION_QUESTION, "criteria": {**{r: r for r in DATE_RELATIONS}, NONE: "no date is restricted that way"}}
    return mapping


# ------------------------------------------------------------------------------------------------ the asked-on call
ASKED_ON_QUESTION = ("Which of these days does the question give as today's date, the day it is asked on, rather than as a date it "
                     "keeps rows by? none if it says of no day that it is today.")
COUNTED_QUESTION = ("Which days does the question name by where they stand from today (yesterday, last month, this week, the last 30 "
                    "days, since Monday)? none if it names no such days: it keeps rows by no date, or only by days, months or years "
                    "it writes out.")
COUNTED_MANY_QUESTION = ("Where the question counts days, weeks, months, quarters or years back or ahead from today, how many of that very "
                         "unit does it say (two weeks is 2 weeks, never 14 days; half a year is 6 months; a couple is 2, a few 3)? none if it "
                         "states no such number.")
COUNTED_SIDE_QUESTION = ("Against the days it names by where they stand from today, which days does the question keep rows of? none if "
                         "it names no such days.")
COUNTED_WEEKDAY_QUESTION = ("Which day of the week does the question name as one certain day near today (last Friday, since Monday, by "
                            "Thursday)? The day of the week it says today is does not count. none if it names no such day.")
# The days a question can name by where they stand from today: each option's words, and what the engine reads in it, the
# unit and how far from today's own it stands (AT), a number of units up to today or from today on (UP_TO, FROM_ON), the
# one unit that many units away (AWAY), the days more than that many units before or after today (OLDER, LATER), the
# named day of the week last before today or first after it (WEEKDAY), or all the days on one side of today. A month or
# a quarter called by its name is none of these (NAMED): "last June" asked in June was read as the month before it, May.
# A run's words show the unit alone as well as a number of it ("the past week"), or it is taken for that many days.
AT, UP_TO, FROM_ON, AWAY, OLDER, LATER = "at", "up to", "from on", "away", "older", "later"
WEEKDAY, BEFORE_TODAY, SINCE_TODAY, NAMED = "weekday", "before today", "since today", "named"
_COUNTED = (("today", AT, "day", 0), ("yesterday", AT, "day", -1), ("tomorrow", AT, "day", 1),
            *((f"this {unit}: the calendar {unit} today stands in", AT, unit, 0) for unit in ("week", "month", "quarter", "year")),
            *((f"last {unit}: the calendar {unit} before it", AT, unit, -1) for unit in ("week", "month", "quarter", "year")),
            *((f"the {unit} before last: two calendar {unit}s before it", AT, unit, -2) for unit in ("week", "month", "quarter", "year")),
            *((f"next {unit}: the calendar {unit} after it", AT, unit, 1) for unit in ("week", "month", "quarter", "year")),
            ("this weekend: the Saturday and Sunday of the week today stands in", AT, "weekend", 0),
            ("last weekend: the Saturday and Sunday of the week before it", AT, "weekend", -1),
            ("next weekend: the Saturday and Sunday of the week after it", AT, "weekend", 1),
            ("a day of the week before today: last Friday, since Monday", WEEKDAY, "day", -1),
            ("a day of the week after today: next Friday, by Thursday", WEEKDAY, "day", 1),
            *((f"a number of {unit}s up to today: {said}", UP_TO, unit, 0)
              for unit, said in (("day", "the last 10 days"), ("week", "the past week, the last 2 weeks"), ("month", "the past month, the last 3 months"),
                                 ("quarter", "the last 2 quarters"), ("year", "the past year, the last 5 years"))),
            *((f"a number of {unit}s from today on: {said}", FROM_ON, unit, 0)
              for unit, said in (("day", "the next 10 days"), ("week", "the coming week, the next 2 weeks"), ("month", "the coming month, the next 3 months"),
                                 ("quarter", "the next 2 quarters"), ("year", "within a year, the next 5 years"))),
            *((f"one {unit}, a number of {unit}s before this one: {many} {unit}s ago", AWAY, unit, -1)
              for unit, many in (("day", 3), ("week", 2), ("month", 2), ("year", 3))),
            *((f"one {unit}, a number of {unit}s after this one: in {many} {unit}s", AWAY, unit, 1)
              for unit, many in (("day", 3), ("week", 2), ("month", 2), ("year", 3))),
            *((f"every day more than a number of {unit}s before today: older than {many} {unit}s", OLDER, unit, 0)
              for unit, many in (("day", 30), ("week", 2), ("month", 6), ("year", 2))),
            *((f"every day more than a number of {unit}s after today: over {many} {unit}s away", LATER, unit, 0)
              for unit, many in (("day", 30), ("week", 2), ("month", 6), ("year", 2))),
            ("every day before today: overdue, already past", BEFORE_TODAY, "day", 0),
            ("today and every day after it: upcoming, still to come", SINCE_TODAY, "day", 0),
            ("a month or a quarter by its own name, whether last, this or next: last June, this December, next Q1", NAMED, "month", 0))
COUNTED_OPTIONS = {f"c{at:02d}": words for at, (words, *_read) in enumerate(_COUNTED)}
COUNTED_OF = {f"c{at:02d}": tuple(read) for at, (_words, *read) in enumerate(_COUNTED)}
# Which days are kept against the ones so named: themselves, or a side of them (_beside), or their days on one side of today.
SO_FAR, REMAINING = "so far", "left"
COUNTED_SIDES = {"on": "those days themselves: last month, in the last 7 days, yesterday",
                 "before": "every day before them: before this week, earlier than last month",
                 "until": "every day up to their end: up to yesterday, by the end of next week, no later than Friday",
                 "from": "every day from their first on: since last month, from tomorrow on",
                 "after": "every day after them: after next week, later than tomorrow",
                 SO_FAR: "those of them up to today: so far this month, the year to date",
                 REMAINING: "those of them from today on: left this month, the rest of the week"}
# The least probability at which the counted-days question reads a way: under it, a way it holds a little likelier than
# none is no second reading of the words ("since last month", the calendar month at 0.92, was answered over the past
# month, at 0.02). Of a month called by its name, at which the nearest of its name are offered beside what it counts.
COUNTED_LEAST = 0.05
DAYS_ASKED_MOST = 4
COUNTED_NUMBERS = (*range(1, 32), 45, 60, 90, 100, 120, 180, 365)     # what a question counts its days in, written as a word; those it writes in digits are offered too
COUNTED_NUMBER_MOST = 9999
WHOLE_NUMBER = re.compile(r"(?<![\w.,/:-])(\d{1,4})(?![\w/:-]|[.,]\d)")
MONTHS_OF = {"month": 1, "quarter": 3, "year": 12}


@dataclass(frozen=True)
class AskedOn:
    """The day a question is asked on, as it writes it, and the periods it names by where they stand from that day: each
    a period coordinate with its term. ``years``: the years among what it counts ("last year"), one of which a month, a
    quarter or a day written beside it without a year is of; ``near``: whether such a name can be the nearest to the day
    instead, where the question calls a month by its name or counts nothing."""
    day: str
    periods: Mapping[str, float]
    years: tuple[str, ...] = ()
    near: bool = True

    def months(self) -> list[tuple[str, str]]:
        """The months and quarters a name without a year can mean in the question, each with its words: those of the
        years it counts from its day and, where the nearest can be meant, the one the day stands in (whole, up to that
        day, and from it on: "so far in December") with the last of its name before it and the next after it, and of
        every other name the last before the day and the next after it."""
        out = {f"{year}-{part}": f"{year}-{part.upper()}" for year in self.years for part in (*(f"{month:02d}" for month in range(1, 13)), "q1", "q2", "q3", "q4")}
        year, month = int(self.day[:4]), int(self.day[5:7])
        for unit, size, today, form in (("month", 12, month, "{:02d}"), ("quarter", 4, (month + 2) // 3, "q{}")) if self.near else ():
            for at in range(1, size + 1):
                own = [(year, f"the {unit} {at} today stands in")] if at == today else []
                last, after = (year if at < today else year - 1), (year if at > today else year + 1)
                for of, words in (*own, (last, f"the last {unit} {at} before {'that one' if own else 'today'}"), (after, f"the next {unit} {at} after {'that one' if own else 'today'}")):
                    if 1 <= of <= 9999:
                        name = f"{of:04d}-{form.format(at)}"
                        out.setdefault(name, f"{name.upper()}: {words}")
            own_name = f"{year:04d}-{form.format(today)}"
            for side, words in ((SO_FAR, "up to today: so far in it"), (REMAINING, "from today on: the rest of it")):
                if (part := _side_of(period_from_name(own_name), side, self.day)) is not None:
                    out.setdefault(part.name, f"{own_name.upper()} {words}")
        return list(out.items())

    def days_of(self, numbers: Collection[int]) -> list[str]:
        """The days (ISO) a number and a month's name without a year can mean in the question: those of the years it
        counts from its day and, where the nearest can be meant, each one's last up to that day and first after it."""
        def held(years: Iterable[int], month: int, number: int) -> list[str]:
            out = []
            for year in years:
                try:
                    out.append(dt.date(year, month, number).isoformat())
                except ValueError:     # no 30th of February, nor a year past the calendar's ends
                    continue
            return out

        out: set[str] = set()
        for month in range(1, 13):
            for number in numbers:
                out.update(held(map(int, self.years), month, number))
                if self.near:
                    around = held(range(int(self.day[:4]) - 8, int(self.day[:4]) + 9), month, number)     # eight years hold a 29th of February on either side
                    out.update((*[day for day in around if day <= self.day][-1:], *[day for day in around if day > self.day][:1]))
        return sorted(out)


def asked_on_record(question: str, catalog: Catalog) -> tuple[dict, dict, dict[str, str]]:
    """The asked-on call: which of the days the question writes in digits is the day it is asked on, which days it names
    by where they stand from that one (with the number of units it counts and the day of the week it says), and which
    side of them it keeps, over the question alone: (STATE, questions, {option: ISO day}), all empty where it writes no
    day or the workbook holds no column of days or years, so no other question's calls change. Asked before the reading,
    which it decides: a day that only says when the question is asked is no date its rows are kept by
    (words.without_day), and "last month" is a month of one year. Until 2026-12-26 such a question was offered that month
    of any year alone, and "How many orders came in last month? Today is Saturday, 2026-12-26." counted the November of
    the year before too, marked likely correct; "this week" was read as two of the days its lines hold, or as the lines
    from one of them on."""
    days = sorted({day for day, _start, _end in written_days(question)})[:DAYS_ASKED_MOST]
    if not days or not (_has_days(catalog) or any(index_of(table).year_columns for table in catalog.tables)):
        return {}, {}, {}
    mapping = {f"d{at:02d}": day for at, day in enumerate(days)}
    numbers = sorted({*COUNTED_NUMBERS, *(int(text) for text in WHOLE_NUMBER.findall(question) if 1 <= int(text) <= COUNTED_NUMBER_MOST)})
    weekdays = {option: words.removesuffix("s") for option, words in WEEKDAY_OPTIONS.items() if len(WEEKDAYS_OF[option]) == 1}
    return ({"question": question},
            {"asked_on": {"instructions": ASKED_ON_QUESTION, "criteria": {**mapping, NONE: "no day is given as today's date"}},
             "counted_days": {"instructions": COUNTED_QUESTION, "criteria": {**COUNTED_OPTIONS, NONE: "no days named by where they stand from today"}},
             "counted_many": {"instructions": COUNTED_MANY_QUESTION, "criteria": {**{f"n{number}": number_text(number) for number in numbers}, NONE: "no such number"}},
             "counted_side": {"instructions": COUNTED_SIDE_QUESTION, "criteria": {**COUNTED_SIDES, NONE: "no days named by where they stand from today"}},
             "counted_weekday": {"instructions": COUNTED_WEEKDAY_QUESTION, "criteria": {**weekdays, NONE: "no such day of the week"}}},
            mapping)


def _months_from(day: dt.date, months: int) -> dt.date:
    """The day of the month ``day`` stands on, ``months`` months away, or that month's last day where it has no such day."""
    at = day.year * 12 + day.month - 1 + months
    first = dt.date(at // 12, at % 12 + 1, 1)
    last = (dt.date(at // 12 + (at % 12 == 11), (at + 1) % 12 + 1, 1) - dt.timedelta(days=1)).day
    return first.replace(day=min(day.day, last))


def _days(first: dt.date | str, last: dt.date | str) -> PeriodSpan:
    """The period from one day to another, both included; the one day where they are the same."""
    first, last = str(first), str(last)
    return PeriodSpan(P_DAY, first, first) if first == last else PeriodSpan(P_RANGE, first, last)


def _beside(span: PeriodSpan, relation: str) -> PeriodSpan:
    """Every day before a named period, up to its end, from its first day on or after it (a relation of DATE_RELATIONS):
    the range between that side of it and the calendar's own end."""
    start, end = dt.date.fromisoformat(span.start), dt.date.fromisoformat(span.end or span.start)
    one = dt.timedelta(days=1)
    first, last = {"before": (PERIOD_FIRST, start - one), "until": (PERIOD_FIRST, end),
                   "from": (start, PERIOD_LAST), "after": (end + one, PERIOD_LAST)}[relation]
    return PeriodSpan(P_RANGE, str(first), str(last))


def counted_period(day: str, option: str, many: int = 1, weekday: int | None = None) -> PeriodSpan | None:
    """The period an option of the asked-on call names, counted from ``day`` (ISO). A week begins on Monday (the engine's
    days of the week are ISO's: Monday 1), its weekend its Saturday and Sunday; a number of units up to the day ends with
    it, so the last 7 days are the day and the six before it, and the last month (a number of months, one) the day and
    those back to the day after the same day of the month before; units from the day on begin with it; one unit a number
    of them away is that calendar unit, a day that day; a day of the week is the last one before the day or the first
    after it. None past the calendar's ends, or where a day of the week is not said which."""
    kind, unit, away = COUNTED_OF[option]
    today, one = dt.date.fromisoformat(day), dt.timedelta(days=1)

    def moved(units: int) -> dt.date:
        return today + units * (one if unit == "day" else 7 * one) if unit in ("day", "week", "weekend") else _months_from(today, units * MONTHS_OF[unit])

    try:
        if kind == BEFORE_TODAY:
            return _beside(_days(today, today), "before")
        if kind == SINCE_TODAY:
            return _beside(_days(today, today), "from")
        if kind == OLDER:
            return _beside(_days(moved(-many), moved(-many)), "before")
        if kind == LATER:
            return _beside(_days(moved(many), moved(many)), "after")
        if kind == UP_TO:
            return _days(moved(-many) + one, today)
        if kind == FROM_ON:
            return _days(today, moved(many) - one)
        if kind == WEEKDAY:
            if weekday is None:
                return None
            apart = (today.isoweekday() - weekday if away < 0 else weekday - today.isoweekday()) % 7 or 7
            return _days(today + away * apart * one, today + away * apart * one)
        at = moved(away * many if kind == AWAY else away)
        if unit == "day":
            return _days(at, at)
        if unit in ("week", "weekend"):
            monday = at - (at.isoweekday() - 1) * one
            return _days(monday + (5 * one if unit == "weekend" else 0 * one), monday + 6 * one)
        return period_from_name(f"{at:%Y-%m}" if unit == "month" else f"{at:%Y}-q{(at.month + 2) // 3}" if unit == "quarter" else f"{at:%Y}")
    except (OverflowError, ValueError):
        return None


def _side_of(span: PeriodSpan, side: str, day: str) -> PeriodSpan | None:
    """The days a question keeps against a period it counts from ``day`` (COUNTED_SIDES): its own, those beside it
    (_beside), or its own on one side of that day; None where it has none there."""
    if side == "on":
        return span
    try:
        if side not in (SO_FAR, REMAINING):
            return _beside(span, side)
    except OverflowError:
        return None
    first, last = (span.start, min(span.end or span.start, day)) if side == SO_FAR else (max(span.start, day), span.end or span.start)
    return _days(first, last) if first <= last else None


def asked_on(mapping: Mapping[str, str], fields: Mapping[str, Mapping[str, float]]) -> AskedOn | None:
    """The day the question is asked on, the likeliest of those it writes where the API holds it likelier than none, and
    the periods it counts from it: each named way the API holds likelier than none and than a month called by its name
    (NAMED), and at COUNTED_LEAST or more, at W * (log p - log p(either)), under the likeliest number it counts (one unit where it states none, "in the
    past week"; a number of days, one unit away and older or later than a number of units need theirs) or the likeliest
    day of the week, on each side of it the API holds likelier than none ("the bookings starting next month" are those
    of that month or from it on; with it or without it, only the likelier, likelier_side), at the lowest of the terms it takes. A way that is itself one side of today takes no
    other. None where no written day is today's."""
    def terms(field: str, silent: Collection[str] = (NONE,)) -> dict[str, float]:
        p = fields.get(field) or {}
        none = math.log(max(sum(p.get(option, 0.0) for option in silent), P_FLOOR))
        return {option: term for option in p if option not in silent and (term := round(W * (_log(p[option]) - none), SCORE_DIGITS)) > 0}

    def likeliest(held: Mapping[str, float]) -> str | None:
        order = {option: at for at, option in enumerate(held)}
        return min(held, key=lambda option: (-held[option], order[option]), default=None)

    days, numbers, weekdays = terms("asked_on"), terms("counted_many"), terms("counted_weekday")
    if not days:
        return None
    day, many, weekday = mapping[likeliest(days)], likeliest(numbers), likeliest(weekdays)
    sides = likelier_side(terms("counted_side"), SIDE_PAIRS) or {"on": math.inf}
    by_name = [option for option, (kind, *_) in COUNTED_OF.items() if kind == NAMED]

    def counted(option: str) -> tuple[float, PeriodSpan | None]:
        """The period one way names, with the term of the number or the day of the week it takes; none where it lacks one."""
        kind, unit, _away = COUNTED_OF[option]
        if kind == WEEKDAY:
            return (weekdays[weekday], counted_period(day, option, weekday=WEEKDAYS_OF[weekday][0])) if weekday is not None else (0.0, None)
        if kind in (UP_TO, FROM_ON, AWAY, OLDER, LATER) and many is not None:
            return numbers[many], counted_period(day, option, int(many[1:]))
        if kind in (AWAY, OLDER, LATER) or (kind in (UP_TO, FROM_ON) and unit == "day"):
            return 0.0, None
        return math.inf, counted_period(day, option)

    periods: dict[str, float] = {}
    for option, term in sorted(terms("counted_days", (NONE, *by_name)).items()):
        if fields["counted_days"][option] < COUNTED_LEAST:
            continue
        lowest, span = counted(option)
        for side, held in (sides if COUNTED_OF[option][0] in (AT, AWAY, WEEKDAY) else {"on": math.inf}).items():
            kept = _side_of(span, side, day) if span is not None else None
            if kept is not None:
                name = coordinate(SLOT_PERIOD, kept.name)
                periods[name] = max(periods.get(name, 0.0), min(term, lowest, held))
    ways = terms("counted_days")
    years = {span.name for option in ways if COUNTED_OF[option][0] in (AT, AWAY) and COUNTED_OF[option][1] == "year" and (span := counted(option)[1]) is not None}
    return AskedOn(day, periods, tuple(sorted(years)), not ways or any(fields["counted_days"].get(option, 0.0) >= COUNTED_LEAST for option in by_name))


def _day_numbers(question: str) -> list[int]:
    """The whole numbers from 1 to 31 the question writes in digits: what a day it names can be."""
    return sorted({int(text) for text in DAY_NUMBER.findall(question) if 1 <= int(text) <= 31})[:DAY_NUMBERS_MOST]


def without_other_years(named: NamedReading, question: str, catalog: Catalog, asked: AskedOn) -> NamedReading:
    """The stock reading of a question that says its day, without the cells of a day it cannot mean. A day written
    without its year ("on 20 Nov") is one of AskedOn.days_of, but its words cover the cell of the same day in any year,
    and the value questions took both as what it names: "How many pick-ups on 20 Nov?" counted the 20 November of two
    years, marked likely correct (2026-12-26). Such a cell stays where no day the question can mean lies within the days
    its column holds: a sheet of years ago has that day in its own years alone."""
    scores = named.reading.scores
    if _stated_periods(scores, P_YEAR) or _stated_periods(scores, P_DAY):
        return named
    meant: dict[str, list[str]] = {}
    for day in asked.days_of(_day_numbers(question)):
        meant.setdefault(day[5:], []).append(day)
    tables = {table.id: table for table in catalog.tables} if meant else {}
    out = dict(scores)
    for name in [name for name in scores if name.startswith(f"{SLOT_VALUE}:")]:
        column, _, text = name.split(":", 1)[1].partition("=")
        table_id, _, position = column.rpartition(".")
        if table_id not in tables or not position.isdigit():
            continue
        days = tables[table_id].days[int(position)]
        lines = index_of(tables[table_id]).value_lines[int(position)].get(text) or ()
        day = (days[lines[0]] or "")[:10] if lines and days else ""
        near = meant.get(day[5:], ())
        if not near or day in near:
            continue
        held = [other[:10] for other in days if other]
        if any(min(held) <= other <= max(held) for other in near):
            del out[name]
    if len(out) == len(scores):
        return named
    reading = Reading(out)
    return replace(named, reading=reading, reach=table_reach(reading))


def _year_columns(catalog: Catalog) -> bool:
    for table in catalog.tables:
        for numbers in table.numbers:
            held = [number for number in numbers if number is not None]
            if len(held) >= 3 and sum(1 for number in held if float(number).is_integer() and 1000 <= number <= 2999) >= YEAR_COLUMN_SHARE * len(held):
                return True
    return False


def stated_year_question(questions: dict, scores: Mapping[str, float], catalog: Catalog) -> dict[str, str]:
    """A year the question compares a column of plain year numbers with ("after 1940" over a 'Year built' column). The
    word reader reads a year written in digits as a period, never as a number, so no number comparison is built with it.
    Options: the years the question writes in digits; an answer joins the reading as the number coordinate. Asked when
    the workbook holds such a column. Returns {option: coordinate}."""
    years = sorted({int(span.start[:4]) for span in _stated_periods(scores, P_YEAR)})
    if not years or not _year_columns(catalog):
        return {}
    mapping = {f"y{chr(97 + at)}": coordinate(SLOT_NUMBER, number_text(year)) for at, year in enumerate(years[:YEARS_ASKED_MOST])}
    criteria = {option: name.split(":", 1)[1] for option, name in mapping.items()}
    questions["stated_year"] = {"instructions": YEAR_QUESTION, "criteria": {**criteria, NONE: "no such comparison"}}
    return mapping


def value_count_question(questions: dict, options: dict) -> bool:
    """How many cell values the question names. The value slot is one choice: a question naming two ("players from Lawton
    or Oklahoma City") splits the API's probability between them, and read against none each can fall below it. Options:
    counts as digits under letter keys. Asked when the value slot offers two values or more."""
    if len(options.get("value") or {}) < 2:
        return False
    criteria = {f"k{chr(97 + at)}": text for at, text in enumerate(VALUE_COUNTS)}
    questions["value_count"] = {"instructions": VALUE_COUNT_QUESTION, "criteria": {**criteria, NONE: "none"}}
    return True


def row_formula_question(questions: dict) -> tuple[str, ...]:
    """Whether a line's figure is computed from two of its columns, and by which formula; of the answer only the three
    formulas over 100 are read (a rate's percent of a measure, the engine's PERCENT_OP). Returns their option keys."""
    criteria = {f"o{at:02d}": formula for at, formula in enumerate(ROW_FORMULAS)}
    criteria[NONE] = "none"
    questions["row_formula"] = {"instructions": ROW_FORMULA_QUESTION, "criteria": criteria}
    return tuple(f"o{at:02d}" for at, formula in enumerate(ROW_FORMULAS) if formula in PERCENT_FORMULAS)


@dataclass(frozen=True)
class ReadingRecord:
    """The reading record: STATE, the questions (name -> {"instructions", "criteria"}), each slot's option -> coordinate,
    and the added questions' maps (empty where a question was not asked)."""
    state: dict
    questions: dict
    options: dict
    numbers: dict
    periods: dict
    days: dict
    years: dict
    counted: bool
    percent: tuple


def reading_record(question: str, named: NamedReading, catalog: Catalog, active_sheet: str | None = None, asked: AskedOn | None = None) -> ReadingRecord:
    """The reading record of a question over the stock reading (engine/program/stock.py): one question per slot with two
    options or more, the stock reading's best first (at most OPTIONS_MOST; VALUE_OPTIONS_MOST for the value slot), then the
    added questions. Options are keyed o00, o01, ... in that order. active_sheet: the client's tab in view (sheet_state).
    asked: the day the question is asked on and the periods it counts from it (asked_on), where it writes one.
    A small workbook is shown whole, line by line (whole_tables), as the choice is shown it."""
    state = sheet_state(catalog, question, active_sheet)
    whole = whole_tables(catalog)
    if whole:
        state = {**state, "lines": whole}
    # every column by its header, the ones STATE leaves out of a wide table (MAX_COLUMNS) too: an option names its column
    columns = {**{f"{table.id}.{position}": {"header": column.name} for table in catalog.tables for position, column in enumerate(table.columns)},
               **{c["id"]: c for t in state["workbook"] for c in t["columns"]}, **_section_columns(catalog)}
    questions: dict[str, dict] = {}
    options: dict[str, dict[str, str]] = {}
    for slot, scored in sorted(_slot_options(named, catalog).items()):
        ids = sorted(scored, key=lambda rest: (-scored[rest], rest))[: VALUE_OPTIONS_MOST if slot == "value" else OPTIONS_MOST]
        criteria = {f"o{at:02d}": _describe(slot, rest, columns) for at, rest in enumerate(ids)}
        if slot in WITH_NONE:
            criteria[NONE] = "none of these"
        if len(criteria) < 2:
            continue
        instruction = FORM_INSTRUCTION if slot == "form" else QUANTIFIER_INSTRUCTION if slot == "quantifier" else READ_FIELDS[slot]
        questions[slot] = {"instructions": instruction, "criteria": criteria}
        options[slot] = {f"o{at:02d}": f"{slot}:{rest}" for at, rest in enumerate(ids)}
    _one_value_each(questions, options)
    scores = named.reading.scores
    numbers = stated_number_question(questions)
    periods = stated_period_question(questions, scores, catalog, question, asked)
    days = written_day_questions(questions, question, scores, catalog, asked)
    years = stated_year_question(questions, scores, catalog)
    counted = value_count_question(questions, options)
    percent = row_formula_question(questions)
    return ReadingRecord(state, questions, options, numbers, periods, days, years, counted, percent)


def value_set_question(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> tuple[dict | None, list[str]]:
    """The second reading call: one choice over the sets of the values the value question's answer ranks highest (at most
    the decoder's NAMED_VALUES_MOST, each above VALUE_SET_FLOOR): every set of them, and none. A question naming
    two values, or a value and a date, spreads the value slot's one choice over them; a yes-or-no question per value has
    no competing option and said yes to five to eight values of one climate table. Returns (the question or None, the
    value coordinates in order)."""
    values, mapping = fields.get("value") or {}, record.options.get("value") or {}
    criteria = record.questions.get("value", {}).get("criteria", {})
    ranked = sorted((option for option in mapping if values.get(option, 0.0) > VALUE_SET_FLOOR), key=lambda option: (-values.get(option, 0.0), option))[:NAMED_VALUES_MOST]
    if not ranked:
        return None, []
    sets = _value_sets(len(ranked))
    offered = {_set_key(at): " and ".join(criteria.get(ranked[i], mapping[ranked[i]]) for i in members) for at, members in enumerate(sets)}
    return {"instructions": VALUE_SET_QUESTION, "criteria": {**offered, NONE: "none of these"}}, [mapping[option] for option in ranked]


def _value_sets(n: int) -> list[tuple[int, ...]]:
    return [members for size in range(1, n + 1) for members in combinations(range(n), size)]


def _set_key(at: int) -> str:
    return f"s{chr(97 + at // 26)}{chr(97 + at % 26)}"


# ------------------------------------------------------------------------------------------ the answers, as a reading
def _log(p: float) -> float:
    return math.log(max(p, P_FLOOR))


def api_scores(scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The stock scores with every slot the API answered replaced by the API's term: W * (log p - log 1/n), the option's
    log odds against the uniform share; on the value slot W * (log p - log p(none)), its log odds against the question
    naming no value (a value at 1% of 160 options is above the uniform share, and lifted filtered candidates over
    unfiltered ones on questions that filter nothing). A coordinate of an answered slot the record did not offer reads
    one below every offered one."""
    out = dict(scores)
    for slot, mapping in record.options.items():
        probabilities = fields.get(slot)
        if not probabilities:
            continue
        base = _log(probabilities[NONE]) if slot == "value" and NONE in probabilities else math.log(1.0 / len(probabilities))
        terms = {name: W * (_log(probabilities.get(option, 0.0)) - base) for option, name in mapping.items()}
        floor = min(terms.values()) - 1.0
        for name in [name for name in out if name.split(":", 1)[0] == slot and name not in terms]:
            out[name] = floor
        out.update(terms)
        if slot == SLOT_SHOWN and NONE in probabilities:     # no column named: the listing of every column, against the uniform share
            out[coordinate(SLOT_LISTING, EVERY_COLUMN)] = W * (_log(probabilities[NONE]) - math.log(1.0 / len(probabilities)))
    return out


def percent_scores(scores: Mapping[str, float], keys: Sequence[str], probabilities: Mapping[str, float] | None) -> dict[str, float]:
    """The percent operator at W * (log P(percent) - log p(none)), P(percent) summed over the three formulas over 100; the
    four row operators stay as the stock reading left them. Without an answer no percent coordinate is set."""
    if not probabilities or not keys:
        return dict(scores)
    out, none = dict(scores), max(probabilities.get(NONE, 0.0), P_FLOOR)
    said = sum(probabilities.get(key, 0.0) for key in sorted(keys))
    out[coordinate(SLOT_ROW_OP, PERCENT_OP)] = round(W * (_log(said) - math.log(none)), SCORE_DIGITS)
    return out


def added_scores(scores: Mapping[str, float], mapping: Mapping[str, str], probabilities: Mapping[str, float] | None) -> dict[str, float]:
    """An added question's readings: an option the API holds likelier than none joins the reading at
    W * (log p - log p(none)). A coordinate the reading already holds keeps its score, and an option no likelier than none
    adds nothing: a number or a period decides whether a condition is built at all, so it is read against none (against
    1/n, a number at 5% of 22 options was positive on 48 of 176 questions the API read as naming none)."""
    out = dict(scores)
    if not probabilities or not mapping:
        return out
    none = max(probabilities.get(NONE, 0.0), P_FLOOR)
    for option, name in mapping.items():
        term = W * (_log(probabilities.get(option, 0.0)) - math.log(none))
        if term > 0 and name not in scores:
            out[name] = term
    return out


def value_set_scores(scores: Mapping[str, float], names: Sequence[str], probabilities: Mapping[str, float] | None,
                     linked: frozenset[tuple[str, str]] = frozenset()) -> dict[str, float]:
    """Each value the set question asked about at W * (log P(in) - log P(not in)), P(in) summed over the sets holding it,
    in place of its term against none; values not asked keep theirs. A key and the column it keys into hold the same
    values (linked: pairs of "<table>.<position>" column ids, both ways, engine/program/connected.py linked_columns): the
    API splits such a value between the two columns and each falls below one half though the question names it, so a
    value's P(in) sums the sets holding it or the same text in a column linked to its own. The same text in columns no
    key links stays two values."""
    out = dict(scores)
    if not probabilities or not names:
        return out
    sets = _value_sets(len(names))
    keys = [_set_key(at) for at in range(len(sets))]
    parts = [(name.split(":", 1)[-1].partition("=")[0], name.partition("=")[2]) for name in names]
    for i, name in enumerate(names):
        same = {j for j, (column, text) in enumerate(parts) if text == parts[i][1] and (j == i or (parts[i][0], column) in linked)}
        inside = sum(probabilities.get(key, 0.0) for key, members in zip(keys, sets) if same & set(members))
        inside = min(max(inside, P_FLOOR), 1 - P_FLOOR)
        out[name] = W * (math.log(inside) - math.log(1 - inside))
    return out


def counted_value_scores(scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """When the count question's likeliest answer is two or more, the values the value question ranks highest, as many as
    counted and each likelier than the value slot's uniform share, are read as named at W * (log P(two or more) - log
    max(p(none), p(one))) when that is positive; a reading already higher keeps its score. Otherwise nothing changes."""
    counts, values = fields.get("value_count"), fields.get("value")
    mapping = record.options.get("value") or {}
    if not counts or not values or not mapping:
        return dict(scores)
    keys = [f"k{chr(97 + at)}" for at in range(len(VALUE_COUNTS))]
    best = max([NONE, *keys], key=lambda option: (counts.get(option, 0.0), option == NONE))
    if best in (NONE, keys[0]):
        return dict(scores)
    named = keys.index(best) + 1
    many = sum(counts.get(option, 0.0) for option in keys[1:])
    term = W * (_log(many) - _log(max(counts.get(NONE, 0.0), counts.get(keys[0], 0.0))))
    if term <= 0:
        return dict(scores)
    uniform = 1.0 / len(values)
    ranked = sorted((option for option in mapping if values.get(option, 0.0) > uniform), key=lambda option: (-values.get(option, 0.0), option))[:named]
    out = dict(scores)
    for option in ranked:
        if out.get(mapping[option], float("-inf")) < term:
            out[mapping[option]] = term
    return out


def named_count_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """named:many at W * (log P(three, or four or more) - log of the likeliest of none, one and two) where that is
    positive: the count question holds that the question names three or more cell values. Only there does the decoder
    keep every named value of a column as one condition (engine/program/decoder.py one_of_atoms): a third value that
    scores beside a named pair, and values that are examples of what a question means ("networks that do not air
    sports", read as three of the other kinds), are no set the question names."""
    counts = fields.get("value_count")
    if not counts:
        return dict(scores)
    keys = [f"k{chr(97 + at)}" for at in range(len(VALUE_COUNTS))]
    many = sum(counts.get(option, 0.0) for option in keys[2:])
    fewer = max(counts.get(option, 0.0) for option in (NONE, *keys[:2]))
    term = W * (_log(many) - _log(fewer))
    out = dict(scores)
    if term > 0:
        out[coordinate(SLOT_NAMED, MANY_NAMED)] = round(term, SCORE_DIGITS)
    return out


def section_scores(scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], catalog: Catalog) -> dict[str, float]:
    """A table's section on the shown and key slots where the slot was answered without it among the options (a table
    wider than OPTIONS_MOST): one below every offered option, as api_scores reads any coordinate of an answered slot the
    record did not offer. No one else scores the section, and unscored it would read above every column answered against."""
    out = dict(scores)
    for slot in ("shown", "key"):
        offered = set((record.options.get(slot) or {}).values())
        if not fields.get(slot) or not offered:
            continue
        floor = min(out.get(name, 0.0) for name in offered) - 1.0
        for rest in _section_columns(catalog):
            if f"{slot}:{rest}" not in offered:
                out[f"{slot}:{rest}"] = floor
    return out


NAMED_PEERS_LEAST = 3      # two named columns are row arithmetic's own; from three they are a set, and two that one
                           # cell of their headers tells apart are a set too (TableIndex.header_sets)
NAMED_PEERS_SHARE = 1 / 3  # each column of a named set is read at no less than this share of the likeliest column
NAMED_PEERS_MASS = 0.5     # and together they hold at least this much of the measure answer
NAMED_RUN_MASS = 1 / 3     # a run between two named columns of an ordered axis: its columns hold this much of the answer
                           # (a family and its tabs split one column's probability: FD-0438's run held 0.39, its tabs the rest)


def peer_set_scores(scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], catalog: Catalog) -> dict[str, float]:
    """Peer sets the measure answer names through its columns, each as a coordinate where the reading does not already
    hold it higher.
    The columns a row total adds up (TableIndex.added_sets), at that total's own term, where it is the answer's
    likeliest column and read above the uniform share: naming a total names what it adds ("the average across all 50
    states" beside a United States column that totals them).
    And the columns the question lists one by one ("across ages 1-4, 5-14 and 15-24"), at the sum of their terms: the
    answer's columns read at NAMED_PEERS_SHARE of its likeliest or more, when they are NAMED_PEERS_LEAST or more number
    columns of one table's peer set, short of the whole set, and together hold NAMED_PEERS_MASS of the answer. A measure
    answer spread thin over lookalike columns lists none. Two listed columns are a set where one cell of their headers
    tells them apart, alone or among others ("senior women or senior men" under one age group: the two a question
    asks to compare; TableIndex.header_sets).
    And the run between two columns of an ordered axis (periods or a sequence across) the answer reads as its two
    likeliest, at the sum of their terms, where a column stands between them: "average annual beet sugar production
    from 2016/17 through 2020/21" reads the two years it names, and the years between them are the run it asks; read
    as the two added ("2016/17 plus 2020/21") it was never built (fresh dev FD-0402, FD-0438, 2026-12-01). Both are
    offered: two years may also be the two the question adds. The far end need not be the second likeliest: the
    answer spreads over the years it names, and 2017/18 read above 2020/21 left no year between the two likeliest
    (FD-0438, 2026-12-02); the likeliest column with each other the answer lists offers its run, where the run's
    columns together hold NAMED_RUN_MASS of the answer (the answer spreads over the years between, not its two ends).
    And the run between two ends the question states (stated_ends), where each end is the one column of an ordered set
    of the table (an axis of periods or a sequence, then its peer sets) whose header holds that number and a column
    stands between them: "the total spending from 2020 through 2024" over a column a year, "the sum of the limits for
    family sizes 1 through 4" over "1 Person" to "8 Person". The measure answer spreads thin over the columns between and
    read the ends alone, and only their sum or difference was built (fresh dev FD-0647, FD-0563, FD-0402, 2026-12-10).
    Its term is the sum of the two ends' terms, as the run above, or the reading's own term for stating the two ends,
    whichever is higher: an answer spread over four columns reads "1 Person" below the uniform share, and the decoder
    offers a set held at a positive term only."""
    probabilities, mapping = fields.get("measure") or {}, record.options.get("measure") or {}
    read = {name: probabilities.get(option, 0.0) for option, name in mapping.items()}
    if not read or max(read.values()) <= 0.0:
        return dict(scores)
    best = max(read.values())
    likeliest = min(name for name, p in read.items() if p == best)
    listed = {name for name, p in read.items() if p >= NAMED_PEERS_SHARE * best}
    stated_pairs = stated_ends(scores)
    out = dict(scores)

    def hold(table_id: str, members: tuple[int, ...], term: float) -> None:
        name = coordinate(SLOT_PEERS, table_id, peers_name(members))
        if out.get(name, float("-inf")) < term:
            out[name] = round(term, SCORE_DIGITS)

    for table in catalog.tables:
        index = index_of(table)
        names = {position: coordinate(SLOT_MEASURE, Col(table.id, position).name) for position in index.number_columns}
        for total, members in sorted(index.added_sets.items()):
            if names.get(total) == likeliest and scores.get(likeliest, 0.0) > 0:
                hold(table.id, members, scores[likeliest])
        held = tuple(position for position, name in names.items() if name in listed)
        ranked = sorted(held, key=lambda position: (-read[names[position]], position))
        for other in ranked[1:]:      # the likeliest column with each other the answer lists: either may be the run's far end
            ends = (ranked[0], other)
            low, high = sorted(ends)
            for axis in table.table.axes:
                run = tuple(position for position in axis.positions if low <= position <= high)
                if axis.kind not in (AXIS_PERIOD, AXIS_SEQUENCE) or low not in axis.positions or high not in axis.positions or len(run) <= 2:
                    continue
                if sum(read.get(names[position], 0.0) for position in run if position in names) >= NAMED_RUN_MASS:
                    term = sum(scores.get(names[position], 0.0) for position in ends)
                    hold(table.id, run, term)
                    for member, members_run in _member_runs(catalog, table, run):
                        hold(member, members_run, term)
        for run, run_ends, stated in _stated_runs(table, index, stated_pairs):
            if all(names.get(position) in scores for position in run_ends):
                term = max(sum(scores[names[position]] for position in run_ends), stated)
                hold(table.id, run, term)
                for member, members_run in _member_runs(catalog, table, run):
                    hold(member, members_run, term)
        paired = len(held) == 2 and any(set(held) <= set(peers) for peers in index.header_sets)
        if len(held) < max(2 if paired else NAMED_PEERS_LEAST, len(listed)) or sum(read[names[position]] for position in held) < NAMED_PEERS_MASS:
            continue
        if paired or any(set(held) < set(peers) for peers in index.peer_sets):
            hold(table.id, held, sum(scores.get(names[position], 0.0) for position in held))
    return out


def _member_runs(catalog: Catalog, family, run: tuple[int, ...]) -> list[tuple[str, tuple[int, ...]]]:
    """A family table's run of columns on each tab it merges: the columns of the same names there, in sheet order. The
    API splits a column's probability between a family and its tabs (FD-0438: the run held on the family, whose merged
    lines no tab's own line answers alone); a tab holding every column of the run reads it too."""
    if family.kind != KIND_FAMILY:
        return []
    tabs = {line.tab for line in family.lines}
    wanted = [family.columns[position].name.casefold() for position in run]
    out = []
    for table in catalog.tables:
        if table.kind != KIND_TABLE or table.tab not in tabs:
            continue
        at = {column.name.casefold(): position for position, column in enumerate(table.columns)}
        if all(name in at for name in wanted):
            out.append((table.id, tuple(sorted(at[name] for name in wanted))))
    return out


def stated_ends(scores: Mapping[str, float]) -> dict[tuple[float, float], float]:
    """The two ends of a run the question states, low end first, each with the reading's own term for stating them, in
    this order: each span of whole years the reading holds ("from 2018 through 2022" read as one span), its first and
    last years at the span's term; the two years it reads likeliest one by one ("from 2020 through 2024" read as 2020
    and 2024) and the two numbers it states likeliest ("family sizes 1 through 4"), each pair at the sum of its two
    terms. A pair stated twice keeps its higher term. The decoder's own range between two stated numbers takes its
    ends so (decoder.py)."""
    out: dict[tuple[float, float], float] = {}

    def held(pair: tuple[float, float], term: float) -> None:
        out[pair] = max(out.get(pair, float("-inf")), term)

    years: list[tuple[float, float]] = []
    for name, score in sorted(scores.items()):
        if not name.startswith(f"{SLOT_PERIOD}:") or score <= 0:
            continue
        span = period_from_name(name.split(":", 1)[1])
        if span.start is None or span.end is None or span.start[5:] != "01-01" or span.end[5:] != "12-31":
            continue
        first, last = float(span.start[:4]), float(span.end[:4])
        if last > first:
            held((first, last), score)
        elif span.kind == P_YEAR:
            years.append((score, first))
    for stated in (years, [(score, float(name.split(":", 1)[1])) for name, score in scores.items() if name.startswith(f"{SLOT_NUMBER}:") and score > 0]):
        likeliest = sorted(stated, key=lambda kept: (round(-kept[0], SCORE_DIGITS), kept[1]))[:2]
        if len(likeliest) == 2 and likeliest[0][1] != likeliest[1][1]:
            held(tuple(sorted(value for _score, value in likeliest)), likeliest[0][0] + likeliest[1][0])
    return out


def _header_numbers(column) -> frozenset[float]:
    """The whole numbers a column's own header cell holds: "2024" holds 2024, "2016/17" 2016 and 17, "1 Person" 1."""
    return frozenset(float(digits) for digits in re.findall(r"\d+", column.path[-1] if column.path else column.name))


def _stated_runs(table, index, ends: Mapping[tuple[float, float], float]) -> list[tuple[tuple[int, ...], tuple[int, int], float]]:
    """For each pair of stated ends, (run, its two end columns, the pair's term): the run between them on the first
    ordered set of the table's number columns whose headers hold both, its axes of periods or a sequence first and then
    its peer sets, in the set's order; each end the one column of that set whose header holds that number, and a column
    between them. None where an end heads two columns of that set (2020 over two quarters: the years are not the set's
    grain, and a narrower set, the first quarters alone, is no reading of the years), or the ends stand side by side."""
    if not ends:
        return []
    columns = table.table.columns
    held = {position: _header_numbers(columns[position]) for position in index.number_columns}
    ordered = [tuple(axis.positions) for axis in table.table.axes if axis.kind in (AXIS_PERIOD, AXIS_SEQUENCE)] + list(index.peer_sets)
    out: list[tuple[tuple[int, ...], tuple[int, int], float]] = []
    for (low, high), term in ends.items():
        for members in ordered:
            at_low = [at for at, position in enumerate(members) if low in held.get(position, ())]
            at_high = [at for at, position in enumerate(members) if high in held.get(position, ())]
            if not at_low or not at_high:
                continue
            if len(at_low) != 1 or len(at_high) != 1:
                break
            first, last = sorted((at_low[0], at_high[0]))
            if last - first >= 2:
                out.append((tuple(sorted(members[first:last + 1])), (members[at_low[0]], members[at_high[0]]), term))
            break
    return out


def _run_of_months(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], term) -> tuple[float, PeriodSpan] | None:
    """(term, range) of the run of months the two run questions name: from the first day of the likeliest first month
    to the last day of the likeliest last month, each likelier than none and the first no later than the last; its term
    the smaller of the two. None where either names none."""
    ends = []
    for key in ("run_first", "run_last"):
        p, criteria = fields.get(key) or {}, (record.questions.get(key) or {}).get("criteria") or {}
        months = [option for option in criteria if option != NONE]
        if not p or not months:
            return None
        best = max(months, key=lambda option: (p.get(option, 0.0), option))
        if term(p, best) <= 0:
            return None
        ends.append((term(p, best), period_from_name(criteria[best])))
    (t_first, first), (t_last, last) = ends
    if not first.start or not last.start or first.start > last.start:
        return None
    return min(t_first, t_last), PeriodSpan(P_RANGE, first.start, last.end or last.start)


def _against_none(p: Mapping[str, float], option: str) -> float:
    """An option's log odds against none, W * (log p - log p(none))."""
    return W * (_log(p.get(option, 0.0)) - _log(p.get(NONE, 0.0)))


def _named_periods(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> list[tuple[float, PeriodSpan]]:
    """What the relation question's answer is about, the likeliest first, each at its log odds against none: the days read
    as written in words or, with none, the months and quarters the period question read."""
    day_p, span_p = fields.get("written_day") or {}, fields.get("stated_period") or {}
    named = [(_against_none(day_p, option), PeriodSpan(P_DAY, day, day)) for option, day in record.days.items()]
    if not any(term > 0 for term, _ in named):
        spans = [(option, period_from_name(name.split(":", 1)[1])) for option, name in record.periods.items()]
        named = [(_against_none(span_p, option), span) for option, span in spans if span.kind in (P_MONTH, P_QUARTER) and span.start]
    return sorted(((term, span) for term, span in named if term > 0), key=lambda item: (-item[0], item[1].start))


def composed_period_scores(scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The period the three date questions say together, as a coordinate the reading does not already hold. With no
    relation (or "on") each named day (_named_periods) is a period of its own; with a relation likelier than none the period is
    everything before, up to, from or after the likeliest named one, or the range between the two likeliest, its term the
    smaller of the relation's and the named one's log odds against none. A run of months the two run questions name
    (_run_of_months), under the relation between, is that range."""
    relation_p, named = fields.get("date_relation") or {}, _named_periods(record, fields)
    run = _run_of_months(record, fields, _against_none)
    if run is not None and relation_p and max(DATE_RELATIONS, key=lambda r: relation_p.get(r, 0.0)) == "between":
        t, span = run
        t = min(t, _against_none(relation_p, "between"))
        out = dict(scores)
        if t > 0 and coordinate(SLOT_PERIOD, span.name) not in scores:
            out[coordinate(SLOT_PERIOD, span.name)] = t
        return out
    relation = max(DATE_RELATIONS, key=lambda r: relation_p.get(r, 0.0)) if relation_p else "on"
    held = _against_none(relation_p, relation) if relation_p else 0.0
    if relation == "between" and held > 0 and len(named) < 2:
        # "fourth quarters from 2020 to 2024": the years the reading holds are the two ends when the period question
        # names fewer than two periods (it read 2020-q4 and 2024-q4 under none; fresh dev FD-0430, 2026-12-01)
        years = [(score, period_from_name(name.split(":", 1)[1])) for name, score in scores.items()
                 if name.startswith(f"{SLOT_PERIOD}:") and score > 0 and name.split(":", 1)[1].isdigit()]
        if len({span.start for _, span in years}) >= 2:
            named = years
    if not named:
        return dict(scores)
    named.sort(key=lambda item: (-item[0], item[1].start))
    added: dict[str, float] = {}
    if held <= 0 or relation == "on":
        added = {span.name: t for t, span in named if span.kind == P_DAY}
    elif relation == "between":
        if len(named) >= 2:
            first, last = sorted(named[:2], key=lambda item: item[1].start)
            added[PeriodSpan(P_RANGE, first[1].start, last[1].end or last[1].start).name] = min(held, first[0], last[0])
    else:
        t, span = named[0]
        added[_beside(span, relation).name] = min(held, t)
    out = dict(scores)
    for name, t in added.items():
        if t > 0 and coordinate(SLOT_PERIOD, name) not in scores:
            out[coordinate(SLOT_PERIOD, name)] = t
    return out


# --------------------------------------------------------------------------------------------------- the side call
# The two sides of a day, a month or a year that differ in that one alone: the one that keeps it, then the one that leaves it out.
SIDE_PAIRS = (("until", "before"), ("from", "after"))
SIDE_QUESTIONS = {"before": ("The question keeps what comes before {named}. Is {named} itself kept too? Up to {named}, until {named}, through "
                             "{named} and by {named} keep it; before {named} and earlier than {named} leave it out."),
                  "after": ("The question keeps what comes after {named}. Is {named} itself kept too? Since {named}, from {named} on and "
                            "starting {named} keep it; after {named} and later than {named} leave it out.")}
SIDE_OPTIONS = {"before": {"in": "yes, it is kept too: up to {named}, until {named}, through {named}, by {named}",
                           "out": "no, only what comes before it is kept: before {named}, earlier than {named}"},
                "after": {"in": "yes, it is kept too: since {named}, from {named} on, starting {named}",
                          "out": "no, only what comes after it is kept: after {named}, later than {named}"}}


SETTLED = "settled"     # among the reading's answers (sided_fields): each day, month or year the side call settled, at the share of the side it took


def likelier_side(held: Mapping[str, float], pairs: Iterable[tuple[str, str]]) -> dict[str, float]:
    """``held`` without the less likely of each pair (SIDE_PAIRS): the two answer one question, whether the named day is
    kept, which a question means one way. With both in the reading the choice took "since 2023-10-18" for the days after
    it, though the period question had read that day in at 0.91 (2026-12-26)."""
    out = dict(held)
    for pair in pairs:
        p, q = (out.get(option, 0.0) for option in pair)
        if p != q:
            out.pop(pair[1] if p > q else pair[0], None)
    return out


def _side_pairs(periods: Mapping[str, str]) -> list[tuple[str, str, str, PeriodSpan]]:
    """Of the period question's options, each two that keep one side of a day or a year the question writes in digits,
    with it and without it: (the option that keeps it, the one that leaves it out, the side, the named one).
    stated_period_question lists the two one after the other."""
    spans = [(option, period_from_name(name.split(":", 1)[1])) for option, name in periods.items()]
    one_day, out = dt.timedelta(days=1), []
    for (first, one), (second, other) in zip(spans, spans[1:]):
        if not one.kind == other.kind == P_RANGE:
            continue
        if one.start == other.start == PERIOD_FIRST:
            kept, left, side, begins, ends = second, first, "before", str(dt.date.fromisoformat(one.end) + one_day), other.end
        elif one.end == other.end == PERIOD_LAST:
            kept, left, side, begins, ends = first, second, "after", one.start, str(dt.date.fromisoformat(other.start) - one_day)
        else:
            continue
        out.append((kept, left, side, PeriodSpan(P_DAY if begins == ends else P_YEAR, begins, ends)))
    return out


def _next_to(periods: Mapping[str, str], named: PeriodSpan, side: str) -> tuple[str, ...]:
    """The period question's options that begin right after the named period, or end right before it."""
    spans, left = {option: period_from_name(name.split(":", 1)[1]) for option, name in periods.items()}, _beside(named, side)
    return tuple(option for option, span in spans.items() if span.start and (span.start == left.start if side == "after" else (span.end or span.start) == left.end))


def side_record(question: str, record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> tuple[dict, dict, dict[str, tuple[str, str, str, str, tuple[str, ...]]]]:
    """The side call: of each day, month or year that the reading call holds both kept and left out, both likelier than
    none, whether the question keeps it, over the question alone: (STATE, questions, {field: (the reading call's
    question, its option that keeps the named one, its option that leaves it out, the named one, the period question's
    options that begin or end where the option that leaves it out does)}), all empty otherwise. "How many people have joined since 2023-10-18" was
    answered for the days after that one, marked very likely correct: the relation's and the period's options are bare
    words, and since was read as after a little more often than as from (30 of 72 such questions wrong, against 1 of
    the 72 that said from, after, before or until; 2026-12-26). A call of its own after the reading call, whose body it
    leaves as it was: put into that call's options, such words ask every question that writes a year anew (444 of the
    1,848 dev questions) and moved answers no day decides."""
    relation_p, span_p, named = fields.get("date_relation") or {}, fields.get("stated_period") or {}, _named_periods(record, fields)
    both: list[tuple[str, str, str, str, PeriodSpan]] = []
    if relation_p and named:
        likeliest = max(DATE_RELATIONS, key=lambda r: relation_p.get(r, 0.0))
        both += [("date_relation", kept, left, left, named[0][1]) for kept, left in SIDE_PAIRS if likeliest in (kept, left)]
    both += [("stated_period", *pair) for pair in _side_pairs(record.periods)]
    pairs, questions = {}, {}
    for field, kept, left, side, period in both:
        p = relation_p if field == "date_relation" else span_p
        if min(_against_none(p, kept), _against_none(p, left)) > 0:
            key, name = f"side_{len(pairs)}", period.name
            pairs[key] = (field, kept, left, name, _next_to(record.periods, period, side))
            questions[key] = {"instructions": SIDE_QUESTIONS[side].format(named=name),
                              "criteria": {**{option: words.format(named=name) for option, words in SIDE_OPTIONS[side].items()}, NONE: "it restricts no date that way"}}
    return ({"question": question} if questions else {}), questions, pairs


def sided_fields(fields: Mapping[str, Mapping[str, float]], pairs: Mapping[str, tuple[str, str, str, str, tuple[str, ...]]], answers: Mapping[str, Mapping[str, float]]) -> dict[str, dict[str, float]]:
    """The reading call's answers with the probability of each two options the side call was asked of shared between them
    as its answer shares it, where it holds one likelier than none. Where it keeps the named one, a period that begins
    where the days after it begin is the same misreading with an end ("since February", asked on 2 March, was answered
    over March); a later one is another period the question names ("of the orders since May, how many came in July").
    SETTLED names the days, months and years it settled."""
    out = {field: dict(held) for field, held in fields.items()}
    for key, (field, kept, left, named, beside) in pairs.items():
        inside, outside, none = (answers.get(key, {}).get(option, 0.0) for option in ("in", "out", NONE))
        if max(inside, outside) <= none:
            continue
        both, share = out[field][kept] + out[field][left], inside / (inside + outside)
        out[field][kept], out[field][left] = both * share, both * (1 - share)
        out.setdefault(SETTLED, {})[named] = max(share, 1 - share)
        if inside > outside and beside:     # none where the period question was not asked
            out["stated_period"].update(dict.fromkeys(beside, 0.0))
    return out


def counted_from_day_scores(scores: Mapping[str, float], asked: AskedOn) -> dict[str, float]:
    """The periods a question counts from the day it is asked on, each at its term. A year of them the reading holds a
    part of ("in November last year": the month, a quarter, a day, a run of them) only says that part's year, as a year
    written in digits does, and is read at a written year's score."""
    held = [span for span in (period_from_name(name.split(":", 1)[1]) for name, score in scores.items()
                              if name.startswith(f"{SLOT_PERIOD}:") and score > 0) if span.start and span.kind != P_YEAR]
    out = dict(scores)
    for name, term in asked.periods.items():
        year = name.split(":", 1)[1]
        parted = year in asked.years and any(span.start[:4] == year == (span.end or span.start)[:4] for span in held)
        out.setdefault(name, min(term, WRITTEN_YEAR) if parted else term)
    return out


def api_closed(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], closed: Mapping[str, Mapping[str, float]]) -> dict[str, dict[str, float]]:
    """The closed heads' probabilities the candidate order reads (engine/named/chooser.py), the API's where it answered the
    head: an answer type's coarse probability is shared among its fine classes; none's probability joins the class none."""
    out = {head: dict(classes) for head, classes in closed.items()}
    for head, classes in CLOSED_HEADS.items():
        probabilities, mapping = fields.get(head), record.options.get(head)
        if not probabilities or not mapping:
            continue
        said: dict[str, float] = {}
        for option, name in mapping.items():
            rest = name.split(":", 1)[1]
            said[rest] = said.get(rest, 0.0) + probabilities.get(option, 0.0)
        if head == SLOT_ANSWER_TYPE:
            share = {c: sum(coarse_type(x) == coarse_type(c) for x in classes) for c in classes}
            fine = {c: said.get(coarse_type(c), 0.0) / share[c] for c in classes}
        else:
            fine = {c: said.get(c, 0.0) for c in classes}
            if NONE in classes:
                fine[NONE] += probabilities.get(NONE, 0.0)
        total = sum(fine.values())
        if total > 0:
            out[head] = {c: round(p / total, SCORE_DIGITS) for c, p in fine.items()}
    return out


# ------------------------------------------------------------------------------------- the question's own two words
SAID_ABOVE_QUESTION = ("Does the question ask which of two outcomes of a comparison holds, its answer being one of the "
                       "question's own words for how one figure compares with another (more or less, higher or lower, "
                       "before or after, longer or shorter)? Choose the words of the question that answer it when what the "
                       "question asks about is more, higher, larger, later or longer than what it is compared with. none if "
                       "the question asks no such either-or, or if its alternatives are things or values it names rather "
                       "than how they compare.")
SAID_BELOW_QUESTION = ("Does the question ask which of two outcomes of a comparison holds, its answer being one of the "
                       "question's own words for how one figure compares with another (more or less, higher or lower, "
                       "before or after, longer or shorter)? Choose the words of the question that answer it when what the "
                       "question asks about is less, lower, smaller, earlier or shorter than what it is compared with. none "
                       "if the question asks no such either-or, or if its alternatives are things or values it names rather "
                       "than how they compare.")
SAID_SPAN_WORDS = 3          # a said word is a span of one to three of the question's words
SAID_OPTIONS_MOST = 254      # the API's 255 options, none among them


def said_spans(question: str) -> list[str]:
    """The question's own word spans of one to SAID_SPAN_WORDS words, as written (the readers' WORD pattern, case kept),
    each distinct span (folded) once, in the order it first stands; at most SAID_OPTIONS_MOST."""
    words = WORD.findall(question)
    seen, out = set(), []
    for size in range(1, SAID_SPAN_WORDS + 1):
        for at in range(len(words) - size + 1):
            span = " ".join(words[at:at + size])
            if fold(span) not in seen:
                seen.add(fold(span))
                out.append(span)
    return out[:SAID_OPTIONS_MOST]


def said_record(question: str) -> tuple[dict, dict, dict[str, str]]:
    """The said call: two closed questions over the question alone (STATE is the question; no sheet is needed to read its
    words): which of its spans answers when what it asks about is above what it is compared with, and which when below.
    Options are the spans under keys w000, w001, ... Returns (STATE, questions, {key: span}); all empty for a question
    with no word."""
    spans = said_spans(question)
    if not spans:
        return {}, {}, {}
    mapping = {f"w{at:03d}": span for at, span in enumerate(spans)}
    criteria = {**mapping, NONE: "none"}
    return ({"question": question},
            {"said_above": {"instructions": SAID_ABOVE_QUESTION, "criteria": criteria},
             "said_below": {"instructions": SAID_BELOW_QUESTION, "criteria": dict(criteria)}}, mapping)


def said_scores(scores: Mapping[str, float], mapping: Mapping[str, str], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """Each span the API holds likelier than none on a side joins the reading as said:<side>=<the span folded>, at
    W * (log p - log p(none)), as added_scores reads its questions; a coordinate already held keeps its score. The decoder
    builds a versus in the question's words only when both sides hold one (engine/program/decoder.py said_words)."""
    out = dict(scores)
    for side, name_of_field in ((SAID_ABOVE, "said_above"), (SAID_BELOW, "said_below")):
        probabilities = fields.get(name_of_field) or {}
        if not probabilities:
            continue
        none = max(probabilities.get(NONE, 0.0), P_FLOOR)
        for key, span in mapping.items():
            term = W * (_log(probabilities.get(key, 0.0)) - math.log(none))
            name = coordinate(SLOT_SAID, side, fold(span))
            if term > 0 and name not in scores:
                out[name] = max(out.get(name, 0.0), round(term, SCORE_DIGITS))
    return out


# ------------------------------------------------------------------------------------- the words a row's text holds
# The word reader proposes a condition that a column's cells hold a word wherever one of the question's words stands
# inside some cell (engine/program/words.py SLOT_CONTAINS), at one score whatever the word, and no reading question
# answers that slot: the decoder listed "y1_state_name holds 'and'" and "Area holds 'the'" as the question's restriction
# (fresh dev FD-0412, FD-0466, FD-0468; DataBench 050_ING/14, 054_Joe/7). The question says which words restrict its
# rows, and no word list does: the holds call asks, over the question alone, which of the texts the reading proposes.
HOLDS_QUESTION = ("Which of these words of the question names what the rows it keeps must mention: a name, a term or a "
                  "code that a cell may hold inside a longer text? none if none of them picks rows: a word that only "
                  "joins or introduces others (and, the, in, on), or one that names a column, a measure or what the "
                  "answer is.")
HOLDS_OPTIONS_MOST = 254     # the API's 255 options, none among them


def holds_record(question: str, scores: Mapping[str, float]) -> tuple[dict, dict, dict[str, str]]:
    """The holds call: one closed question over the question alone, whose options are the texts the reading proposes a
    column's cells hold (each distinct text once, the likeliest first, then by text), under keys h000, h001, ... Returns
    (STATE, questions, {key: text}); all empty when the reading proposes none."""
    best: dict[str, float] = {}
    for name, score in scores.items():
        parts = contains_parts(name)
        if parts and parts[1]:
            best[parts[1]] = max(best.get(parts[1], score), score)
    texts = sorted(best, key=lambda text: (-best[text], text))[:HOLDS_OPTIONS_MOST]
    if not texts:
        return {}, {}, {}
    mapping = {f"h{at:03d}": text for at, text in enumerate(texts)}
    return {"question": question}, {"holds": {"instructions": HOLDS_QUESTION, "criteria": {**mapping, NONE: "none"}}}, mapping


def holds_scores(scores: Mapping[str, float], mapping: Mapping[str, str], probabilities: Mapping[str, float] | None) -> dict[str, float]:
    """Each contains coordinate whose text the holds question offered is capped by the API's term, W * (log p - log
    p(none)): a text the question keeps no rows by ("and", "the") lowers the coordinate to its term, and no term raises
    one. Raised, a text the reading already says another way ("florida" beside State is "FL") outranked that reading:
    which word the kept rows mention is true of it whatever else holds it. An anchored condition reads as its text."""
    if not probabilities:
        return dict(scores)
    none = max(probabilities.get(NONE, 0.0), P_FLOOR)
    terms = {text: round(W * (_log(probabilities.get(key, 0.0)) - math.log(none)), SCORE_DIGITS) for key, text in mapping.items()}
    out = dict(scores)
    for name in scores:
        parts = contains_parts(name)
        if parts and parts[1] in terms:
            out[name] = min(scores[name], terms[parts[1]])
    return out


def fused_reading(named: NamedReading, record: ReadingRecord, fields: Mapping[str, Mapping[str, float]],
                  set_names: Sequence[str] = (), set_probabilities: Mapping[str, float] | None = None,
                  said_words: Mapping[str, str] | None = None, said_fields: Mapping[str, Mapping[str, float]] | None = None,
                  linked: frozenset[tuple[str, str]] = frozenset(), order_fields: Mapping[str, Mapping[str, float]] | None = None,
                  catalog: Catalog | None = None, scales: Collection[int] = (), held_texts: Mapping[str, str] | None = None,
                  held: Mapping[str, float] | None = None, weekdays: Mapping[str, float] | None = None,
                  part_spans: Mapping[str, str] | None = None, part_fields: Mapping[str, Mapping[str, float]] | None = None,
                  late: bool = False, asked: AskedOn | None = None) -> NamedReading:
    """The stock reading with the API's answers in it, applied in order: the slots' terms, the percent operator, the
    stated number, period and year, the periods the question counts from the day it is asked on (``asked``), the value
    set (a value read as one across the columns a key links), the counted
    values, the composed period, the question's own two words, the texts a row's cells hold (``held_texts``, the holds
    question's options, and ``held``, its answer), the days of the week it restricts a date to (``weekdays``, the
    weekday call's answer), the part of a text it keeps rows by (``part_spans``, the part call's spans, and
    ``part_fields``, its answers), the end of the table it takes its lines from, a stated
    number at the magnitude the question writes after it, a section
    the shown or key question did not offer and the peer sets its measure columns name (both over ``catalog``); and the
    closed heads. ``scales``: the powers of ten the workbook's tables write their figures in (table_scales).
    ``late``: the late reading (engine/program/answer.py), which alone takes the weekday, part and compared calls'
    answers and a stated number at each smaller unit; the stock reading is given none of them and is the reading no
    late evidence moves. The kinds list's reading is the late reading given the kinds call's answers too (among
    ``order_fields``); the late list's is given none of them."""
    scores = api_scores(named.reading.scores, record, fields)
    scores = percent_scores(scores, record.percent, fields.get("row_formula"))
    scores = added_scores(scores, record.numbers, fields.get("stated_number"))
    scores = added_scores(scores, record.periods, likelier_side(fields.get("stated_period") or {}, [(kept, left) for kept, left, *_ in _side_pairs(record.periods)]))
    scores = added_scores(scores, record.years, fields.get("stated_year"))
    scores = value_set_scores(scores, set_names, set_probabilities, linked)
    if record.counted:
        scores = counted_value_scores(scores, record, fields)
        scores = named_count_scores(scores, fields)
    scores = composed_period_scores(scores, record, fields)
    scores = scores | {coordinate(SLOT_SETTLED, named): W for named in fields.get(SETTLED, ())}
    if asked is not None:
        scores = counted_from_day_scores(scores, asked)
    if late:
        scores = weekday_scores(scores, weekdays)
    if said_words and said_fields:
        scores = said_scores(scores, said_words, said_fields)
    if held_texts:
        scores = holds_scores(scores, held_texts, held)
    if late and part_spans and catalog is not None:
        scores = part_scores(scores, part_spans, part_fields, catalog)
    if order_fields:
        scores = order_scores(scores, order_fields)
        if late:
            scores = compared_scores(scores, order_fields)
            scores = kinds_scores(scores, order_fields)
        scores = magnitude_scores(scores, order_fields.get("number_magnitude"), scales, late)
    if catalog is not None:
        scores = section_scores(scores, record, fields, catalog)
        scores = peer_set_scores(scores, record, fields, catalog)
    reading = Reading(scores)
    read = replace(named.read, closed=api_closed(record, fields, named.read.closed))
    return replace(named, read=read, reading=reading, reach=table_reach(reading))


# --------------------------------------------------------------------------------------------------- the order call
ORDER_QUESTION = ("Does the question take rows by where they stand in the table as it is listed, rather than by a value "
                  "they hold: its first rows, or its last rows?")
ORDER_OPTIONS = {"o00": "its first rows, as the table lists them", "o01": "its last rows, as the table lists them"}
ORDER_ENDS_OF = {"o00": FIRST, "o01": LAST}
RUN_QUESTION = ("Does the question ask how many rows stand in an unbroken run, one right after another as the table lists "
                "them, all meeting what it says, rather than how many there are in all?")
RUN_OPTIONS = {"r00": "the most rows in an unbroken run, one right after another"}
FIGURE_QUESTION = ("Does the question ask for the median of a set of numbers (their middle value), or for their standard "
                   "deviation (how spread out they are), rather than a total, an average, a count, a lowest or a highest?")
FIGURE_OPTIONS = {"f00": "their median: the middle value", "f01": "their standard deviation"}
FIGURES_OF = {"f00": MEDIAN, "f01": DEVIATION}
RANGE_QUESTION = ("Does the question keep the rows whose number lies between two numbers it states, a range with a lower "
                  "and an upper end, rather than above or below one number?")
RANGE_OPTIONS = {"b00": "between two numbers the question states, both ends included"}
# A figure asked by its sign: "how many rows have a negative change", "did the state see a net job loss" state no
# number, so no comparison was built and the count matched a cell that happened to hold a negative figure. The API
# says which side of zero the question asks about; zero joins the reading as its stated number under that comparison.
# It asks for a test of the sign, not for a figure's name: "the average monthly trade surplus" asks the amount of a
# figure called a surplus, and was read as the months above zero under a wording that listed such names.
SIGN_QUESTION = ("Does the question keep or count rows by the sign of a figure, or ask whether a figure is below zero or "
                 "above zero, with no number stated to compare it with (how many rows have a negative change; was there a "
                 "net loss; did it fall)? Choose the side of zero it tests. none if it asks for the amount of a figure, "
                 "whatever the figure is called (the trade surplus, the deficit, the loss), if it compares with a number "
                 "it states, or if it does not test a sign.")
SIGN_OPTIONS = {"s00": "below zero", "s01": "above zero"}
SIGNS_OF = {"s00": LT, "s01": GT}
# A figure asked rounded, or in a unit of magnitude: "the average price, rounded to two decimal places" was answered
# 1.63545888594164456233, and "in trillions of dollars" 4241235792784.94 (fresh dev's second round: seven questions
# ask a rounding, two were right). The API says how many decimal places and which unit; the decoder states its
# one-number programs so (engine/program/language.py Stated). A unit is a billion or a trillion only (Stated).
# The question must say to round: a count is a whole number without being asked rounded, and a wording that offered "a
# whole number" was chosen for "how many drivers were retired", whose stated twins took the choice's mass from the count.
PLACES_QUESTION = ("Does the question itself say to round its answer (rounded to two decimal places, to the nearest whole "
                   "number, to one decimal)? Choose the rounding it states. none if it does not say to round, whatever "
                   "kind of number its answer is: a count, a year or an amount asked plainly is not asked rounded.")
PLACES_OPTIONS = {"p00": "rounded to the nearest whole number", "p01": "rounded to 1 decimal place", "p02": "rounded to 2 decimal places",
                  "p03": "rounded to 3 decimal places", "p04": "rounded to 4 decimal places"}
PLACES_OF = {"p00": 0, "p01": 1, "p02": 2, "p03": 3, "p04": 4}
UNIT_QUESTION = ("Does the question itself write that its answer is to be given in billions or in trillions (in billions of "
                 "dollars, in trillions)? Choose the unit it writes. none if the question does not write the word billions or "
                 "trillions for its answer, however large the figure it asks for; none if it writes thousands or millions, or "
                 "writes a billion or a trillion only as a number to compare with.")
UNIT_OPTIONS = {"u09": "in billions", "u12": "in trillions"}
UNITS_OF = {"u09": 9, "u12": 12}
# A place of a ranking below its top. The top one and several from the top ("the two highest") are ranks the reading
# call's questions read already; "the second highest" was read as the two highest and answered with two lines.
NTH_QUESTION = ("Does the question ask for the one item that stands second, third, fourth or fifth when the items are ranked "
                "by a figure or a count it names (the second highest rent, the third largest city, the second most common "
                "category)? Choose its place. none if it asks for the top one, for several from the top (the two highest, "
                "the top 3), or names a place with no figure to rank by (who finished second, the third row).")
NTH_OPTIONS = {"n02": "the second", "n03": "the third", "n04": "the fourth", "n05": "the fifth"}
NTH_OF = {"n02": 2, "n03": 3, "n04": 4, "n05": 5}
# An order the question states for ties of its ranking: "What are the highest 5 review IDs in terms of rating? If you
# find a tie then keep the highest IDs" kept the first five lines of the top rating as the sheet lists them, and "If
# there is a tie use reverse alphabetical order" the groups from A (DataBench dev 061_Disneyland/16 and /17, 16 of its
# 320 questions state a rule for ties, 2026-12-13). The decoder breaks a ranking's ties by its shown column, or a
# group's by its key, in the order stated (engine/program/language.py Rank.tie).
TIE_QUESTION = ("Does the question itself say how to order items that tie in its ranking (if there is a tie, use "
                "alphabetical order; keep the highest IDs; give priority to the lowest number)? Choose the order it states "
                "for the tied items. none if it states no rule for ties.")
TIE_OPTIONS = {"t00": "ascending: alphabetical order (A to Z), the lowest number or the earliest first",
               "t01": "descending: reverse alphabetical order (Z to A), the highest number or the latest first"}
TIE_OF = {"t00": TIE_UP, "t01": TIE_DOWN}
# A fall asked by its size: "by what percentage did the number of data entry clerks decline between 1996 and 2016" on
# a sheet that writes the change as -59 was answered -59 (HiTab's dev find sample, 2026-12-04: ten such questions, none
# right). The decoder builds a figure stated by its size already (a total, a difference); no closed question read
# whether the question asks for one, so those readings stood at the stock reading's score, listed at places 8 to 32
# for seven of the ten and never chosen. The API says whether the question names a fall and asks how large it is.
SIZE_QUESTION = ("Does the question itself name a fall (it decreased, declined, dropped, receded, was lower, was lost) and "
                 "ask how large that fall is, so that its answer is an amount written with no minus sign even where the "
                 "sheet writes the figure below zero? none if it asks for a figure as the sheet writes it (the change, the "
                 "growth, the balance, the difference), or names no fall.")
SIZE_OPTIONS = {"z00": "how large the fall is: the figure's size, with no minus sign"}
# One figure asked as so many times another: "what is the times that women are more likely to have ms than men" was
# answered with their difference, which the reading call's calculation question reads from "more ... than".
RATIO_QUESTION = ("Does the question ask how many times as large one figure is as another (how many times higher, how many "
                  "times more likely, twice as many, the ratio between two figures), so that its answer is one figure "
                  "divided by the other? none if it asks for a difference, for one figure, or for a share or a rate the "
                  "sheet itself may hold.")
RATIO_OPTIONS = {"q00": "how many times as large: one figure divided by the other"}


# A number written under a magnitude: the word reader reads "one million" as nothing and the stated number as 1, and
# "40k" as 40. The API says which magnitude the question writes; the numbers the reading holds join it at that size.
MAGNITUDE_QUESTION = ("Does the question write a number with a magnitude after it, as a word or a letter (2 thousand, one "
                      "million, 3.5 billion, 40k, 2M; in any language), so that the number it means is that many times the "
                      "digits or the number word alone? none if it writes every number out in full, or states no number.")
MAGNITUDES = {"g03": 3, "g06": 6, "g09": 9, "g12": 12}       # option -> the power of ten
MAGNITUDE_OPTIONS = {"g03": "thousands: the number times 1,000", "g06": "millions: the number times 1,000,000",
                     "g09": "billions: the number times 1,000,000,000", "g12": "trillions: the number times 1,000,000,000,000"}
MAGNITUDE_UNDER = 1000     # a number of a thousand or more is written out in full: a magnitude scales only smaller ones


def magnitude_scores(scores: Mapping[str, float], probabilities: Mapping[str, float] | None, scales: Collection[int] = (), late: bool = False) -> dict[str, float]:
    """A stated number at its size: where the API holds one magnitude likelier than none, each number the reading holds
    below MAGNITUDE_UNDER (written in digits or as a word) joins the reading again times that magnitude, at its own
    score: "one million" is 1 and 1,000,000, "40k" is 40 and 40,000. The number as written stays, since a question may
    state a count beside it ("which three states had over one million"); the decoder builds from both and the choice
    reads the lines. ``scales``: the powers of ten the workbook's tables write their figures in (table_scales; 0 for
    a table that writes them in full): the number joins at its size in each, "over 100 million dollars" as 100,000 on
    a table of thousands of dollars ("Fiscal Years 2020 to 2024 ($000)"), and at its full size only where a table
    writes its figures in full (none given: every table does), and where no table states a unit at each smaller unit
    of magnitude as well (a thousand times, a million times smaller): a late reading's alone (``late``)."""
    out = dict(scores)
    if not probabilities:
        return out
    best = max(sorted(MAGNITUDES), key=lambda option: probabilities.get(option, 0.0))
    if probabilities.get(best, 0.0) <= max(probabilities.get(NONE, 0.0), P_FLOOR):
        return out
    powers = sorted({MAGNITUDES[best] - scale for scale in (scales or (0,))}, reverse=True)
    if late and not any(scales):
        # nothing says what unit any table writes its figures in (a list of net worths in millions under the header
        # "finalWorth"): the number at each smaller unit of magnitude too, and the choice reads the lines each keeps.
        # Until 2026-12-22 "worth more than 50 billion dollars" was read at 50,000,000,000 and at 50 alone, and kept
        # no line or every line.
        powers = sorted({*powers, *(power for power in range(MAGNITUDES[best] - 3, 0, -3))}, reverse=True)
    prefix = f"{SLOT_NUMBER}:"
    for name, score in scores.items():
        if not name.startswith(prefix) or score <= 0:
            continue
        try:
            number = Decimal(name[len(prefix):])
        except ArithmeticError:
            continue
        if 0 < abs(number) < MAGNITUDE_UNDER:
            # the number's own comparison (compared_scores: bounds:<number>=<comparison>) is its comparison at each size
            own = [(bound.rpartition("=")[2], held) for bound, held in scores.items() if bound.startswith(f"{SLOT_BOUNDS}:{number_text(number)}=")]
            for power in powers:
                sized = number_text(number * Decimal(10) ** power)
                out.setdefault(coordinate(SLOT_NUMBER, sized), score)
                for op, held in own:
                    out.setdefault(coordinate(SLOT_BOUNDS, sized, op), held)
    return out


# The unit of magnitude a table writes its figures in: "Fiscal Years 2020 to 2024 ($000)" counts thousands of dollars,
# so "over 100 million dollars" is 100,000 there (fresh dev FD-0452, 2026-12-02: compared at 100,000,000, no line
# kept). One question per table with number columns, asked once when the workbook is prepared
# (engine/program/answer.py prepare): its tab, its title where the lines over its header name it, and its number
# columns' headers. The answer is the table's; no word of a title is read here.
SCALE_QUESTION = ("In what unit of magnitude does this table write its figures, as its title or its headers say (in "
                  "thousands, $000, (000s), in millions, $ billions)? none if they are written in full or nothing says.")
SCALE_OPTIONS = {"g03": "thousands: each figure counts thousands", "g06": "millions: each figure counts millions",
                 "g09": "billions: each figure counts billions", "g12": "trillions: each figure counts trillions"}
SCALE_TABLES_MOST = 12
SCALE_HEADERS_MOST = 12


def scale_record(catalog: Catalog) -> tuple[dict, dict, dict[str, str]]:
    """(STATE, questions, question key -> table id) of the scale call: one question per data table holding a number
    column, at most SCALE_TABLES_MOST. Empty questions where no table holds one."""
    tables: dict[str, dict] = {}
    questions: dict[str, dict] = {}
    keys: dict[str, str] = {}
    for table in catalog.tables:
        if table.kind not in (KIND_TABLE, KIND_FAMILY) or not table.lines or len(keys) >= SCALE_TABLES_MOST:
            continue
        numbers = [column.name[:OPTION_CHARS] for column in table.table.columns if column.kind == V_NUMBER]
        if not numbers:
            continue
        key = f"s{len(keys):02d}"
        title = table.table.name
        tables[key] = {"tab": table.tab, **({"title": title[:TITLE_CHARS]} if title and title != table.tab else {}),
                       "number columns": numbers[:SCALE_HEADERS_MOST]}
        questions[key] = {"instructions": f"Table {key}. {SCALE_QUESTION}", "criteria": {**SCALE_OPTIONS, NONE: "written in full, or nothing says"}}
        keys[key] = table.id
    return {"tables": tables}, questions, keys


def table_scales(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, str]) -> dict[str, int]:
    """Each asked table's power of ten: the magnitude the API holds likelier than none and than every other, else 0."""
    out: dict[str, int] = {}
    for key, table_id in keys.items():
        probabilities = fields.get(key) or {}
        best = max(sorted(SCALE_OPTIONS), key=lambda option: probabilities.get(option, 0.0))
        out[table_id] = MAGNITUDES[best] if probabilities.get(best, 0.0) > max(probabilities.get(NONE, 0.0), P_FLOOR) else 0
    return out


GROUP_VALUES_MOST = 80     # a column asked which of its values stand for several of the others holds at most this many
GROUP_HEADER_CHARS = 80
GROUP_VALUE_CHARS = 60
GROUP_QUESTION = ('In a table, the column "{header}" holds the values listed. Is the value {key} one of the kinds the column tells '
                  "apart, or does it stand for several of the other values together (a total, all of them, a region over its members)?")
GROUP_OPTIONS = {"one": "one of the kinds the column tells apart", "group": "it stands for several of the other values together"}


def group_records(catalog: Catalog) -> list[tuple[dict, dict, str, int, dict[str, str]]]:
    """The group calls of a workbook's loading: one (STATE, questions, tab, sheet column, question key -> value) for
    each column a value of which may stand for several of the others on a long table (engine/sheet/compiler.py
    key_values), of at most GROUP_VALUES_MOST values, every such column of every table; one closed question per
    value. Two columns of one header and one value list make one request body: groups_of asks it once.

    No column is left out by its place in the workbook: the first draft asked the first 16, so a question's answer
    depended on where its tab stood (the Accuracy review, 2026-12-16). No sum shows a rate's "Total" among its age groups, or a count of distinct people's "All"
    among its kinds, and the lines holding it were added, averaged and ranked with the lines they stand for
    (2026-12-16); which value does is the column's own meaning, read here once, and the compiler sets its lines
    apart (S_KEY_STATED)."""
    out: list[tuple[dict, dict, str, int, dict[str, str]]] = []
    for table in catalog.tables:
        if table.kind != KIND_TABLE:
            continue
        columns = {column.col: column for column in table.table.columns}
        for col, values in key_values(table.table).items():
            if len(values) > GROUP_VALUES_MOST:
                continue
            header = _both_ends(columns[col].name, GROUP_HEADER_CHARS)
            # keyed in the values' own order, not the lines': a sheet sorted another way asks the same body
            keys = {f"v{at:02d}": value for at, value in enumerate(sorted(values, key=lambda value: (fold(value), value)))}
            questions = {key: {"instructions": GROUP_QUESTION.format(header=header, key=key), "criteria": dict(GROUP_OPTIONS)} for key in keys}
            out.append(({"column": header, "values": {key: _both_ends(value, GROUP_VALUE_CHARS) for key, value in keys.items()}}, questions, table.tab, col, keys))
    return out


def _both_ends(text: str, most: int) -> str:
    """The text, or where it is longer than most characters its start and its end with an ellipsis between: two values
    that differ only at their end ("Total, all ages" and "Total, all ages, both sexes") stay two values."""
    if len(text) <= most:
        return text
    tail = (most - 1) // 2
    return f"{text[:most - 1 - tail]}…{text[-tail:]}"


def group_values(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, str]) -> dict[str, float]:
    """{value: the API's probability that it stands for several of the others} of the asked values it holds likelier to
    do so than to be one of the kinds. The probability is the reading's own: an answer resting on it carries it
    (CatalogTable.stated_probability)."""
    return {value: probabilities.get("group", 0.0) for key, value in keys.items()
            if (probabilities := fields.get(key) or {}).get("group", 0.0) > max(probabilities.get("one", 0.0), P_FLOOR)}


def order_record(question: str) -> tuple[dict, dict]:
    """The order call: closed questions over the question alone (no sheet is needed to read them): whether it takes
    the first or the last lines of a table as the sheet lists them ("the first venue", "the last 3 entries"), or
    neither; whether it counts the most lines in a row ("how many consecutive wins"), or not; whether it asks for
    a median or a standard deviation, figures the reading call's aggregate question does not offer; whether it
    keeps rows whose number lies between two numbers it states, a comparison that question does not offer; whether
    it writes a number under a magnitude ("one million", "40k"), which the word reader reads at its digits; and whether
    it asks about figures by their sign ("a negative change", "a net loss"), which states no number; and how it asks
    its figure stated: rounded to a number of decimal places, in billions or in trillions; and whether it asks for
    the one item at a place of a ranking below its top ("the second highest"); whether it names a fall and asks how
    large it is ("by what percentage did it decline"); and whether it asks how many times one figure is another. It is a call of
    its own, so the reading call's body is the same whether it is asked or not; the endpoint answers each question of
    a call by itself (a question added here moved no other answer on 40 questions, 2026-11-26)."""
    return {"question": question}, {"line_order": {"instructions": ORDER_QUESTION, "criteria": {**ORDER_OPTIONS, NONE: "neither"}},
                                    "line_run": {"instructions": RUN_QUESTION, "criteria": {**RUN_OPTIONS, NONE: "neither"}},
                                    "series_figure": {"instructions": FIGURE_QUESTION, "criteria": {**FIGURE_OPTIONS, NONE: "neither"}},
                                    "number_range": {"instructions": RANGE_QUESTION, "criteria": {**RANGE_OPTIONS, NONE: "no"}},
                                    "number_magnitude": {"instructions": MAGNITUDE_QUESTION, "criteria": {**MAGNITUDE_OPTIONS, NONE: "no number is written under a magnitude"}},
                                    "figure_sign": {"instructions": SIGN_QUESTION, "criteria": {**SIGN_OPTIONS, NONE: "neither"}},
                                    "answer_places": {"instructions": PLACES_QUESTION, "criteria": {**PLACES_OPTIONS, NONE: "no rounding is asked"}},
                                    "answer_unit": {"instructions": UNIT_QUESTION, "criteria": {**UNIT_OPTIONS, NONE: "neither"}},
                                    "rank_place": {"instructions": NTH_QUESTION, "criteria": {**NTH_OPTIONS, NONE: "none of these"}},
                                    "figure_size": {"instructions": SIZE_QUESTION, "criteria": {**SIZE_OPTIONS, NONE: "no"}},
                                    "figure_ratio": {"instructions": RATIO_QUESTION, "criteria": {**RATIO_OPTIONS, NONE: "no"}}}


def tie_record(question: str) -> tuple[dict, dict]:
    """The tie call: whether the question states an order for the items its ranking ties ("if there is a tie use
    alphabetical order"), over the question alone. A call of its own beside the order call, so the order call's body,
    and every answer recorded for it, is the same as before it was asked (2026-12-13: asked inside the order call, it
    changed every question's body and the endpoint's answers to the order call's other questions with it)."""
    return {"question": question}, {"tie_rule": {"instructions": TIE_QUESTION, "criteria": {**TIE_OPTIONS, NONE: "no rule for ties"}}}


# ------------------------------------------------------------------------------------------------ the compared call
COMPARED_QUESTION = ("The question states the number {number}. Does it keep the rows whose figure is compared with that number, and "
                     "how? none if that number is not a bound on a figure: how many items the question asks for (the top 3), a "
                     "calendar year, a date, a name, or a value a cell is equal to.")
# The options, each a comparison a condition of that number reads; the last, an end of a range, joins as a stated number.
COMPARED_OPTIONS = {"c00": "above it: more than, over, greater than, exceeding",
                    "c01": "below it: less than, under, fewer than",
                    "c02": "it or more: at least, no less than, a minimum of",
                    "c03": "it or less: at most, up to, no more than, a maximum of",
                    "c04": "one end of a range of a figure: between it and another number, from it to another number"}
RANGE_END = "c04"
COMPARED_OF = {"c00": GT, "c01": LT, "c02": GE, "c03": LE}
COMPARED_MOST = 4
COMPARED = "compared:"


def compared_record(question: str, scores: Mapping[str, float]) -> tuple[dict, dict, dict[str, str]]:
    """The compared call: for each number the question states (the reading's likeliest COMPARED_MOST), how the question
    compares a figure with it, over the question alone; asked only where the reading holds two stated numbers or a
    number it read as a year:
    (STATE, questions, {field: the number's text}), all empty otherwise. A call of its own beside the reading call, as
    the tie call is. The reading's comparison question names one comparison for the whole question: "over 60 with
    cholesterol above 240" kept one bound (its one word was one condition's), and "a trip distance above 1.59 and a
    fare below 12.1" none of the second (the generated sweep, 2026-12-23: 5 of 8 such questions wrong). Asked of each
    number, the answer names the comparison that number's condition reads, and says of a count, a year or a date that
    it bounds nothing: read as a bound whenever two numbers were stated, "which three states ... as of September 30"
    lost its answer to the conditions that added (fresh dev FD-0141, FD-0211)."""
    prefix = f"{SLOT_NUMBER}:"
    best = [text for _score, text in sorted(((score, name[len(prefix):]) for name, score in scores.items() if name.startswith(prefix) and score > 0), key=lambda held: (-held[0], held[1]))]
    # a number from 1900 to 2099 is read as a year and never as a number (words._YEAR): "how many products cost more
    # than 2000" built no condition and counted every line. Each such number is asked too, alone as well: a bound
    # joins as the number it is (compared_scores), a year stays the period it was read as.
    years = [number_text(int(span.start[:4])) for span in sorted(_stated_periods(scores, P_YEAR), key=lambda span: span.start or "") if span.start]
    years = [text for text in dict.fromkeys(years) if text not in best]
    if len(best) < 2 and not years:
        return {}, {}, {}
    mapping = {f"compared_{at}": text for at, text in enumerate((*best, *years)[:COMPARED_MOST])}
    questions = {field: {"instructions": COMPARED_QUESTION.format(number=text), "criteria": {**COMPARED_OPTIONS, NONE: "that number bounds no figure"}}
                 for field, text in mapping.items()}
    return {"question": question}, questions, mapping


def compared_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The comparison the API holds likeliest for a stated number, where likelier than none (the fields named compared:<number>) joins
    the reading as that comparison, at W * (log p - log p(none)) unless the reading holds it higher, and as
    bounds:<number>=<comparison>, by which the decoder builds that number's conditions under its own comparison alone
    (reading_atoms); the number as a value of any column falls by the same term. Two numbers so compared join as
    bounds:each: their conditions may read one comparison word (decoder._lent). A bounds name is no coordinate of any
    program: it scores nothing and a condition's coordinates are as they were (a fourth coordinate on every comparison
    put each behind the readings it tied with, whatever the question: the pool orders ties by their count)."""
    out = dict(scores)
    bound = 0
    # only where the reading itself, which sees the sheet, reads a comparison: "veterans aged 70 and older" over columns
    # of age groups compares no cell, and the call, which sees the question alone, says "70 or more" (fresh dev FD-0536,
    # 2026-12-23: the bound on a column of counts filled the list and the right total left it)
    if not any(scores.get(coordinate(SLOT_COMPARISON, op), 0.0) > 0 for op in (*COMPARED_OF.values(), BETWEEN)):
        return out
    for field, probabilities in fields.items():
        if not field.startswith(COMPARED) or not probabilities:
            continue
        number = field[len(COMPARED):]
        none = max(probabilities.get(NONE, 0.0), P_FLOOR)
        key = max(COMPARED_OPTIONS, key=lambda option: (probabilities.get(option, 0.0), option))     # the likeliest comparison alone: one number, one bound
        term = W * (_log(probabilities.get(key, 0.0)) - math.log(none))
        if term <= 0:     # a number the call holds to bound no figure keeps the conditions the reading builds for it
            continue
        if key == RANGE_END:     # a range's end is a stated number (the range question and decoder.range_ends build the range)
            out.setdefault(coordinate(SLOT_NUMBER, number), round(term, SCORE_DIGITS))
            continue
        bound += 1
        op = COMPARED_OF[key]
        out[coordinate(SLOT_COMPARISON, op)] = max(out.get(coordinate(SLOT_COMPARISON, op), 0.0), round(term, SCORE_DIGITS))
        out[coordinate(SLOT_BOUNDS, number, op)] = round(min(term, W), SCORE_DIGITS)
        out.setdefault(coordinate(SLOT_NUMBER, number), round(term, SCORE_DIGITS))     # a number read as a year until now
        # a bound is no cell's value: "fare below 12.1" over a column that holds a 12.1 is not the lines whose fare is 12.1
        tail = f"={number}"
        for name in [name for name in out if name.startswith(f"{SLOT_VALUE}:") and name.endswith(tail)]:
            out[name] = min(out[name], round(-term, SCORE_DIGITS))
    if bound >= 2:
        out[coordinate(SLOT_BOUNDS, EACH_BOUND)] = round(W, SCORE_DIGITS)
    return out


# --------------------------------------------------------------------------------------------------- the kinds call
# Twelve kinds of question the language held no form for until 2026-12-23, each read of the question alone. The decoder
# builds a kind's programs only where its question is read likelier than none, and for the kinds list alone
# (engine/program/answer.py), so a question of none of these kinds is decoded as before the call, and the stock list
# and the late list of every question are. From the sweep of written questions over DataBench's training tables (2026-12-23, 1,887
# questions): "where does alabama rank among states by number of tornadoes" was answered 2,358 for 10 (the count of its
# lines; 32 such questions, 3 right), "how many song titles appear more than once" counted the lines of a number above 1
# (about 20), "which day of the week has the most trips" named a date (5), and "patients with hypertension or heart
# disease" was read as both at once (9). The questions' own examples are none of the sweep's: a question that is its
# own example measures nothing.
GROUPS_QUESTION = ("Is the question about the groups of some column (the cities, the products, the customers) that a figure of "
                   "each group as a whole keeps: how many rows the group has, or the total or the average of a figure over its "
                   "rows (order numbers entered more than once, cities with more than 10 stores, customers whose orders total "
                   "over 500, regions whose average sale is above the overall average)? It may ask which groups those are, how many there are, or whether there are any at all. Choose "
                   "how it keeps them. none if it keeps single rows by their own cells (people older than 60, orders over "
                   "500), asks for the top group, or keeps no groups.")
GROUPS_OPTIONS = {"g00": "the groups that appear more than once: repeated, duplicated, on several rows",
                  "g01": "the groups that appear exactly once: on one row only, never repeated",
                  "g02": "the groups whose number of rows is compared with a number the question states",
                  "g03": "the groups whose total of a figure is compared with a number the question states",
                  "g04": "the groups whose average of a figure is compared with a number the question states",
                  "g05": "the groups whose average of a figure is above or below that figure's average over all the rows (the overall average)"}
GROUPS_OF = {"g00": KEPT_REPEATED, "g01": KEPT_SINGLE, "g02": COUNT, "g03": SUM, "g04": AVG, "g05": KEPT_OVERALL}
PLACE_QUESTION = ("Does the question name one item and ask for the place or rank that item holds when the items are ranked by "
                  "a figure or a count (where does Norway rank among the countries by number of medals; what is Ford's "
                  "rank by revenue; what position does the film hold by ticket sales)? none if it asks which item stands at "
                  "a place (the second highest, the top one), or names no item to place.")
PLACE_OPTIONS = {"k00": "the place or rank the named item holds in a ranking"}
GRAIN_QUESTION = ("Does the question ask for a figure for each day of the week, or which day of the week has the most or the "
                  "least (sales by day of the week; which weekday has the most visits; the busiest day of the week)? none "
                  "if it names a day of the week only to keep rows (sales on Mondays, weekend visits), or asks about dates, "
                  "months or years.")
GRAIN_OPTIONS = {"w00": "the days of the week are the groups it compares or lists"}
EITHER_QUESTION = ("Does the question keep the rows that meet either of two different conditions, one or the other or both "
                   "(employees who are remote or part-time; orders that are late or damaged; a weight under 50 or over 90; "
                   "titles that mention storm or flood)? none if every condition it states must hold together, if it "
                   "offers two whole values of one column (from Paris or Lyon), or if it asks which of two is higher.")
EITHER_OPTIONS = {"e00": "either of two conditions keeps a row"}
# A text measured by how long it is: "how many names have more than 29 characters" counted the one line holding a name
# near the question's words, and "which name is the longest" the name on the most lines (the generated sweep,
# 2026-12-23: none of the four length families right on any table). An option reads the unit; where the question names
# none, both units are read and the choice between the programs is the reader's.
LENGTH_QUESTION = ("Does the question measure a text itself by how long it is: by its number of characters or letters, or by "
                   "its number of words (the longest title; titles of more than 40 characters; the average length of a "
                   "comment in words)? none if what is long or short is a time, a distance, an amount or another figure "
                   "(the longest flight, the shortest route), or it measures no text.")
LENGTH_OPTIONS = {"l00": "by its number of characters or letters",
                  "l01": "by its number of words",
                  "l02": "by its length, with no unit named"}
LENGTH_OF = {"l00": (LENGTH_CHARACTERS,), "l01": (LENGTH_WORDS,), "l02": (LENGTH_CHARACTERS, LENGTH_WORDS)}
# A column against a figure of its own: "how many passengers have an age above the average" counted every line (no
# number is stated for a comparison to hold), and "how many passengers have the highest age" printed the lines of each
# age (the generated sweep, 2026-12-23: none of 14 and 3 of 14 right).
# The rows of a date column's latest or earliest year or month are kept the same way, by a figure of the column's
# own: "how many reviews have a published date in the last year of the data" printed each year's count where the last
# year holds 4,953 (the generated sweep, 2026-12-23: 1 of 4 such questions right; the options of the highest and the
# lowest number read two of three wordings, so the period has options of its own).
OWN_QUESTION = ("Does the question keep rows by comparing each row's cell with a figure of that same column taken over the "
                "whole table: a number above or below the column's average or its median, a number that is the column's "
                "highest or lowest, or a date that falls in the latest or the earliest year or month the column holds "
                "(employees who earn more than the average salary; products priced below the median; how many students "
                "got the top score; the visits in the most recent year on record; sign-ups in the first month of the "
                "data)? Choose the figure. none if it compares with a number or a period it states (older than 60; in "
                "2021), with another row or item (more than Canada), or asks for the average, the highest, the lowest or "
                "the latest date itself (the average salary; who has the top score; when was the last visit).")
OWN_OPTIONS = {"o00": "the column's average (its mean)",
               "o01": "the column's median",
               "o02": "the column's highest number: the rows that hold it",
               "o03": "the column's lowest number: the rows that hold it",
               "o04": "the latest year or month a date column holds: the rows dated in it",
               "o05": "the earliest year or month a date column holds: the rows dated in it"}
OWN_OF = {"o00": AVG, "o01": MEDIAN, "o02": MAX, "o03": MIN, "o04": MAX, "o05": MIN}
# One average over the groups of a column: "what is the average number of patients per sex" was answered with each
# sex's count, where 918 patients of two sexes average 459 (the generated sweep, 2026-12-23: none of 10 right).
PER_QUESTION = ("Does the question ask for one figure that is an average over the groups of some column, where each "
                "group's own figure is how many rows it has or its total of a number (the average number of orders per "
                "customer; on average, how many players does each team have; the average total spend per customer)? "
                "Choose each group's own figure. none if it asks for a figure of every group (the orders of each "
                "customer; the average price by category), for the average of a column's own numbers (the average "
                "price), or for the group with the most.")
PER_OPTIONS = {"a00": "how many rows each group has, averaged over the groups",
               "a01": "each group's total of a number, averaged over the groups"}
PER_OF = {"a00": COUNT, "a01": SUM}
# A change as a share of where it started: "the percent change in the number of reviews from 2020 to 2021" was answered
# 2.825, the ratio of the two counts, where the change is 182.5% (the generated sweep, 2026-12-23: none of 4 right).
CHANGE_QUESTION = ("Does the question ask how much a figure changed from one period, group or item to another as a percent "
                   "or a share of where it started (the percent change in sales from March to April; the growth rate of "
                   "the population between the two censuses; by what percent did revenue fall)? none if it asks for the "
                   "difference itself (how much more; the change in sales), for a share of a whole (what percent of "
                   "orders are late), or for how many times as large one figure is as another.")
CHANGE_OPTIONS = {"c00": "the change as a percent or a share of where it started"}
# The pairs two columns make: "which pair of sex and chest pain type has the most patients" was answered with one
# column's group under a value of the other, "how many different combinations of sex and chest pain type are there"
# with one column's count, and "the average age by sex and chest pain type" with one average (the generated sweep,
# 2026-12-23: none of 34 pair questions right, each warned). Two columns' values together are one item.
PAIRS_QUESTION = ("Does the question treat two columns together, so that each combination of a value of one with a value of "
                  "the other is one item (every city with every product; each team in each season)? It may ask how many "
                  "different combinations there are, which combination has the most or the least, or for a figure of "
                  "every combination (how many distinct pairings of author and publisher are there; which combination of "
                  "color and size sold the most; the number of employees for each department and job title). Choose "
                  "what it asks of them. none if one column alone makes the groups, even where it names a value of "
                  "another (the products sold in Paris; the busiest team in 2019), or if it compares two columns' figures.")
PAIRS_OPTIONS = {"p00": "how many different combinations of the two columns' values there are",
                 "p01": "which combination of the two columns' values has the most or the least",
                 "p02": "a figure for every combination of the two columns' values"}
PAIRS_OF = {"p00": PAIRS_COUNTED, "p01": PAIRS_RANKED, "p02": PAIRS_EACH}
# What a date column's days cover: "how many days are there between the earliest and the latest published date" was
# answered with the number of different dates (814, where the days span 906), and "how many different years does the
# published date cover" with the number of different days (the generated sweep, 2026-12-23: 1 of 6 and none of 4
# right). Asked of a workbook holding a column of days.
EXTENT_QUESTION = ("Does the question ask how much time the dates of a column cover: the number of days between its "
                   "earliest and its latest date, or how many different years or different months its dates fall in (how "
                   "many days passed between the first and the last delivery; over how many years do the invoices run; "
                   "in how many separate months were there sign-ups)? none if it asks for a date itself (the earliest "
                   "delivery), counts rows in a period (invoices in 2021), asks for a figure of each year or month, or "
                   "measures the time between two different columns' dates.")
EXTENT_OPTIONS = {"x00": "the number of days between the column's earliest and latest date",
                  "x01": "how many different years its dates fall in",
                  "x02": "how many different months its dates fall in"}
EXTENT_OF = {"x00": EXTENT_DAYS, "x01": GRAIN_YEAR, "x02": GRAIN_MONTH}
# A number column's percentile: "what is the 90th percentile of ladder score" was answered with the column's average,
# as "what is the first quartile of fare" was (the generated sweep, 2026-12-23: 34 of 35 percentile questions so, each
# warned). An option is a whole percent (names.PERCENTILE_LEVELS), a quartile by the percent it is. Asked of a workbook
# holding a column of numbers.
PERCENTILE_QUESTION = ("Does the question ask for a percentile of a column of numbers: the value that a stated percent of the "
                       "column's numbers fall at or below (the 95th percentile of delivery times; the 10th percentile of "
                       "rents; the upper quartile of the salaries)? Choose the percentile. none if it asks what percent or "
                       "share of the rows something is (what percent of orders are late), which rows stand above or below a "
                       "percentile, for a percentile that is not listed here, or for the median, an average, a highest or a "
                       "lowest by that name.")
PERCENTILE_QUARTILES = {25: "the first or lower quartile", 75: "the third or upper quartile"}
PERCENTILE_OF = {f"q{level:02d}": level for level in PERCENTILE_LEVELS}
PERCENTILE_OPTIONS = {option: f"the {ordinal(level)} percentile" + (f": {PERCENTILE_QUARTILES[level]}" if level in PERCENTILE_QUARTILES else "")
                      for option, level in PERCENTILE_OF.items()}
# Two number columns' correlation: "what is the correlation between pregnancies and glucose" was answered with one
# column's average, or with a figure for each value of the other (the generated sweep, 2026-12-23: none of 31 right).
# Asked of a workbook holding a table of two columns of numbers.
RELATION_QUESTION = ("Does the question ask how closely two columns of numbers move together: the correlation between them, "
                     "how strongly one is related to the other (the correlation between rainfall and crop yield; how "
                     "strongly are price and mileage correlated; the correlation coefficient of height and weight)? none "
                     "if it compares two figures (which of two is higher, the difference between them), asks for a figure "
                     "of each group of a column (the average yield by region), or relates no two columns of numbers.")
RELATION_OPTIONS = {"r00": "the correlation between two columns of numbers: how closely one rises or falls with the other"}
# One figure of the few highest or lowest numbers of a column: "what is the total of the three highest age values"
# was answered with the three lines, and "what is the average of the five highest age values" with the average of the
# ages above 5 (the generated sweep, 2026-12-23: none of 10 right, each marked very likely wrong). An option is the
# end the numbers are taken from (taken:highest, taken:lowest); how many is the number the question states, and the
# figure the aggregate the reading call reads. Asked of a workbook holding a column of numbers.
TAKEN_QUESTION = ("Does the question ask for one figure, a total or an average, of only the few highest or the few lowest "
                  "numbers of a column, as many as it states (the total of the three largest orders; what the ten best "
                  "scores add up to; the mean of the 4 shortest delivery times)? Choose which numbers. none if it asks "
                  "for those rows or numbers themselves as a list (the three largest orders; the five cheapest products), "
                  "for the single highest or lowest number, for a figure of the rows above or below a number it states "
                  "(the total of the orders over 500), or for a figure of the first or the last rows as they are listed.")
TAKEN_OPTIONS = {"n00": "a figure of the few highest numbers of a column",
                 "n01": "a figure of the few lowest numbers of a column"}
TAKEN_OF = {"n00": HIGHEST, "n01": LOWEST}
# A bound that is a multiple of another figure: "how many passengers have an age more than twice the average" counted
# every line where 30 is right, "how many patients have an age of at least half the highest age" was answered 'Age is at
# least 0.5' (918 for 853), and "for how many passengers is the age at least double the fare" 'Age is at least Fare' (593
# for 412): the generated sweep, 2026-12-23, 1 of 20 such questions right. An option is one of the plain multiples
# (names.MULTIPLES); which figure it multiplies is the own-figure question's to read (the column's average, median,
# highest or lowest), or the reading's own two columns. Asked of a workbook holding a column of numbers.
MULTIPLE_QUESTION = ("Does the question keep rows by comparing each row's number with a multiple or a fraction of another "
                     "figure: with twice, three times or half the same column's average, median, highest or lowest, or with a "
                     "multiple of another column's number on the same row (employees who earn more than twice the average "
                     "salary; products priced at half the highest price or less; orders whose shipping cost is at least "
                     "double their tax)? Choose the multiple. none if the bound is a number the question states (older "
                     "than 60; more than 2 orders), if it compares with the figure itself and no multiple of it (above the "
                     "average; a shipping cost higher than the tax), if it states a percent of a figure or a number of "
                     "standard deviations, or if the multiple is not listed here.")
MULTIPLE_WORDS = {0.5: "half the figure: 0.5 times it", 1.5: "one and a half times the figure: 1.5 times it", 2: "twice the figure: double it, 2 times it",
                  3: "three times the figure: triple it", 4: "four times the figure", 5: "five times the figure", 10: "ten times the figure"}
MULTIPLE_OF = {f"m{at:02d}": multiple for at, multiple in enumerate(MULTIPLES)}
MULTIPLE_OPTIONS = {option: MULTIPLE_WORDS[multiple] for option, multiple in MULTIPLE_OF.items()}
# A bound a number of standard deviations from a column's average: "how many patients have an age more than two
# standard deviations above the average" (15) was answered with every line, and "how many passengers have an age over 2
# standard deviations above the mean age" 'Age is above 2' (the generated sweep, 2026-12-23). An option is a whole
# number of them (names.DEVIATION_COUNTS); above or below is the comparison's to read. Asked of a workbook holding a
# column of numbers.
DEVIATIONS_QUESTION = ("Does the question keep rows whose number lies more or less than a stated number of standard "
                       "deviations above or below the same column's average (patients whose cholesterol is more than two "
                       "standard deviations above the mean; orders at least one standard deviation below the average "
                       "value)? Choose the number of standard deviations. none if it asks for the standard deviation "
                       "itself, compares with the average itself, a multiple of it or a number it states, keeps the rows "
                       "within some standard deviations of the average on both sides, or if the number is not listed here.")
DEVIATIONS_OF = {f"s{count:02d}": count for count in DEVIATION_COUNTS}
DEVIATIONS_OPTIONS = {option: f"{count} standard deviation{'' if count == 1 else 's'} above or below the column's average" for option, count in DEVIATIONS_OF.items()}
# A number within a percent of its column's average: "how many patients have an age within 10% of the average" (360) was
# answered 'Age is at least 0.1', and "how many tornadoes have a dy within 10 percent of the mean dy" (6,938) 'dy is equal
# to 10' (the generated sweep, 2026-12-23). The percent is a number the reading already holds. Asked of a workbook
# holding a column of numbers.
WITHIN_QUESTION = ("Does the question keep rows whose number lies within a stated percent of the same column's average, on "
                   "either side of it (orders within 10% of the average order value; days whose temperature is within 5 "
                   "percent of the mean)? none if it compares with the average itself or a multiple of it, states a number "
                   "of standard deviations, keeps rows above or below a stated number, or states no percent.")
WITHIN_OPTIONS = {"p00": "within a stated percent of the column's average, above or below it"}
# The days between two date columns of one row: "what is the average number of days between recorded date and
# published date" was answered 'the average of the cells in talk_id to duration', and "how many talks took more than
# 104 days from recorded date to published date" with the count of every line (the generated sweep, 2026-12-23: none
# of 6 such questions right, each marked likely wrong). Asked of a workbook holding a table of two date columns.
APART_QUESTION = ("Does the question ask about the time between two different dates of the same row, the days from one "
                  "column's date to another column's date on each row: a figure of those days (the average number of "
                  "days from order date to ship date; the longest time between opened and closed), or the rows kept by "
                  "how many days lie between their two dates (orders that took more than 30 days to deliver; tickets "
                  "closed within 2 days of being opened)? Choose which. none if it asks how much time one column's "
                  "dates cover (the days between the earliest and the latest order), keeps rows whose date falls in a "
                  "period (orders in 2021; sign-ups in March), or asks for a date itself.")
APART_OPTIONS = {"t00": "a figure of the days between each row's two dates: their average, highest, lowest or total",
                 "t01": "the rows whose days between their two dates are compared with a number the question states"}
APART_OF = {"t00": APART_FIGURE, "t01": APART_LINES}
# A day of the month, whatever the month and the year: "how many talks have a recorded date on day 15 of any month" was
# answered 'the number of lines where recorded_date holds "15"' (525, the year 2015 too, where 229 fall on a 15th), and
# "how many properties have an actualización on the 1st of a month" with the count of every line (the generated
# sweep, 2026-12-23: 7 of 19 right, 5 served wrong with no warning). An option is a day, 1 to 31, read as the period of
# that name (language.PeriodSpan.monthday, "d15"), a condition of its own beside the column's other period. Asked of a
# workbook holding a column of days.
MONTHDAY_QUESTION = ("Does the question keep rows whose date falls on one day of the month, whatever the month and the year "
                     "(payments made on the 1st of a month; deliveries on day 20 of any month; invoices dated the "
                     "fifteenth)? Choose the day. none if it names a whole date (March 15, 2021), only a month or a year, "
                     "a day of the week, the first or the last date of the data, or no day of the month.")
MONTHDAY_OF = {f"n{day:02d}": f"d{day:02d}" for day in range(1, 32)}
MONTHDAY_OPTIONS = {f"n{day:02d}": f"day {day} of a month: the {ordinal(day)}" for day in range(1, 32)}
# Each field's options, as the reading's values each is read as: one value, or the values an option reads alike.
KINDS = (("kept_groups", SLOT_GROUPS, GROUPS_OF), ("place_held", SLOT_PLACE, {"k00": PLACE_HELD}), ("week_groups", SLOT_GRAIN, {"w00": GRAIN_WEEKDAY}),
         ("either_rows", SLOT_EITHER, {"e00": EITHER_OR}), ("text_length", SLOT_LENGTH, LENGTH_OF), ("own_figure", SLOT_OWN, OWN_OF),
         ("group_average", SLOT_PER, PER_OF), ("change_share", SLOT_CHANGE, {"c00": CHANGE_SHARE}), ("column_pairs", SLOT_PAIRS, PAIRS_OF),
         ("date_extent", SLOT_EXTENT, EXTENT_OF), ("percentile_level", SLOT_PERCENTILE, PERCENTILE_OF),
         ("column_relation", SLOT_RELATION, {"r00": RELATION_CORRELATION}))
KINDS = (*KINDS, ("taken_numbers", SLOT_TAKEN, TAKEN_OF))
# Two number columns multiplied line by line, and one column's average weighted by another: "what is the sum of age
# times resting bp across all patients" was answered 'the total of RestingBP' (121,540 for 6,544,454), "what is the sum
# of age times fare across all passengers" with the two columns added across, and "what is the average age weighted by
# resting bp" with the plain average (53.51 for 53.846092; the generated sweep, 2026-12-23: none of 7 such questions
# right, each marked very likely wrong). The reading's measure is one choice of one column, so it names one of the
# two and no frame multiplied them. Asked of a workbook holding a table of two columns of numbers.
PRODUCT_QUESTION = ("Does the question multiply two columns of numbers row by row: a total, an average, a highest or a "
                    "lowest of one column times another on each row (the total of price times quantity; the average of "
                    "hours multiplied by hourly rate; the sum of length times width over all rooms), or the average of "
                    "one column weighted by another, each row's number counting as much as its weight (the average price "
                    "weighted by units sold; the credit-weighted average grade)? Choose what it asks. none if it adds two "
                    "columns (price plus tax), asks for the ratio or the difference of two figures (total cost over total "
                    "units; revenue less cost), for how closely two columns move together (their correlation), or for a "
                    "figure of one column alone.")
PRODUCT_OPTIONS = {"t00": "a figure of two columns multiplied row by row: the total, average, highest or lowest of one times the other",
                   "t01": "the average of one column weighted by another column"}
PRODUCT_OF = {"t00": PRODUCT_LINES, "t01": PRODUCT_WEIGHTED}
KINDS = (*KINDS, ("column_product", SLOT_PRODUCT, PRODUCT_OF))
# The time of day, three more fields, asked of a workbook holding a column of days whose cells write a time
# (_has_times). "how many respondents have a submitted at before 6 am" counted every line, as "... after 8 pm" and
# "... between 9 am and 5 pm" did, and "which hour of the day has the most respondents by submitted at" counted the
# lines of each day (the generated sweep over DataBench's training tables, 2026-12-23: 2 of 25 questions of the time of
# day right, the rest warned): a cell's day was read and its time dropped. A part of the day runs from a whole hour up
# to, not including, another: one field reads the hour it starts at, one the hour it ends before, and the question's
# own words for an hour ("8 pm", "noon", "17:00") are the model's to read, each option an hour of the 24-hour clock.
HOUR_FROM_QUESTION = ("Does the question keep rows by the time of day they fall at, in a part of the day that starts at a whole "
                      "hour it states: at or after that hour, between that hour and a later one, or within that one hour "
                      "(calls made after 10 pm; arrivals at 3 pm or later; logins from 1 pm to 4 pm; orders placed between "
                      "7:00 and 11:00; visits during the 2 pm hour, which starts at 14:00)? Choose the hour that part of the "
                      "day starts at, on the 24-hour clock. none if it states no hour the part starts at (calls before 7 "
                      "am), states a time that is no whole hour (after 9:30), names a part of the day with no hour (in the "
                      "evening), or asks about dates, days of the week or a figure for each hour.")
HOUR_BEFORE_QUESTION = ("Does the question keep rows by the time of day they fall at, in a part of the day that ends before a "
                        "whole hour it states: earlier than that hour, between an earlier hour and that one, or within the one "
                        "hour before it (calls made before 7 am; deliveries earlier than midday; logins from 1 pm to 4 pm; "
                        "orders placed between 7:00 and 11:00; visits during the 2 pm hour, which ends before 15:00)? Choose "
                        "the hour that part of the day ends before, on the 24-hour clock. none if it states no hour the part "
                        "ends before (calls after 10 pm), states a time that is no whole hour (before 9:30), names a part of "
                        "the day with no hour (at night), or asks about dates, days of the week or a figure for each hour.")
HOUR_GROUPS_QUESTION = ("Does the question ask for a figure for each hour of the day, or which hour of the day has the most or "
                        "the least (orders by hour of the day; the busiest hour for calls; at which hour are the fewest "
                        "tickets opened)? none if it names an hour only to keep rows (calls after 10 pm, logins before 7 am), "
                        "or asks about dates, days of the week, months or years.")


def _hour_words(hour: int) -> str:
    """An hour option's words: the hour on the 24-hour clock, then as a 12-hour clock says it; midnight at either end
    of the day and noon by their names."""
    if hour in (0, 24):
        return f"{hour}:00, midnight at the {'start' if hour == 0 else 'end'} of the day"
    return f"{hour}:00, {hour % 12 or 12} {'am' if hour < 12 else 'pm'}" + (", noon" if hour == 12 else "")


HOUR_FROM_OF = {f"f{hour:02d}": hour for hour in HOURS_FROM}
HOUR_BEFORE_OF = {f"b{hour:02d}": hour for hour in HOURS_BEFORE}
HOUR_FROM_OPTIONS = {option: _hour_words(hour) for option, hour in HOUR_FROM_OF.items()}
HOUR_BEFORE_OPTIONS = {option: _hour_words(hour) for option, hour in HOUR_BEFORE_OF.items()}
HOUR_GROUPS_OPTIONS = {"h00": "the hours of the day are the groups it compares or lists"}
KINDS += (("hours_from", SLOT_HOUR_FROM, HOUR_FROM_OF), ("hours_before", SLOT_HOUR_BEFORE, HOUR_BEFORE_OF), ("hour_groups", SLOT_GRAIN, {"h00": GRAIN_HOUR}))


def _has_times(catalog: Catalog) -> bool:
    """Whether the workbook holds a column of days whose cells write a time of day (CatalogTable.time_columns). The
    time of day is asked of such a workbook alone, so the kinds call's body is what it was for every other."""
    return any(table.time_columns for table in catalog.tables)
# Two parts of one column's cells, both held or one without the other (language.Both): "how many job postings have a
# job title containing both analyst and associate" counted the titles holding "analyst" (7 hold both), "how many talks
# list both en and es in available lang" and "how many talks have en but not es among their available lang" were read
# by one of the two, and "how many posts list test 1 without test 2 in test" was served 0 for 420 (the generated sweep,
# 2026-12-23: 2 of 17 right). Two conditions of a program are of two columns; whether the question states two parts of
# one, and whether the second is held or not, is read here. Asked of a workbook holding a column of text or of lists.
BOTH_QUESTION = ("Does the question keep rows by two different words, phrases or list items that it looks for inside the "
                 "cells of one and the same column, a text or a list: the rows whose cell holds both of them, or the rows "
                 "whose cell holds one of them and does not hold the other (subjects that mention both invoice and "
                 "overdue; recipes whose ingredients include both garlic and basil; tickets tagged urgent but not "
                 "billing; reviews that mention refund without apology)? Choose which. none if holding either one of "
                 "the two is enough (titles that mention storm or flood), if the two are looked for in two different "
                 "columns or are whole values of two columns (from Lyon and paid by card), or if it looks for one word, "
                 "phrase or item only.")
BOTH_OPTIONS = {"b00": "the same text or list holds both of the two",
                "b01": "it holds one of the two and does not hold the other"}
BOTH_OF = {"b00": BOTH_AND, "b01": BOTH_WITHOUT}
# A list by how many items it holds: "how many talks have more than one item in available lang" and "how many articles
# list more than one keywords" were read with no count of a list's items (the generated sweep, 2026-12-23: 1 of 5
# right), a list having no characters for the length question's units to measure. Its number of items is the number
# Words counts of a list column, read under the words unit (length:words); the length question is asked as it was.
# "How many articles have nothing in keywords" is the same count at 0, of the cells written "[]". Asked of a workbook
# holding a column of lists.
LIST_QUESTION = ("Does the question count the items that one cell lists, where a cell holds several tags, languages or "
                 "names as a list: the rows whose list has more or fewer items than a number it states, the rows whose "
                 "list is empty, or a figure of the number of items (recipes with more than five ingredients; posts with "
                 "no tags at all; the paper with the most authors; the average number of tags on a post)? none if it "
                 "looks for an item in the lists (posts tagged travel), counts the rows or how often an item appears "
                 "across the rows (the most common tag), or measures a text by its characters or its words.")
LIST_OPTIONS = {"i00": "the number of items in each row's own list"}
KINDS = (*KINDS, ("both_parts", SLOT_BOTH, BOTH_OF), ("list_size", SLOT_LENGTH, {"i00": LENGTH_WORDS}))
KINDS = (*KINDS, ("bound_multiple", SLOT_MULTIPLE, MULTIPLE_OF))
KINDS = (*KINDS, ("bound_deviations", SLOT_DEVIATIONS, DEVIATIONS_OF))
KINDS = (*KINDS, ("bound_within", SLOT_WITHIN, {"p00": WITHIN_SHARE}))
KINDS += (("date_apart", SLOT_APART, APART_OF),)
KINDS += (("month_day", SLOT_PERIOD, MONTHDAY_OF),)     # a day of any month: the period of that name, of the kinds reading alone
# The highest group's figure against the lowest's: "what is the difference between the highest and the lowest average
# unit price across branch values" was answered with the column's own highest less its lowest (89.88 for 1.828171), and
# "how far apart are the highest and lowest average tmin among the season values" with each season's average (the
# generated sweep, 2026-12-23: none of 13 right, each marked very likely wrong). An option is how the two ends are set
# against each other (language.group_gap); each group's figure is the aggregate the reading call reads, the groups the
# key it reads. Asked of every workbook, as the groups kept by a figure and the average over groups are: a count of each
# group's rows needs no column of numbers.
GAP_QUESTION = ("Does the question ask how far apart the highest and the lowest of the groups of some column are, by one "
                "figure of each group as a whole: how many rows the group has, or the total or the average of a number "
                "over its rows (the gap between the best and the worst average rating of the stores; how many more visits "
                "the busiest ward had than the quietest; how many times the top region's total sales are the bottom "
                "region's)? Choose whether it asks their difference or how many times one is the other. none if it asks "
                "for the figure of every group, for the top or the bottom group or its figure alone, for the highest and "
                "the lowest numbers of a column itself (the range of the prices), or compares two groups it names.")
GAP_OPTIONS = {"d00": "the difference: the highest group's figure less the lowest group's",
               "d01": "how many times one is the other: the highest group's figure divided by the lowest group's"}
GAP_OF = {"d00": GAP_DIFFERENCE, "d01": GAP_RATIO}
KINDS += (("group_gap", SLOT_GAP, GAP_OF),)

# One figure of a column over the few rows holding another column's highest or lowest values: "what is the average tmin
# of the 10 days with the latest fecha" was answered with the average of tmin where fecha holds "10", and "what is the
# average rank of the ten most recent billionaires according to birth date" with the average of rank where birthDate is
# filled (the generated sweep over DataBench's training tables, 2026-12-23: none of 10 right, each marked very likely
# wrong). The other column orders the rows and the figure reads its own column, which the own-number question reads as
# one (taken_numbers): an option is the end the rows are taken from (taken_by:highest, taken_by:lowest); how many is
# the number the question states, the figure the aggregate the reading call reads, and the two columns the reading's
# measure. Asked of a workbook holding a table of a column of numbers beside another of numbers or of days.
TAKEN_ROWS_QUESTION = ("Does the question ask for one figure, a total, an average, a lowest or a highest, of one column over "
                       "only the few rows that hold the highest, the lowest, the latest or the earliest values of another "
                       "column, as many as it states (the average temperature of the 10 most recent days; the total sales of "
                       "the three largest orders by quantity; the average fare of the 5 oldest passengers; the highest "
                       "score of the 4 earliest entries)? Choose which rows. none if the figure is of the same column whose "
                       "values pick the rows (the total of the three largest orders), if it asks for the rows or their "
                       "values themselves as a list (the 10 most recent days), for a figure of the rows above or below a "
                       "value it states (the average fare of the passengers over 60), or for a figure of the first or the "
                       "last rows as they are listed.")
TAKEN_ROWS_OPTIONS = {"t00": "the rows with the highest numbers or the latest dates of another column",
                      "t01": "the rows with the lowest numbers or the earliest dates of another column"}
TAKEN_ROWS_OF = {"t00": HIGHEST, "t01": LOWEST}
KINDS += (("taken_rows", SLOT_TAKEN_BY, TAKEN_ROWS_OF),)

# The sheet itself: "how many columns does the sheet have" and "how many columns are there in the sheet" were answered
# with the number of lines (the generated sweep over DataBench's training tables, 2026-12-23: none of 47 right; Heart's
# 12 columns read 918, Titanic's 8 read 887), and "which column has the most missing values" or "... the most blank
# cells" with the column of the highest total or of the most of some text (3 of 29 right; Titanic's is age). No
# reading's aggregate names a count of columns, and no peer set every column. Asked of every workbook.
SHEET_QUESTION = ("Does the question ask about the sheet or table itself rather than about the values in its rows: how many "
                  "columns it has (how many columns does the sheet have; the number of fields in the table), or which of "
                  "its columns holds the most blank, empty or missing cells (which column has the most missing values; the "
                  "field left empty most often)? Choose which. none if it counts rows or records, asks how many blank "
                  "cells one column it names holds, keeps or counts rows by a blank cell, or asks about the values themselves.")
SHEET_OPTIONS = {"s00": "how many columns the sheet or table has",
                 "s01": "which of its columns holds the most blank, empty or missing cells"}
SHEET_OF = {"s00": SHEET_COLUMNS, "s01": SHEET_BLANKS}
KINDS += (("sheet_itself", SLOT_SHEET, SHEET_OF),)


def _date_columns_most(catalog: Catalog) -> int:
    """The most date columns one table of the workbook has: the days between two of a line's dates read two of one
    table (TableIndex.date_columns)."""
    return max((len(index_of(table).date_columns) for table in catalog.tables), default=0)


def _number_columns_most(catalog: Catalog) -> int:
    """The most columns holding a number that one table of the workbook has: a percentile reads one, a correlation two
    of one table."""
    return max((len(index_of(table).number_columns) for table in catalog.tables), default=0)


def _ordered_by_another(catalog: Catalog) -> bool:
    """Whether one table of the workbook holds a column of numbers beside another column of numbers or of days: a
    figure of the one over the rows the other's highest or lowest values pick reads two of one table (Taken.by)."""
    for table in catalog.tables:
        index = index_of(table)
        ordered = set(index.number_columns) | set(index.date_columns)
        if set(index.number_columns) - set(index.date_columns) and len(ordered) >= 2:
            return True
    return False


def kinds_record(question: str, catalog: Catalog) -> tuple[dict, dict]:
    """The kinds call: closed questions of the question alone, each a kind of question the language had no stock form
    for, in a call of its own beside the reading call, as the tie call is, so every body recorded before it is the same;
    its questions were written together, as one body's questions answer together (2026-12-13). Asked of every workbook:
    whether the question keeps groups by a figure of their own, asks the place a named item holds in a ranking, keeps
    the rows meeting either of two conditions, measures a text by its length, compares a column with a figure of its
    own, averages a figure over the groups of a column, states a change as a share of where it started, or treats two
    columns' values together as one item. Each other question only of a workbook holding what it reads (2026-12-23): of
    a column of days, the day of the week as the groups, what the days cover and a day of the month; of a table of two
    date columns, the days between a line's two dates; of a column of numbers, a percentile, a bound that is a multiple
    of a figure, standard deviations from the average or within a percent of it, and a figure of the few highest or
    lowest numbers; of a table of two number columns, their correlation, and the two multiplied line by line or one's
    average weighted by the other; of a column of times (_has_times), the hour a part of the day starts at, the hour it
    ends before, and the hours of the day as the groups; of a column of text or of lists, two parts of one column's
    cells, both held or one without the other; of a column of lists, a list's number of items.
    Asked of every workbook too: how far apart the highest and the lowest group's figures are (GAP_QUESTION).
    Of a table of a column of numbers beside another of numbers or of days (_ordered_by_another), a figure of the few
    rows the other's highest or lowest values pick.
    Asked of every workbook too (2026-12-24): whether the question asks about the sheet itself, its number of columns
    or which of its columns holds the most blank cells."""
    questions = {"kept_groups": {"instructions": GROUPS_QUESTION, "criteria": {**GROUPS_OPTIONS, NONE: "no groups kept so"}},
                 "place_held": {"instructions": PLACE_QUESTION, "criteria": {**PLACE_OPTIONS, NONE: "no place of a named item"}},
                 "either_rows": {"instructions": EITHER_QUESTION, "criteria": {**EITHER_OPTIONS, NONE: "no"}},
                 "text_length": {"instructions": LENGTH_QUESTION, "criteria": {**LENGTH_OPTIONS, NONE: "no text measured by its length"}},
                 "own_figure": {"instructions": OWN_QUESTION, "criteria": {**OWN_OPTIONS, NONE: "no column compared with a figure of its own"}},
                 "group_average": {"instructions": PER_QUESTION, "criteria": {**PER_OPTIONS, NONE: "no average over groups"}},
                 "change_share": {"instructions": CHANGE_QUESTION, "criteria": {**CHANGE_OPTIONS, NONE: "no change as a share"}},
                 "column_pairs": {"instructions": PAIRS_QUESTION, "criteria": {**PAIRS_OPTIONS, NONE: "no two columns together"}}}
    if _has_written_days(catalog):
        questions["week_groups"] = {"instructions": GRAIN_QUESTION, "criteria": {**GRAIN_OPTIONS, NONE: "no"}}
        questions["date_extent"] = {"instructions": EXTENT_QUESTION, "criteria": {**EXTENT_OPTIONS, NONE: "no"}}
    numbers = _number_columns_most(catalog)
    if numbers >= 1:
        questions["percentile_level"] = {"instructions": PERCENTILE_QUESTION, "criteria": {**PERCENTILE_OPTIONS, NONE: "no percentile"}}
        # a bound that is a multiple of another figure (twice the average, half the highest, double another column)
        questions["bound_multiple"] = {"instructions": MULTIPLE_QUESTION, "criteria": {**MULTIPLE_OPTIONS, NONE: "no bound that is a multiple of a figure"}}
        # a bound a number of standard deviations above or below the column's average
        questions["bound_deviations"] = {"instructions": DEVIATIONS_QUESTION, "criteria": {**DEVIATIONS_OPTIONS, NONE: "no bound in standard deviations"}}
        # a number within a stated percent of the column's average
        questions["bound_within"] = {"instructions": WITHIN_QUESTION, "criteria": {**WITHIN_OPTIONS, NONE: "no band about the average"}}
    if numbers >= 2:
        questions["column_relation"] = {"instructions": RELATION_QUESTION, "criteria": {**RELATION_OPTIONS, NONE: "no correlation of two columns"}}
        questions["column_product"] = {"instructions": PRODUCT_QUESTION, "criteria": {**PRODUCT_OPTIONS, NONE: "no two columns multiplied row by row and no weighted average"}}
    if numbers >= 1:     # one figure of the few highest or lowest numbers of a column
        questions["taken_numbers"] = {"instructions": TAKEN_QUESTION, "criteria": {**TAKEN_OPTIONS, NONE: "no figure of only the few highest or lowest"}}
    if _has_times(catalog):     # the time of day: the hours a part of the day runs between, and the hours as the groups
        questions["hours_from"] = {"instructions": HOUR_FROM_QUESTION, "criteria": {**HOUR_FROM_OPTIONS, NONE: "no hour a part of the day starts at"}}
        questions["hours_before"] = {"instructions": HOUR_BEFORE_QUESTION, "criteria": {**HOUR_BEFORE_OPTIONS, NONE: "no hour a part of the day ends before"}}
        questions["hour_groups"] = {"instructions": HOUR_GROUPS_QUESTION, "criteria": {**HOUR_GROUPS_OPTIONS, NONE: "no"}}
    # two parts of one column's cells, of a workbook holding a column whose cells are text (one the sheet does not type
    # as numbers); a list's number of items, of one holding a column of lists. A workbook of numbers alone is asked
    # neither, and its body is the one it was.
    if any(table.character_columns or table.list_columns for table in catalog.tables):
        questions["both_parts"] = {"instructions": BOTH_QUESTION, "criteria": {**BOTH_OPTIONS, NONE: "no two parts of one column's cells"}}
    if any(table.list_columns for table in catalog.tables):
        questions["list_size"] = {"instructions": LIST_QUESTION, "criteria": {**LIST_OPTIONS, NONE: "no count of a list's items"}}
    if _has_written_days(catalog):     # a day of any month: asked of a workbook holding a column of days
        questions["month_day"] = {"instructions": MONTHDAY_QUESTION, "criteria": {**MONTHDAY_OPTIONS, NONE: "no day of the month"}}
    if _date_columns_most(catalog) >= 2:     # the days between two dates of a line: asked of a table holding two date columns
        questions["date_apart"] = {"instructions": APART_QUESTION, "criteria": {**APART_OPTIONS, NONE: "no days between two dates of a row"}}
    # the highest group's figure against the lowest's: asked of every workbook, a count of each group's rows needing no number
    questions["group_gap"] = {"instructions": GAP_QUESTION, "criteria": {**GAP_OPTIONS, NONE: "no gap between the highest and the lowest group"}}
    if _ordered_by_another(catalog):     # a figure of the few rows another column's highest or lowest values pick
        questions["taken_rows"] = {"instructions": TAKEN_ROWS_QUESTION, "criteria": {**TAKEN_ROWS_OPTIONS, NONE: "no figure of only the few rows another column picks"}}
    # the sheet itself, its number of columns or the column holding the most blank cells: asked of every workbook
    questions["sheet_itself"] = {"instructions": SHEET_QUESTION, "criteria": {**SHEET_OPTIONS, NONE: "no question about the sheet's own columns"}}
    return {"question": question}, questions


def kinds_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """Each kind the API holds likelier than none joins the reading at W * (log p - log p(none)): groups:<how kept>,
    place:held, grain:weekday, either:or, length:<unit>, own:<figure>, per:<figure>, change:share, pairs:<what is
    asked of them>, extent:<days, year or year_month>, percentile:<percent>, relation:correlation, taken:<end>,
    product:<lines or weighted>, hour_from:<hour>, hour_before:<hour>, grain:hour, both:<and or without>,
    multiple:<factor>, deviations:<count>, within:share, apart:<figure or lines>, period:d<day of the month>. The
    decoder builds that kind's programs only where its coordinate is set (engine/program/decoder.py table_frames,
    atoms_of), and each program of the kind fills it. A value two options read (a length's unit, named or not, as a
    list's number of items is length:words, the unit Words counts a list's items in; a column's highest number and its
    latest period) joins at the likelier of them.
    The highest group's figure against the lowest's joins as gap:<difference or ratio>.
    And taken_by:<end>, the rows another column's highest or lowest values pick.
    A question about the sheet itself joins as sheet:<columns or blanks>."""
    out = dict(scores)
    for field, slot, read in KINDS:
        probabilities = fields.get(field) or {}
        if not probabilities:
            continue
        none = max(probabilities.get(NONE, 0.0), P_FLOOR)
        for key, values in read.items():
            term = round(W * (_log(probabilities.get(key, 0.0)) - math.log(none)), SCORE_DIGITS)
            for value in values if isinstance(values, tuple) else (values,):
                if term > 0 and term > out.get(coordinate(slot, value), 0.0):
                    out[coordinate(slot, value)] = term
    return out


# ------------------------------------------------------------------------------------------------- the weekday call
WEEKDAY_QUESTION = ("Does the question restrict a date to certain days of the week, whatever the week: one day of the week, "
                    "the weekend, or the working days? none if it names no day of the week.")
# The options, each the ISO numbers of its days (Monday 1 to Sunday 7): a period of that name (PeriodSpan.weekdays).
WEEKDAY_OPTIONS = {"d01": "Mondays", "d02": "Tuesdays", "d03": "Wednesdays", "d04": "Thursdays", "d05": "Fridays",
                   "d06": "Saturdays", "d07": "Sundays", "d67": "the weekend: Saturdays and Sundays",
                   "d15": "the working days: Mondays to Fridays"}
WEEKDAYS_OF = {"d01": (1,), "d02": (2,), "d03": (3,), "d04": (4,), "d05": (5,), "d06": (6,), "d07": (7,), "d67": (6, 7), "d15": (1, 2, 3, 4, 5)}


def weekday_record(question: str, catalog: Catalog) -> tuple[dict, dict]:
    """The weekday call: whether the question restricts a date to days of the week ("sales made on weekends", "hired on
    a Monday"), over the question alone, asked of a workbook holding a column of days: (STATE, questions), both empty
    of any other workbook. A call of its own beside the reading call, as the tie call is, so every body recorded before
    it is the same. Until 2026-12-22 nothing read a day of the week: "how many sales were made on weekends" counted
    every line."""
    if not _has_written_days(catalog):
        return {}, {}
    return {"question": question}, {"weekday": {"instructions": WEEKDAY_QUESTION, "criteria": {**WEEKDAY_OPTIONS, NONE: "no day of the week"}}}


def weekday_scores(scores: Mapping[str, float], probabilities: Mapping[str, float] | None) -> dict[str, float]:
    """The days of the week the API holds likelier than none join the reading as a period of any week (period:w67 for
    the weekend), at W * (log p - log p(none)): the decoder builds a date condition from any positive period."""
    mapping = {option: coordinate(SLOT_PERIOD, PeriodSpan(P_WEEKDAY, weekdays=days).name) for option, days in WEEKDAYS_OF.items()}
    return added_scores(scores, mapping, probabilities)


# ---------------------------------------------------------------------------------------------------- the part call
PART_QUESTION = ("Does the question keep the rows whose text begins with, ends with or contains letters or words it states "
                 "(names starting with A, emails ending in .org, titles with love in them)? none if it keeps rows no such way.")
PART_OPTIONS = {"p00": "begins with them", "p01": "ends with them", "p02": "contains them, anywhere in the text"}
PART_OF = {"p00": STARTS, "p01": ENDS, "p02": ANYWHERE}
PART_TEXT_QUESTION = ("Where the question keeps the rows whose text begins with, ends with or contains letters or words it "
                      "states, which of these are those letters or words? none if it keeps rows no such way.")


def part_record(question: str) -> tuple[dict, dict, dict[str, str]]:
    """The part call: whether the question keeps rows by a part of a text, and which of its spans is that part, over
    the question alone: (STATE, questions, {key: span}), all empty for a question with no word. A call of its own, as
    the tie call is. The language holds the condition (Contains and its anchor) and, until 2026-12-22, no reading
    proposed an anchored one, nor a text inside longer cells where some cell is exactly it (semantics.exact_wins):
    "how many foods have names starting with A" counted every line."""
    spans = said_spans(question)
    if not spans:
        return {}, {}, {}
    mapping = {f"w{at:03d}": span for at, span in enumerate(spans)}
    return ({"question": question},
            {"text_part": {"instructions": PART_QUESTION, "criteria": {**PART_OPTIONS, NONE: "no such way"}},
             "part_text": {"instructions": PART_TEXT_QUESTION, "criteria": {**mapping, NONE: "none"}}}, mapping)


def part_scores(scores: Mapping[str, float], mapping: Mapping[str, str], fields: Mapping[str, Mapping[str, float]] | None,
                catalog: Catalog) -> dict[str, float]:
    """Each way the API holds likelier than none with each span it holds likelier than none joins the reading as a
    contains coordinate (anchored for begins and ends) on every column of text some cell of which holds the span that
    way, at the lower of the two terms, W * (log p - log p(none)); a coordinate the reading holds higher keeps its
    score."""
    out = dict(scores)
    ways, texts = (fields or {}).get("text_part") or {}, (fields or {}).get("part_text") or {}
    if not ways or not texts:
        return out
    term = lambda probabilities, key: W * (_log(probabilities.get(key, 0.0)) - math.log(max(probabilities.get(NONE, 0.0), P_FLOOR)))     # noqa: E731
    anchors = {anchor: way for key, anchor in PART_OF.items() if (way := term(ways, key)) > 0}
    stated = {fold(span): said for key, span in mapping.items() if (said := term(texts, key)) > 0}
    if not anchors or not stated:
        return out
    for table in catalog.tables:
        index = index_of(table)
        for position, cells in index.value_lines.items():
            if table.columns[position].kind == "number":
                continue
            column = Col(table.id, position).name
            for text, said in stated.items():
                for anchor, way in anchors.items():
                    held = (cell for cell in cells if (cell.startswith(text) if anchor == STARTS else cell.endswith(text) if anchor == ENDS else text in cell))
                    if any(cell != text for cell in held):     # where every cell that holds it is the text itself, the column's value reads it
                        name = coordinate(SLOT_CONTAINS, column, text) if anchor == ANYWHERE else coordinate(SLOT_CONTAINS, column, text, anchor)
                        out[name] = max(out.get(name, 0.0), round(min(way, said), SCORE_DIGITS))
    return out


def order_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """Each end the API holds likelier than neither joins the reading as order:first or order:last, and a run it holds
    likelier than neither as order:run, at W * (log p - log p(none)), as said_scores reads its spans; the decoder ranks
    lines by where they stand, or counts the most in a row, only where one is set (engine/program/decoder.py
    table_frames). A median or a standard deviation it holds likelier than neither joins the same way as
    aggregate:median or aggregate:stdev, and a range between two stated numbers as comparison:between, each of which
    the decoder offers only where set. A sign it holds likelier than neither joins as the number 0 under below or
    above ("a negative change" keeps the figures below 0, "a net loss" checks a total against 0). A rounding or a unit
    it holds likelier than none joins as places:<n> or unit:<power of ten>, which state a one-number program, and a
    place of a ranking it holds likelier than none as nth:<n>, which a rank of one answers, and an order for ties (the
    tie call's, tie_record) as tie:up or tie:down, which every ranking of lines or groups then breaks its ties by. A fall asked by its size
    joins as size:stated (a total or a difference stated by its size, the decoder's own readings) and a figure asked as
    so many times another as the calculation "/", each at that term unless the reading already holds it higher."""
    out = dict(scores)
    for field, slot, read in (("line_order", SLOT_ORDER, ORDER_ENDS_OF), ("line_run", SLOT_ORDER, {"r00": RUN}),
                              ("series_figure", SLOT_AGGREGATE, FIGURES_OF), ("number_range", SLOT_COMPARISON, {"b00": BETWEEN}),
                              ("answer_places", SLOT_PLACES, PLACES_OF), ("answer_unit", SLOT_UNIT, UNITS_OF),
                              ("rank_place", SLOT_NTH, NTH_OF), ("tie_rule", SLOT_TIE, TIE_OF)):
        probabilities = fields.get(field) or {}
        if not probabilities:
            continue
        none = max(probabilities.get(NONE, 0.0), P_FLOOR)
        for key, value in read.items():
            term = W * (_log(probabilities.get(key, 0.0)) - math.log(none))
            if term > 0:
                out[coordinate(slot, value)] = round(term, SCORE_DIGITS)
    # a sign the API holds likelier than neither: zero as the stated number, under below or above, each at that term
    # unless the reading already holds it higher
    signs = fields.get("figure_sign") or {}
    if signs:
        none = max(signs.get(NONE, 0.0), P_FLOOR)
        for key, op in SIGNS_OF.items():
            term = round(W * (_log(signs.get(key, 0.0)) - math.log(none)), SCORE_DIGITS)
            if term > 0:
                for name in (coordinate(SLOT_NUMBER, number_text(0)), coordinate(SLOT_COMPARISON, op)):
                    out[name] = max(out.get(name, term), term)
    for field, key, name in (("figure_size", "z00", coordinate(SLOT_SIZE, STATED_BY_SIZE)), ("figure_ratio", "q00", coordinate(SLOT_CALC_OP, OVER))):
        probabilities = fields.get(field) or {}
        if probabilities:
            term = round(W * (_log(probabilities.get(key, 0.0)) - math.log(max(probabilities.get(NONE, 0.0), P_FLOOR))), SCORE_DIGITS)
            if term > 0:
                out[name] = max(out.get(name, term), term)
    return out


# ------------------------------------------------------------------------------------------------ the convert record
CONVERT_INSTRUCTIONS = ("STATE describes the person's spreadsheet and their question. The sheet holds amounts of money, each row in its own currency. "
                        "Does the question ask for its answer expressed in one currency, whatever currencies the rows are in? Choose that currency. "
                        "Choose none when the question names a currency only to pick rows, or names no currency.")
CONVERT_NONE = "no conversion"
# The question's likeliest currency is offered from this probability: its converted columns join the catalog, and the
# reading and the choice decide between an amount as held and the amount converted.
CONVERT_OFFER = 0.1


def convert_record(catalog: Catalog, question: str, targets: Sequence[str], active_sheet: str | None = None) -> tuple[dict, dict, dict[str, str]]:
    """The convert question: which of ``targets`` (currency codes, options o00, o01, ...) the question wants its answer
    in, or none. Returns (STATE, questions, criteria)."""
    criteria = {f"o{at:02d}": code for at, code in enumerate(targets)}
    criteria[NONE] = CONVERT_NONE
    return sheet_state(catalog, question, active_sheet), {"convert": {"instructions": CONVERT_INSTRUCTIONS, "criteria": criteria}}, criteria


def convert_choice(probabilities: Mapping[str, float], criteria: Mapping[str, str]) -> str | None:
    """The likeliest currency (the first option among equals) when its probability reaches CONVERT_OFFER, else None."""
    best = max(sorted(key for key in probabilities if key != NONE), key=probabilities.__getitem__)
    return criteria[best] if probabilities[best] >= CONVERT_OFFER else None


# -------------------------------------------------------------------------------------------------- the choice record
CHOICE_INSTRUCTION = ("STATE describes the person's spreadsheet. Each option is one reading of the question as a computation "
                      "over it, listed in the order the program decoder ranked them, followed by the answer that computation "
                      "returns. Choose the reading whose answer answers the question exactly as asked, keeping every filter, "
                      "period and grouping it states. Choose none when no reading does.")
CHOICE_NONE = "None of these readings answers the question as asked."
# The choice saw each column's header and three example cells, so readings whose answers only the lines tell apart read
# alike to it ("which game had the greatest score difference", a line standing under one heading or another). A small
# workbook is shown to it whole (whole_tables), and STATE says so; a choice over a larger one is asked as before.
CHOICE_INSTRUCTION_WHOLE = CHOICE_INSTRUCTION.replace(
    "STATE describes the person's spreadsheet.",
    "STATE describes the person's spreadsheet and, under \"lines\", gives each of its tables whole: every line's cells in its "
    "columns' order, with the headings a line stands under where the sheet prints any.", 1)
# A workbook too large to show whole is shown to the choice in the columns its options read (read_tables): what tells
# its readings apart is in those columns' lines, a total line among the records, a line under one heading or another.
CHOICE_INSTRUCTION_READ = CHOICE_INSTRUCTION.replace(
    "STATE describes the person's spreadsheet.",
    "STATE describes the person's spreadsheet and, under \"lines\", gives every line of each table the readings read, in the "
    "columns they read and the table's first, named under \"columns\", with the headings a line stands under where the sheet "
    "prints any.", 1)
WHOLE_CELLS, WHOLE_CELL_CHARS = 600, 40      # a workbook whose tables hold at most this many cells together is shown whole
READ_AS_CHARS = 300
PREVIEW_ROWS, PREVIEW_CELL, PREVIEW_CHARS = 3, 40, 160


def preview(rows: Sequence[Sequence]) -> str:
    """An answer as the choice shows it: its first rows' cells, clipped, and how many rows follow."""
    rows = list(rows)
    text = " | ".join(", ".join(str(cell)[:PREVIEW_CELL] for cell in row) for row in rows[:PREVIEW_ROWS])
    if len(rows) > PREVIEW_ROWS:
        text += f" (and {len(rows) - PREVIEW_ROWS} more rows)"
    return text[:PREVIEW_CHARS]


def choice_record(catalog: Catalog, question: str, listed: Sequence[tuple[str, Sequence[Sequence]]], active_sheet: str | None = None,
                  programs: Sequence[Program] = ()) -> tuple[dict, dict]:
    """(STATE, questions) of the choice over listed candidates, each (read-as sentence, rows), in decoder order: option
    r00 is the first, at most CHOOSE_K, and none. active_sheet: the client's tab in view (sheet_state). programs: the
    listed candidates' programs, in the same order; a workbook too large to show whole is shown in the columns they read
    (read_tables)."""
    criteria = {f"r{at:02d}": f"{read_as[:READ_AS_CHARS]} -> answer: {preview(rows)}" for at, (read_as, rows) in enumerate(listed[:CHOOSE_K])}
    criteria[NONE] = CHOICE_NONE
    state = sheet_state(catalog, question, active_sheet)
    whole = whole_tables(catalog)
    if whole:
        return {**state, "lines": whole}, {"reading": {"instructions": CHOICE_INSTRUCTION_WHOLE, "criteria": criteria}}
    read = read_tables(catalog, programs[:CHOOSE_K])
    if read:
        return {**state, "lines": read}, {"reading": {"instructions": CHOICE_INSTRUCTION_READ, "criteria": criteria}}
    return state, {"reading": {"instructions": CHOICE_INSTRUCTION, "criteria": criteria}}


def _data_tables(catalog: Catalog) -> list:
    return [table for table in catalog.tables if table.kind in (KIND_TABLE, KIND_FAMILY) and table.lines]


def _table_lines(table, positions: Sequence[int]) -> list:
    """A table line by line in the columns at positions, each cell as the sheet wrote it (to WHOLE_CELL_CHARS); where its
    lines stand under headings, each line as its headings, outermost first, and its cells, since a reading names them
    ("under ...")."""
    cells = [[(table.written[position][at] or "")[:WHOLE_CELL_CHARS] for position in positions] for at in range(len(table.lines))]
    if any(line.section for line in table.lines):
        return [{"under": [" ".join(band.split())[:WHOLE_CELL_CHARS] for band in line.section], "cells": row} for line, row in zip(table.lines, cells)]
    return cells


def whole_tables(catalog: Catalog) -> dict[str, list]:
    """Each data table line by line (_table_lines), where the workbook's tables hold at most WHOLE_CELLS cells together:
    the choice checks an answer against the lines, as a reader of the sheet would. Empty for a larger workbook."""
    data = _data_tables(catalog)
    widths = {table.id: min(len(table.columns), MAX_COLUMNS) for table in data}
    if not data or sum(len(table.lines) * widths[table.id] for table in data) > WHOLE_CELLS:
        return {}
    return {table.id: _table_lines(table, range(widths[table.id])) for table in data}


def read_tables(catalog: Catalog, programs: Sequence[Program]) -> dict[str, dict]:
    """Every line of each data table the programs read, in the columns any of them reads there and the table's first
    (the column a line is most often named by), each column by its id and header, where those lines hold at most
    WHOLE_CELLS cells together; else empty, and the choice keeps the examples only. A reading that names no column of a
    table it reads (a count of its lines under a heading) shows the table in its first column."""
    read: dict[str, set[int]] = {}
    for program in programs:
        for table in tables_of(program):
            read.setdefault(table, {0})
        for column in columns_of(program):
            if column.position != SECTION:
                read.setdefault(column.table, {0}).add(column.position)
    data = [table for table in _data_tables(catalog) if table.id in read]
    positions = {table.id: sorted(at for at in read[table.id] if at < len(table.columns)) for table in data}
    if not data or sum(len(table.lines) * len(positions[table.id]) for table in data) > WHOLE_CELLS:
        return {}
    return {table.id: {"columns": [{"id": f"{table.id}.{at}", "header": table.columns[at].name} for at in positions[table.id]],
                       "lines": _table_lines(table, positions[table.id])} for table in data}


def answer_key(rows: Sequence[Sequence]) -> str:
    """An answer's identity: candidates returning the same rows give the same answer."""
    return hashlib.sha1(json.dumps([list(row) for row in rows], default=str, ensure_ascii=False).encode("utf-8"), usedforsecurity=False).hexdigest()[:12]


@dataclass(frozen=True)
class AnswerChoice:
    """The decision over the choice's probabilities. pick: the listed candidate served for the likeliest answer, of the
    listings returning it the one the choice gave the most probability (the first among equals), so the read-as served
    is the reading the choice preferred; runner_up: the first listing of the next likeliest answer; mass: the likeliest
    answer's probability, summed over the candidates returning it; mark: the fitted formula's probability that it is
    right (engine/program/mark.py); alike: the listing of another answer that reads word for word like a reading of this
    one (in the sheet's header words), or None; sure: an answered answer the formula holds very likely correct (from its
    cut ``sure``; below it, likely correct); facts: what the formula read of it, each fact by its name
    (mark.mark_features), which the evaluation's records keep and the formula is fitted on, so a fit reads what serving
    read and rebuilds none of it."""
    kind: str
    pick: int | None
    runner_up: int | None
    mass: float | None
    none: float
    alike: int | None = None
    sure: bool = False
    mark: float | None = None
    facts: Mapping[str, float] | None = None


def answer_masses(probabilities: Mapping[str, float] | None, answers: Sequence[str]) -> tuple[dict[str, float], dict[str, int]]:
    """(each answer's probability, summed over the listed candidates returning it; each answer's first listing) from the
    choice's probabilities, for the answers the choice offered (answers[i] is listing i's answer_key)."""
    mass: dict[str, float] = {}
    first: dict[str, int] = {}
    for key in sorted(key for key in (probabilities or {}) if key != NONE):
        answer = answers[int(key[1:])]
        mass[answer] = mass.get(answer, 0.0) + probabilities[key]
        first.setdefault(answer, int(key[1:]))
    return mass, first


def choose_answer(probabilities: Mapping[str, float] | None, answers: Sequence[str], lines: Sequence[str] = (),
                  reading: Mapping[str, Mapping[str, float]] | None = None, rests_on: Sequence[float] = ()) -> AnswerChoice:
    """Per answer, not per candidate: the API spreads its probability over readings that return the same answer (a right
    answer at ranks 0, 5, 9 and 12 read 0.33, 0.28 and 0.13 on three of them), so a candidate's probability is summed over
    the listed candidates whose answer (answers[i], answer_key) is the same (answer_masses). The likeliest answer, ties to
    the earlier listing, is served in every case, with its mark and at once: nothing here waits for another model. Its
    mark is the fitted formula's probability that it is right (engine/program/mark.py) over the reading call's fields
    (``reading``), the choice's probabilities, its mass and the next answer's: very likely wrong (ERRED) below the cut
    ``erred``, likely wrong (WARNED) below ``flag``, answered otherwise: likely correct, or very likely correct from
    ``sure`` up. ERRED with no answer when nothing was listed. It is warned
    too when a reading of it reads, word for word (``lines``: each listing's read-as in the sheet's own header words,
    output.in_header_words), like a reading the choice was offered of another answer (``alike``): "total Amount" on a
    sheet with two columns headed Amount read "the total of Amount" for both, 40 and 60, and the question cannot tell
    which it means; the served reading names its column by the sheet's letter ("Amount [C]"). rests_on: per listed
    candidate, the probability of the sheet's reading it rests on (index.stated_probability: a figure leaving out lines
    the loading's group question read as summaries), 1.0 where none is given; a candidate's probability is the choice's
    times it, so a near-even reading of the sheet lowers the answer's mass and its mark, and may serve its twin."""
    from engine.program.mark import mark_features, mark_formula
    probabilities = {key: p * (rests_on[int(key[1:])] if key != NONE and int(key[1:]) < len(rests_on) else 1.0)
                     for key, p in (probabilities or {}).items()}
    none = probabilities.get(NONE, 0.0)
    mass, first = answer_masses(probabilities, answers)
    if not mass:
        return AnswerChoice(ERRED, None, None, None, none)
    ranked = sorted(mass, key=lambda answer: (-mass[answer], first[answer]))
    best = ranked[0]
    runner_up = first[ranked[1]] if len(ranked) > 1 else None
    offered = [(answer, lines[at]) for at, answer in enumerate(answers[:CHOOSE_K]) if at < len(lines)]
    worded = {line for answer, line in offered if answer == best}
    alike = next((at for at, (answer, line) in enumerate(offered) if answer != best and line in worded), None)
    formula = mark_formula()
    facts = mark_features(reading, probabilities, mass[best], mass[ranked[1]] if len(ranked) > 1 else 0.0)
    mark = formula.probability(facts)
    kind = marked_kind(formula, mark, alike is not None)
    served = min((key for key in probabilities if key != NONE and answers[int(key[1:])] == best), key=lambda key: (-probabilities[key], int(key[1:])))
    other = alike if alike is not None else runner_up
    return AnswerChoice(kind, int(served[1:]), other, mass[best], none, alike, kind == ANSWERED and mark >= formula.sure, mark, facts)


def marked_kind(formula, mark: float, alike: bool) -> str:
    """The kind an answer of this mark is served as under ``formula``'s cuts: very likely wrong (ERRED) below ``erred``,
    likely wrong (WARNED) below ``flag`` or where another answer's reading reads word for word like it (``alike``),
    else ANSWERED. One rule for serving and for the formula's fit (training/marks/fit.py), which reads a candidate's
    marks through it."""
    if mark < formula.erred:
        return ERRED
    return WARNED if alike or mark < formula.flag else ANSWERED


__all__ = ["AskedOn", "asked_on", "asked_on_record", "counted_period", "ORDER_QUESTION", "order_record", "order_scores", "tie_record", "kinds_record", "kinds_scores", "compared_record", "COMPARED", "weekday_record", "part_record", "ANSWERED", "CHOOSE_K", "ERRED", "W", "WARNED",
           "AnswerChoice", "ReadingRecord", "answer_key", "answer_masses", "marked_kind",
           "choice_record", "choose_answer", "convert_choice", "convert_record", "fused_reading", "reading_record", "said_record", "sheet_state", "side_record", "sided_fields",
           "value_set_question", "value_set_scores", "scale_record", "table_scales", "group_records", "group_values", "without_other_years"]
