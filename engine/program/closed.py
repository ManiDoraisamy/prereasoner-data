"""The closed questions: the ONE owner of what the Decisions API (engine/llm.py decide) is asked about a question and how
its probabilities come back into the engine. The API writes no text, no SQL and no program: every question is a closed
choice among options this module built from the sheet and the stock reading, and every answer is a probability per option.

Two records, both over the same description of the sheet (``sheet_state``: each table's tab, line count, and per column
its header, kind and three example cells; on a workbook of several tabs, the tab in view if supplied):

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
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import combinations

from engine.named.names import CLOSED_HEADS, NONE
from engine.named.reader import NamedReading
from engine.program.catalog import KIND_FAMILY, KIND_TABLE, Catalog
from engine.program.decoder import NAMED_VALUES_MOST, table_reach
from engine.program.index import WORD, index_of, words_of
from engine.program.language import SECTION, Col, PeriodSpan, Program, Rank, columns_of, peers_name, period_from_name, tables_of
from engine.program.names import (SUM, AVG, MIN, MAX, GRAIN_YEAR, GRAIN_MONTH, GRAIN_CALENDAR_MONTH, SLOT_GRAIN, A_LIST, COUNT, RANK, SLOT_FORM, OVER, SLOT_CALC_OP, SLOT_SIZE, STATED_BY_SIZE, BETWEEN, DEVIATION, EVERY_COLUMN, FIRST, GT, LAST, LT, MEDIAN, PERCENT_OP, RUN, SLOT_AGGREGATE, SLOT_COMPARISON, SAID_ABOVE, SAID_BELOW, SLOT_ANSWER_TYPE, SLOT_LISTING, SLOT_MEASURE, SLOT_NAMED, MANY_NAMED, PAIR_NAMED, SLOT_VALUE, SLOT_NTH, SLOT_NUMBER, SLOT_ORDER, SLOT_PEERS, SLOT_PERIOD, SLOT_PLACES, SLOT_UNIT,
                                  SLOT_ROW_OP, SLOT_SAID, SLOT_SHOWN, SLOT_TABLE, SLOT_KEY, SLOT_FILTER, coarse_type, contains_parts, coordinate, SLOT_TIE, TIE_DOWN, TIE_UP)
from engine.program.scoring import QuestionIntent, Reading
from engine.program.semantics import fold, header_numbers, number_text
from engine.program.verifier import CountConflict
from engine.program.words import YEARS_FROM
from engine.sheet.compiler import key_values
from engine.sheet.names import AXIS_PERIOD, AXIS_SEQUENCE, P_DAY, P_MONTH, P_QUARTER, P_RANGE, P_YEAR, V_NUMBER, V_TEXT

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
TAB_IN_VIEW_CONVENTION = ("A question that names no tab, when tables on several tabs could answer it alike, asks about "
                          "the tab in view.")


def sheet_state(catalog: Catalog, question: str, active_sheet: str | None = None) -> dict:
    """STATE of both records: the question and each table's tab, line count and columns (id, header, kind, three example
    cells). A family table is named by all the tabs it merges, as the engine's read-as names it. A workbook whose data
    tables sit on two tabs or more names the active tab only when the client supplies one.
    Otherwise table titles and measurements distinguish the tabs. A lone tab needs no hint. The request carries the tab in view (engine/prepared.py RequestDatabase.active_sheet)."""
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
    tabs = {table.tab for table in data if table.kind != KIND_FAMILY}
    tabs.update(line.tab for table in data if table.kind == KIND_FAMILY for line in table.lines)
    if len(tabs) < 2:
        return state
    if active_sheet in tabs:
        return {**state, "tab in view": active_sheet, "convention": TAB_IN_VIEW_CONVENTION}
    for entry, table in zip(tables, catalog.tables, strict=True):
        title = table.table.name
        if title and title != table.tab:
            entry["title"] = title[:TITLE_CHARS]
    # A workbook may contain several copies of the same layout. Lacking a UI
    # focus is not a request for the union. Give a default only for a tie among
    # compatible readings. Unlike active_sheet this is never a claim about the user.
    layouts = {}
    repeated = False
    for table in data:
        if table.kind == KIND_FAMILY:
            repeated = True
            break
        schema = tuple((c.name, c.kind, c.unit) for c in table.table.columns)
        if layouts.setdefault(schema, table.tab) != table.tab:
            repeated = True
            break
    if not repeated:
        return {**state, "convention": "No tab is selected. Use the tab whose title, units and columns answer the "
                                       "question. Sheet order has no meaning. Distinguish reported measures from "
                                       "their uncertainty, rates and supporting calculations."}
    first = next((t.tab for t in data if t.kind == KIND_TABLE), data[0].lines[0].tab)
    return {**state, "default tab": first,
            "convention": "No tab is selected. Answer on one tab unless the question asks to combine tabs. "
                          "Choose the requested measure by title, units and columns. A measurement and its "
                          "uncertainty are different. When several tabs answer alike, use the default tab."}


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
PERIOD_FIRST, PERIOD_LAST = "0001-01-01", "9999-12-31"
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


def stated_period_question(questions: dict, scores: Mapping[str, float], catalog: Catalog, question: str = "") -> dict[str, str]:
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
    (composed_period_scores joins them). Returns {option: coordinate}."""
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

    if years:
        months = {f"r{at:02d}": f"{year}-{month:02d}" for at, (year, month) in enumerate((year, month) for year in years for month in range(1, 13))}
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
    if not years and not days:
        options += [(f"m{month:02d}", f"month {month:02d} of any year") for month in range(1, 13)]
    mapping = {f"o{at:02d}": coordinate(SLOT_PERIOD, name) for at, (name, _) in enumerate(options)}
    criteria = {f"o{at:02d}": words for at, (_, words) in enumerate(options)}
    criteria[NONE] = "no such period"
    questions["stated_period"] = {"instructions": STATED_PERIOD_QUESTION, "criteria": criteria}
    return mapping


def written_day_questions(questions: dict, question: str, scores: Mapping[str, float], catalog: Catalog) -> dict[str, str]:
    """A day the question writes with its month as a word ("before July 10, 2026"): which day, and how the question
    restricts a date to it. The day's options are every month of each year the question writes in digits with each whole
    number from 1 to 31 its text writes in digits, as ISO days; the relation's options are DATE_RELATIONS. Asked when the
    workbook holds a column of days and the question writes a year and such a number. With a year and no such number,
    the relation alone is asked where the period question is: the months it names in words are then the named periods
    ("from January through June of 2025" is the range between two of them, composed_period_scores). Returns {option:
    ISO day}."""
    if not _has_days(catalog):
        return {}
    years = sorted({int(span.start[:4]) for span in _stated_periods(scores, P_YEAR) if span.start})[:PERIODS_STATED_MOST]
    numbers = sorted({int(text) for text in DAY_NUMBER.findall(question) if 1 <= int(text) <= 31})[:DAY_NUMBERS_MOST]
    if years and not numbers and "stated_period" in questions:
        questions["date_relation"] = {"instructions": DATE_RELATION_QUESTION, "criteria": {**{r: r for r in DATE_RELATIONS}, NONE: "no date is restricted that way"}}
    if not years or not numbers:
        return {}
    days = []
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


def reading_record(question: str, named: NamedReading, catalog: Catalog, active_sheet: str | None = None) -> ReadingRecord:
    """The reading record of a question over the stock reading (engine/program/stock.py): one question per slot with two
    options or more, the stock reading's best first (at most OPTIONS_MOST; VALUE_OPTIONS_MOST for the value slot), then the
    added questions. Options are keyed o00, o01, ... in that order. active_sheet: the client's tab in view (sheet_state).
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
    periods = stated_period_question(questions, scores, catalog, question)
    days = written_day_questions(questions, question, scores, catalog)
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
        if slot == SLOT_GRAIN:
            for option, name in mapping.items():
                probability = probabilities.get(option, 0)
                out[name] = W * (_log(probability) - _log(1 - probability)) if probability > .5 else 0.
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


def named_count_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]],
                       question: str = "") -> dict[str, float]:
    """Keep the signal for exactly two when it beats every competing count,
    including three or more together. It permits a pair, without scoring it twice.
    named:many at W * (log P(three, or four or more) - log of the likeliest of none, one and two) where that is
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
    else:
        pair = counts.get(keys[1], 0.0)
        other = max(many, counts.get(NONE, 0.0), counts.get(keys[0], 0.0))
        if pair > other:
            # A count alone cannot identify a pair. Require two disjoint
            # literal mentions of alternatives from the same column.
            original = " ".join(question.split())
            text = fold(original)
            mentions = {}
            for name in scores:
                if not name.startswith(SLOT_VALUE + ":"):
                    continue
                column, _, word = name.split(":", 1)[1].partition("=")
                word = fold(word)
                if not word or word not in text:
                    continue
                match = re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", text)
                if match:
                    mentions.setdefault(column, {})[word] = (name, match.span())
            for values in mentions.values():
                if len(values) > 2:
                    # All-capital codes can also spell ordinary words. If
                    # case folding introduces extra matches, use the two
                    # explicit codes only when they are also the top two.
                    codes = {word: item for word, item in values.items()
                             if word.isascii() and len(word) > 1 and word.isalpha()
                             and original[slice(*item[1])] == word.upper()}
                    if len(codes) != 2 or min(scores[v[0]] for v in codes.values()) <= max(
                            scores[v[0]] for word, v in values.items() if word not in codes):
                        continue
                    values = codes
                if len(values) != 2:
                    continue
                (a, (lo, hi)), (b, (start, end)) = values.values()
                if hi <= start or end <= lo:
                    for member in (a, b):
                        out[coordinate(SLOT_NAMED, PAIR_NAMED, member)] = 1.0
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


def _fiscal_range(question: str, table, index) -> tuple[int, ...]:
    """Two complete fiscal-year labels identify a contiguous sequence of peer columns.
    A single day, a missing year or duplicate runs cannot establish the range."""
    from engine.sheet.values import split_year

    periods = [split_year(text) for text in re.findall(r"(?<![\d/–-])\d{4}\s*[/–-]\s*(?:\d{4}|\d{2})(?![\d/–-])", question)]
    if len(periods) != 2 or None in periods or periods[0] == periods[1]:
        return ()
    start, stop = sorted(periods)
    years = {col.position: split_year(col.path[-1] if col.path else col.name) for col in table.columns}
    matches = set()
    for peers in index.peer_sets:
        labels = [years.get(p) for p in peers]
        if labels.count(start) == labels.count(stop) == 1:
            lo, hi = sorted((labels.index(start), labels.index(stop)))
            run = tuple(peers[lo:hi + 1])
            expected = list(range(start, stop + 1))
            if labels[lo:hi + 1] in (expected, expected[::-1]):
                matches.add(run)
    return next(iter(matches)) if len(matches) == 1 else ()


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
        if scores.get(coordinate(SLOT_AGGREGATE, COUNT), 0.0) > 0:
            fiscal = _fiscal_range(record.state.get("question", ""), table, index)
            if fiscal:
                # The endpoint votes refer to the same comparison on two different headers.
                ends = [Col(table.id, p).name for p in (fiscal[0], fiscal[-1])]
                hold(table.id, fiscal, sum(max(0.0, scores.get(coordinate(SLOT_FILTER, name), 0.0)) for name in ends))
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


def _stated_runs(table, index, ends: Mapping[tuple[float, float], float]) -> list[tuple[tuple[int, ...], tuple[int, int], float]]:
    """For each pair of stated ends, (run, its two end columns, the pair's term): the run between them on the first
    ordered set of the table's number columns whose headers hold both, its axes of periods or a sequence first and then
    its peer sets, in the set's order; each end the one column of that set whose header holds that number, and a column
    between them. None where an end heads two columns of that set (2020 over two quarters: the years are not the set's
    grain, and a narrower set, the first quarters alone, is no reading of the years), or the ends stand side by side."""
    if not ends:
        return []
    columns = table.table.columns
    held = {position: header_numbers(columns[position]) for position in index.number_columns}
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


def composed_period_scores(scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The period the three date questions say together, as a coordinate the reading does not already hold. The named
    periods are the days read as written in words or, with none, the months and quarters the period question read. With
    no relation (or "on") each named day is a period of its own; with a relation likelier than none the period is
    everything before, up to, from or after the likeliest named one, or the range between the two likeliest, its term the
    smaller of the relation's and the named one's log odds against none. A run of months the two run questions name
    (_run_of_months), under the relation between, is that range."""
    day_p, relation_p, span_p = fields.get("written_day") or {}, fields.get("date_relation") or {}, fields.get("stated_period") or {}

    def term(p: Mapping[str, float], option: str) -> float:
        return W * (_log(p.get(option, 0.0)) - _log(p.get(NONE, 0.0)))

    named = [(term(day_p, option), PeriodSpan(P_DAY, day, day)) for option, day in record.days.items() if term(day_p, option) > 0]
    run = _run_of_months(record, fields, term)
    if run is not None and relation_p and max(DATE_RELATIONS, key=lambda r: relation_p.get(r, 0.0)) == "between":
        t, span = run
        t = min(t, term(relation_p, "between"))
        out = dict(scores)
        if t > 0 and coordinate(SLOT_PERIOD, span.name) not in scores:
            out[coordinate(SLOT_PERIOD, span.name)] = t
        return out
    if not named:
        for option, name in record.periods.items():
            span = period_from_name(name.split(":", 1)[1])
            if span.kind in (P_MONTH, P_QUARTER) and span.start and term(span_p, option) > 0:
                named.append((term(span_p, option), span))
    relation = max(DATE_RELATIONS, key=lambda r: relation_p.get(r, 0.0)) if relation_p else "on"
    held = term(relation_p, relation) if relation_p else 0.0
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
        start, end = dt.date.fromisoformat(span.start), dt.date.fromisoformat(span.end or span.start)
        one = dt.timedelta(days=1)
        first, last = {"before": (PERIOD_FIRST, (start - one).isoformat()), "until": (PERIOD_FIRST, end.isoformat()),
                       "from": (start.isoformat(), PERIOD_LAST), "after": ((end + one).isoformat(), PERIOD_LAST)}[relation]
        added[PeriodSpan(P_RANGE, first, last).name] = min(held, t)
    out = dict(scores)
    # A single day in a confirmed calendar date is not a second quantity. Keep a second
    # mention in digits or words ("top ten on March 10"), and leave uncertain readings alone.
    if added and record.days:
        mentions = [int(token) for token in DAY_NUMBER.findall(record.state.get("question", ""))]
        written = added_scores({}, record.numbers, fields.get("stated_number"))
        for option, day in record.days.items():
            if day_p.get(option, 0) > 0.5:
                number = int(day[-2:])
                name = coordinate(SLOT_NUMBER, number)
                if mentions.count(number) == 1 and name not in written:
                    out.pop(name, None)
    for name, t in added.items():
        if t > 0 and coordinate(SLOT_PERIOD, name) not in scores:
            out[coordinate(SLOT_PERIOD, name)] = t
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


def _unoffered_label(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], catalog: Catalog) -> str | None:
    """A rank can return names or the ranked numbers. When a truncated offer only let the reader name the
    measure, keep the table's unique text key as a label alternative. Do not invent a key among several."""
    shown = record.options.get(SLOT_SHOWN, {})
    if len(shown) < OPTIONS_MOST:
        return None

    def majority(slot):
        return next((name.split(":", 1)[1] for key, name in record.options.get(slot, {}).items()
                     if fields.get(slot, {}).get(key, 0) > 0.5), None)

    if majority(SLOT_FORM) != RANK or majority(SLOT_ANSWER_TYPE) != A_LIST:
        return None
    measure = majority(SLOT_MEASURE)
    if not measure or majority(SLOT_SHOWN) != measure:
        return None
    owner = majority(SLOT_TABLE) if len(catalog.tables) > 1 else catalog.tables[0].id
    if not owner or not measure.startswith(owner + "."):
        return None
    table = catalog.table(owner)
    index = index_of(table)
    if not any(Col(owner, p).name == measure for p in index.number_columns):
        return None
    labels = []
    for column in table.columns:
        if column.kind != V_TEXT:
            continue
        values = [value for value, data in zip(table.folds[column.position], table.is_data) if data]
        if values and None not in values and len(set(values)) == len(values):
            labels.append(coordinate(SLOT_SHOWN, Col(owner, column.position).name))
    return labels[0] if len(labels) == 1 and labels[0] not in shown.values() else None


def _unoffered_measures(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], catalog: Catalog) -> tuple[str, ...]:
    """A wide workbook may fill the whole measure offer with columns from other tabs. When the reading rejects
    that offer, do not treat a clearly named numeric header it never saw as a rejected column. Require two or more
    words and a majority of the header on the selected table. Keep ties unless one count demonstrably covers the others."""
    offered = record.options.get(SLOT_MEASURE, {})
    if len(offered) < OPTIONS_MOST or fields.get(SLOT_MEASURE, {}).get(NONE, 0) <= 0.5:
        return ()
    if len(catalog.tables) == 1:
        table = catalog.tables[0]
    else:
        selected = [name for key, name in record.options.get(SLOT_TABLE, {}).items()
                    if fields.get(SLOT_TABLE, {}).get(key, 0) > 0.5]
        if len(selected) != 1:
            return ()
        table = catalog.table(selected[0].split(":", 1)[1])
    question = frozenset(words_of(record.state.get("question", "")))
    index = index_of(table)
    matches = {}
    for position in index.number_columns:
        header = index.name_words[position]
        hits = len(question & header)
        if hits >= 2 and hits * 2 > len(header):
            matches[position] = (hits, -len(header))
    if not matches:
        return ()
    best = max(matches.values())
    positions = tuple(p for p, strength in matches.items() if strength == best)
    winners = tuple(coordinate(SLOT_MEASURE, Col(table.id, p).name) for p in positions)
    if any(name in offered.values() for name in winners):
        return ()
    if len({index.name_words[p] & question for p in positions}) == 1:
        total = index.covering_count(positions)
        if total is not None:
            return (coordinate(SLOT_MEASURE, Col(table.id, total).name),)
    return winners


def _unoffered_filter(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> str | None:
    """A selected cell value identifies its own filter column. Do not penalize that column merely because
    it fell outside the filter offer. A rejected or ambiguous value cannot supply the evidence."""
    offered = record.options.get(SLOT_FILTER, {})
    values = fields.get(SLOT_VALUE, {})
    if len(offered) < OPTIONS_MOST or not values:
        return None
    best = max(values.values())
    top = [key for key, p in values.items() if p == best]
    if len(top) != 1 or best <= 1 / len(values):
        return None
    value = record.options.get(SLOT_VALUE, {}).get(top[0])
    if not value:
        return None
    column = value.split(":", 1)[1].partition("=")[0]
    name = coordinate(SLOT_FILTER, column)
    return name if name not in offered.values() else None


def summary_tab_scores(scores: Mapping[str, float], catalog: Catalog) -> Mapping[str, float]:
    """The same fields read on a detail tab can refer to its printed figures on a summary tab.
    Share evidence for the schema only. Values, sections and individual lines stay on their own tab.
    """
    if not catalog.summary_tabs:
        return scores
    out = dict(scores)
    for source, target in catalog.summary_tabs:
        aliases = [(coordinate(SLOT_TABLE, source), coordinate(SLOT_TABLE, target))]
        for pos in range(len(catalog.table(source).table.columns)):
            for slot in (SLOT_MEASURE, SLOT_KEY, SLOT_SHOWN, SLOT_FILTER):
                aliases.append((coordinate(slot, Col(source, pos).name), coordinate(slot, Col(target, pos).name)))
        for original, alternate in aliases:
            if original in scores and scores[original] > out.get(alternate, 0.0):
                out[alternate] = scores[original]
    return out


def _question_intent(record, fields, set_names, set_probabilities, linked):
    """The most specific closed evidence for each role. Do not treat marginal membership
    probabilities as proof that an arbitrary combination of values was requested."""
    from engine.program.names import slot_of
    intent = QuestionIntent.from_fields(record.options, fields)
    if set_names and set_probabilities:
        for i, members in enumerate(_value_sets(len(set_names))):
            key = _set_key(i)
            p = set_probabilities.get(key, 0)
            if p <= .5 or len(members) < 2:
                continue
            names = tuple(set_names[j] for j in members)
            columns = [name.split(":", 1)[1].partition("=")[0] for name in names]
            if any((a, b) in linked for a in columns for b in columns if a != b):
                break
            rival = max((v for k, v in set_probabilities.items() if k != key), default=0.)
            intent = intent.bind(SLOT_VALUE, names, p - rival)
            break
    for field, mapping in (("stated_number", record.numbers), ("stated_period", record.periods),
                           ("stated_year", record.years)):
        votes = fields.get(field, {})
        for key, name in mapping.items():
            p = votes.get(key, 0)
            if p <= .5:
                continue
            slot = slot_of(name)
            if slot in (SLOT_NUMBER, SLOT_PERIOD) and not intent.members(slot):
                intent = intent.bind(slot, (name,), p - max((v for k, v in votes.items() if k != key), default=0.))
    return intent


def fused_reading(named: NamedReading, record: ReadingRecord, fields: Mapping[str, Mapping[str, float]],
                  set_names: Sequence[str] = (), set_probabilities: Mapping[str, float] | None = None,
                  said_words: Mapping[str, str] | None = None, said_fields: Mapping[str, Mapping[str, float]] | None = None,
                  linked: frozenset[tuple[str, str]] = frozenset(), order_fields: Mapping[str, Mapping[str, float]] | None = None,
                  catalog: Catalog | None = None, scales: Collection[int] = (), held_texts: Mapping[str, str] | None = None,
                  held: Mapping[str, float] | None = None) -> NamedReading:
    """The stock reading with the API's answers in it, applied in order: the slots' terms, the percent operator, the
    stated number, period and year, the value set (a value read as one across the columns a key links), the counted
    values, the composed period, the question's own two words, the texts a row's cells hold (``held_texts``, the holds
    question's options, and ``held``, its answer), the end of the table it takes its lines from, a stated
    number at the magnitude the question writes after it, a section
    the shown or key question did not offer and the peer sets its measure columns name (both over ``catalog``); and the
    closed heads. ``scales``: the powers of ten the workbook's tables write their figures in (table_scales)."""
    scores = api_scores(named.reading.scores, record, fields)
    scores = percent_scores(scores, record.percent, fields.get("row_formula"))
    scores = added_scores(scores, record.numbers, fields.get("stated_number"))
    scores = added_scores(scores, record.periods, fields.get("stated_period"))
    scores = added_scores(scores, record.years, fields.get("stated_year"))
    scores = value_set_scores(scores, set_names, set_probabilities, linked)
    if record.counted:
        scores = counted_value_scores(scores, record, fields)
        scores = named_count_scores(scores, fields, record.state.get("question", ""))
    scores = composed_period_scores(scores, record, fields)
    if said_words and said_fields:
        scores = said_scores(scores, said_words, said_fields)
    if held_texts:
        scores = holds_scores(scores, held_texts, held)
    base_threshold = None
    if order_fields:
        scores = order_scores(scores, order_fields)
        magnitudes = order_fields.get("number_magnitude") or {}
        powers = [power for key, power in MAGNITUDES.items() if magnitudes.get(key, 0.) > .5]
        stated = [name.split(":", 1)[1] for name, value in scores.items()
                  if name.startswith(SLOT_NUMBER + ":") and value > 0]
        if len(powers) == len(stated) == 1 and 0 < abs(Decimal(stated[0])) < MAGNITUDE_UNDER:
            base_threshold = float(Decimal(stated[0]) * Decimal(10) ** powers[0])
        scores = magnitude_scores(scores, order_fields.get("number_magnitude"), scales)
    if catalog is not None:
        # Remove the negative floor only. This supplies no evidence for arithmetic or a set of measures.
        for missing in (*_unoffered_measures(record, fields, catalog), _unoffered_label(record, fields, catalog),
                        _unoffered_filter(record, fields)):
            if missing is not None:
                scores[missing] = max(0.0, scores.get(missing, 0.0))
        scores = section_scores(scores, record, fields, catalog)
        scores = peer_set_scores(scores, record, fields, catalog)
        scores = summary_tab_scores(scores, catalog)
    intent = _question_intent(record, fields, set_names, set_probabilities, linked)
    windows = ()
    if (catalog is not None and intent.role(SLOT_AGGREGATE) in (AVG, SUM, MIN, MAX)
            and scores.get(coordinate(SLOT_COMPARISON, BETWEEN), 0) > 0):
        windows = tuple((t.id, run) for t in catalog.tables if t.id == intent.role(SLOT_TABLE)
                        and len(run := _fiscal_range(record.state.get("question", ""), t, index_of(t))) >= 3)
    reading = Reading(scores, no_comparison=fields.get(SLOT_COMPARISON, {}).get(NONE, 0) > 0.5,
                      intent=intent, windows=windows, base_threshold=base_threshold, aliases=linked)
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


def magnitude_scores(scores: Mapping[str, float], probabilities: Mapping[str, float] | None, scales: Collection[int] = ()) -> dict[str, float]:
    """A stated number at its size: where the API holds one magnitude likelier than none, each number the reading holds
    below MAGNITUDE_UNDER (written in digits or as a word) joins the reading again times that magnitude, at its own
    score: "one million" is 1 and 1,000,000, "40k" is 40 and 40,000. The number as written stays, since a question may
    state a count beside it ("which three states had over one million"); the decoder builds from both and the choice
    reads the lines. ``scales``: the powers of ten the workbook's tables write their figures in (table_scales; 0 for
    a table that writes them in full): the number joins at its size in each, "over 100 million dollars" as 100,000 on
    a table of thousands of dollars ("Fiscal Years 2020 to 2024 ($000)"), and at its full size only where a table
    writes its figures in full (none given: every table does)."""
    out = dict(scores)
    if not probabilities:
        return out
    best = max(sorted(MAGNITUDES), key=lambda option: probabilities.get(option, 0.0))
    if probabilities.get(best, 0.0) <= max(probabilities.get(NONE, 0.0), P_FLOOR):
        return out
    powers = sorted({MAGNITUDES[best] - scale for scale in (scales or (0,))}, reverse=True)
    prefix = f"{SLOT_NUMBER}:"
    for name, score in scores.items():
        if not name.startswith(prefix) or score <= 0:
            continue
        try:
            number = Decimal(name[len(prefix):])
        except ArithmeticError:
            continue
        if 0 < abs(number) < MAGNITUDE_UNDER:
            for power in powers:
                out.setdefault(coordinate(SLOT_NUMBER, number_text(number * Decimal(10) ** power)), score)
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


_DATE_OPTIONS = {f"o{i:02d}": coordinate(SLOT_GRAIN, grain)
                 for i, grain in enumerate((GRAIN_YEAR, GRAIN_MONTH, GRAIN_CALENDAR_MONTH))}


def tie_record(question: str, record=None, catalog=None) -> tuple[dict, dict]:
    """The tie call: whether the question states an order for the items its ranking ties ("if there is a tie use
    alphabetical order"), over the question alone. A call of its own beside the order call, so the order call's body,
    and every answer recorded for it, is the same as before it was asked (2026-12-13: asked inside the order call, it
    changed every question's body and the endpoint's answers to the order call's other questions with it)."""
    questions = {"tie_rule": {"instructions": TIE_QUESTION, "criteria": {**TIE_OPTIONS, NONE: "no rule for ties"}}}
    # Keep the main table, measure and predicate questions byte-for-byte independent
    # of the grouping prompt. It needs no sheet data and no additional model call.
    if record is not None and catalog is not None:
        dates = {table.col(p).name for table in catalog.tables for p in index_of(table).date_columns}
        if any(name.partition(":")[2] in dates for name in record.options.get(SLOT_KEY, {}).values()):
            questions[SLOT_GRAIN] = {
                "instructions": "Do rows form groups by a date? A date used only to filter rows is not a group.",
                "criteria": {"o00": "one group per year", "o01": "one group per year and month",
                             "o02": "one group per calendar month combining years", NONE: "no such grouping"}}
    return {"question": question}, questions


def grouping_fields(record, fields, tie_fields):
    """Attach the separately observed grain to the same interpretation and audit."""
    if SLOT_GRAIN not in tie_fields:
        return record, fields
    return (replace(record, options={**record.options, SLOT_GRAIN: _DATE_OPTIONS}),
            {**fields, SLOT_GRAIN: tie_fields[SLOT_GRAIN]})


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


def _rank_multiplicity(programs, listed) -> str:
    """Explain a consequential choice between ranking observations and ranking values.
    Keep the very same request when the distinction cannot affect the result."""
    from engine.program.names import ENTITY_LINE

    lines = {}
    groups = {}
    for program, (_, rows) in zip(programs[:CHOOSE_K], listed[:CHOOSE_K]):
        if not isinstance(program, Rank) or not isinstance(program.measure, Col):
            continue
        key = (program.measure, program.direction, program.count, program.nth, frozenset(program.where))
        if program.distinct_values:
            groups[key] = answer_key(rows)
        elif (program.entity == ENTITY_LINE and program.shown == (program.measure,)
              and not program.by_size and not program.tie):
            lines[key] = answer_key(rows)
    if any(key in groups and groups[key] != value for key, value in lines.items()):
        return (" When ranking measurements, keep one result per observation, including repeated values. "
                "Rank distinct values only if the question asks for different values or ranks identifiers "
                "of separate entities. Equal measurements on two rows still occupy two places.")
    return ""


def choice_record(catalog: Catalog, question: str, listed: Sequence[tuple[str, Sequence[Sequence]]], active_sheet: str | None = None,
                  programs: Sequence[Program] = ()) -> tuple[dict, dict]:
    """(STATE, questions) of the choice over listed candidates, each (read-as sentence, rows), in decoder order: option
    r00 is the first, at most CHOOSE_K, and none. active_sheet: the client's tab in view (sheet_state). programs: the
    listed candidates' programs, in the same order; a workbook too large to show whole is shown in the columns they read
    (read_tables)."""
    criteria = {f"r{at:02d}": f"{read_as[:READ_AS_CHARS]} -> answer: {preview(rows)}" for at, (read_as, rows) in enumerate(listed[:CHOOSE_K])}
    criteria[NONE] = CHOICE_NONE
    multiplicity = _rank_multiplicity(programs, listed)
    state = sheet_state(catalog, question, active_sheet)
    whole = whole_tables(catalog)
    if whole:
        return {**state, "lines": whole}, {"reading": {"instructions": CHOICE_INSTRUCTION_WHOLE + multiplicity, "criteria": criteria}}
    read = read_tables(catalog, programs[:CHOOSE_K])
    if read:
        return {**state, "lines": read}, {"reading": {"instructions": CHOICE_INSTRUCTION_READ + multiplicity, "criteria": criteria}}
    return state, {"reading": {"instructions": CHOICE_INSTRUCTION + multiplicity, "criteria": criteria}}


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
    cut ``sure``; below it, likely correct)."""
    kind: str
    pick: int | None
    runner_up: int | None
    mass: float | None
    none: float
    alike: int | None = None
    sure: bool = False
    mark: float | None = None
    scores: tuple[float, ...] = ()  # final answer mass at every listing, including duplicates
    adjustments: tuple[tuple[int, CountConflict], ...] = ()  # only conflicts actually applied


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
                  reading: Mapping[str, Mapping[str, float]] | None = None, rests_on: Sequence[float] = (),
                  conflicts: Mapping[int, CountConflict] | None = None, *, required_pick: int | None = None) -> AnswerChoice:
    """Per answer, not per candidate: the API spreads its probability over readings that return the same answer (a right
    answer at ranks 0, 5, 9 and 12 read 0.33, 0.28 and 0.13 on three of them), so a candidate's probability is summed over
    the listed candidates whose answer (answers[i], answer_key) is the same (answer_masses). The likeliest answer, ties to
    the earlier listing, is served unless one verified source constraint requires a particular program. Its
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
    times it, so a near-even reading of the sheet lowers the answer's mass and its mark, and may serve its twin. A competing interpretation can discount a conflicting listing by one independently supported reading margin.
    Keep the original rival mass for the mark so a discount alone cannot make the answer look more certain."""
    from engine.program.mark import mark_features, mark_formula
    probabilities = {key: p * (rests_on[int(key[1:])] if key != NONE and int(key[1:]) < len(rests_on) else 1.0)
                     for key, p in (probabilities or {}).items()}
    none = probabilities.get(NONE, 0.0)
    weighted = probabilities
    applied = []
    if conflicts:
        weighted = probabilities.copy()
        # A disagreement among losing readings should not change an uncontested choice or its mark.
        # Count operands have their own narrower, population-equivalence checks.
        raw_mass, raw_first = answer_masses(probabilities, answers)
        leader = min(raw_mass, key=lambda a: (-raw_mass[a], raw_first[a]), default=None)
        for i, conflict in conflicts.items():
            if conflict.reason != "count" and answers[i] != leader:
                continue
            key = f"r{i:02d}"
            if weighted.get(key, 0) > 0 and probabilities.get(f"r{conflict.alternative:02d}", 0) > 0:
                weighted[key] *= 1 - conflict.margin
                applied.append((i, conflict))
    mass, first = answer_masses(weighted, answers)
    original = raw_mass if applied else mass
    if applied:
        # A local disagreement cannot justify promotion of a third, unrelated answer.
        before = min(original, key=lambda answer: (-original[answer], first[answer]))
        after = min(mass, key=lambda answer: (-mass[answer], first[answer]))
        if before != after and not any(answers[i] == before and answers[c.alternative] == after for i, c in applied):
            weighted, mass = probabilities, original
            applied.clear()
        elif before == after and any(c.reason != "count" for _, c in applied):
            # A disputed reading is not an observed error rate. Without a competing
            # answer that actually wins, keep the calibrated mark on its original
            # inputs. Preserve count-only evidence and its unrelated-winner guard.
            counts = {i: c for i, c in applied if c.reason == "count"}
            return choose_answer(probabilities, answers, lines, reading, (), counts, required_pick=required_pick)
    scores = tuple(mass.get(key, 0.0) for key in answers)
    if not mass:
        return AnswerChoice(ERRED, None, None, None, none, scores=scores)
    ranked = sorted(mass, key=lambda answer: (-mass[answer], first[answer]))
    # A verified binding is an eligibility constraint, not extra model votes.
    # Preserve the raw answer masses and use the strongest competing mass for
    # the usual confidence calculation, even when it exceeds the chosen mass.
    if required_pick is not None and f"r{required_pick:02d}" in probabilities:
        ranked.insert(0, ranked.pop(ranked.index(answers[required_pick])))
    else:
        required_pick = None
    best = ranked[0]
    runner_up = first[ranked[1]] if len(ranked) > 1 else None
    offered = [(answer, lines[at]) for at, answer in enumerate(answers[:CHOOSE_K]) if at < len(lines)]
    worded = {line for answer, line in offered if answer == best}
    alike = next((at for at, (answer, line) in enumerate(offered) if answer != best and line in worded), None)
    formula = mark_formula()
    rival = max((value for answer, value in original.items() if answer != best), default=0.0)
    mark = formula.probability(mark_features(reading, probabilities, mass[best], rival))
    # The fitted mark assumes a leading answer. A physical constraint can
    # select a non-leader, but the disagreement must remain visible.
    if required_pick is not None and mass[best] <= rival:
        mark = min(mark, math.nextafter(formula.flag, -math.inf))
    if mark < formula.erred:
        kind = ERRED
    elif alike is not None or mark < formula.flag:
        kind = WARNED
    else:
        kind = ANSWERED
    served = min((key for key in probabilities if key != NONE and answers[int(key[1:])] == best), key=lambda key: (-weighted[key], int(key[1:])))
    other = alike if alike is not None else runner_up
    return AnswerChoice(kind, required_pick if required_pick is not None else int(served[1:]), other, mass[best], none, alike, kind == ANSWERED and mark >= formula.sure, mark, scores, tuple(applied))


__all__ = ["ORDER_QUESTION", "order_record", "order_scores", "tie_record", "ANSWERED", "CHOOSE_K", "ERRED", "W", "WARNED",
           "AnswerChoice", "ReadingRecord", "answer_key", "answer_masses",
           "choice_record", "choose_answer", "grouping_fields", "convert_choice", "convert_record", "fused_reading", "reading_record", "said_record", "sheet_state",
           "value_set_question", "value_set_scores", "scale_record", "table_scales", "group_records", "group_values"]
