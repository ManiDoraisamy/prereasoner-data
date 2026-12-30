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

import ast
import calendar
import datetime as dt
import hashlib
import itertools
import json
import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
from itertools import combinations, islice, permutations, product
from types import MappingProxyType

from engine.currency_intent import CURRENCY_OTHER, CURRENCY_OWN, CURRENCY_UNSAID
from engine.enrichment.value_types import writes_a_currency_sign
from engine.llm import P_FLOOR, as_one
from engine.numeric import hundredth
from engine.named.names import CLOSED_HEADS, NONE
from engine.named.reader import NamedReading
from engine.program.catalog import KIND_FAMILY, KIND_SAID, KIND_TABLE, SAID, SAID_OF, STATES, Catalog, CatalogTable, tabs_named
from engine.program.decoder import NAMED_LISTED_MOST, NAMED_VALUES_MOST, in_versions_read, table_reach, versions_read
from engine.program.execute import answer_order, sheet_columns
from engine.program.index import WORD, TableIndex, bitmask, index_of, question_words, words_of
from engine.program.language import PERIOD_FIRST, PERIOD_LAST, SECTION, Col, PeriodSpan, Program, columns_of, conditions_of, day_from, keeps_currencies_apart, of_any_table, over_lines, peers_name, period_from_name, tables_of, times_of
from engine.program.names import (SLOT_STATES, STATES_ABOVE, STATES_BELOW, STATES_COUNT, STATES_LEAST, STATES_MOST, STATES_OTHER, STATES_RANGE, STATES_TIME, STATES_VALUE, SLOT_WORDED, SLOT_VALUE, LE, GE, SLOT_SETTLED, SLOT_BOUNDS, EACH_BOUND, BELOW_ZERO, OVER, ANYWHERE, STARTS, ENDS, SLOT_CONTAINS, SLOT_CALC_OP, SLOT_SIZE, STATED_BY_SIZE, BETWEEN, DEVIATION, EVERY_COLUMN, FIRST, GT, LAST, LT, MEDIAN, PERCENT_OP, RUN, SLOT_AGGREGATE, SLOT_COMPARISON, SAID_ABOVE, SAID_BELOW, SLOT_ANSWER_TYPE, SLOT_LISTING, SLOT_MEASURE, SLOT_NAMED, MANY_NAMED, SLOT_NTH, SLOT_NUMBER, SLOT_ORDER, SLOT_PEERS, SLOT_PERIOD, SLOT_PLACES, SLOT_UNIT,
                                  SLOT_ROW_OP, SLOT_SAID, SLOT_SHOWN, coarse_type, contains_parts, coordinate, SLOT_TIE, TIE_DOWN, TIE_UP)
from engine.program.names import EQ, MINUS, PLUS, TIMES
from engine.program.names import NO, SLOT_ABSENT, SLOT_LEFTOVER, SLOT_QUANTIFIER, SLOT_SECTION, SLOT_WHOLE
from engine.program.names import CALC, CHECK, SLOT_FORM
from engine.program.language import TURNED, Across, AverageAcross, CompareFigure, holds_an_average, LineAmount, Measure, PercentOf, RowArithmetic, Size, amount_name, measure_columns, one_over_another, part_of_itself, worked_in_steps, worked_name
from engine.program.names import AMOUNT_GROSS, AMOUNT_LESS, AMOUNT_PLUS, AMOUNT_PROFIT, AMOUNT_SHARE
from engine.program.names import (AVG, COUNT, EITHER_OR, GRAIN_WEEKDAY, KEPT_OVERALL, KEPT_REPEATED, KEPT_SINGLE, LENGTH_CHARACTERS, LENGTH_WORDS, MAX, MIN, PLACE_HELD, SLOT_EITHER, SLOT_GRAIN,
                                  SLOT_DIFFERENT, SLOT_GROUPS, SLOT_LENGTH, SLOT_OWN, SLOT_PLACE, SLOT_AS_WORDS, AS_WORD, SUM)
from engine.program.names import (CHANGE_SHARE, EXTENT_DAYS, GRAIN_MONTH, GRAIN_YEAR, PAIRS_COUNTED, PAIRS_EACH, PAIRS_RANKED, SLOT_CHANGE, SLOT_EXTENT, SLOT_PAIRS,
                                  SLOT_PER)
from engine.program.names import PERCENTILE_LEVELS, RELATION_CORRELATION, SLOT_PERCENTILE, SLOT_RELATION
from engine.program.names import HIGHEST, LOWEST, SLOT_DIRECTION, SLOT_TAKEN
from engine.program.names import PRODUCT_LINES, PRODUCT_WEIGHTED, SLOT_PRODUCT
from engine.program.names import GRAIN_HOUR, HOURS_BEFORE, HOURS_FROM, SLOT_HOUR_BEFORE, SLOT_HOUR_FROM
from engine.program.names import SLOT_SIZED, SLOT_TIME_UNIT, SLOT_TIMED, TIMED_AM, TIMED_NONE, TIMED_PM
from engine.program.names import BOTH_AND, BOTH_WITHOUT, SLOT_BOTH
from engine.program.names import MULTIPLES, SLOT_MULTIPLE
from engine.program.names import DEVIATION_COUNTS, SLOT_DEVIATIONS
from engine.program.names import SLOT_WITHIN, WITHIN_SHARE
from engine.program.names import APART_FIGURE, APART_LINES, APART_RANKED, APART_ROWS, DAY_UNITS, SLOT_APART
from engine.program.names import OWN_DAYS, OWN_FIRST, OWN_LAST, SLOT_OWN_DAY
from engine.program.names import GAP_DIFFERENCE, GAP_RATIO, SLOT_GAP
from engine.program.names import SLOT_TAKEN_BY
from engine.program.names import LIMIT_HALF, LIMITS, SLOT_LIMIT, SLOT_LIMITED
from engine.program.names import COUNT_DISTINCT, ENTITY_PEER, SEVERAL_EACH, SEVERAL_ENDS, SEVERAL_FIGURES, SLOT_ENTITY, SLOT_OF_SEVERAL, SLOT_SEVERAL
from engine.program.language import STATED_SIZES, figures_name
from engine.program.names import SHEET_BLANKS, SHEET_COLUMNS, SLOT_SHEET, SLOT_SORTED
from engine.program.names import PAIR_BY_DAY, PAIR_DIFFER, PAIR_SAME, SLOT_PAIR, SLOT_STATED_SHARE
from engine.program.names import AGG, RATIO
from engine.program.names import LISTED_ONE, LISTED_SEVERAL, SLOT_LISTED
from engine.program.names import SLOT_STANDS, STANDS_EVERY, STANDS_NAMED
from engine.program.names import MARK_WITH, MARK_WITHOUT, SLOT_MARKED
from engine.program.names import ACROSS_OP, COMPARE_OPS, FIGURES_APART, FIGURES_LINES, FIGURES_ONE, FIGURES_PART, SLOT_FIGURES
from engine.program.names import NE, SLOT_CALC_LEFT, SLOT_CELLS, SLOT_FILTER, SLOT_KEY
from engine.program.language import TOGETHER, figures_once, is_an_amount, one_by_one, read_again, worked_from
from engine.program.names import CELL_TEXTS, SLOT_ASKED_UNIT, SLOT_HELD_UNIT, SLOT_IN_UNIT
from engine.program.output import ordinal
from engine.program.scoring import Reading, as_merged
from engine.program.names import SLOT_RATE_PER
from engine.program.semantics import band_labels, bands_name, bands_named, cell_text, digits_stated, fold, number_text, times_stated, times_written, written_whole
from engine.program.language import Between, Calc, Compare, CompareColumns, Condition, Contains, Either, Equals, InHours, InPeriod, IsBlank, NotEquals, OneOf, Rank, among_name, each_coordinate, group_gap, order_name, whole_coordinates
from engine.program.quantities import KINDS_SAID, OPTIONS, SECONDS, TEMPERATURE, options_of
from engine.program.words import YEARS_FROM, WRITTEN_YEAR, WrittenNumber, WrittenNumbers, ranges_read, written_days
from engine.program.names import BREAKDOWN, SLOT_STEP, STEP_FALLS, STEP_RISES
from engine.program.names import A_DATE, A_LIST, A_NAME, A_NUMBER, EACH_GRAINS, SLOT_BLANK, SLOT_ORDERED, SLOT_SEVERAL_KEPT, SLOT_SPLIT
from engine.program.names import GRAIN_HALF, GRAIN_QUARTER, GRAIN_WEEK, GRAIN_WEEKEND, GRAIN_WIDTH, GRAIN_YEARS, SLOT_AMONG, SLOT_BANDS, SLOT_SHARED, slot_of
from engine.program.names import GRAIN_CALENDAR_MONTH, SLOT_DAY_PART
from engine.sheet.arranged import BY_CELL, BY_COLUMN, BY_GROUP, BY_HEADINGS, BY_ITEM, BY_LINES, BY_PAIR, EARLIEST, LATEST, Steps, may_step
from engine.sheet.compiler import blank_lines, key_values, last_labels, lone_labels, stamps_in, times_in
from engine.sheet.lists import LINE, NUMBERS, numbers_apart, split_items, unsettled_mark
from engine.sheet.currencies import written_in_several
from engine.sheet.full_names import name_parts, paired
from engine.sheet.model import Cell, Column, Line, Table
from engine.sheet.values import unsettled_suffixes
from engine.sheet.patterns import far_above, label_patterns
from engine.sheet.peers import peer_candidates, says_something
from engine.sheet.split_amounts import headers_of, split_columns
from engine.sheet.tied import first_figure, names_of_line, tied_lines
from engine.sheet.values import DAY_SECONDS, HOUR_SECONDS, clock_seconds, parse_number, time_written, without_marks
from engine.sheet.model import TimesRead
from engine.sheet.names import F_PERCENT, IN_HOURS, IN_MINUTES, OF_DAY
from engine.sheet.families import one_schema
from engine.sheet.names import AXIS_PERIOD, AXIS_SEQUENCE, MIXED, P_DAY, P_MONTH, P_QUARTER, P_RANGE, P_WEEKDAY, P_YEAR, RECORD, ROW_TOTAL, TAB_NAME, V_DATE, V_ERROR, V_MARKER, V_NUMBER, V_PERIOD, V_TEXT
from engine.sheet.model import SheetModel
from engine.sheet.values import COMMA, COMMA_PAIR, CURRENCY_CODES, LED_POINT, POINT, POINT_THREE, POINTED, SPACED, decimal_mark, written_digits
from engine.sql_ast import MONTH_NAMES

W = 2.0                    # an API probability's weight on the decoder's reading
CHOOSE_K = 50              # candidates the choice offers
SCORE_DIGITS = 4
ANSWERED, WARNED, ERRED = "answered", "warned", "erred"

# ------------------------------------------------------------------------------------------- the sheet's description
EXAMPLES, CELL_CHARS, MAX_COLUMNS = 3, 30, 60
TITLE_CHARS = 160          # a table's title in the scale call, its unit with it ("Fiscal Years 2020 to 2024 ($000)"), clipped
FAMILY_TABS_LISTED = 12
TOTAL_OF_LISTED = 8        # the columns a total's column adds up that a laid-out sheet names, of more the first and the last
# The one rule for which of a workbook's tabs a question asks about: the reading and the choice are told it (sheet_state),
# and the retry (engine/retry.py SYSTEM). Until 2026-12-25 it spoke of a question that names no tab alone, so one that
# writes a column of another tab was answered from a column of like meaning on the open one: "What is the total amount?"
# with Orders open added up its Revenue, and the only Amount stands on Q1/Q2.
TAB_IN_VIEW_CONVENTION = ("A question asks about the tab it names, or the only tab that has the column it names (a word for "
                          "the calculation, as total, average or count, names no column). Any other question that tables "
                          "on several tabs could answer alike asks about the tab in view.")


def _in_cents(amount: float) -> str:
    """An amount of money as money is written, to the cent; one below a cent by its first two figures."""
    return f"{amount:.2f}" if abs(amount) >= 0.01 or not amount else f"{amount:.2g}"


def _as_told(table, position: int, times: frozenset[Col], cells: Sequence[str | None], in_cents: bool = False) -> Sequence[str | None]:
    """The cells of a table's column as a record shows them: ``cells``, or, in a column of ``times``, each day with the
    time of day the cell writes after it (CatalogTable.timed); a cell that holds no day ("n/a") as it stands in ``cells``.
    An amount read at the exchange rate of the day the question is asked on is told as an example of its column by what it
    is ("180 USD in GBP", CatalogTable.told), which no day changes, and where the lines are shown one by one to the cent
    (``in_cents``), as the choice shows the answers' figures it weighs against them (preview). "total amount for all
    European countries in GBP" was the one total on 29 of 30 days and a figure for each country on 29 December 2026, by
    nothing but the further digits of that day's rates; to the cent it is the one total on all thirty. Of 28 questions over
    sheets with such amounts asked on four days, 99 of 112 answers were very likely correct so, 100 with every digit shown,
    84 with the lines told by what they are where the question is read and to the cent for the choice alone, and 3 of 28 a
    day told so throughout: the figures are what a reading is checked against (2026-12-30)."""
    if position in table.told:
        return [None if amount is None else _in_cents(amount) for amount in table.numbers[position]] if in_cents else table.told[position]
    if Col(table.id, position) not in times:
        return cells
    return [cell if moment is None else moment for moment, cell in zip(table.timed(position), cells)]


def sheet_state(catalog: Catalog, question: str, active_sheet: str | None = None, times: frozenset[Col] = frozenset()) -> dict:
    """STATE of both records: the question and each table's tab, line count and columns (id, header, kind, three example
    cells). A family table is named by all the tabs it merges, as the engine's read-as names it. A workbook whose data
    tables sit on two tabs or more also names the tab in view (the client's active sheet when it is one of them, else the
    tab of the first data table) and which tab a question asks about (TAB_IN_VIEW_CONVENTION); a workbook on one tab
    is described without them. The request carries the tab in view (engine/prepared.py RequestDatabase.active_sheet).
    times: the columns of days whose examples show their times (_as_told). Of a table laid out anew a column that is a
    total of others says which (Layout.totals): beside "Lee" and "Moe" a column "Kim" was one more unit, and "the total
    headcount" Kim, Lee and Moe together, 40 for 20, held 0.87 likely (the review of 2026-12-28)."""
    tables = []
    for table in catalog.tables:
        columns = []
        totals = {} if table.layout is None else table.layout.totals
        header_at = {column.col: column.name for column in table.columns} if totals else {}
        for position, column in enumerate(table.columns[:MAX_COLUMNS]):
            seen: list[str] = []
            for text in _as_told(table, position, times, table.texts[position]):
                if text and text not in seen:
                    seen.append(text[:CELL_CHARS])
                if len(seen) >= EXAMPLES:
                    break
            columns.append({"id": f"{table.id}.{position}", "header": column.name, "kind": getattr(column, "kind", ""), "examples": seen})
            if getattr(column, "col", -1) in totals:
                added = [header_at[col] for col in totals[column.col] if col in header_at]
                columns[-1]["total of"] = [*added[:TOTAL_OF_LISTED - 1], f"… {len(added) - TOTAL_OF_LISTED} more …", added[-1]] if len(added) > TOTAL_OF_LISTED else added or "other columns"
        entry = {"table": table.id, "tab": table.tab, "lines": len(table.lines), "columns": columns}
        if table.merges_tabs:
            entry["tab"] = table.sheet_name
            entry["merges tabs"] = list(table.sheets[:FAMILY_TABS_LISTED])
        tables.append(entry)
    state = {"question": question, "workbook": tables}
    in_view = tab_in_view(catalog, active_sheet)
    return {**state, "tab in view": in_view, "convention": TAB_IN_VIEW_CONVENTION} if in_view else state


def _data_tabs(catalog: Catalog) -> list[str]:
    """The tabs the workbook's data tables sit on, in their order."""
    return list(dict.fromkeys(line.tab for table in catalog.tables if table.kind in (KIND_TABLE, KIND_FAMILY) for line in table.lines))


def tab_in_view(catalog: Catalog, active_sheet: str | None) -> str | None:
    """The tab a question that names none asks about, on a workbook whose data tables sit on two tabs or more."""
    tabs = _data_tabs(catalog)
    if len(tabs) < 2:
        return None
    return active_sheet if active_sheet in tabs else tabs[0]


# A question may name the sheet it reads by a period: "total amount of the April invoices", of a workbook with a sheet a
# month. The calls that see the question alone read April in it as well, and the total left out the invoices of the April
# sheet issued in March, with no warning (made-up workbooks, 2026-12-26). Told the names of the sheets and this rule, they
# read no period in such a question, and still the one it states besides: "how many January invoices were paid in February".
SHEETS_HELD = "sheets of the workbook"
SHEETS_TOLD = "what a sheet's name says"      # the rule's name in STATE
SHEETS_RULE = ("Where words of the question say which of these sheets it reads ('the May orders' or 'in May, how many orders were late' of a sheet May), they state no period. "
               "The time a question says something was done, paid, due or sent in is a period it states, whether or not a sheet has the same name.")


def sheets_told(catalog: Catalog) -> dict:
    """What the kinds list's calls of the question alone are told of a workbook whose data tables sit on two tabs or more: the
    sheets' names, and that the words which name one state no period. Empty for any other, whose calls stand as they were."""
    tabs = _data_tabs(catalog)
    return {SHEETS_HELD: tabs, SHEETS_TOLD: SHEETS_RULE} if len(tabs) > 1 else {}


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
COLUMN_SLOTS = ("measure", "key", "shown", "filter")     # the slots that offer columns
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
OPTIONS_MOST = 80          # options of every slot but the value slot; what it has no room for is asked beside it (_further_questions)
VALUE_OPTIONS_MOST = 160
WRITTEN_VALUES_MOST = 24   # and as many more of the values past those that hold the question's own words (_written_values)
OFFERED_SCORE = -50.0      # an option the stock reading did not score sorts after every one it did
SIZE_STEP = 0.01           # per distinct text of its column (per place, for a line), an offered value sorts this much later
VALUES_PER_COLUMN = 20     # the stock reading's values kept per column, best first
EXPAND_VALUES = 30         # every distinct text of a column holding at most this many is offered as a value
FILTER_SCORE_BOUND = 40.0
LINES_PER_TABLE = 60


def _clipped(text: str) -> str:
    return text if len(text) <= OPTION_CHARS else text[:OPTION_CHARS] + "..."


def _describe(slot: str, rest: str, columns: Mapping[str, dict], alike: Sequence[str] = ()) -> str:
    """How an option reads: a column by id and header, a value by its column's header and its text, a line or section by
    its label and table. Every column of the workbook is named, past the MAX_COLUMNS of a wide table that STATE lists
    too: an option "column t0.122" said nothing, and the API read "air carrier fatalities" as the one air safety
    fatalities column it could see (2026-11-29). alike: what else the option stands for (_further_questions)."""
    if slot in COLUMN_SLOTS:
        column = columns.get(rest)
        if column and "section" in column:
            return column["section"]
        named = ", ".join((rest, *alike))
        return f"column {named}: {column['header']}" if column else f"column {named}"
    if slot == "value" and "=" in rest:
        target, value = rest.split("=", 1)
        column = columns.get(target)
        return f"{column['header'] if column else target} = {_clipped(value)!r}"
    if slot in {"line", "section"} and "=" in rest:
        table, label = rest.split("=", 1)
        return f"{slot} {_clipped(label)!r} on {', '.join((table, *(one.split('=', 1)[0] for one in alike)))}"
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
            if position in table.told:     # an amount at the day's exchange rate: no question names one by its figure
                continue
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


def _written_values(question: str, offered: list[str], left: list[str], catalog: Catalog) -> list[str]:
    """Of the values past the value slot's options, those the question names: its words tell more than half of what the
    value's own words tell (a word tells as much as the fewer of its column's values hold it). The most telling first, at
    most WRITTEN_VALUES_MOST. The options are the stock reading's best, by meaning, and a short code is near every
    question: over eight linked tabs "in process", "ben" and "na", each once a tab a key copies it to, took all 160 of
    "how many Jaguar XK 120s have been ordered in total", and "1949 Jaguar XK 120" was the 436th. Offered no such
    product, the API named one by its code: S12_1666, a bus (the generated sweep, 2026-12-25). A value offered in one
    spelling is not offered again in another ("nancy", and "Nancy" past the options), and one that shares its lesser
    words with the question is not named by it: "the mayflower" for "the", "2004-02-02" for 2004, a note of forty words
    for "ordered"."""
    def alike(rest: str) -> str:
        column, _, value = rest.partition("=")
        return f"{column}={fold(value)}"
    asked = set(question_words(question))
    asked |= {word[:-1] for word in asked if len(word) > 3 and word.endswith("s")}     # "120s", "Jaguars"
    held_already = {alike(rest) for rest in offered}
    ranked: dict[str, tuple[float, int, str]] = {}
    for at, rest in enumerate(left):
        column, _, value = rest.partition("=")
        table_id, _, position = column.rpartition(".")
        words, one = set(words_of(value)), alike(rest)
        held = asked & words
        if not any(len(word) > 2 for word in held) or one in held_already or not position.isdigit():
            continue
        if one in ranked:
            if value != fold(value):          # the sheet's own spelling words the option
                ranked[one] = (*ranked[one][:2], rest)
            continue
        index = index_of(catalog.table(table_id))
        distinct = max(2, len(index.value_lines.get(int(position), ())))
        tells = {word: math.log(distinct / min(distinct, max(1, sum(owner == int(position) for owner, _text in index.value_words.get(word, ())))))
                 for word in words}
        told = sum(tells[word] for word in held)
        if 2 * told > sum(tells.values()):
            ranked[one] = (-told, at, rest)
    return [rest for _told, _at, rest in sorted(ranked.values())[:WRITTEN_VALUES_MOST]]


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


@dataclass(frozen=True)
class FurtherQuestion:
    """A question of the options a slot's own question has no room for: its name, the slot, what it asks and offers, and
    the coordinates each option stands for."""
    name: str
    slot: str
    asked: dict
    names: dict[str, tuple[str, ...]]


def _further_questions(slot: str, left: Sequence[str], columns: Mapping[str, dict], merged: Mapping[str, str]) -> list[FurtherQuestion]:
    """A slot's question again, of the options past OPTIONS_MOST (``left``, likeliest first), as many as one takes in each,
    sent beside the reading call. A workbook can hold a thousand columns: of the 1,078 of a utilization report the
    facility administrator's came 174th by its likeness to "who was reported as the facility administrator" and the
    facility's name 257th to "which three healthcare facilities"; neither was offered, and both questions were answered
    wrongly (fresh dev, 2026-12-28). A column, or a line of one label, of a table that merges tabs and of those tabs'
    own tables (``merged``: {the table of a tab: the one it is merged into}) is one option, which stands for each."""
    alike: dict[tuple, list[str]] = {}
    for rest in left:
        table, _, part = rest.partition("." if slot in COLUMN_SLOTS else "=")
        told = columns.get(rest, {}).get("header") if slot in COLUMN_SLOTS else part     # one column of a table by each header
        alike.setdefault((merged.get(table, table), told) if told else (rest,), []).append(rest)
    groups, out = list(alike.values()), []
    for at in range(0, len(groups), SAID_OPTIONS_MOST):
        offered = {f"o{place:02d}": group for place, group in enumerate(groups[at:at + SAID_OPTIONS_MOST])}
        criteria = {option: _describe(slot, first, columns, rest) for option, (first, *rest) in offered.items()}
        out.append(FurtherQuestion(f"{slot}_{len(out) + 1}", slot, {"instructions": READ_FIELDS[slot], "criteria": {**criteria, NONE: "none of these"}},
                                   {option: tuple(coordinate(slot, rest) for rest in group) for option, group in offered.items()}))
    return out


def with_further_options(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], further: Mapping[str, Mapping[str, float]]) -> tuple[ReadingRecord, dict]:
    """The reading record and its answers with the options its questions had no room for among theirs (``further``: the
    answers to record.further), as one question over all of them would say: each option as likely against none as its own
    question holds it, none as likely as the first holds it."""
    questions, options, said = dict(record.questions), dict(record.options), dict(fields)
    for slot in dict.fromkeys(one.slot for one in record.further):
        held = fields.get(slot) or {}
        if NONE not in held:
            continue
        asked = [(one, {option: answers.get(option, 0.0) for option in (*one.names, NONE)}) for one in record.further if one.slot == slot and (answers := further.get(one.name))]
        shares, others = as_one(held, [answers for _one, answers in asked])
        names, criteria = dict(options[slot]), dict(questions[slot]["criteria"])
        for (one, _answers), shared in zip(asked, others):
            for option, share in shared.items():
                for name in one.names[option]:
                    place = f"o{len(names):02d}"
                    names[place], criteria[place], shares[place] = name, one.asked["criteria"][option], share
        questions[slot], options[slot], said[slot] = {**questions[slot], "criteria": criteria}, names, shares
    return replace(record, questions=questions, options=options, further=()), said


# ------------------------------------------------------------------------------------------------ the numbers call
# What a writing means that says more than one number: "1.000" is a thousand in German and one to three decimals in English,
# "12,5" a decimal or two numbers, "1 500" one number or two. The digits cannot say; the question's language and what it asks
# can: of 63 such writings in 16 languages the API read 62 right (2026-12-25), and until then every one was read as English
# writes it.
TENS_QUESTION = ("The question writes '{text}', with no century. What does it name there? Of ten years of the calendar it names the latest such ten, unless the question itself speaks "
                 "of an older time.")
NUMBERS_QUESTION = ('The question writes "{text}". Which number does it write there, going by the language the question is written in, by what it asks and compares, and by how the sheet writes its own '
                    "numbers where they are shown?")


@dataclass(frozen=True)
class NumbersRecord:
    """The numbers call's record: STATE, its questions, and what each asks and offers ({question: (the number as the question
    writes it, {option: its plain digits})})."""
    state: dict
    questions: dict
    readings: dict


def numbers_record(question: str, written: WrittenNumbers, catalog: Catalog) -> NumbersRecord | None:
    """The numbers call: which number the question writes, for each of its writings that say more than one
    (words.WrittenNumbers), over the question alone and, where the sheet's own cells write a comma before their decimals,
    some of those; None where every writing says one number, as an English question's do. A number written as English
    groups it ("1,000") is that number, and is asked only where something shows that it may be another: the sheet's
    cells write the comma so, another number of the question is asked or reads so, or the number lies beyond every
    figure of the workbook and read another way does not ("1,025" over densities, "101,102" over orders 1 to 500). Of two
    digits that may begin ten years ("the 80s") it asks what they name, beside the sheets."""
    counted = [number for number in written.numbers if not number.tens]
    shown = catalog.comma_numbers if counted else ()
    other = bool(shown) or any(not number.thousands and (len(number.readings) > 1 or decimal_mark(number.text) == COMMA) for number in counted)
    asked = {number.text: number for number in written.numbers if len(number.readings) > 1 and (not number.thousands or other or _beyond(number, catalog))}
    if not asked:
        return None
    questions, readings = {}, {}
    for at, (text, number) in enumerate(asked.items()):
        options = {f"n{place:02d}": reading for place, reading in enumerate(number.readings)}
        questions[f"number_{at}"] = {"instructions": (TENS_QUESTION if number.tens else NUMBERS_QUESTION).format(text=text), "criteria": {option: told for option, (told, _plain) in options.items()}}
        readings[f"number_{at}"] = (text, {option: plain for option, (_told, plain) in options.items()})
    state = sheet_state(catalog, question) if any(number.tens for number in asked.values()) else {"question": question}
    return NumbersRecord({**state, **({"numbers in the sheet": list(shown)} if shown else {})}, questions, readings)


def _beyond(number: WrittenNumber, catalog: Catalog) -> bool:
    """Whether a number, as English groups it, lies beyond every figure of the workbook, and read another way does not."""
    whole, *others = (max(float(part.replace(",", "")) for part in plain.split(", ")) for _told, plain in number.readings)
    return min(others) <= max((index_of(table).largest for table in catalog.tables), default=0.0) < whole


def numbers_said(record: NumbersRecord, fields: Mapping[str, Mapping[str, float]]) -> dict[str, str]:
    """{a number as the question writes it: its plain digits}, by the option the API holds likeliest of each."""
    return {text: options[max(sorted(options), key=lambda option: probabilities.get(option, 0.0))]
            for field, (text, options) in record.readings.items() if (probabilities := fields.get(field))}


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
# The days a question writes without a year, asked in the written call: a question's two days share one choice, and read
# with the wording above each fell below none ("total sales from March 9 to June 2": 0.27 and 0.27 against 0.42, so the
# sales of those two days alone were added up; made-up sheets, 2026-12-25). In digits alone too ("between 3/5 and 6/15"),
# both ways round where neither the question nor the sheets tell the order.
DAYS_NAMED_QUESTION = ("Which days of the calendar does the question name, each by its day and month, with or without a year (July 10; the 4th of August; "
                       "4 Aug 2026; 3/5; between May 3 and May 20 names two)? none if it names no day: a number it states is then a count, an amount or a "
                       "place, and a month it names stands for the whole month.")
DAY_IN_DIGITS = re.compile(r"(?<![\d.,/:-])(\d{1,2})(?:/(\d{1,2})(?![\d/:-]|[.,]\d)|\.(\d{1,2})\.(?!\d))")
DAY_SHARE = 0.1     # a day the question names holds at least this much of the one choice,
DAYS_SHARED = 4     # shared among so many; of a longer list each holds as much less as the list is longer
DATE_RELATION_QUESTION = ("How does the question restrict a date to the day or month it names? on = on that day or within that month; "
                          "before = earlier, the named one not included; until = up to it, the named one included; from = from it on, the "
                          "named one included; after = later, the named one not included; between = from the first named to the second, "
                          "both included. none if it restricts no date that way.")
DATE_RELATIONS = ("on", "before", "until", "from", "after", "between")
DAY_NUMBERS_MOST = 20      # "on March 2, 5, 9, 11, 16, 20 and 23" was read of its four lowest numbers alone (made-up orders, 2026-12-27)
DAY_OPTIONS_MOST = 240     # a question takes 255 options at most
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
# Options in symbols only; the first four read the operators over a line's two columns (RowArithmetic), the three
# formulas over 100 the engine's percent operator (PercentOf). Peers added across have an operator of their own, which
# no question asks (names.ACROSS_OP).
ROW_FORMULAS = ("a × b", "a − b", "a + b", "a ÷ b", "a × b ÷ 100", "a − a × b ÷ 100", "a + a × b ÷ 100")
PERCENT_FORMULAS = ROW_FORMULAS[4:]
FORMULA_KEYS = {formula: f"o{at:02d}" for at, formula in enumerate(ROW_FORMULAS)}
FORMULA_OPS = dict(zip((FORMULA_KEYS[formula] for formula in ROW_FORMULAS[:4]), (TIMES, MINUS, PLUS, OVER)))
VALUE_SET_QUESTION = ("Which cell values does the question keep, count or compare the lines by? Choose the option that holds "
                      "every value the question names among these and no other. none if it names none of them.")
VALUE_SET_FLOOR = 0.005
RANKED_LISTED_MOST = 24    # the longest list offered of the likeliest values; one the question writes out may be longer (NAMED_LISTED_MOST)
WRITTEN_LISTED_LEAST = 3   # so many values of one column written out in the question are a list (_written_lists), at most WRITTEN_LISTS_MOST of them
WRITTEN_LISTS_MOST = 4
BESIDE_LISTED_MOST = 3     # and each is offered beside so many of the likeliest values of other columns
LISTED_SHARE = 0.25        # a value past the sixth is one of a longer list the question names where it is read at this much of the sixth's probability or more


def _days_in_digits(question: str, day_first: bool | None) -> list[tuple[int, int]]:
    """The (month, day) pairs the question's days written in digits without a year can be: "3/5" is March 5 or May 3, "5.3."
    March 5. Their order is the one a number above twelve tells, else the sheets' own (``day_first``), else either."""
    pairs = [(int(first), int(slashed or dotted), bool(dotted)) for first, slashed, dotted in DAY_IN_DIGITS.findall(question)]
    told = any(first > 12 for first, _, _ in pairs), any(second > 12 for _, second, _ in pairs)
    day_first = told[0] if told[0] != told[1] else day_first
    out = []
    for first, second, dotted in pairs:
        ways = [(second, first)] if dotted or day_first else [(first, second)] if day_first is not None else [(first, second), (second, first)]
        out.extend((month, day) for month, day in ways if 1 <= month <= 12 and 1 <= day <= 31)
    return list(dict.fromkeys(out))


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


def sheet_years(catalog: Catalog) -> tuple[str, ...]:
    """The years a month or a day the question writes without one can be of: each year that is the one year of some date
    column's days, the latest SHEET_YEARS_MOST, after the twelve months that are some column's over the new year
    (TableIndex.calendars). "How many orders were placed before april" counted April's 2 for 6, since
    how a question restricts a date was asked only of a question that writes a year; a column of birth dates beside it
    lies in many years and gives none."""
    return tuple(sorted(set().union(*(index_of(table).calendars for table in catalog.tables)), key=lambda held: (len(held) == 4, held))[-SHEET_YEARS_MOST:])


def months_of(year: str) -> dict[int, str]:
    """Each month as it stands in a year ("2024"), or in the twelve months from the one named on ("2023-09": September is
    2023-09, April 2024-04), in their order."""
    first = int(year[5:] or 1)
    return {month: f"{int(year[:4]) + (month < first):04d}-{month:02d}" for month in (*range(first, 13), *range(1, first))}


SHEET_YEARS_MOST = 3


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

    def ranged(first: str | None, last: str | None, words: str) -> None:
        if first is not None and last is not None:     # no day stands before the calendar's first, or after its last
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
        ranged(PERIOD_FIRST, day_from(f"{year}-01-01", -1), f"before {year}, {year} not included")
        ranged(PERIOD_FIRST, f"{year}-12-31", f"up to {year}, {year} included")
        ranged(f"{year}-01-01", PERIOD_LAST, f"from {year} on, {year} included")
        ranged(day_from(f"{year}-12-31", 1), PERIOD_LAST, f"after {year}, {year} not included")
        if year in decades:     # "the 1970s" names the ten years 1970 begins; "the 1800s" maybe the hundred 1800 begins
            ranged(f"{year}-01-01", f"{y + 9:04d}-12-31", f"the ten years {year} to {y + 9}, both included")
            if y % 100 == 0:
                ranged(f"{year}-01-01", f"{y + 99:04d}-12-31", f"the hundred years {year} to {y + 99}, both included")
    if len(years) == 2:
        ranged(f"{years[0]}-01-01", f"{years[1]}-12-31", f"{years[0]} to {years[1]}, both included")
    for day in days:
        ranged(PERIOD_FIRST, day_from(day, -1), f"before {day}, that day not included")
        ranged(PERIOD_FIRST, day, f"up to {day}, that day included")
        ranged(day, PERIOD_LAST, f"from {day} on, that day included")
        ranged(day_from(day, 1), PERIOD_LAST, f"after {day}, that day not included")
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
    near = []
    if asked is not None and not years and not _stated_periods(scores, P_DAY):     # every month of as many of the numbers as the question's options hold
        near = next((days for most in range(len(numbers), 0, -1) if len(days := asked.days_of(numbers[:most])) <= DAY_OPTIONS_MOST), [])
    named = bool(years) or (asked is not None and bool(asked.months()) and not _stated_periods(scores, P_DAY))
    if named and not (numbers and (years or near)) and "stated_period" in questions:
        questions["date_relation"] = {"instructions": DATE_RELATION_QUESTION, "criteria": {**{r: r for r in DATE_RELATIONS}, NONE: "no date is restricted that way"}}
    if not numbers or not (years or near):
        return {}
    days = list(near)
    for year in years:
        for month in range(1, 13):
            for day in numbers[:DAY_OPTIONS_MOST // (12 * len(years))]:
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


def asked_on_record(question: str, catalog: Catalog, layouts: Iterable[Catalog] = ()) -> tuple[dict, dict, dict[str, str]]:
    """The asked-on call: which of the days the question writes in digits is the day it is asked on, which days it names
    by where they stand from that one (with the number of units it counts and the day of the week it says), and which
    side of them it keeps, over the question alone: (STATE, questions, {option: ISO day}), all empty where it writes no
    day or the workbook holds no column of days or years, as it lies or in any of its ``layouts`` (the catalogs of its
    tables laid out anew, read only of such a question: a day a column, "How many guests stayed last month? Today is
    Tuesday, 2024-03-19." asks of its headings), so no other question's calls change. Asked before the reading,
    which it decides: a day that only says when the question is asked is no date its rows are kept by
    (words.without_day), and "last month" is a month of one year. Until 2026-12-26 such a question was offered that month
    of any year alone, and "How many orders came in last month? Today is Saturday, 2026-12-26." counted the November of
    the year before too, marked likely correct; "this week" was read as two of the days its lines hold, or as the lines
    from one of them on."""
    days = sorted({day for day, _start, _end in written_days(question)})[:DAYS_ASKED_MOST]
    if not days or not any(_has_days(held) or any(index_of(table).year_columns for table in held.tables) for held in itertools.chain((catalog,), layouts)):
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


def _beside(span: PeriodSpan, relation: str) -> PeriodSpan | None:
    """Every day before a named period, up to its end, from its first day on or after it (a relation of DATE_RELATIONS):
    the range between that side of it and the calendar's own end. None where no day stands there."""
    end = span.end or span.start
    first, last = {"before": (PERIOD_FIRST, day_from(span.start, -1)), "until": (PERIOD_FIRST, end),
                   "from": (span.start, PERIOD_LAST), "after": (day_from(end, 1), PERIOD_LAST)}[relation]
    return None if first is None or last is None else PeriodSpan(P_RANGE, first, last)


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
    if side not in (SO_FAR, REMAINING):
        return _beside(span, side)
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
    reading = replace(named.reading, scores=out)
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
    """Whether a line's figure is computed from two of its columns, and by which formula (row_formula_scores reads the
    answer). Returns the option keys of the three formulas over 100 (a rate's percent of a measure, the engine's
    PERCENT_OP)."""
    criteria = {key: formula for formula, key in FORMULA_KEYS.items()}
    criteria[NONE] = "none"
    questions["row_formula"] = {"instructions": ROW_FORMULA_QUESTION, "criteria": criteria}
    return tuple(FORMULA_KEYS[formula] for formula in PERCENT_FORMULAS)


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
    year: str = ""      # the year a month or a day written without one is read in (written_record)
    lists: tuple[tuple[tuple[str, tuple[str, ...]], ...], ...] = ()     # the lists of values the question writes out (_written_lists)
    further: tuple[FurtherQuestion, ...] = ()     # the questions of what its own have no room for, asked in a request beside it (_further_questions)


def reading_record(question: str, named: NamedReading, catalog: Catalog, active_sheet: str | None = None, asked: AskedOn | None = None, told: Mapping[str, str] | None = None) -> ReadingRecord:
    """The reading record of a question over the stock reading (engine/program/stock.py): one question per slot with two
    options or more, the stock reading's best first (at most OPTIONS_MOST; VALUE_OPTIONS_MOST for the value slot), then the
    added questions. Options are keyed o00, o01, ... in that order. active_sheet: the client's tab in view (sheet_state).
    asked: the day the question is asked on and the periods it counts from it (asked_on), where it writes one.
    told: what STATE says besides, on a sheet laid out anew, of how the question was read (changes_told).
    A small workbook is shown whole, line by line (whole_tables), as the choice is shown it."""
    state = {**sheet_state(catalog, question, active_sheet), **(told or {})}
    whole = whole_tables(catalog)
    if whole:
        state = {**state, "lines": whole}
    # every column by its header, the ones STATE leaves out of a wide table (MAX_COLUMNS) too: an option names its column
    columns = {**{f"{table.id}.{position}": {"header": column.name} for table in catalog.tables for position, column in enumerate(table.columns)},
               **{c["id"]: c for t in state["workbook"] for c in t["columns"]}, **_section_columns(catalog)}
    questions: dict[str, dict] = {}
    options: dict[str, dict[str, str]] = {}
    further: list[FurtherQuestion] = []
    merged = {table.id: family.id for family in reversed(catalog.tables) if family.merges_tabs for table in catalog.tables if not table.merges_tabs and table.tab in family.sheets}
    for slot, scored in sorted(_slot_options(named, catalog).items()):
        ids = sorted(scored, key=lambda rest: (-scored[rest], rest))
        if slot == "value":
            ids = ids[:VALUE_OPTIONS_MOST] + _written_values(question, ids[:VALUE_OPTIONS_MOST], ids[VALUE_OPTIONS_MOST:], catalog)
        elif slot in WITH_NONE:
            further += _further_questions(slot, ids[OPTIONS_MOST:], columns, merged)
        ids = ids if slot == "value" else ids[:OPTIONS_MOST]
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
    periods = stated_period_question(questions, scores, catalog, named.reading.plain, asked)
    days = written_day_questions(questions, named.reading.plain, scores, catalog, asked)
    years = stated_year_question(questions, scores, catalog)
    counted = value_count_question(questions, options)
    percent = row_formula_question(questions)
    return ReadingRecord(state, questions, options, numbers, periods, days, years, counted, percent, lists=_written_lists(question, catalog, columns), further=tuple(further))


WRITTEN_RELATION_QUESTION = ("How does the question restrict a date to the day or month it names? on = on that day or within that month; "
                            "before = earlier, the named one not included; until = up to it, the named one included (until, through, by "
                            "the end of); from = from it on, the named one included (since, from, starting in); after = later, the named "
                            "one not included; between = from the first named to the second, both included. none if it restricts no date "
                            "that way. A number the question compares an amount or a count with is no date.")
PERIOD_COUNT_QUESTION = ("How many different months or quarters does the question name, to keep the lines of each or to set one "
                         "against another (march and may are 2)? none if it names no month and no quarter.")
WRITTEN_BLANK_QUESTION = ("Does the question keep rows by whether a column has anything in it, without naming a value? filled = rows "
                         "where the column has something (used a code, has a note, assigned, with a date), or an amount above zero; blank = "
                         "rows where it has nothing, an empty cell or an amount of zero (missing, without, unassigned, no date, none at "
                         "all). none if it names the values it keeps or keeps every row.")
WRITTEN_MAGNITUDE_QUESTION = (
    "Which magnitude does the question write an amount in, as a word or a letter (hundred, thousand, k, million, M, billion, bn, trillion; in "
    "any language)? The word stands after digits (40k, 2 million), after a number word (ten thousand, half a million) or alone, meaning one of "
    "it (a hundred, a thousand, over a million). none if the question writes its amounts in digits alone, states no amount, or the word is part "
    "of a name or of a text it looks for.")
WRITTEN_MAGNITUDES = {"g02": "hundreds: the number times 100 (a hundred, two hundred)", "g03": "thousands: the number times 1,000 (a thousand, ten thousand, 40k)",
                      "g04": "ten thousands: the number times 10,000 (3万)",
                      "g05": "hundreds of thousands: the number times 100,000 (a hundred thousand, 2 lakh)",
                      "g06": "millions: the number times 1,000,000", "g07": "ten millions: the number times 10,000,000 (3 crore)",
                      "g08": "hundreds of millions: the number times 100,000,000 (3億)", "g09": "billions: the number times 1,000,000,000",
                      "g12": "trillions: the number times 1,000,000,000,000"}
MAGNITUDE_ALONE_QUESTION = (
    "Does a magnitude word of the question (hundred, thousand, million, billion, trillion; in any language) stand with no number before it, so "
    "that it means one of it (a hundred, over a thousand, a million)? alone = one does, whatever else the question writes (between half a "
    "million and a million; the top 3 with over a million). none if each such word follows its number (2 million, ten thousand, half a million, "
    "40k), or the question writes no such word for an amount.")
MAGNITUDE_FLOOR = 0.1     # a question can write two magnitudes ("400k to 1 million"): each held likelier than none and at least this
EACH_MAGNITUDE_QUESTION = (
    "Which magnitude does the question write its number {number} in (written in digits or as a word: 0.5 is half, 2 is two): a word or a letter after "
    "that number (thousand, k, million, M, billion, bn, trillion; in any language), or one written after another end of the same range that both ends "
    "share (between 1 and 2 million)? none if that number is written out in full, as a count, an age, a place or an amount in digits alone.")
# An amount a question states by its size where a column holds it with a minus sign. The question alone does not say:
# "how many payments out was for more than $2,000" is of figures below zero in a column that writes a payment -2,472.13
# and of figures above it in one that lists the bills, and asked without the column it was read as the second (0.09 for
# five payments; the generated sweep, 2026-12-25). So the call shows each such column with lines on both sides of zero.
SIGNED_QUESTION = (
    'A column of the sheet holds figures below zero and figures above zero; "columns" shows each such column with some of its lines. Does the question '
    "state an amount without a minus sign that these columns hold with one: the size of a payment, a withdrawal, a loss, a fall, a deficit or a shortfall "
    "that is written there as a figure below zero (refunds of over 300 where a refund is written -312.40; dropped by at least 4 points where a drop is "
    "written -4.6), or how far below zero or below what it is set against a figure lies (cheaper by 20 or more, over 30 metres beneath the surface)? "
    "none if the amount it states is of the figures written without a minus sign (a deposit over 1,000, a rise of more than 5%, a balance under 60, a "
    "temperature below 5), if the question writes the minus sign itself, or if it states no amount.")
SIGNED_OPTIONS = {"xc": "the amount is the size of figures the columns write with a minus sign"}
SIGNED_COLUMNS_MOST = 8    # the columns the call shows, the likeliest the reading names first,
SIGNED_BELOW_MOST = 4      # with this many lines of each below zero
SIGNED_ABOVE_MOST = 3      # and above it
SIGNED_NAMES_MOST = 3      # each line by the cells of this many of its table's columns of names
WRITTEN_NUMBERS_MOST = 4     # the numbers a question is asked that of, where it writes two or more under a thousand
WRITTEN_BLANK = {"xa": "filled", "xb": "blank"}
# A rate asked per so many of something ("registered nurses per 1,000 people"): the number says how the ratio is given and
# bounds nothing. It was served as the bare ratio, 0.0122 for 12.2 (the generated sweep, 2026-12-25). Asked only of a
# question that writes such a number in digits, so every other question's body is the one it was.
RATE_QUESTION = (
    "Does the question give a figure as a rate, how many of one thing there are for every so many of another (nurses per 1,000 people, "
    "accidents for every 100,000 drivers, sales per 100 visits)? For every how many? none if it gives no such rate: a number it states is "
    "then an amount, a bound, a place or a count of what it asks for.")
RATES_PER = {"p2": 100, "p3": 1_000, "p4": 10_000, "p5": 100_000, "p6": 1_000_000}


@dataclass(frozen=True)
class WrittenRecord:
    """The written call's record: STATE, its questions, the days a day number of the question can be ({option: ISO day}),
    in the last of the years they can be of (sheet_years; none where the question writes a year or a day), and the
    numbers asked which magnitude each is written in ({question: number})."""
    state: dict
    questions: dict
    days: dict
    years: tuple[str, ...]
    amounts: dict


def written_record(question: str, scores: Mapping[str, float], catalog: Catalog, digits: str | None = None, asked: AskedOn | None = None) -> WrittenRecord:
    """What the question writes that the reading call leaves unread, in a call of its own beside it, so that the reading
    call's body, and with it every answer the stock list gives, is the one it was: worded into that body, such questions
    moved the lists of 338 of 446 dev questions, most of which name no month and no amount. Of the question alone, as
    the kinds call. How it restricts a month or a day it writes without a year, where some date column's days lie in one
    year ("before april" counted April's), and how many months it names; which magnitudes it writes its amounts in, and
    whether one stands alone ("over a million"); whether a column has nothing, an
    amount of zero among it ("left no tip" kept the blank tips and none of the zeros); and the number a rate is given per.
    A question that says what day it is asked on (``asked``) means the months and days nearest to that day, which the
    reading call offers (AskedOn), and is asked of no other year.
    Its answers join the late and the kinds lists' reading alone (fused_reading). digits: the question with its numbers in plain digits (Reading.plain); as asked where None."""
    questions = {"written_blank": {"instructions": WRITTEN_BLANK_QUESTION, "criteria": {**WRITTEN_BLANK, NONE: "no such condition"}},
                 "written_magnitude": {"instructions": WRITTEN_MAGNITUDE_QUESTION, "criteria": {**WRITTEN_MAGNITUDES, NONE: "no amount is written under a magnitude"}},
                 "magnitude_alone": {"instructions": MAGNITUDE_ALONE_QUESTION, "criteria": {"alone": "one stands alone, meaning one of it", NONE: "none stands alone"}}}
    stated = sorted((text for text in (name.split(":", 1)[1] for name, score in scores.items() if name.startswith(f"{SLOT_NUMBER}:") and score > 0) if 0 < abs(float(text)) < MAGNITUDE_UNDER), key=float)
    amounts = {f"magnitude_{at}": text for at, text in enumerate(stated[:WRITTEN_NUMBERS_MOST])} if len(stated) > 1 else {}
    questions.update({field: {"instructions": EACH_MAGNITUDE_QUESTION.format(number=text), "criteria": {**WRITTEN_MAGNITUDES, NONE: "that number is written out in full"}}
                      for field, text in amounts.items()})
    if not set(RATES_PER.values()).isdisjoint(digits_stated(digits or question)):
        questions["rate_per"] = {"instructions": RATE_QUESTION, "criteria": {**{option: f"for every {number:,}" for option, number in RATES_PER.items()}, NONE: "no rate per so many"}}
    years = () if asked is not None or _stated_periods(scores, P_YEAR) or _stated_periods(scores, P_DAY) else sheet_years(catalog)
    days: dict[str, str] = {}
    if years:
        held = months_of(years[-1])
        months = {f"r{month - 1:02d}": name for month, name in held.items()}
        questions["run_first"] = {"instructions": RUN_FIRST_QUESTION, "criteria": {**months, NONE: "no such run"}}
        questions["run_last"] = {"instructions": RUN_LAST_QUESTION, "criteria": {**months, NONE: "no such run"}}
        questions["period_count"] = {"instructions": PERIOD_COUNT_QUESTION, "criteria": {**{f"k{chr(97 + at)}": text for at, text in enumerate(VALUE_COUNTS)}, NONE: "none"}}
        questions["date_relation"] = {"instructions": WRITTEN_RELATION_QUESTION, "criteria": {**{relation: relation for relation in DATE_RELATIONS}, NONE: "no date is restricted that way"}}
        numbers = sorted({int(text) for text in DAY_NUMBER.findall(digits or question) if 1 <= int(text) <= 31})[:DAY_NUMBERS_MOST]
        named = dict.fromkeys([*_days_in_digits(question, catalog.day_first), *((month, day) for month in held for day in numbers)])
        written = [f"{held[month]}-{day:02d}" for month, day in named if day <= calendar.monthrange(int(held[month][:4]), month)[1]][:DAY_OPTIONS_MOST]
        if written:
            days = {f"d{at:03d}": day for at, day in enumerate(written)}
            questions["written_day"] = {"instructions": DAYS_NAMED_QUESTION, "criteria": {**days, NONE: "no day is named"}}
    return WrittenRecord({"question": question}, questions, days, years, amounts)


# The lines call: what the question makes of a line's own figures. The reading call asks each slot once, so it names one
# column where a question works a figure out from two of a line: "which county lost the most residents between 2010 and
# 2022" was answered with the smallest county, "lung cancer rate for each age group from 45 up" with the bare rates, and
# "more than half" of a column of percents was read as above 0.5 (16 for 5): the generated sweep over HiTab's,
# WikiTableQuestions' and DataBench's training tables, 2026-12-25. Its answers raise the coordinates the reading holds
# for one column at a time, for the late and the kinds lists alone (lines_scores), so the decoder's own forms read them.
# How two cells of a line stand to each other is the cells call's (line_cells_record).
LINE_PAIR_QUESTION = (
    "What figure does the question work out from two columns of figures of the same line? "
    "gap = the difference between the two on each line, to rank, average or keep the lines by it (grew the most between two years; the "
    "widest gap between men's and women's pay); "
    "share = one as a share, a percent, a rate or a multiple of the other on each line, to rank, average or keep the lines by it (the "
    "biggest share of its workers in a union; revenue per employee; grew the fastest in percentage terms). "
    "none if it only looks for, counts or checks the lines where one of the two is above the other, or where they hold the same or do "
    "not (spent more than it took in; fewer teachers than needed), reads one column of each line, compares figures of two different lines "
    "or groups, compares a column with a number or a value it states, or asks that of one single line it names.")
LINE_PAIRS = {"pd": "gap", "pe": "share"}
PAIR_FIRST_QUESTION = (
    "The question holds two columns of the same line against each other. Which is the first: the one that has to be the higher, the "
    "later one a change ends at, or the one taken as a share of the other? none if it holds no two columns against each other.")
PAIR_SECOND_QUESTION = (
    "The question holds two columns of the same line against each other. Which is the second: the one that has to be the lower, the "
    "earlier one a change starts from, or the one the share is taken of? none if it holds no two columns against each other.")
LINE_KEPT_QUESTION = (
    "Does the question keep, count or look for lines by a figure worked out from two of their columns, held against a number it states? "
    "gap = how far apart the two are, or by how much the one passes the other (sold at least 100 above its target; weighs over 5 kilos less than last year); "
    "share = the one as a share, a percent or a multiple of the other (a profit of more than a fifth of its sales; under half of its budget spent). "
    "none if the number is held against one column as it stands, says how many lines are asked for or is a year or a name, or if the question asks for the figure itself.")
LINE_KEPT = {"ka": "gap", "kb": "share"}
# Whether what the question is about takes several columns of a line, asked once and of any part of it: the figure it asks
# for, or one it keeps the lines by. The reading's own formula question asks of the figure alone and of two columns, and a
# question of its own asked whether a number is held against columns added up; "by how much is Legal over budget", over a
# budget and four quarters, was opened by neither. Of 318 questions over 45 made-up sheets heard both ways, this one
# closes none that the two opened and opens 24 more, every one of several columns (2026-12-27).
LINE_WORKED_QUESTION = (
    "To answer the question, do the figures of two or more columns of the same line have to be put together (added up, taken from each other, multiplied or divided), because no one column of the sheet holds what they make? "
    "none if each figure the question is about stands in one column.")
LINE_WORKED = {"y": "yes, worked out from several columns"}
# And against what the sheet itself holds: "which shops made an above-average profit", "a profit above their target", "more
# in the second half of the year than in the first" keep the lines by a figure no column holds, and of 23 such questions
# over nine made-up sheets three were right: the reading named the figure and its columns, and nothing asked what it is
# held against. Of 464 questions over twelve sets of made-up sheets 449 are read as they mean so, and the others are of two
# columns as they stand, of which the worked call then names no third (2026-12-27).
LINE_AGAINST_QUESTION = (
    "Does the question keep, count, check or look for lines by a figure that no one column holds, and that several columns of the line make together (their sum, the one less the other, a price times a quantity)? "
    "If so, what is that figure held against? average = its own average over all the lines (a total score above the average total; an above-average profit, over revenue and costs); "
    "line = another figure of the same line, a column or made of columns too (a profit above its target, over revenue, costs and target; more in one store than in two others together; whether each total is the sum of its parts). "
    "none if one column holds the figure (a price above the average price; spent more than planned, over a column of each), if it is held against a number the question states, or if the question keeps no lines by such a figure.")
LINE_AGAINST = {"aa": "average", "ab": "line"}
# By the number and not by what is better: "on which matchday did the team drop the most places" was read as falls at 0.78
# and "how many times did the song climb the chart" as rises at 0.88, each the other way than the places written in the
# sheet go; of 21 such questions over six made-up sheets 12 were read right, and 20 so (2026-12-27).
LINE_STEP_QUESTION = (
    "Does the question ask how a figure moves from one line to the next, each line against the one before it (up every single year; the biggest "
    "drop from the year before; how many months it fell; the first year it went down)? rises = that the number in the sheet gets higher, by how much "
    "or where the most; falls = that the number in the sheet gets lower, by how much or where the most; moves = by how much it changes either way. "
    "Go by the number and not by what is better: a team that climbs from 9th place to 5th, or a runner who gets faster, is a number that falls. "
    "none if it compares two periods or lines it names, or asks for the figure itself.")
STEP_MOVES = "moves"
LINE_STEPS = {"sa": STEP_RISES, "sb": STEP_FALLS, "sc": STEP_MOVES}
# What the sheet as it lies read of the question's step, told to every call that is shown the sheet of its changes
# (changes_told). Read anew over the changes, "on which matchday did the team drop the most places" rose at 0.54 and fell
# at 0.38, for 0.96 and 0.02 over the places themselves, and its end of a ranking was the lowest at 0.83, for the highest
# at 0.91: the matchday the team climbed the most was served, likely correct. Of 142 questions about steps over five sets
# of made-up sheets that one is right so, and none is lost (2026-12-27).
CHANGES_TOLD = "the changes the question asks of"
CHANGES_RULES = {STEP_RISES: "the number gets higher: the changes above zero", STEP_FALLS: "the number gets lower: the changes below zero"}
EACH_ITEM_QUESTION = (
    "Does the question ask for a figure of each of several items, so that its answer sets every item beside its own figure (the population of each "
    "city; the rate for whites, blacks and Asians; sales by region)? none if it asks for one figure, for the items alone, or for one column's "
    "values without saying whose each is.")
EACH_ITEM = {"ea": "each item with its own figure"}
EACH_BY_QUESTION = ("Which column names the items the question asks a figure for each of? none if it asks for no figure of each of several items.")
# A share the question states as a bound, in percent: the fractions people write as words, and each number up to a hundred it
# writes in digits. "More than a third" was read as above 3 and "more than half" as above 0.5, of a column whose figures
# are out of a hundred; the decoder holds a stated share against a column in that column's own scale (TableIndex.share_scale).
STATED_SHARE_QUESTION = (
    "Which share of a whole does the question state, as a fraction in words (half, a third, two fifths) or as a percent (60%, 15 percent), "
    "to compare a figure with? none if it states no share, if the fraction is of an amount (half a million, a quarter of an hour), or if the "
    "word is a place or a period (the third row, the second quarter).")
WORDED_SHARES = {(1, 2): "a half", (1, 3): "a third", (2, 3): "two thirds", (1, 4): "a quarter", (3, 4): "three quarters", (1, 5): "a fifth",
                 (2, 5): "two fifths", (3, 5): "three fifths", (4, 5): "four fifths", (1, 6): "a sixth", (1, 8): "an eighth", (1, 10): "a tenth", (9, 10): "nine tenths"}
PAIR_NAMED_MOST = 3     # the columns the pair questions name that are read: one side is often split over two alike


@dataclass(frozen=True)
class LinesRecord:
    """The lines call's record: STATE (the reading call's), its questions, the column each option names, and the share each
    stated-share option is, as (percent, the numbers its words also read as)."""
    state: dict
    questions: dict
    columns: dict
    shares: dict


def lines_record(question: str, record: ReadingRecord, scores: Mapping[str, float]) -> LinesRecord:
    """What the question makes of a line's own figures, in a call of its own beside the reading call, over the same state:
    two columns held against each other and which is which, whether the figure of the two keeps the lines against a number
    it states, whether it is about a figure several columns make, and one held against its average or another of its line, a line against the one
    before it, a figure for each of several items and the column naming them, and a share it states as a bound."""
    offered = {option: name.split(":", 1)[1] for option, name in record.options.get("shown", {}).items()}
    criteria = {option: text for option, text in record.questions.get("shown", {}).get("criteria", {}).items() if option in offered}
    digits = sorted({float(name.split(":", 1)[1]) for name, score in scores.items() if name.startswith(f"{SLOT_NUMBER}:") and score > 0 and 0 < float(name.split(":", 1)[1]) <= 100})
    shares: dict[str, tuple[float, tuple[float, ...]]] = {f"w{at:02d}": (100 * top / bottom, (float(top), float(bottom))) for at, (top, bottom) in enumerate(WORDED_SHARES)}
    worded = {f"w{at:02d}": f"{text}: {number_text(round(100 * top / bottom, 1))} percent" for at, ((top, bottom), text) in enumerate(WORDED_SHARES.items())}
    for at, number in enumerate(digits[:WRITTEN_NUMBERS_MOST]):
        shares[f"d{at:02d}"] = (number, ())
        worded[f"d{at:02d}"] = f"{number_text(number)} percent, written in digits"
    questions = {"line_step": {"instructions": LINE_STEP_QUESTION, "criteria": {**LINE_STEPS, NONE: "no line against the one before it"}},
                 "stated_share": {"instructions": STATED_SHARE_QUESTION, "criteria": {**worded, NONE: "no share stated"}}}
    if len(offered) > 1:
        questions.update({"line_pair": {"instructions": LINE_PAIR_QUESTION, "criteria": {**LINE_PAIRS, NONE: "no two columns of one line"}},
                          "line_kept": {"instructions": LINE_KEPT_QUESTION, "criteria": {**LINE_KEPT, NONE: "no lines kept so"}},
                          "line_worked": {"instructions": LINE_WORKED_QUESTION, "criteria": {**LINE_WORKED, NONE: "no"}},
                          "pair_first": {"instructions": PAIR_FIRST_QUESTION, "criteria": {**criteria, NONE: "none"}},
                          "pair_second": {"instructions": PAIR_SECOND_QUESTION, "criteria": {**criteria, NONE: "none"}},
                          "each_item": {"instructions": EACH_ITEM_QUESTION, "criteria": {**EACH_ITEM, NONE: "no figure of each of several items"}},
                          "each_by": {"instructions": EACH_BY_QUESTION, "criteria": {**criteria, NONE: "none"}},
                          "line_against": {"instructions": LINE_AGAINST_QUESTION, "criteria": {**LINE_AGAINST, NONE: "none of the two"}}})
    return LinesRecord(record.state, questions, offered, shares)


def signed_record(question: str, scores: Mapping[str, float], catalog: Catalog) -> tuple[dict, dict]:
    """The signed call, beside the reading call: whether an amount the question states is one the sheet holds with a minus
    sign, over the columns that hold figures on both sides of zero (TableIndex.signed_columns), each with some of its
    lines: (STATE, questions), both empty where no column does."""
    held = [(table, position) for table in catalog.tables for position in sorted(index_of(table).signed_columns) if position not in table.told]     # the amounts it converts stand beside it, with their signs
    named = lambda table, position: max(scores.get(coordinate(slot, Col(table.id, position).name), 0.0) for slot in (SLOT_MEASURE, SLOT_FILTER))     # noqa: E731
    held = sorted(held, key=lambda one: -named(*one))[:SIGNED_COLUMNS_MOST]
    columns, seen = {}, set()
    for table, position in held:
        names = [at for at in index_of(table).text_columns if len({fold_ for fold_ in table.folds[at] if fold_ is not None}) > 1][:SIGNED_NAMES_MOST]
        sides: dict[str, list[str]] = {"below zero": [], "above zero": []}
        for at, number in enumerate(table.numbers[position]):
            side = "below zero" if number is not None and number < 0 else "above zero"
            if number and len(sides[side]) < (SIGNED_BELOW_MOST if number < 0 else SIGNED_ABOVE_MOST):
                line = ", ".join(text[:GROUP_LINE_CHARS] for name in names if (text := table.written[name][at]))
                sides[side].append(f"{line}: {number_text(number)}" if line else number_text(number))
        shown = {"header": table.columns[position].name[:GROUP_HEADER_CHARS], **sides}
        if json.dumps(shown) not in seen:
            seen.add(json.dumps(shown))
            columns[f"c{len(columns):02d}"] = shown
    if not columns:
        return {}, {}
    return {"question": question, "columns": columns}, {"signed": {"instructions": SIGNED_QUESTION, "criteria": {**SIGNED_OPTIONS, NONE: "no amount is stated so"}}}


def signed_scores(scores: Mapping[str, float], probabilities: Mapping[str, float] | None) -> dict[str, float]:
    """The reading with bounds:below, where the signed call holds an amount to be a size of figures below zero likelier than
    not: each bound of a signed column is built below zero too (decoder.below_bound), and the choice decides."""
    said = probabilities or {}
    if said.get("xc", 0.0) <= max(said.get(NONE, 0.0), P_FLOOR):
        return dict(scores)
    return {**scores, coordinate(SLOT_BOUNDS, BELOW_ZERO): W * (_log(said["xc"]) - _log(said.get(NONE, 0.0)))}


def rate_scores(scores: Mapping[str, float], question: str, probabilities: Mapping[str, float] | None) -> dict[str, float]:
    """The late reading with the number a rate is asked per (RATE_QUESTION), the likeliest where it is likelier than none,
    and without that number as an amount: "how many nurses are there per 1,000 people" holds nothing against 1,000. It
    is the number written as such, or where none is the one a thousand or a million may stand after ("per 100 thousand"):
    "more than 100 cases per 100,000 residents" holds the cases against 100 (made-up sheets, 2026-12-25). A number the
    question writes twice stays, its other place its own."""
    best = max(RATES_PER, key=lambda option: ((probabilities or {}).get(option, 0.0), option))
    term = _over_none(probabilities, best) if probabilities else 0.0
    if term <= 0:
        return dict(scores)
    per = RATES_PER[best]
    written = digits_stated(question)
    size = next((size for size in (1, 1_000, 1_000_000) if any(number * size == per for number in written)), 1)
    spent = {coordinate(SLOT_NUMBER, number_text(number)) for number in written if number * size == per and written.count(number) < 2}
    return {**{name: score for name, score in scores.items() if name not in spent}, coordinate(SLOT_RATE_PER, per): term}


def _over_none(probabilities: Mapping[str, float], option: str) -> float:
    """An option's log odds against none, in the reading's scale."""
    return round(W * (_log(probabilities.get(option, 0.0)) - math.log(max(probabilities.get(NONE, 0.0), P_FLOOR))), SCORE_DIGITS)


def takes_several_columns(fields: Mapping[str, Mapping[str, float]]) -> bool:
    """Whether the lines call holds likelier than none that the question is about a figure several columns of a line make
    together: the worked call then asks which (worked_record), and the formula call how."""
    return _over_none(fields.get("line_worked") or {}, "y") > 0


def two_figures_stand(fields: Mapping[str, Mapping[str, float]]) -> bool:
    """Whether the lines call holds likelier than none, and than against its own average, that the question holds a figure
    several columns of a line make against another figure of the same line."""
    read = fields.get("line_against") or {}
    return _over_none(read, "ab") > 0 and read["ab"] > read.get("aa", 0.0)


def line_step_read(fields: Mapping[str, Mapping[str, float]]) -> str:
    """How the lines call reads the question as asking a figure to move from one line to the next: up or down, where it
    holds the one likelier than not, else either way; nothing where it does not hold every way together likelier than
    none."""
    step = fields.get("line_step") or {}
    if sum(step.get(option, 0.0) for option in LINE_STEPS) <= step.get(NONE, 1.0):
        return ""
    best = max(LINE_STEPS, key=lambda option: (step.get(option, 0.0), option))
    return LINE_STEPS[best] if step[best] >= READ_ALONE else STEP_MOVES


def changes_told(moves: str) -> dict[str, str]:
    """What the calls over the sheet of changes are told of the way the question's figure moves (line_step_read), by its name
    in STATE."""
    return {CHANGES_TOLD: CHANGES_RULES[moves]} if moves in CHANGES_RULES else {}


def stated_shares(record: LinesRecord, fields: Mapping[str, Mapping[str, float]]) -> tuple[tuple[float, tuple[float, ...], float], ...]:
    """The share the question states, as (percent, the numbers its words also read as, score): the likeliest option the
    lines call holds above none, or nothing."""
    held = fields.get("stated_share") or {}
    best = max((option for option in record.shares), key=lambda option: (held.get(option, 0.0), option), default=None)
    term = _over_none(held, best) if best is not None and held else 0.0
    return ((*record.shares[best], term),) if term > 0 else ()


def share_scores(scores: Mapping[str, float], shares: Sequence[tuple[float, tuple[float, ...], float]], stated: Mapping[str, float]) -> dict[str, float]:
    """The reading with a share the question states as its number, out of a hundred and as a fraction (the decoder keeps
    the one a column's scale holds), and without the whole numbers its words were read as: "a third" is no 3.
    ``stated``: the numbers the question writes in digits, which stay."""
    out = dict(scores)
    for percent, parts, term in shares:
        for number in parts:
            name = coordinate(SLOT_NUMBER, number_text(number))
            if stated.get(name, 0.0) <= 0:
                out.pop(name, None)
        for number in (percent, hundredth(percent)):
            name = coordinate(SLOT_NUMBER, number_text(number))
            out[name] = max(out.get(name, 0.0), term)
        out[coordinate(SLOT_STATED_SHARE, number_text(percent))] = term
    return out


def _raise(scores: dict[str, float], name: str, term: float) -> None:
    """A coordinate at a call's log odds against none, where that is above what the reading holds."""
    if term > 0:
        scores[name] = max(scores.get(name, 0.0), term)


APART_BESIDE = 1.0     # how far apart two columns are, beside the one less the other: under what a side the question names adds to that


def pair_scores(scores: dict[str, float], kind: str, asked: float, sides: Mapping[str, tuple[float, float]]) -> None:
    """The figure a question works out from two columns of one line, one less or over the other, on the coordinates the
    decoder reads it by: both as measures under the row operator, the first as its left, and beside them how far apart
    the two are, whichever is the higher: at the whole of ``asked`` it left no signed difference on the list, and "which
    community lost the most people from 2011 to 2012" was the one that changed the least (2026-12-25). ``kind``: one of
    LINE_PAIRS, at the score ``asked``; ``sides``: each column with its scores as the first and as the second."""
    _raise(scores, coordinate(SLOT_ROW_OP, MINUS if kind == "gap" else OVER), asked)
    _raise(scores, coordinate(SLOT_FIGURES, FIGURES_APART), min(asked, APART_BESIDE) if kind == "gap" else 0.0)
    for column, (first, second) in sides.items():
        _raise(scores, coordinate(SLOT_MEASURE, column), max(first, second))
        _raise(scores, coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, column)), first)


def _states_number(scores: Mapping[str, float]) -> bool:
    """Whether the reading holds a number the question states, in digits or as a share in words (share_scores)."""
    return any(name.startswith(f"{SLOT_NUMBER}:") and score > 0 for name, score in scores.items())


def kept_scores(scores: dict[str, float], op: str, asked: float, sides: Mapping[str, tuple[float, float]]) -> None:
    """The lines a question keeps by a figure worked out from columns of theirs, held against a number it states
    (language.CompareFigure): how the figure is worked out, each column a condition's, and which is the one the other is
    taken from or stands under. ``sides``: as pair_scores takes them. The columns are no measures of such a question:
    read as asking the margin too, "how many games did they win by more than 10 points" listed fifty totals and averages
    of it over those games, and no count."""
    _raise(scores, coordinate(SLOT_FIGURES, FIGURES_LINES, op), asked)
    for column, terms in sides.items():
        _raise(scores, coordinate(SLOT_FILTER, column), max(terms))
        for bound in COMPARE_OPS:
            if scores.get(coordinate(SLOT_COMPARISON, bound), 0.0) > 0:
                _raise(scores, coordinate(SLOT_COMPARISON, f"{bound}@{column}"), terms[0])


def lines_scores(scores: Mapping[str, float], record: LinesRecord, fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The reading with the columns the lines call names raised to its log odds against none, on the coordinates the decoder
    reads them by: the figure of a line's two columns (pair_scores), or the lines kept by it ("sold at least 100
    above its target": kept_scores), which the figures call may have read already of the two one cell writes; a figure
    for each of several items, the items' column and the figures shown together, or an answer for each group of that
    column (split:<column>): the lines call asks for "each item with its own figure", and read as a list of two columns
    alone "when did each user last log in" had fifty lines that name users and log-ins together, and none that gives a
    user's last (made-up sheets, 2026-12-26). And which way the question says a figure
    moves from line to line, which the sheet of its changes reads (language.Compare ``stepped``)."""
    out = dict(scores)
    for option, moves in LINE_STEPS.items():
        term = _over_none(fields["line_step"], option) if moves in (STEP_FALLS, STEP_RISES) and fields.get("line_step") else 0.0
        if term > 0:
            _raise(out, coordinate(SLOT_STEP, moves), term)
    pair = fields.get("line_pair") or {}
    best = max(LINE_PAIRS, key=lambda option: (pair.get(option, 0.0), option))
    asked = _over_none(pair, best) if pair else 0.0
    if asked > 0:
        first, second = fields.get("pair_first") or {}, fields.get("pair_second") or {}
        sides = {option: (_over_none(first, option), _over_none(second, option)) for option in record.columns}
        named = sorted((option for option, terms in sides.items() if max(terms) > 0), key=lambda option: (-max(sides[option]), option))[:PAIR_NAMED_MOST]
        kind, columns, keeps = LINE_PAIRS[best], {record.columns[option]: sides[option] for option in named}, fields.get("line_kept") or {}
        op = {"gap": MINUS, "share": OVER}.get(kind)
        kept = _over_none(keeps, next(option for option, read in LINE_KEPT.items() if read == kind)) if op is not None and keeps and _states_number(out) else 0.0
        if kept > 0:
            kept_scores(out, op, kept, columns)
        elif op is None or not any(out.get(name, 0.0) > 0 for name in (coordinate(SLOT_FIGURES, FIGURES_LINES, op), *([coordinate(SLOT_FIGURES, FIGURES_ONE)] if op == MINUS else []))):
            pair_scores(out, kind, asked, columns)
    each = _over_none(fields.get("each_item") or {}, "ea") if fields.get("each_item") else 0.0
    if each > 0:
        by = fields.get("each_by") or {}
        items = max(record.columns, key=lambda option: (by.get(option, 0.0), option), default=None)
        term = _over_none(by, items) if items is not None else 0.0
        if term > 0:
            _raise(out, coordinate(SLOT_SHOWN, record.columns[items]), term)
            _raise(out, coordinate(SLOT_SHOWN, TOGETHER, 2), each)
            _raise(out, coordinate(SLOT_LISTING, "yes"), each)
            _raise(out, coordinate(SLOT_KEY, record.columns[items]), term)
            _raise(out, coordinate(SLOT_SPLIT, record.columns[items]), each)
    return out


def _in_year(record: ReadingRecord, year: str) -> ReadingRecord:
    """The record with the months and days written without a year read in ``year`` (months_of), the others as they are."""
    if year == record.year:
        return record
    held = months_of(year)
    moved = lambda day: held[int(day[5:7])] + day[7:]     # noqa: E731
    runs = {name: {**record.questions[name], "criteria": {option: text if option == NONE else moved(text) for option, text in record.questions[name]["criteria"].items()}}
            for name in ("run_first", "run_last") if name in record.questions}
    days = {option: moved(day) for option, day in record.days.items() if day[5:] != "02-29" or calendar.isleap(int(held[2][:4]))}
    return replace(record, questions={**record.questions, **runs}, days=days, year=year)


@dataclass(frozen=True)
class NamedSets:
    """What the value-set question asks about: ``names``, each value's coordinates, on every table that holds it, the
    likeliest first; ``sets``, the sets of them its options offer, in their order, as places in ``names`` (left out:
    _value_sets of them)."""
    names: Sequence[tuple[str, ...]] = ()
    sets: Sequence[tuple[int, ...]] | None = None

    def __post_init__(self):
        if self.sets is None:
            object.__setattr__(self, "sets", tuple(_value_sets(len(self.names))))


def value_set_question(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> tuple[dict | None, NamedSets]:
    """The second reading call: one choice over the sets of the values the value question's answer ranks highest (at most
    the decoder's NAMED_VALUES_MOST, each above VALUE_SET_FLOOR): every set of them, and none. A question naming
    two values, or a value and a date, spreads the value slot's one choice over them; a yes-or-no question per value has
    no competing option and said yes to five to eight values of one climate table. Options that read alike are one value:
    a workbook of thirteen tables of states offered "Geographic area = 'california'" thirteen times, six of them took
    every place of this question, and its answer, split among their sets, held each below one half ("did Texas issue more
    long-term debt than California" was read with neither state). Where the count question holds that four or more are
    named and more than NAMED_VALUES_MOST are read, alike likely, the longer lists are offered too, each the likeliest so
    many of them (_value_sets): no set of six is what "the sales of Ann, Bo, Cy, Di, Ed, Fay and Gil" names, so the answer
    was none, and none of the seven was read (made-up orders, 2026-12-27: five of five such questions wrong). And each
    list the question writes out (_written_lists), alone and beside the likeliest values of other columns, and lists of
    different values together: of "which of orders 2101, 2103, ... and 2126 are still open" the value question held the
    status alone, the ten numbers one in a thousand each, and every open order was listed. Returns (the question or None,
    what it asks about)."""
    values, mapping = fields.get("value") or {}, record.options.get("value") or {}
    criteria = record.questions.get("value", {}).get("criteria", {})
    alike: dict[str, list[str]] = {}
    for option in mapping:
        alike.setdefault(criteria.get(option, mapping[option]), []).append(option)
    held = {text: sum(values.get(option, 0.0) for option in options) for text, options in alike.items()}
    ranked = sorted((text for text in alike if held[text] > VALUE_SET_FLOOR), key=lambda text: (-held[text], alike[text][0]))
    counts = fields.get("value_count") or {}
    listed = max(counts, key=lambda option: (counts[option], option), default=NONE) == f"k{chr(96 + len(VALUE_COUNTS))}"
    ranked = [*ranked[:NAMED_VALUES_MOST], *(text for text in ranked[NAMED_VALUES_MOST:RANKED_LISTED_MOST] if listed and held[text] >= LISTED_SHARE * held[ranked[NAMED_VALUES_MOST - 1]])]
    sets, few = _value_sets(len(ranked)), ranked[:NAMED_VALUES_MOST]
    names = {text: [mapping[option] for option in options] for text, options in alike.items()}
    worded = {name: text for text, held_by in names.items() for name in held_by}      # a value reads as its option words it ("kt-127")
    lists: list[dict[str, tuple[str, ...]]] = [{next((worded[name] for name in of if name in worded), text): of for text, of in held} for held in record.lists]
    apart: dict[str, tuple[str, ...]] = {}          # the lists that share no value, as one
    for held in lists:
        if not {name.partition("=")[2] for of in held.values() for name in of} & {name.partition("=")[2] for of in apart.values() for name in of}:
            apart.update(held)
    if len(apart) > max(map(len, lists), default=0):
        lists.append(apart)
    for held in lists:
        for text, of in held.items():
            names[text] = [*dict.fromkeys((*names.get(text, ()), *of))]
        ranked += [text for text in held if text not in ranked]
        columns = {name.partition("=")[0] for of in held.values() for name in of}
        beside = [text for text in few if columns.isdisjoint(name.partition("=")[0] for name in names[text])][:BESIDE_LISTED_MOST]
        sets += [tuple(sorted(ranked.index(text) for text in (*held, *also))) for size in range(len(beside) + 1) for also in combinations(beside, size)]
    if not ranked:
        return None, NamedSets()
    sets = list(dict.fromkeys(sets))
    offered = {_set_key(at): " and ".join(ranked[i] for i in members) for at, members in enumerate(sets)}
    return {"instructions": VALUE_SET_QUESTION, "criteria": {**offered, NONE: "none of these"}}, NamedSets(tuple(tuple(names[text]) for text in ranked), tuple(sets))


def _written_lists(question: str, catalog: Catalog, columns: Mapping[str, dict]) -> tuple[tuple[tuple[str, tuple[str, ...]], ...], ...]:
    """The lists the question writes out, the longest first: WRITTEN_LISTED_LEAST or more values of one column, read off
    its cells, in the question's order, each as an option words it with its coordinate on every table whose column of that
    header holds it. A paste of 40 codes has more values than the stock reading keeps of a column (VALUES_PER_COLUMN).
    A number or a day is one word of the question ("orders 2101, 2103 and 2107")."""
    lists: dict[str, dict[str, list[str]]] = {}
    words = {word.strip(".,;:!?()[]\"'") for word in fold(question).split()}
    for table in catalog.tables:
        index = index_of(table)
        for position, lines in index.value_lines.items():
            column, spelled = f"{table.id}.{position}", table.written_spelling[position]
            written = written_whole(question, lines if position in index.text_columns else [word for word in words if word in lines], spelled)
            if len(written) >= WRITTEN_LISTED_LEAST:
                held = lists.setdefault(columns[column]["header"], {})
                for value in written[:NAMED_LISTED_MOST]:
                    held.setdefault(_describe("value", f"{column}={spelled[value]}", columns), []).append(f"value:{column}={value}")
    longest = sorted(lists.values(), key=len, reverse=True)[:WRITTEN_LISTS_MOST]
    return tuple(tuple((text, tuple(names)) for text, names in held.items()) for held in longest)


def _value_sets(n: int) -> list[tuple[int, ...]]:
    """The sets offered of n values, the likeliest first: every one of the first NAMED_VALUES_MOST, and of more the
    first seven, the first eight, and so on."""
    few = min(n, NAMED_VALUES_MOST)
    return [*(members for size in range(1, few + 1) for members in combinations(range(few), size)), *(tuple(range(size)) for size in range(few + 1, n + 1))]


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
        uniform = math.log(1.0 / min(len(probabilities), OPTIONS_MOST + 1))     # of a wide workbook's columns too, each asked of beside the first ones
        base = _log(probabilities[NONE]) if slot == "value" and NONE in probabilities else uniform
        terms = {name: W * (_log(probabilities.get(option, 0.0)) - base) for option, name in mapping.items()}
        floor = min(terms.values()) - 1.0
        for name in [name for name in out if name.split(":", 1)[0] == slot and name not in terms]:
            out[name] = floor
        out.update(terms)
        if slot == SLOT_SHOWN and NONE in probabilities:     # no column named: the listing of every column, against the uniform share
            out[coordinate(SLOT_LISTING, EVERY_COLUMN)] = W * (_log(probabilities[NONE]) - uniform)
    return out


def row_formula_scores(scores: Mapping[str, float], keys: Sequence[str], probabilities: Mapping[str, float] | None) -> dict[str, float]:
    """The row operators at W * (log p - log p(none)): the percent operator's p summed over the three formulas over 100
    (``keys``), and each of the four formulas over two columns as its own operator (a × b times, a − b minus, a + b plus,
    a ÷ b over). The stock reading sets every operator at 0 (stock.py, the closed heads), so until the answer was read
    every list held each pair of the columns a question names under each operator at no cost: "sum of the top 3 host
    listings count" (Airbnb) was listed first as the total of host_listings_count times host_total_listings_count (the
    generated sweep, 2026-12-24). The API answers the question plainly: a × b at 0.997 for "the total of unit price
    times quantity", none at 0.995 for "the total of unit price". Peers added across keep an operator of their own that
    no answer reads (names.ACROSS_OP): the question asks of two columns, and answers none at 0.98 for twelve months added.
    Without an answer no operator is set and the stock reading's 0 stands."""
    if not probabilities or not keys:
        return dict(scores)
    out, none = dict(scores), max(probabilities.get(NONE, 0.0), P_FLOOR)
    said = sum(probabilities.get(key, 0.0) for key in sorted(keys))
    out[coordinate(SLOT_ROW_OP, PERCENT_OP)] = round(W * (_log(said) - math.log(none)), SCORE_DIGITS)
    for key, op in FORMULA_OPS.items():
        out[coordinate(SLOT_ROW_OP, op)] = round(W * (_log(probabilities.get(key, 0.0)) - math.log(none)), SCORE_DIGITS)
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


WORDED_SHARE = 0.1


def worded_scores(scores: Mapping[str, float], mapping: Mapping[str, str], probabilities: Mapping[str, float] | None) -> dict[str, float]:
    """Each number the API holds written as a word, likelier than none and at WORDED_SHARE or more, named as so written
    (SLOT_WORDED): a number written in digits and as a word is stated twice ("which three 3-star hotels")."""
    probabilities = probabilities or {}
    likely = {option: name for option, name in mapping.items() if probabilities.get(option, 0.0) >= WORDED_SHARE}
    return {**scores, **{coordinate(SLOT_WORDED, name.split(":", 1)[1]): score for name, score in added_scores({}, likely, probabilities).items() if score > 0}}


def value_set_scores(scores: Mapping[str, float], asked: NamedSets, probabilities: Mapping[str, float] | None,
                     linked: frozenset[tuple[str, str]] = frozenset()) -> dict[str, float]:
    """Each value the set question asked about at W * (log P(in) - log P(not in)), P(in) summed over the sets holding it,
    in place of its term against none; values not asked keep theirs. A key and the column it keys into hold the same
    values (linked: pairs of "<table>.<position>" column ids, both ways, engine/program/connected.py linked_columns): the
    API splits such a value between the two columns and each falls below one half though the question names it, so a
    value's P(in) sums the sets holding it or the same text in a column linked to its own. The same text in columns of
    two names no key links stays two values; in columns of one name it is one (value_set_question), on each table."""
    out, names, sets = dict(scores), asked.names, asked.sets
    if not probabilities or not names:
        return out
    keys = [_set_key(at) for at in range(len(sets))]
    parts = [{(name.split(":", 1)[-1].partition("=")[0], name.partition("=")[2]) for name in held} for held in names]
    for i, held in enumerate(names):
        same = {j for j in range(len(names)) if j == i or any(text == other and (column, beside) in linked for column, text in parts[i] for beside, other in parts[j])}
        inside = sum(probabilities.get(key, 0.0) for key, members in zip(keys, sets) if same & set(members))
        inside = min(max(inside, P_FLOOR), 1 - P_FLOOR)
        out.update({name: W * (math.log(inside) - math.log(1 - inside)) for name in held})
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


def listed_scores(scores: Mapping[str, float], asked: NamedSets, probabilities: Mapping[str, float] | None, counted: bool) -> dict[str, float]:
    """What the set question holds of how many values are named together, each at W * (log P(so many) - log P(fewer)) where
    that is positive. named:<n>: a list of n of them, more than NAMED_VALUES_MOST, where that is the likeliest set, and
    the decoder keeps n values of a column and not six. named:many, where the reading counts them so (``counted``): "list
    everyone except Ann, Bo and Cy" named the three at 0.99 here and none at 0.50 beside three at 0.48 in the count, and
    the list left out Cy alone (made-up contacts, 2026-12-27)."""
    held = [(len(members), (probabilities or {}).get(_set_key(at), 0.0)) for at, members in enumerate(asked.sets)]
    of = lambda least: W * (_log(sum(p for size, p in held if size >= least)) - _log(1.0 - min(sum(p for size, p in held if size >= least), 1.0)))     # noqa: E731
    out, longest = dict(scores), max(held, key=lambda option: (option[1], -option[0]), default=(0, 0.0))[0]
    said = ([(MANY_NAMED, 3)] if counted else []) + ([(str(longest), NAMED_VALUES_MOST + 1)] if longest > NAMED_VALUES_MOST else [])
    for name, least in said:
        name, term = coordinate(SLOT_NAMED, name), round(of(least), SCORE_DIGITS)
        if term > max(out.get(name, 0.0), 0.0):
            out[name] = term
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


def peer_set_scores(scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], catalog: Catalog, late: bool = False) -> dict[str, float]:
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
    asks to compare; TableIndex.header_sets). For the late lists (``late``) three or more, each read above the uniform
    share, need hold no more than NAMED_PEERS_MASS of what the answer gives to columns: no one column is what a question
    asks that adds three, and the answer says so. "What do the breast, lung and colorectal rates add up to" read none
    of them at 0.68 and the three rates at 0.12, 0.10 and 0.08, every other column under 0.005, and was answered with
    two of the three (the generated sweep, 2026-12-25). And where the reading asks for an addition, the set's own total
    is that addition: a calculation sets two figures against each other and adds no third, so the form of one figure
    holds what the calculation and its plus hold.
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
        answered = sum(read.values()) if late and not paired and all(scores.get(names[position], 0.0) > 0 for position in held) else 1.0
        if len(held) < max(2 if paired else NAMED_PEERS_LEAST, len(listed)) or sum(read[names[position]] for position in held) < NAMED_PEERS_MASS * answered:
            continue
        if paired or any(set(held) < set(peers) for peers in index.peer_sets):
            hold(table.id, held, sum(scores.get(names[position], 0.0) for position in held))
            addition = [scores.get(name, 0.0) for name in (coordinate(SLOT_FORM, CALC), coordinate(SLOT_CALC_OP, PLUS))]
            if late and not paired and min(addition) > 0:
                out[coordinate(SLOT_FORM, AGG)] = max(out.get(coordinate(SLOT_FORM, AGG), 0.0), round(sum(addition), SCORE_DIGITS))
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


def counted_period_scores(scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The months or quarters of a question that names two or more, as counted_value_scores reads its values: the period
    question takes one choice, so two months share its probability and each can fall below none ("were there more sales
    in january than in march": 0.28 and 0.16 against none's 0.55)."""
    counts, spans = fields.get("period_count"), fields.get("stated_period")
    keys = [f"k{chr(97 + at)}" for at in range(len(VALUE_COUNTS))]
    if not counts or not spans or max([NONE, *keys], key=lambda option: (counts.get(option, 0.0), option == NONE)) in (NONE, keys[0]):
        return dict(scores)
    named = keys.index(max(keys, key=lambda option: counts.get(option, 0.0))) + 1
    term = W * (_log(sum(counts.get(option, 0.0) for option in keys[1:])) - _log(max(counts.get(NONE, 0.0), counts.get(keys[0], 0.0))))
    out = dict(scores)
    for option in sorted((option for option in record.periods if spans.get(option, 0.0) > 1.0 / len(spans)), key=lambda option: (-spans.get(option, 0.0), option))[:named]:
        out[record.periods[option]] = max(out.get(record.periods[option], float("-inf")), term)
    return out


def run_of_periods_scores(scores: Mapping[str, float]) -> dict[str, float]:
    """Three or more years, quarters or months the question names, each the one after the last ("for each of 2024, 2025 and
    2026"), as the one stretch they make, at their scores together: a condition holds one period of a column, and the
    breakdown by year kept 2024 alone (the generated sweep, 2026-12-25). Two periods are the two ends of a stretch, which
    the date questions read (composed_period_scores), or the two sides of a contrast."""
    out = dict(scores)
    for kind in (P_YEAR, P_QUARTER, P_MONTH):
        spans = sorted((span for span in _stated_periods(scores, kind) if span.start), key=lambda span: span.start)
        if len(spans) >= 3 and all(day_from(one.end, 1) == after.start for one, after in zip(spans, spans[1:])):
            out.setdefault(coordinate(SLOT_PERIOD, PeriodSpan(P_RANGE, spans[0].start, spans[-1].end).name), sum(scores[coordinate(SLOT_PERIOD, span.name)] for span in spans))
    return out


def yearless_scores(scores: Mapping[str, float], catalog: Catalog | None) -> dict[str, float]:
    """The months, days and stretches of a year the question writes, as they stand in a column whose days are written
    without one (Column.no_year) too: "how many races were run before July 2012" of a list of the season's races, whose
    year its title may say and its cells do not. A year alone tells such days nothing, and neither does a stretch of
    more than one."""
    yearless = {min(day for day in table.days[column.position] if day)[:4] for table in catalog.tables for column in table.columns
                if column.no_year and any(table.days[column.position])} if catalog is not None else set()
    out = dict(scores)
    for year in sorted(yearless):
        held = months_of(next((held for held in sheet_years(catalog) if held[:4] == year), year))
        moved = lambda day: day if day in (PERIOD_FIRST, PERIOD_LAST) else held[int(day[5:7])] + day[7:]     # noqa: E731
        for name, score in scores.items():
            span = period_from_name(name.split(":", 1)[1]) if score > 0 and name.startswith(f"{SLOT_PERIOD}:") else None
            years = {day[:4] for day in (span.start, span.end or span.start) if day not in (PERIOD_FIRST, PERIOD_LAST)} if span is not None and span.start else set()
            if len(years) != 1 or span.kind == P_YEAR or min(moved(span.start), PERIOD_LAST) > moved(span.end or span.start):
                continue
            out.setdefault(coordinate(SLOT_PERIOD, replace(span, start=moved(span.start), end=moved(span.end or span.start)).name), score)
    return out


def _against_none(p: Mapping[str, float], option: str) -> float:
    """An option's log odds against none, W * (log p - log p(none))."""
    return W * (_log(p.get(option, 0.0)) - _log(p.get(NONE, 0.0)))


def _named_periods(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], scores: Mapping[str, float] | None = None) -> list[tuple[float, PeriodSpan]]:
    """What the relation question's answer is about, the likeliest first, each at its log odds against none: the days read
    as written in words or, with none, the months and quarters the period question read, or the count of months did
    (``scores``, counted_period_scores), of those the reading at hand holds: the kinds list's are the ones the question
    alone states (stated_period_scores). A day of a sheet of one year is written so where it is read likelier than not,
    and a month of any year is that year's (ReadingRecord.year)."""
    day_p, span_p = fields.get("written_day") or {}, fields.get("stated_period") or {}
    share = DAY_SHARE * min(1.0, DAYS_SHARED / max(1, len({day[8:] for day in record.days.values()})))
    named = [(_against_none(day_p, option), PeriodSpan(P_DAY, day, day)) for option, day in record.days.items() if not record.year or day_p.get(option, 0.0) >= share]
    if not any(term > 0 for term, _ in named):
        named = []
        for option, name in record.periods.items():
            span = period_from_name(name.split(":", 1)[1])
            if span.kind == P_MONTH and not span.start and record.year:
                span = period_from_name(months_of(record.year)[span.month])
            if span.kind in (P_MONTH, P_QUARTER) and span.start and (scores is None or name in scores):
                named.append((max(_against_none(span_p, option), (scores or {}).get(name, 0.0)), span))
    return sorted(((term, span) for term, span in named if term > 0), key=lambda item: (-item[0], item[1].start))


def composed_period_scores(scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The period the three date questions say together, as a coordinate the reading does not already hold. With no
    relation (or "on") each named day (_named_periods) is a period of its own; with a relation likelier than none the period
    is everything before, up to, from or after the likeliest named day, or each month or quarter read, or the range between
    the two likeliest, its term the smaller of the relation's and the named one's log odds against none: "due before
    April 2024" over a sheet that begins in January was read as the first quarter (0.59) before April (0.27), and the days
    before that quarter alone were offered (2026-12-26). A run of months the two run questions name
    (_run_of_months), under the relation between, is that range, unless the question names two days: "between March 5 and
    June 15" was read as March through June (1,335 for 1,155: made-up sheets, 2026-12-25)."""
    relation_p, named = fields.get("date_relation") or {}, _named_periods(record, fields, scores)
    run = _run_of_months(record, fields, _against_none) if sum(span.kind == P_DAY for _, span in named) < 2 else None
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
    for t, span in () if held <= 0 or relation in ("on", "between") else named[:1] if named[0][1].kind == P_DAY else named:
        if (beside := _beside(span, relation)) is not None:
            added[beside.name] = min(held, t)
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
    stated_period_question lists the two one after the other, and one alone at the calendar's own ends."""
    spans, out = [(option, period_from_name(name.split(":", 1)[1])) for option, name in periods.items()], []
    for (first, one), (second, other) in zip(spans, spans[1:]):
        if not one.kind == other.kind == P_RANGE:
            continue
        if one.start == other.start == PERIOD_FIRST:
            kept, left, side, begins, ends = second, first, "before", day_from(one.end, 1), other.end
        elif one.end == other.end == PERIOD_LAST:
            kept, left, side, begins, ends = first, second, "after", one.start, day_from(other.start, -1)
        else:
            continue
        if begins is None or ends is None or begins[:4] != ends[:4]:     # "up to 9999" beside "from 9999 on": no two sides of one day or year
            continue
        out.append((kept, left, side, PeriodSpan(P_DAY if begins == ends else P_YEAR, begins, ends)))
    return out


def _next_to(periods: Mapping[str, str], named: PeriodSpan, side: str) -> tuple[str, ...]:
    """The period question's options that begin right after the named period, or end right before it."""
    spans, left = {option: period_from_name(name.split(":", 1)[1]) for option, name in periods.items()}, _beside(named, side)
    return tuple(option for option, span in spans.items() if left is not None and span.start and (span.start == left.start if side == "after" else (span.end or span.start) == left.end))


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


def said_spans(question: str, written: bool = False) -> list[str]:
    """The question's own word spans of one to SAID_SPAN_WORDS words, as written (the readers' WORD pattern, case kept),
    each distinct span (folded, or as written where ``written``) once, in the order it first stands; at most
    SAID_OPTIONS_MOST. The part call offers them as written (part_record): "how many players have a name starting with
    the letter A" holds the letter A beside the article of "have a name", one span folded, and the call chose "letter
    A", which no name starts with (the generated sweep, 2026-12-24)."""
    words = WORD.findall(question)
    seen, out = set(), []
    for size in range(1, SAID_SPAN_WORDS + 1):
        for at in range(len(words) - size + 1):
            span = " ".join(words[at:at + size])
            key = span if written else fold(span)
            if key not in seen:
                seen.add(key)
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
                  asked_sets: NamedSets = NamedSets(), set_probabilities: Mapping[str, float] | None = None,
                  said_words: Mapping[str, str] | None = None, said_fields: Mapping[str, Mapping[str, float]] | None = None,
                  linked: frozenset[tuple[str, str]] = frozenset(), order_fields: Mapping[str, Mapping[str, float]] | None = None,
                  catalog: Catalog | None = None, scales: Collection[int] = (), held_texts: Mapping[str, str] | None = None,
                  held: Mapping[str, float] | None = None, weekdays: Mapping[str, float] | None = None,
                  part_spans: Mapping[str, str] | None = None, part_fields: Mapping[str, Mapping[str, float]] | None = None,
                  late: bool = False, written: tuple[WrittenRecord, Mapping[str, Mapping[str, float]]] | None = None,
                  lines: tuple[LinesRecord, Mapping[str, Mapping[str, float]], bool] | None = None,
                  absence: tuple[Mapping[str, str], Mapping[str, float]] | None = None,
                  amount: tuple[Mapping[str, tuple[str, int]], Mapping[str, Mapping[str, float]]] | None = None,
                  worked: tuple[Mapping[str, Sequence], Mapping[str, float]] | None = None,
                  limited: tuple[Mapping[str, Mapping[str, float]], Mapping[str, Sequence[tuple[str, int]]]] | None = None,
                  whole: tuple[Mapping[str, tuple[str, ...]], Mapping[str, Mapping[str, float]]] | None = None,
                  leftover: tuple[Mapping[str, tuple[str, ...]], Mapping[str, Mapping[str, float]]] | None = None,
                  signed: Mapping[str, float] | None = None, units: tuple | None = None,
                  cells: tuple[LineCellsRecord, Mapping[str, Mapping[str, float]]] | None = None,
                  among: tuple[AmongRecord, Mapping[str, Mapping[str, float]]] | None = None, shares: tuple[LinesRecord, Mapping[str, Mapping[str, float]]] | None = None,
                  several: tuple[Mapping[str, Mapping[str, float]], Mapping[str, Sequence[tuple[str, int]]], float] | None = None,
                  together: tuple[Mapping[str, Mapping[str, float]], Mapping[str, Sequence[tuple[str, int]]]] | None = None,
                  items: tuple[Mapping[str, tuple[str, tuple[str, ...], str]], Mapping[str, Mapping[str, float]]] | None = None,
                  asked: AskedOn | None = None,
                  stands: tuple[Mapping[str, Sequence[CompareFigure]], Mapping[str, float]] | None = None,
                  size: Mapping[str, float] | None = None, shared: tuple[SharedRecord, Mapping[str, Mapping[str, float]]] | None = None,
                  day_part: Mapping[str, float] | None = None) -> NamedReading:
    """The stock reading with the API's answers in it, applied in order: the slots' terms, the row operators, the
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
    ``order_fields``); the late list's is given none of them. ``written``: the written call's record and answers, for the
    same two readings: its date questions stand where the reading call asked none (a month written with no year), a blank
    it reads joins where that call read none, and the numbers join at the magnitudes it reads (written_magnitude_scores).
    ``lines``: the lines call's record and answers for the same two readings, with whether the list takes its columns too: a
    share it reads joins both as a number (share_scores), a line's two columns the kinds list's alone (lines_scores), as
    the copies of a column on two tables do on every late list (copies_alike). ``absence``: the absence call's options and answer, given to
    the kinds list's reading alone (absence_scores), ``amount`` the amount call's options and answers (amount_scores),
    ``worked`` the formulas over a line's columns the formula call offers and its answer (worked_scores), ``stands`` the
    ways it offers two figures of a line to stand and its answer (stands_scores),
    ``limited`` the limited call's answers and the columns each is of (limited_scores), and ``several`` the several call's
    with how far a figure of each column is asked (several_scores). ``together``: the together call's answers and the column
    each is of, ``items`` the items the lists call offers and its answers, for the late reading and the kinds list's
    (together_scores, item_scores).
    ``whole``: the whole call's columns and answers, the same for every reading (whole_scores). ``signed``: the signed
    call's answer, for the late reading and the kinds list's (signed_scores). ``shares``: the lines call's record and
    answers for the stock reading, which takes of them that a number it reads is a share, and no number or column: "half"
    is no 0.5 of a column of percents (decoder.on_scale).
    ``units``: the units call's two records and their answers, for the kinds list's reading alone: the period the question
    alone states, which holds down the one the reading call reads (stated_period_scores), the number the question
    writes in words, in place of the reading call's where it reads one (number_words_scores), the size each number is written in
    (sized_scores), the units the question writes and asks for, and the units the columns count in (unit_scores), read of the numbers at their magnitudes, the groups no
    column lists it sorts the rows into (group_scores), how a text it keeps rows by stands in them (as_words_scores), and
    what it asks of the two ends of an order (ends_scores).
    ``cells``: the cells call's record and its answers, for the same reading alone (line_cells_scores); where they ask an
    answer for each of the sheets alike, what is read of one of those is read of all (merged_scores).
    ``among``: the among call's, for the same (among_scores). ``size``: the asked-size call's answer, for the same, in
    place of the unit the order call reads (asked_size_scores). ``shared``: the shared call's record and answers, for the
    same (shared_scores). ``day_part``: the asked-part call's answer, for the same (asked_part_scores)."""
    if written is not None:
        wrote, seen = written
        dated = {name: seen[name] for name in ("run_first", "run_last", "period_count", "date_relation", "written_day") if name in seen and name not in fields}
        fields = {**fields, **dated}
        record = replace(record, questions={**record.questions, **{name: wrote.questions[name] for name in dated}}, days=record.days or wrote.days, year=wrote.years[-1] if wrote.years and dated else "")
    scores = api_scores(named.reading.scores, record, fields)
    scores = row_formula_scores(scores, record.percent, fields.get("row_formula"))
    scores = (number_words_scores(scores, units) if units is not None else {}) or worded_scores(added_scores(scores, record.numbers, fields.get("stated_number")), record.numbers, fields.get("stated_number"))
    scores = stated_period_scores(scores, record, fields, units)
    scores = added_scores(scores, record.years, fields.get("stated_year"))
    scores = value_set_scores(scores, asked_sets, set_probabilities, linked)
    if record.counted:
        scores = counted_value_scores(scores, record, fields)
        scores = named_count_scores(scores, fields)
    scores = listed_scores(scores, asked_sets, set_probabilities, written is not None)
    if written is not None:
        scores = counted_period_scores(scores, record, fields)
        for year in written[0].years[:-1] if record.year else ():
            scores = composed_period_scores(scores, _in_year(record, year), fields)
    scores = composed_period_scores(scores, record, fields)
    scores = scores | {coordinate(SLOT_SETTLED, named): W for named in fields.get(SETTLED, ())}
    if asked is not None:
        scores = counted_from_day_scores(scores, asked)
    if written is not None:
        scores = yearless_scores(run_of_periods_scores(scores), catalog)
    if written is not None and all(scores.get(coordinate(SLOT_BLANK, held), 0.0) <= 0 for held in WRITTEN_BLANK.values()):
        scores = {name: score for name, score in scores.items() if name not in {coordinate(SLOT_BLANK, held) for held in WRITTEN_BLANK.values()}}
        scores = added_scores(scores, {option: coordinate(SLOT_BLANK, held) for option, held in WRITTEN_BLANK.items()}, written[1].get("written_blank"))
    if written is not None:
        scores = rate_scores(scores, named.reading.plain, written[1].get("rate_per"))
        scores = signed_scores(scores, signed)
    if late:
        scores = weekday_scores(scores, weekdays)
    if said_words and said_fields:
        scores = said_scores(scores, said_words, said_fields)
    if held_texts:
        scores = holds_scores(scores, held_texts, held)
    if late and part_spans and catalog is not None:
        scores = part_scores(scores, part_spans, part_fields, catalog)
    if items is not None and catalog is not None:
        scores = item_scores(scores, *items, catalog)
    if order_fields:
        scores = order_scores(scores, order_fields)
        if late:
            scores, order_fields = time_in_words(*length_in_parts(scores, order_fields, named.reading.plain))
            scores = compared_scores(scores, order_fields, named.reading.plain)
            scores = clock_scores(scores, order_fields)
            scores = kinds_scores(scores, order_fields if lines is None else one_over_groups(order_fields, lines[1]))
            scores = marked_scores(scores, order_fields)
        else:
            scores = states_scores(scores, order_fields, named.reading.plain)
        magnitude = order_fields.get("number_magnitude")
        scores = magnitude_scores(scores, magnitude, scales, late) if written is None else written_magnitude_scores(scores, magnitude, written, scales)
    if lines is not None:
        lined, seen, paired = lines
        scores = share_scores(scores, stated_shares(lined, seen), named.reading.scores)
    if shares is not None:
        scores = {**scores, **{coordinate(SLOT_STATED_SHARE, number_text(percent)): term for percent, _parts, term in stated_shares(*shares)}}
    if late and order_fields:
        scores = figures_scores(scores, order_fields)     # once every number the question states is read, a share in words too
    if lines is not None:
        scores = lines_scores(scores, lined, seen) if paired else scores
    if units is not None:
        scores = ends_scores(as_words_scores(sized_scores(scores, units, scales), units[1]), units[1])
        scores = group_scores(unit_scores(scores, units), units, catalog)
    if cells is not None:
        scores = line_cells_scores(scores, cells, catalog)
    if among is not None:
        scores = among_scores(scores, among)
    if shared is not None:
        scores = shared_scores(scores, shared, catalog)
    if catalog is not None:
        scores = section_scores(scores, record, fields, catalog)
        scores = peer_set_scores(scores, record, fields, catalog, written is not None)
        scores = together_scores(scores, *together) if together is not None else scores
        scores = copies_alike(scores, catalog) if late else scores
        scores = absence_scores(scores, *absence, named.reading.plain, catalog) if absence is not None else scores
        scores = amount_scores(scores, *amount, catalog) if amount is not None else scores
        scores = worked_scores(scores, *worked) if worked is not None else scores
        scores = stands_scores(scores, *stands) if stands is not None else scores
        scores = limited_scores(scores, *limited, named.reading.scores) if limited is not None else scores
        scores = several_scores(scores, *several, catalog) if several is not None else scores
    scores = whole_scores(scores, *whole) if whole is not None else scores
    scores = leftover_scores(scores, *leftover) if leftover is not None else scores
    scores = merged_scores(scores, catalog) if cells is not None and catalog is not None else scores     # once all that is read of a column stands
    scores = asked_size_scores(scores, size) if size is not None else scores
    scores = asked_part_scores(scores, day_part) if day_part is not None else scores
    reading = Reading(scores, named.read.question, named.reading.digits)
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
# one-number programs so (engine/program/language.py Stated). Of units this call reads billions and trillions alone; the
# size a question asks its figures in, whichever it is, is the asked-size call's (asked_size_record).
# The question must say to round: a count is a whole number without being asked rounded, and a wording that offered "a
# whole number" was chosen for "how many drivers were retired", whose stated twins took the choice's mass from the count.
PLACES_QUESTION = ("Does the question itself say to round its answer (rounded to two decimal places, to the nearest whole "
                   "number, to one decimal)? Choose the rounding it states. none if it does not say to round, whatever "
                   "kind of number its answer is: a count, a year or an amount asked plainly is not asked rounded.")
PLACES_OPTIONS = {"p00": "rounded to the nearest whole number", "p01": "rounded to 1 decimal place", "p02": "rounded to 2 decimal places",
                  "p03": "rounded to 3 decimal places", "p04": "rounded to 4 decimal places", "p11": "rounded to the nearest ten",
                  "p12": "rounded to the nearest hundred", "p13": "rounded to the nearest thousand", "p14": "rounded to the nearest ten thousand",
                  "p15": "rounded to the nearest hundred thousand", "p16": "rounded to the nearest million"}
PLACES_OF = {"p00": 0, "p01": 1, "p02": 2, "p03": 3, "p04": 4, "p11": -1, "p12": -2, "p13": -3, "p14": -4, "p15": -5, "p16": -6}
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
MAGNITUDES = {"g02": 2, "g03": 3, "g04": 4, "g05": 5, "g06": 6, "g07": 7, "g08": 8, "g09": 9, "g12": 12}       # option -> the power of ten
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
    # a late reading holds the number at its full size too: a table's unit is what one of its headers says, and need not be
    # every column's ("Valuation ($bn)" beside Revenue in full: "over 2 million" was read above 2 and above 0.002 alone)
    powers = sorted({MAGNITUDES[best] - scale for scale in (*(scales or (0,)), *((0,) if late else ()))}, reverse=True)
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
            # (its first "=" ends the number: the comparison may hold one itself, and "at least 1 million but under 2 million"
            # carried no comparison to its sizes, so no list held the range)
            own = [(bound.partition("=")[2], held) for bound, held in scores.items() if bound.startswith(f"{SLOT_BOUNDS}:{number_text(number)}=")]
            for power in powers:
                sized = number_text(number * Decimal(10) ** power)
                out.setdefault(coordinate(SLOT_NUMBER, sized), score)
                if late:
                    out.setdefault(coordinate(SLOT_SIZED, sized, number_text(number)), score)
                for op, held in own:
                    out.setdefault(coordinate(SLOT_BOUNDS, sized, op), held)
    return out


def written_magnitude_scores(scores: Mapping[str, float], probabilities: Mapping[str, float] | None, written: tuple[WrittenRecord, Mapping[str, Mapping[str, float]]],
                             scales: Collection[int]) -> dict[str, float]:
    """A late reading's numbers at the magnitudes the question writes them in. A number asked on its own
    (EACH_MAGNITUDE_QUESTION) joins at its own: "between 400k and 1 million" is 400,000 and 1,000,000, where one choice for
    the whole question sized both alike and compared with 1,000 and 400,000; one the question writes once, at the likeliest
    alone ("between 1 lakh and 1.5 million" gave the 1 a tenth of a chance to be millions, and counted from 1,000,000). The others join at the order call's one
    magnitude (``probabilities``) and at each the question is read to write (WRITTEN_MAGNITUDE_QUESTION), and so do those asked
    where such a magnitude is no asked number's. One that stands alone is one of it ("over a million euros" writes no
    number to multiply, and every line was counted, 26,026 for 1,955), at W * (log p - log p(none))."""
    record, fields = written
    alone, one, numbers = fields.get("magnitude_alone") or {}, coordinate(SLOT_NUMBER, "1"), f"{SLOT_NUMBER}:"
    term = W * (_log(alone.get("alone", 0.0)) - _log(alone.get(NONE, 0.0)))

    def writes(answer: Mapping[str, float]) -> list[str]:
        return [option for option in sorted(WRITTEN_MAGNITUDES) if answer.get(option, 0.0) > max(answer.get(NONE, 0.0), MAGNITUDE_FLOOR)]

    def at(held: Collection[str], answer: Mapping[str, float] | None) -> dict[str, float]:
        return magnitude_scores({name: score for name, score in scores.items() if not name.startswith(numbers) or name in held}, answer, scales, True)
    said = digits_stated(record.state["question"])
    own = {}
    for field, text in record.amounts.items():
        answer = fields.get(field) or {}
        held = writes(answer)
        own[coordinate(SLOT_NUMBER, text)] = held if said.count(float(text)) > 1 else sorted(held, key=lambda option: -answer[option])[:1]
    read = writes(fields.get("written_magnitude") or {})
    others = [name for name in scores if name.startswith(numbers) and name not in own]
    loose = [option for option in read if term <= 0 and not any(option in held for held in own.values())]
    out = dict(scores)
    for more in (at(others, probabilities), *(at(others, {option: 1.0}) for option in read), *(at((name,), {option: 1.0}) for name, held in own.items() for option in held),
                 *(at(own, {option: 1.0}) for option in loose if own)):
        for name, score in more.items():
            out.setdefault(name, score)
    for option in read if term > 0 else ():
        for name in magnitude_scores({one: 1.0}, {option: 1.0}, scales, True):
            if name != one:
                out[name] = max(out.get(name, 0.0), term)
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
# Chinese, Japanese and Korean sheets count in ten thousands and hundreds of millions, Indian ones in lakhs and crores. With no
# option for them "(₹ lakh)" and "单位：万元" stood for figures in full, and exports of "more than 50 crore" were those above 500 of a
# sheet in lakhs, 5,000; and "miles de millones", billions, was read as millions (made-up sheets, 2026-12-27; of 86 headings in many
# languages 63 were read right, with these all). They are asked of in a request of its own beside the first (answer.scales_of):
# among that one's options they moved what it reads of 13 of 692 workbooks that write none of them, the number of mines of a table
# in "thousand short tons" to thousands of mines; asked by itself, of none.
OTHER_SCALE_QUESTION = ("Does this table write its figures in ten thousands (万), in lakhs, in crores, in hundreds of millions (億) or in thousands of millions "
                        "(miles de millones), as its title or its headers say in any language? none if it writes them in another unit (thousands, millions, "
                        "billions), in full, or nothing says.")
OTHER_SCALE_OPTIONS = {"g04": "ten thousands: each figure counts ten thousands (万)", "g05": "hundreds of thousands: each figure counts hundreds of thousands (lakh)",
                       "g07": "ten millions: each figure counts ten millions (crore)", "g08": "hundreds of millions: each figure counts hundreds of millions (億)",
                       "g09": "thousands of millions: each figure counts thousands of millions (miles de millones)"}
OTHER_SCALE = "other_"     # ... under the name of the table's question in the first
COLUMN_SCALES = dict(sorted({**OTHER_SCALE_OPTIONS, **SCALE_OPTIONS}.items()))     # every unit a column is asked of (unit_record)
# One table may write its columns in several units: "GDP (billion USD)" beside "Population (millions)", "thousands of dollars"
# under the police services and "number" under the residents. Its one unit was then a guess for every column, and GDP over
# people came to 88.27 dollars a head for 88,273. Such a table says so, and each number column is asked by itself (unit_record).
SCALE_MIXED = "gmx"
SCALE_MIXED_OPTION = ("its columns differ: some of them count in a unit of magnitude of their own (one header says millions, or "
                      "thousands), and others in another one or in full")
# ... and is shown some figures of each: a sheet writes the unit once and means it of every column that counts the same thing
# ("Revenue ($M)", "Profit", "Employees"). Asked by its own header alone, Profit stood in full, and a margin of 130 over 1,200
# would have come out a million times too small (made-up sheets, one of them Spanish: 27 of 32 columns right, 32 so asked).
UNIT_QUESTION_OF = ('In what unit of magnitude are the figures of the column headed "{header}" written? A unit is stated in that header, in the '
                    "table's title or the lines over it, or in the header of another column that counts the same thing in figures of the "
                    "same size (a cost beside a revenue in millions is in millions too). none if they are written in full, are a share, a "
                    "rate or a year.")
UNIT_FIGURES = 4           # the figures shown of each column, its first
UNIT_SHARE = 0.1           # the columns are asked one by one where the API gives the table this much for "its columns differ"
UNIT_COLUMNS_MOST = 40     # ... at most this many of the workbook's, in its order
SCALE_TABLES_MOST = 12
SCALE_HEADERS_MOST = 12
SCALE_LINES_MOST = 6       # the lines written over a table's header beside its title: "In millions of dollars" is the second of two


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
        tables[key] = {**_titled(table), "number columns": numbers[:SCALE_HEADERS_MOST]}
        mixed = {SCALE_MIXED: SCALE_MIXED_OPTION} if len(numbers) > 1 else {}
        questions[key] = {"instructions": f"Table {key}. {SCALE_QUESTION}", "criteria": {**SCALE_OPTIONS, **mixed, NONE: "written in full, or nothing says"}}
        keys[key] = table.id
    return {"tables": tables}, questions, keys


# A line that names its currency in a column of codes ("Currency": usd, inr, eur) holds amounts that do not add to another
# line's, so a figure there is given for each currency (decoder._per_unit). Nothing in the cells tells those amounts from the
# numbers of other things beside them, and every column's were: "What is the total weight of all shipments?" was the kilos
# charged in pounds, in euros and in dollars, and the hours worked were three figures too, each likely correct (made-up
# sheets, 2026-12-29). So what each column holds is asked; one that is held to be no money is one figure.
TALLY_QUESTION = 'Each row of table {key} names a currency in its column "{codes}". What are the numbers of its column "{header}" ({figures}, ...)?'
TALLY_OPTIONS = {"money": "money in the currency its row names: a price, a pay, a cost, a fee, a tax, a balance; or what one currency is worth in another",
                 "other": "no money: how many, how heavy, how long or how far something is, a time, an age, a share, a score, or a number that names something",
                 NONE: "cannot tell"}
TALLY_FLOOR = 0.5
TALLY_FIGURES = 3         # the first figures its question names; its cells beside the others' stand in STATE


def tally_records(catalog: Catalog) -> list[tuple[dict, dict, dict[str, tuple[tuple[str, ...], str]]]]:
    """[(STATE, questions, question key -> (the ids of the tables its answer is told of, the column's folded header))] of the
    calls that ask whether the numbers beside a column of currency codes (TableIndex.currency_column) are money: a question a
    header of each schema, whose other tables' columns so headed are told the same (tabs alike and the table they are read
    as), CURRENCY_ASKED_MOST a call. Not of a column that states its currency. None for a workbook with no such column."""
    schemas: dict[tuple[str, ...], tuple[CatalogTable, list[str], list[int]]] = {}
    for table in catalog.tables:
        index = index_of(table)
        if table.kind not in (KIND_TABLE, KIND_FAMILY) or index.currency_column is None:
            continue
        asked = [position for position in index.number_columns if table.columns[position].name and position not in table.knowledgebase and not index.states_currency(position)]
        if asked:
            schemas.setdefault(tuple(table.columns[position].name for position in (index.currency_column, *asked)), (table, [], asked))[1].append(table.id)
    columns = [(f"s{at:02d}", table, tuple(ids), position) for at, (table, ids, asked) in enumerate(schemas.values()) for position in asked]
    records = []
    for part in (columns[at:at + CURRENCY_ASKED_MOST] for at in range(0, len(columns), CURRENCY_ASKED_MOST)):
        tables, questions, told = {}, {}, {}
        for key, table, ids, position in part:
            if key not in tables:
                beside = {index_of(table).currency_column, *(at for of, _table, _ids, at in part if of == key)}
                shown = [column for column in table.columns if column.position in beside or column.position < UNIT_HEADERS_MOST and column.position not in table.knowledgebase]
                tables[key] = {**_titled(table), "columns": [{"header": column.name[:OPTION_CHARS], "cells": _cells_written(table.table, column.position, CURRENCY_CELLS)} for column in shown]}
            option = f"k{len(questions):02d}"
            header = table.columns[position].name
            told[option] = (ids, fold(header))
            questions[option] = {"instructions": TALLY_QUESTION.format(key=key, codes=table.columns[index_of(table).currency_column].name[:OPTION_CHARS], header=header[:OPTION_CHARS],
                                                                       figures=", ".join(_cells_written(table.table, position, TALLY_FIGURES))), "criteria": dict(TALLY_OPTIONS)}
        records.append(({"tables": tables}, questions, told))
    return records


def tallies_told(fields: Mapping[str, Mapping[str, float]], told: Mapping[str, tuple[tuple[str, ...], str]]) -> dict[str, set[str]]:
    """{table id: the folded headers of its columns whose numbers are no money} of an answered call of tally_records."""
    out: dict[str, set[str]] = {}
    for option, (ids, header) in told.items():
        if (fields.get(option) or {}).get("other", 0.0) >= TALLY_FLOOR:
            for table_id in ids:
                out.setdefault(table_id, set()).add(header)
    return out


def _titled(table: CatalogTable) -> dict:
    """What a sheet says over a table: its tab, its title and the other lines over its header."""
    title = table.table.name
    # a table's unit stands as often on a line of its own under the title ("U.S. International Trade ..." over "In
    # millions of dollars. Seasonally adjusted"): asked from its title alone, "a deficit over $60 billion" was compared
    # with 60 and with 60,000,000,000 on a table of millions, and kept no month (the generated sweep, 2026-12-25)
    over = [text for text in dict.fromkeys(text[:TITLE_CHARS] for _address, text in table.table.context.titles) if text not in (title, title[:TITLE_CHARS], table.tab)]
    return {"tab": table.tab, **({"title": title[:TITLE_CHARS]} if title and title != table.tab else {}), **({"lines over it": over[:SCALE_LINES_MOST]} if over else {})}


def other_scale_questions(keys: Mapping[str, str]) -> dict[str, dict]:
    """The questions of the scale call's second request, over the first's STATE: of each table that one asks of (``keys``), does
    it write its figures in a unit the first has no option for?"""
    return {f"{OTHER_SCALE}{key}": {"instructions": f"Table {key}. {OTHER_SCALE_QUESTION}", "criteria": {**OTHER_SCALE_OPTIONS, NONE: "none of these"}} for key in keys}


def table_scales(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, str]) -> dict[str, int]:
    """Each asked table's power of ten: the magnitude the API holds likelier than none, than every other and than several
    units side by side (SCALE_MIXED), else 0. ``fields``: the answers of both requests."""
    return {table_id: _unit_said(fields.get(key) or {}, fields.get(f"{OTHER_SCALE}{key}") or {}) for key, table_id in keys.items()}


def _unit_said(*answers: Mapping[str, float]) -> int:
    """The power of ten of the unit the API holds likeliest, of the answers on one table or column, each unit likelier than its own
    answer's none; 0 where there is none or the columns' units are likelier to differ."""
    read = {(answer[option], option) for answer in answers for option in answer if option in COLUMN_SCALES and answer[option] > max(answer.get(NONE, 0.0), P_FLOOR)}
    held, best = max(read, key=lambda one: (one[0], -MAGNITUDES[one[1]]), default=(0.0, None))
    return MAGNITUDES[best] if best is not None and held > max(answer.get(SCALE_MIXED, 0.0) for answer in answers) else 0


def unit_record(catalog: Catalog, fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, str]) -> tuple[dict, dict, dict[str, tuple[str, str]]]:
    """(STATE, questions, question key -> (table id, folded header)) of the call that asks the unit of each number column
    of the tables whose columns differ, as the scale call (its answers ``fields``, its questions' tables ``keys``) says.
    No question where every table writes one unit."""
    tables: dict[str, dict] = {}
    questions: dict[str, dict] = {}
    asked: dict[str, tuple[str, str]] = {}
    for key, table_id in keys.items():
        if (fields.get(key) or {}).get(SCALE_MIXED, 0.0) < UNIT_SHARE:
            continue
        table = catalog.table(table_id)
        shown: dict[str, list[str]] = {}
        for position, column in enumerate(table.table.columns):
            if column.kind == V_NUMBER and len(shown) < UNIT_COLUMNS_MOST - len(asked):
                shown.setdefault(column.name, [text for text in table.written[position][:LINES_PER_TABLE] if text][:UNIT_FIGURES])
        tables[key] = {**_titled(table), "number columns": {header[:OPTION_CHARS]: figures for header, figures in shown.items()}}
        for header in shown:
            option = f"m{len(asked):02d}"
            questions[option] = {"instructions": f"Table {key}. {UNIT_QUESTION_OF.format(header=header[:OPTION_CHARS])}",
                                 "criteria": {**COLUMN_SCALES, NONE: "written in full, a share, a rate or a year, or nothing says"}}
            asked[option] = (table_id, fold(header))
    return {"tables": tables}, questions, asked


def column_units(fields: Mapping[str, Mapping[str, float]], asked: Mapping[str, tuple[str, str]]) -> dict[str, dict[str, int]]:
    """{table id: {a number column's folded header: the power of ten of its unit, 0 in full}} of the unit call's answers."""
    out: dict[str, dict[str, int]] = {}
    for option, (table_id, header) in asked.items():
        out.setdefault(table_id, {})[header] = _unit_said(fields.get(option) or {})
    return out


NONE_COLUMNS_MOST = 60     # columns asked which of their texts say there is none, in the workbook's order
NONE_VALUES_MOST = 24      # ... each of at most this many of its texts, half of them its commonest and half its shortest
NONE_VALUE_CHARS = 32      # ... none longer than this: a sentence is no such text
NONE_SHARE = 0.25          # a text says there is none where the API gives it this much and "no" less than half; two such texts of a column share it
NONE_QUESTION = ('A column of a table is headed "{header}" and holds {many} different texts, the ones listed among them. Does one of the '
                 "listed say that a line has none of what the column names, or that it is not known, not given or does not apply, where the "
                 "column's other texts name one?")
NONE_OPTION = "no: each of the listed names one, or answers yes or no"
NONE_REST = "rest"         # ... the one option that is neither: a text that says something of other lines
NONE_REST_OPTION = "no, though one of the listed is the rest of them taken together (\"other\"), a total or an average of them, or a heading or a note"


def none_record(catalog: Catalog) -> tuple[dict, dict, dict[str, tuple[str, tuple[str, ...]]]]:
    """(STATE, questions, question key -> its column's folded header and the folded texts its options are of) of the call
    that asks which texts of a column say that a line has none of what the column names: one question per header, over
    every table of the workbook that has it, of a text column of three different texts or more. Empty questions where
    no column holds a text to ask of.

    "None" on five of twelve seasons is no cable network, and "how many seasons had both a cable network and a radio
    station" counted the season without a radio station, since the one "other than None" the question could be read to
    hold went to the other column; "N/A" and "unknown" were named among sources, counties and regions. No list of such
    words is kept: the API is shown the column's own texts, and "NA" among the territories EMEA, APAC and Japan names
    North America. Over the 86 tables of the generated sweep (2026-12-25) "None", "N/A" and "unknown", one of them or
    two together, stand at 0.85 or above in the 18 columns that write them, and "other", a kind of its own, at 0.14 or below in every column: without
    the option of its own (NONE_REST) it stood at 0.55 to 0.88 in three."""
    headers, counted, spelled = _texts_by_header(catalog)
    questions: dict[str, dict] = {}
    keys: dict[str, tuple[str, tuple[str, ...]]] = {}
    for header, counts in counted.items():
        texts = [text for text in counts if len(text) <= NONE_VALUE_CHARS and not any(letter.isdigit() for letter in text)]
        if len(counts) < 3 or not texts:
            continue
        if len(keys) == NONE_COLUMNS_MOST:
            break
        texts.sort(key=lambda text: (-counts[text], len(text), text))
        common, rest = texts[:NONE_VALUES_MOST // 2], sorted(texts[NONE_VALUES_MOST // 2:], key=lambda text: (len(text), text))
        texts = common + rest[:NONE_VALUES_MOST - len(common)]
        key = f"n{len(keys):02d}"
        questions[key] = {"instructions": NONE_QUESTION.format(header=_both_ends(headers[header], GROUP_VALUE_CHARS), many=len(counts)),
                          "criteria": {**{f"v{at:02d}": f'"{spelled[header, text]}"' for at, text in enumerate(texts)}, NONE_REST: NONE_REST_OPTION, NONE: NONE_OPTION}}
        keys[key] = (header, tuple(texts))
    return {}, questions, keys


def none_texts(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple[str, tuple[str, ...]]]) -> dict[str, tuple[str, ...]]:
    """{a column's folded header: its folded texts that say there is none}, from the none call's answers."""
    out: dict[str, tuple[str, ...]] = {}
    for key, (header, texts) in keys.items():
        probabilities = fields.get(key) or {}
        if probabilities.get(NONE, 0.0) + probabilities.get(NONE_REST, 0.0) >= 0.5:
            continue
        held = tuple(text for at, text in enumerate(texts) if probabilities.get(f"v{at:02d}", 0.0) >= NONE_SHARE)
        if held:
            out[header] = held
    return out


# A line for what is left over beside the things a column names: "Undistributed" among the states, "all other HHE
# institutions" among ten named, a police force's headquarters among the provinces. Which state leans on companies the most
# was "Undistributed", five provinces' police spending fell for four, and the state with over 20,000 pilots numbered
# fifteen with "Outside United States" (the generated sweep, 2026-12-25). Two looks, since one question of a whole column
# picks its oddest text: "DC" among the states stood at 0.66 and 'Hong Kong' among the countries at 0.63, and each asked
# of by itself is one more thing like the others (0.95 and 0.97), where the leftover lines stand at 0.61 to 0.96.
LEFT_COLUMNS_MOST = 60     # columns asked, in the workbook's order
LEFT_VALUES_MOST = 80      # ... each of at most this many of its texts: the first and the last it lists, its longest, others drawn evenly
LEFT_TEXTS_MOST = 400      # a column of more different texts names no such few things
LEFT_ENDS = 10
LEFT_SHARE = 0.05          # a text its column's question gives this much is asked of by itself,
LEFT_ASKED_MOST = 4        # ... the likeliest of a column, at most this many,
LEFT_BESIDE = 2            # ... with those the column first lists within this many of it: such lines stand together ("International", "Undistributed"),
LEFT_OTHERS = 5            # ... beside this many others of the column
LEFT_QUESTION = ('A column of a table is headed "{header}" and holds {many} different texts, the ones listed among them. Do the listed name things of one kind (states, products, people, '
                 "industries), and one of them no thing of that kind but what is left over beside them: all the others together, those outside the list, the ones not known or not assigned to "
                 "any, an office or an area that is none of them?")
LEFT_NO = "no: each of the listed is one of that kind, a total or a group of several of them, a heading or a note, or they are of no one kind"
LEFT_TEXT_QUESTION = ('The column "{header}" of a table holds {others} and "{text}". Is "{text}" one more thing like the others there, or a line for what is left over beside them?')
LEFT_TEXT_OPTIONS = {"own": "one more thing like the others: a place, a person, a product, a kind of its own, even a small or an odd one, or one that differs from them in name only",
                     "left": "what is left over beside them: all the others together, what lies outside the list, what is not known or not assigned to any of them, or an office that serves them all",
                     "neither": "neither: it says that there is none, or is a total or an average of them, a heading or a note"}


def _texts_by_header(catalog: Catalog) -> tuple[dict[str, str], dict[str, dict[str, int]], dict[tuple[str, str], str]]:
    """({a text column's folded header: the header}, {it: {each folded text of its data lines: on how many}}, {(it, a
    folded text): the text as written}), over every table of the workbook, the columns of one header together."""
    headers: dict[str, str] = {}
    counted: dict[str, dict[str, int]] = {}
    spelled: dict[tuple[str, str], str] = {}
    for table in catalog.tables:
        if table.kind != KIND_TABLE:
            continue
        for position, column in enumerate(table.columns):
            if column.kind != V_TEXT or column.col < 0 or not column.name:
                continue
            header = fold(column.name)
            headers.setdefault(header, column.name)
            counts = counted.setdefault(header, {})
            for folded, text, data in zip(table.folds[position], table.written[position], table.is_data):
                if data and folded is not None:
                    counts[folded] = counts.get(folded, 0) + 1
                    spelled.setdefault((header, folded), text or folded)
    return headers, counted, spelled


def left_record(catalog: Catalog) -> tuple[dict, dict, dict[str, tuple[str, tuple[str, ...]]]]:
    """(STATE, questions, question key -> its column's folded header and the folded texts its options are of) of the call
    that asks whether one text of a column is of a line for what is left over beside the things it names: one question
    per header, of a text column of four different texts or more. Empty questions where no column holds as many."""
    headers, counted, spelled = _texts_by_header(catalog)
    questions: dict[str, dict] = {}
    keys: dict[str, tuple[str, tuple[str, ...]]] = {}
    for header, counts in counted.items():
        if len(counts) < 4 or len(counts) > LEFT_TEXTS_MOST or len(keys) == LEFT_COLUMNS_MOST:
            continue
        texts = list(counts)
        if len(texts) > LEFT_VALUES_MOST:
            ends = {*texts[:LEFT_ENDS], *texts[-LEFT_ENDS:]}
            longest = set(sorted((text for text in texts if text not in ends), key=lambda text: (-len(text), text))[:2 * LEFT_ENDS])
            plain = [text for text in texts if text not in ends and text not in longest]
            room = LEFT_VALUES_MOST - len(ends) - len(longest)
            drawn = {plain[at * len(plain) // room] for at in range(room)}
            texts = [text for text in texts if text in ends or text in longest or text in drawn]
        key = f"r{len(keys):02d}"
        questions[key] = {"instructions": LEFT_QUESTION.format(header=_both_ends(headers[header], GROUP_VALUE_CHARS), many=len(counts)),
                          "criteria": {**{f"v{at:02d}": f'"{_both_ends(spelled[header, text], GROUP_VALUE_CHARS)}"' for at, text in enumerate(texts)}, NONE: LEFT_NO}}
        keys[key] = (header, tuple(texts))
    return {}, questions, keys


def left_text_record(catalog: Catalog, fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple[str, tuple[str, ...]]]) -> tuple[dict, dict, dict[str, tuple[str, str]]]:
    """The second look: (STATE, questions, question key -> (folded header, folded text)) of the texts the left call gives
    LEFT_SHARE or more and of those beside them, each asked of by itself beside the column's commonest others."""
    headers, counted, spelled = _texts_by_header(catalog)
    questions: dict[str, dict] = {}
    asked: dict[str, tuple[str, str]] = {}
    for key, (header, texts) in keys.items():
        shares = {text: (fields.get(key) or {}).get(f"v{at:02d}", 0.0) for at, text in enumerate(texts)}
        found = sorted((text for text in texts if shares[text] >= LEFT_SHARE), key=lambda text: -shares[text])[:LEFT_ASKED_MOST]
        listed = list(counted[header])
        near = [listed[at] for text in found for at in range(max(0, listed.index(text) - LEFT_BESIDE), min(len(listed), listed.index(text) + LEFT_BESIDE + 1))]
        plain = sorted((text for text in listed if text not in found), key=lambda text: -counted[header][text])
        for text in dict.fromkeys((*found, *near)) if len(plain) > 1 else ():
            name = f"t{len(asked):02d}"
            others = [other for other in plain if other != text][:LEFT_OTHERS]
            said = {"header": _both_ends(headers[header], GROUP_VALUE_CHARS), "text": _both_ends(spelled[header, text], GROUP_VALUE_CHARS),
                    "others": ", ".join(f'"{_both_ends(spelled[header, other], GROUP_VALUE_CHARS)}"' for other in others)}
            questions[name] = {"instructions": LEFT_TEXT_QUESTION.format(**said), "criteria": dict(LEFT_TEXT_OPTIONS)}
            asked[name] = (header, text)
    return {}, questions, asked


def left_texts(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple[str, str]]) -> dict[str, tuple[str, ...]]:
    """{a column's folded header: its folded texts of lines for what is left over}, from the second look's answers."""
    out: dict[str, tuple[str, ...]] = {}
    for key, (header, text) in keys.items():
        if (fields.get(key) or {}).get("left", 0.0) > 0.5:
            out[header] = (*out.get(header, ()), text)
    return out


# Whether a question asks of the things a column names alone, or of one of its lines for what is left over too: asked of
# each such line, beside the reading call. Whether the line is one of those things is weighed with the question, since what
# a column names is only half known at loading: "Other services (except public administration)" is an industry like the
# others (0.10 against 0.89), "Unclassified establishments" none (0.88), and how many payment methods there are may count
# "Other" or not (0.42), so both are listed.
LEFTOVER_QUESTION = ('The column "{header}" of the sheet names {examples} and others like them, and also "{text}". Does the question ask of that line too? Where it counts, ranks, compares or lists the '
                     'things the column names (which state, how many provinces, the top three fields), only if "{text}" is itself one of those things, and not a line for what is left over beside them '
                     "(the others together, the unknown or unassigned ones, those outside, an office that serves them all). Where it asks of every line there is, of the whole they add up to, or of "
                     "that line by name, yes.")
LEFTOVER_OPTIONS = {"out": "no: it asks only of the things the column names, and that line is not one of them",
                    "in": "yes: of that line as well, as one of them, as part of the whole or by its name",
                    NONE: "the question asks nothing of that column"}
LEFTOVERS_ASKED = 8        # such lines asked of at most


def leftover_record(question: str, catalog: Catalog) -> tuple[dict, dict, dict[str, tuple[str, ...]]]:
    """The leftover call, beside the reading call: of each line for what is left over beside the things a column names
    (CatalogTable.leftovers), whether the question asks of it too: (STATE, questions, {question: the coordinates its
    answer is of, one of each column that holds the line})."""
    asked: dict[tuple[str, str, tuple[str, ...]], list[str]] = {}
    for table in catalog.tables:
        for position, held in table.leftovers.items():
            written = {folded: text for folded, text in zip(table.folds[position], table.written[position]) if folded is not None and text}
            examples = tuple(dict.fromkeys(text for folded, text, data in zip(table.folds[position], table.written[position], table.is_data) if data and text and folded not in held))[:3]
            for folded in held if examples else ():
                asked.setdefault((table.columns[position].name, written.get(folded, folded), examples), []).append(coordinate(SLOT_LEFTOVER, Col(table.id, position).name, folded))
    questions, coordinates = {}, {}
    for at, ((header, text, examples), names) in enumerate(list(asked.items())[:LEFTOVERS_ASKED]):
        said = {"header": _both_ends(header, GROUP_VALUE_CHARS), "text": _both_ends(text, GROUP_VALUE_CHARS), "examples": ", ".join(f'"{_both_ends(example, GROUP_VALUE_CHARS)}"' for example in examples)}
        questions[f"leftover{at}"] = {"instructions": LEFTOVER_QUESTION.format(**said), "criteria": dict(LEFTOVER_OPTIONS)}
        coordinates[f"leftover{at}"] = tuple(names)
    return ({"question": question} if questions else {}), questions, coordinates


def leftover_scores(scores: Mapping[str, float], coordinates: Mapping[str, tuple[str, ...]], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The reading with each line the leftover call was asked of, at W * (log p(the question asks only of the things its
    column names, and it is none of them) - log p(of it too, or of nothing there))."""
    out = dict(scores)
    for name, held in coordinates.items():
        if name in fields:
            only = max(fields[name].get("out", 0.0), P_FLOOR)
            also = max(fields[name].get("in", 0.0) + fields[name].get(NONE, 0.0), P_FLOOR)
            out.update(dict.fromkeys(held, W * (math.log(only) - math.log(also))))
    return out


# What a column's cells write where nothing on the workbook says it (engine/sheet/grid.py Grid.open): "1.234" is 1,234 where the
# point sets the thousands apart, "12,5" is one number or two, "612 345 678" how many or a telephone number. The sheet's language
# and what the column holds say it, so each such column is asked once, when the workbook is prepared (engine/program/answer.py
# marks_of). Each way of writing with its two readings, and the mark its numbers are read by under each (None: no numbers to
# work with, the cells stay the names or the lists they are). {digits}: the digits of one of its cells, {number}: with the marks
# among them, {first} and {second}: what stands on either side of its comma ("12,5 kg").
COLUMN_QUESTION = 'What does "{text}" in column {key} write, going by what the column holds, the language of the sheet and what stands beside it?'
_HOW_MUCH = "the number {digits}: how many or how much, which could be added up"
_NAMES_IT = "a number that names or identifies something, which is never added up"
COLUMN_READINGS = {
    POINT_THREE: ((COMMA, "the number {digits}: the point sets the thousands apart"), (POINT, "the number {number}: the point stands before the decimals")),
    COMMA_PAIR: ((COMMA, "the number {first}.{second}: the comma stands before the decimals"), (None, "two numbers, one after the other: {first} and {second}")),
    SPACED: ((POINT, _HOW_MUCH), (None, _NAMES_IT)),
    POINTED: ((COMMA, _HOW_MUCH), (None, _NAMES_IT)),
    LED_POINT: ((POINT, "an amount or a measure: {number} of a currency or a unit, which could be added up"), (None, "a label that names something, its number never added up"))}
COLUMNS_ASKED = 24         # the columns of a table one call asks about
COLUMNS_BESIDE = 12        # the columns shown beside them, and each one's cells
CELLS_BESIDE = 3
COLUMN_HEADER_CHARS = 80
# Of a column of whole numbers with a mark between them and nothing beside them (lists.numbers_apart) it is asked what those
# are: "101,102" is two rooms under "Rooms" and one number under "Visitors", "3,1" a score, a price or two plates. The cells
# were numbers wherever they could be, and "How many plates does c have?" was 20.11 (made-up sheets, 2026-12-28).
PARTED_OTHERS = 8          # the table's other headers shown beside the column's
PARTED_QUESTION = ("The cells of column {key} write whole numbers with {mark} between them. Does such a cell hold one number, several numbers of the same kind, "
                   "or one thing told by several numbers?")
PARTED_OPTIONS = {"number": "one number, an amount or a measure: {mark} parts its decimals or its thousands",
                  "list": "several numbers, each one more of what the header names (rooms, tickets, years, pages)",
                  "one": "one thing told by several numbers together (the score of a match, coordinates, a width and a height, a version)"}


@dataclass(frozen=True)
class ColumnRecord:
    """One call about how some columns write their numbers: STATE, its questions, and {question: ({option: what a column so
    read is told (engine/sheet/grid.py Grid.told); None: its cells stand as they are}, the (tab, sheet column) of every
    column it is asked for)}."""
    state: dict
    questions: dict
    asked: dict[str, tuple[dict[str, str | None], list[tuple[str, int]]]]


def column_records(model: SheetModel) -> list[ColumnRecord]:
    """The column calls of a workbook's loading: a question for each table column whose own cells and the workbook's others
    leave open what they write (TabModel.open), over the sheet's name and title, the column's header and some of its
    numbers, and the first cells of the columns beside it; and one, in calls of their own, for each of whole numbers with a
    mark between them (PARTED_QUESTION), over the headers of its table and its cells of the most numbers. A column of one name
    written the same way on several tabs (twelve months) is asked once and read alike on each; none is left out by its place
    in the workbook. None where every column says it, as on nearly every sheet."""
    out: list[ColumnRecord] = []
    alike: dict[tuple[str, str], list[tuple[str, int]]] = {}
    numbers: dict[tuple, list[tuple[str, int]]] = {}
    for tab in model.tabs:
        held: set[int] = set()
        for table in tab.tables:
            columns = []
            for column in table.columns:
                if column.col in held:
                    continue
                if (asked := _numbers_between(table, column, tab.marks.get(column.col))) is not None:
                    held.add(column.col)
                    numbers.setdefault(asked, []).append((tab.name, column.col))
                    continue
                if column.col not in tab.open:
                    continue
                held.add(column.col)
                way, texts = tab.open[column.col]
                known = alike.get((fold(column.name), way)) if column.path else None
                if known is not None:
                    known.append((tab.name, column.col))
                    continue
                places = [(tab.name, column.col)]
                if column.path:
                    alike[(fold(column.name), way)] = places
                columns.append((column, way, texts, places))
            title = table.name
            sheet = {"sheet": tab.name, **({"title": title[:TITLE_CHARS]} if title and title != tab.name else {})}
            for at in range(0, len(columns), COLUMNS_ASKED):
                keys = {f"c{place:02d}": asked for place, asked in enumerate(columns[at:at + COLUMNS_ASKED])}
                shown = {column.position for column, *_ in keys.values()}
                beside = {column.name[:COLUMN_HEADER_CHARS]: cells for column in table.columns
                          if column.position not in shown and column.col != -1 and (cells := _cells_written(table, column.position))}
                out.append(ColumnRecord({**sheet, "columns": {key: {"header": column.name[:COLUMN_HEADER_CHARS], "cells": list(texts)} for key, (column, _way, texts, _places) in keys.items()},
                                         "beside them": dict(islice(beside.items(), COLUMNS_BESIDE))},
                                        {key: {"instructions": COLUMN_QUESTION.format(text=texts[0], key=key), "criteria": _column_options(way, texts[0])} for key, (_column, way, texts, _places) in keys.items()},
                                        {key: ({option: mark for option, (mark, _told) in zip("ab", COLUMN_READINGS[way])}, places) for key, (_column, way, _texts, places) in keys.items()}))
    asked_of = list(numbers.items())
    for at in range(0, len(asked_of), LISTING_COLUMNS):
        keys = {f"c{place:02d}": asked for place, asked in enumerate(asked_of[at:at + LISTING_COLUMNS])}
        out.append(ColumnRecord({"columns": {key: {"header": header, "other columns": list(others), "cells": list(cells)} for key, ((header, others, cells, _mark, _told), _places) in keys.items()}},
                                {key: {"instructions": PARTED_QUESTION.format(key=key, mark=LISTING_MARKS[mark]), "criteria": {option: PARTED_OPTIONS[option].format(mark=LISTING_MARKS[mark]) for option, _said in told}}
                                 for key, ((_header, _others, _cells, mark, told), _places) in keys.items()},
                                {key: (dict(told), places) for key, ((*_shown, told), places) in keys.items()}))
    return out


def _numbers_between(table: Table, column: Column, read_by: str | None) -> tuple | None:
    """What a column whose cells write whole numbers with a mark between them is asked by, where they leave open what those
    are (lists.numbers_apart): (its header, the table's others, its cells of the most numbers first, the mark, ((option, what
    the column is told of it), ...)). None of any other column. ``read_by``: the mark its numbers are read by already."""
    if column.col < 0 or column.items is not None:
        return None
    cells = [cell for line in table.lines if (cell := line.cells.get(column.position)) is not None and cell.row == line.row and cell.kind not in (V_MARKER, V_ERROR)]
    if not any(isinstance(cell.raw, str) and ("," in cell.raw or ";" in cell.raw) for cell in cells):
        return None
    texts = [cell.raw if isinstance(cell.raw, str) else number_text(cell.raw) if isinstance(cell.raw, (int, float)) else str(cell.raw) for cell in cells]
    found = numbers_apart(texts)
    if found is None:
        return None
    mark, decimals = found
    told = (*((("number", read_by or decimals),) if decimals else ()), ("list", NUMBERS + mark), ("one", NUMBERS))
    several = sorted((text for text in dict.fromkeys(texts) if mark in text), key=lambda text: -text.count(mark))      # those of the most numbers say the most
    others = [_both_ends(other.name, GROUP_HEADER_CHARS) for other in table.columns if other.col >= 0 and other is not column]
    return _both_ends(column.name, GROUP_HEADER_CHARS), tuple(others[:PARTED_OTHERS]), tuple(text.strip()[:LISTING_CHARS] for text in several[:LISTING_CELLS]), mark, told


def _cell_written(cell: Cell | None) -> str:
    """A cell as the sheet writes it, not as the engine reads it: its text, or its number between what its format shows
    beside it ("$85" of 85 shown as "$85.00"); empty where it holds nothing."""
    if cell is None or isinstance(cell.raw, str):
        return "" if cell is None else " ".join(cell.raw.split())
    before, after = cell.beside or ("", "")
    text = cell_text(cell)
    return f"{before}{text}{after}" if text else ""


def _cells_written(table: Table, position: int, most: int = CELLS_BESIDE) -> list[str]:
    """A column's first different cells, at most ``most``, as the sheet writes them (_cell_written): how another column
    writes its figures says how this one does, and "$1,240.00" says its currency."""
    held: dict[str, None] = {}
    for line in table.lines:
        text = _cell_written(line.cells.get(position))
        if text:
            held.setdefault(text[:CELL_CHARS])
        if len(held) == most:
            break
    return list(held)


def _column_options(way: str, text: str) -> dict[str, str]:
    """The two readings of a column written one way, each telling what one of its cells then writes."""
    number = written_digits(text)
    first, _, second = number.partition(COMMA)
    digits = "".join(character for character in number if character.isdigit())
    return {option: told.format(digits=digits, number=number, first=first, second=second) for option, (_mark, told) in zip("ab", COLUMN_READINGS[way])}


def column_marks(records: Sequence[ColumnRecord], answers: Sequence[Mapping[str, Mapping[str, float]]]) -> dict[str, dict[int, tuple[str, float]]]:
    """{tab: {sheet column: (what it is told, the API's probability of that reading)}} of the asked columns whose likeliest
    reading tells them something. One read as names, or as likely another way, stands as it is."""
    out: dict[str, dict[int, tuple[str, float]]] = {}
    for record, fields in zip(records, answers):
        for key, (told, places) in record.asked.items():
            said = [((fields.get(key) or {}).get(option, 0.0), mark) for option, mark in told.items()]
            (sure, mark), (other, _mark) = sorted(said, key=lambda read: -read[0])[:2]
            if mark is not None and sure > other:
                for tab, column in places:
                    out.setdefault(tab, {})[column] = (mark, sure)
    return out


GROUP_VALUES_MOST = 80     # a column asked which of its values stand for several of the others holds at most this many
GROUP_PLAIN_MOST = 24      # of a longer column, the plain values shown beside the few asked of
GROUP_WAYS_MOST = 24       # and the ways of writing asked of in one call, those most of its values are written in first
GROUP_ALIKE = " ({count} values are written so)"
GROUP_HEADER_CHARS = 80
GROUP_VALUE_CHARS = 60
GROUP_QUESTION = ('In a table, the column "{header}" holds the values listed. Is the value {key} one of the kinds the column tells '
                  "apart, or does it stand for several of the other values together (a total, all of them, a region over its members)?")
GROUP_OPTIONS = {"one": "one of the kinds the column tells apart", "group": "it stands for several of the other values together"}


def _asked_values(table, column, values: Sequence[str]) -> list[dict[str, tuple[str, ...]]]:
    """{a value to ask of: the values its answer is of}, a call each: each value of a column of at most GROUP_VALUES_MOST,
    itself. Of a longer one, one value of each way several are written ("AL Total Migration-US", of the fifty-one written so) and the
    values whose figures stand far above the others' (engine/sheet/patterns.py), among others of the column drawn evenly
    so what its plain values are is seen; none where it holds neither. A column written in many ways is asked of
    GROUP_WAYS_MOST of them a call: the full names beside a column of first names are written one way a last name, and a
    sheet of 35,000 lines asked 1,800 questions of them at once, more than a call may hold (2026-12-27)."""
    if len(values) <= GROUP_VALUES_MOST:
        return [{value: (value,) for value in values}]
    ways: dict[str, list[str]] = {}
    for value, way in label_patterns(table, column).items():
        ways.setdefault(way, []).append(value)
    commonest = [ways[way] for way in sorted(ways, key=lambda way: (-len(ways[way]), way))]
    written = {value for held in commonest for value in held}
    above = {value: (value,) for value in far_above(table, column) if value not in written}
    plain = sorted((value for value in values if value not in written and value not in above), key=lambda value: (fold(value), value))
    calls = [{min(held, key=lambda value: (fold(value), value)): tuple(held) for held in commonest[first:first + GROUP_WAYS_MOST]} for first in range(0, len(commonest), GROUP_WAYS_MOST)]
    if above:
        calls = [{**(calls[0] if calls else {}), **above}, *calls[1:]]
    for asked in calls:
        room = min(GROUP_PLAIN_MOST, GROUP_VALUES_MOST - len(asked))
        if room > 0 and plain:
            asked.update({plain[at * len(plain) // min(room, len(plain))]: () for at in range(min(room, len(plain)))})
    return calls


def group_records(catalog: Catalog) -> list[tuple[dict, dict, str, int, dict[str, tuple[str, ...]]]]:
    """The group calls of a workbook's loading: one (STATE, questions, tab, sheet column, question key -> the values its
    answer is of) for each column a value of which may stand for several of the others on a long table
    (engine/sheet/compiler.py key_values), every such column of every table, a column of more than GROUP_VALUES_MOST
    values by the few that may (_asked_values); one closed question per value asked. Two columns of one header and one
    value list make one request body: groups_of asks it once.

    No column is left out by its place in the workbook: the first draft asked the first 16, so a question's answer
    depended on where its tab stood (the Accuracy review, 2026-12-16). No sum shows a rate's "Total" among its age groups, or a count of distinct people's "All"
    among its kinds, and the lines holding it were added, averaged and ranked with the lines they stand for
    (2026-12-16); which value does is the column's own meaning, read here once, and the compiler sets its lines
    apart (S_KEY_STATED)."""
    out: list[tuple[dict, dict, str, int, dict[str, tuple[str, ...]]]] = []
    for table in catalog.tables:
        if table.kind != KIND_TABLE:
            continue
        columns = {column.col: column for column in table.table.columns}
        for col, values in key_values(table.table).items():
            header = _both_ends(columns[col].name, GROUP_HEADER_CHARS)
            for standing in _asked_values(table.table, columns[col], values):
                # keyed in the values' own order, not the lines': a sheet sorted another way asks the same body
                named = {f"v{at:02d}": value for at, value in enumerate(sorted(standing, key=lambda value: (fold(value), value)))}
                keys = {key: standing[value] for key, value in named.items()}
                questions = {key: {"instructions": GROUP_QUESTION.format(header=header, key=key), "criteria": dict(GROUP_OPTIONS)} for key, held in keys.items() if held}
                shown = {key: _both_ends(value, GROUP_VALUE_CHARS) + (GROUP_ALIKE.format(count=len(keys[key])) if len(keys[key]) > 1 else "") for key, value in named.items()}
                out.append(({"column": header, "values": shown}, questions, table.tab, col, keys))
    return out


def _both_ends(text: str, most: int) -> str:
    """The text, or where it is longer than most characters its start and its end with an ellipsis between: two values
    that differ only at their end ("Total, all ages" and "Total, all ages, both sexes") stay two values."""
    if len(text) <= most:
        return text
    tail = (most - 1) // 2
    return f"{text[:most - 1 - tail]}…{text[-tail:]}"


def group_values(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple[str, ...]]) -> dict[str, float]:
    """{value: the API's probability that it stands for several of the others} of the asked values it holds likelier to
    do so than to be one of the kinds. The probability is the reading's own: an answer resting on it carries it
    (CatalogTable.stated_probability)."""
    return {value: probabilities.get("group", 0.0) for key, values in keys.items()
            if (probabilities := fields.get(key) or {}).get("group", 0.0) > max(probabilities.get("one", 0.0), P_FLOOR) for value in values}


GROUP_LINES_MOST = 40      # the lines one call asks of
GROUP_LINE_COLUMNS = 12    # the columns a line is shown in, beside those asked of
GROUP_LINE_EXAMPLES = 5    # the table's plain lines shown beside them
GROUP_LINE_OTHERS = 8      # and the column's other values
GROUP_LINE_CHARS = 40
GROUP_LINES_ABOVE = 4      # the column's cells shown above the line asked of,
GROUP_LINES_BELOW = 6      # and below it
GROUP_LINE_QUESTION = ('A table has the columns listed, and "examples" are some of its lines. In the line {key}, the column "{header}" holds "{value}"; '
                       "other lines hold there: {others}. Around that line, from the lines above it to those below, the column reads: {around}. "
                       "Is that line one more of the things the column lists, a figure for several of the lines the table also lists by themselves, or a line about the list as a whole?")
GROUP_LINE_OPTIONS = {"own": "one more of the things the column lists, like the lines around it: a place, a person, a product, a category or a measure of its own; what it names is "
                             "listed nowhere in parts, or it names several things that are together here (a pair, a group that is one entry of the list), or it is a remainder "
                             "(all other, unknown)",
                      "sum": "a figure for several of the lines the table also lists by themselves: their total, subtotal or average, or the place, group or period those lines "
                             "are the parts of",
                      "about": "a line about the list as a whole that names none of its things: a majority or a turnout, a heading written again, a note, a source, a rate or a "
                               "balance of the whole"}


def group_line_records(catalog: Catalog, standing: Mapping[tuple[str, int], Sequence[tuple[str, ...]]]) -> list[tuple[dict, dict, str, dict[str, tuple[int, tuple[str, ...]]]]]:
    """The group lines calls: (STATE, questions, tab, question key -> the sheet column and the values its answer is of) for
    each table holding values the group calls say stand for several of their column's others. standing: {(tab, sheet
    column): the values, those written alike together}.

    A value may stand for several others and its line be one of the table's own all the same: a second place two couples
    shared ("Kyal and Kara/Brad and Dale"), a region beside its counties, a remainder ("All other"), an employee of
    "Sales and Marketing". Of the 61 values the group question named on the generated sweep's tables 28 were of such lines, and
    of 22 on WikiTableQuestions' dev tables 16; set apart as summaries, they were left out of counts, lists and
    rankings (2026-12-25). So the line itself is asked of, whole, beside plain lines of its table and with what the
    column holds around it: the one that holds the value and the fewest others so named. Three answers, because two
    left one kind out either way: asked only whether it is a figure for several lines, an election's "Majority" and
    "Turnout" are none and stood among the candidates; asked only whether it is one more of the things listed, "REGION:
    Western NY" among counties and "United States" among states are. Of the 61 values named on the sweep's first 86
    tables the three set apart 32 totals and 8 lines about the whole, and kept 21 that are lines of the list, all but one
    of them right: "List2", the heading of a second list, was kept (2026-12-25)."""
    out: list[tuple[dict, dict, str, dict[str, tuple[int, tuple[str, ...]]]]] = []
    for table in catalog.tables:
        if table.kind != KIND_TABLE:
            continue
        columns = table.table.columns
        asked = [(at, values) for at, column in enumerate(columns) for values in standing.get((table.tab, column.col), ())]
        if not asked:
            continue
        # every line is read once, whatever the number of values asked of: of 1,800 of them on 16,000 lines, read again
        # for each, two thirds of the loading were spent here (2026-12-27)
        named: dict[int, dict[object, list[int]]] = {}
        for which, (at, values) in enumerate(asked):
            for value in dict.fromkeys(values):
                named.setdefault(at, {}).setdefault(value, []).append(which)
        plain, best = [], {}
        for line in table.table.lines:
            held = [which for at, whose in named.items() if at in line.cells for which in (whose.get(line.cells[at].value),) if which]     # its cells that hold a value so named
            if not held:
                plain.append(line)
            for which in itertools.chain.from_iterable(held):     # the line that holds the value and the fewest others so named, the first of those
                if which not in best or len(held) < best[which][0]:
                    best[which] = (len(held), line)
        examples = plain[::max(1, len(plain) // GROUP_LINE_EXAMPLES)][:GROUP_LINE_EXAMPLES]
        found = [(at, values, best[which][1]) for which, (at, values) in enumerate(asked) if which in best]
        place = {id(line): i for i, line in enumerate(table.lines)}
        others_of: dict[int, list[str]] = {}
        for first in range(0, len(found), GROUP_LINES_MOST):
            part = found[first:first + GROUP_LINES_MOST]
            shown = sorted({*range(min(GROUP_LINE_COLUMNS, len(columns))), *(at for at, _values, _line in part)})

            def cells(line) -> list[str]:
                return [(table.written[at][place[id(line)]] or "")[:GROUP_LINE_CHARS] for at in shown]

            def around(at: int, line) -> str:
                """The column's cells from the lines above that line to those below, a run of one text once."""
                runs: list[str] = []
                here: int | None = None
                for one in table.lines:
                    if here is not None and len(runs) > here + GROUP_LINES_BELOW:
                        break
                    text = str(one.cells[at].value)[:GROUP_LINE_CHARS] if at in one.cells else "(blank)"
                    if one is line:
                        runs = runs[:-1] if runs and runs[-1] == text else runs
                        here = len(runs)
                    elif runs and runs[-1] == text:
                        continue
                    runs.append(text)
                return "; ".join([*(f'"{text}"' for text in runs[max(0, here - GROUP_LINES_ABOVE):here]), f'"{runs[here]}" (that line)', *(f'"{text}"' for text in runs[here + 1:here + 1 + GROUP_LINES_BELOW])])

            questions, keys, lines = {}, {}, {}
            for number, (at, values, line) in enumerate(part):
                key = f"l{number:02d}"
                if at not in others_of:
                    others_of[at] = list(dict.fromkeys(str(one.cells[at].value)[:GROUP_LINE_CHARS] for one in plain if at in one.cells))
                others = others_of[at]
                told = "; ".join(f'"{other}"' for other in others[::max(1, len(others) // GROUP_LINE_OTHERS)][:GROUP_LINE_OTHERS])
                questions[key] = {"instructions": GROUP_LINE_QUESTION.format(key=key, header=_both_ends(columns[at].name, GROUP_VALUE_CHARS),
                                                                             value=_both_ends(str(line.cells[at].value), GROUP_VALUE_CHARS),
                                                                             others=told + (f"; … ({len(others)} in all)" if len(others) > GROUP_LINE_OTHERS else "") if told else "nothing", around=around(at, line)),
                                  "criteria": dict(GROUP_LINE_OPTIONS)}
                keys[key], lines[key] = (columns[at].col, values), cells(line)
            out.append(({"columns": [_both_ends(columns[at].name, GROUP_VALUE_CHARS) for at in shown], "examples": [cells(line) for line in examples], "lines": lines},
                        questions, table.tab, keys))
    return out


def own_lines(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple[int, tuple[str, ...]]]) -> set[tuple[int, str]]:
    """(sheet column, value) of the values whose line the API holds likelier one more of the things its column lists than not."""
    return {(col, value) for key, (col, values) in keys.items() if (fields.get(key) or {}).get("own", 0.0) > 0.5 for value in values}


# ------------------------------------------------------------------------------------------- lines that are a total by a few figures
TIED_MOST = 40            # lines asked of in the one call, those whose sum says the least first
TIED_SHOWN = 10           # the lines one adds up that are shown, of more the first TIED_FIRST and the last three
TIED_FIRST = 6
TIED_QUESTION = ('In a list, the line {key} is named "{name}". Its figure ({figure} under "{column}") equals the sum of {these} of the list: {lines}. '
                 'Does the name "{name}" stand for those lines together, as their total, subtotal, group or whole? Or is it a name of the same kind as theirs, one more thing listed beside them, so that the equal sum is chance?')
TIED_OPTIONS = {"parts": "it stands for those lines together: a word for a total or a sum, or the place, group, period or kind that they are the parts of",
                "beside": "its name is one more of the same kind as theirs (another person, product, bill, place, date, letter or number), and says nothing of holding them"}


def _figure_text(cell) -> str:
    return str(cell.raw).strip() if isinstance(cell.raw, str) else number_text(cell.value)


def tied_record(tables: Iterable[Table], seen: Collection[tuple[str, tuple[int, int]]] = ()) -> tuple[dict, dict, dict[str, tuple[str, tuple[int, int], frozenset[tuple[int, int]], tuple[int, int] | None]]]:
    """The call about the lines a workbook's tables set apart as totals on a figure or a few and nothing else the sheet
    says, and those of their list that add up a few lines beside them (engine/sheet/tied.py): (STATE, questions, question key ->
    its tab, the place of the cell that names it, those of all its cells and, of a line of the list, the first and the last row of the
    lines it adds up); no question where there is none, and none of a line of ``seen``. Asked of 40 such lines and 307 that
    tie on more figures, of the 1,859 open and office tables the rules were read on, it held every total to be one but
    "hhs", whose ten figures leave no doubt and are not asked about; of 23 made-up lines it told the 16 that only happen
    to be a sum ("Rent", "Dee Pike", a salary, a date) from "Travel", "Mountain West", "Gesamtsumme" and "合計" (2026-12-25)."""
    found = []
    for table in tables:
        for tied in tied_lines(table):
            place = (tied.names[0].row, tied.names[0].col)
            if (table.tab, place) not in seen:
                found.append((tied.listed, tied.said, len(found), table, tied, place))
    lists, questions, keys = {}, {}, {}

    def named(line) -> str:
        cells = names_of_line(table, line)
        if not cells and not names_of_line(table, tied.line) and (first := first_figure(table, line)):      # figures alone among such lines
            return _figure_text(first[0])
        return " | ".join(dict.fromkeys(str(cell.value).strip()[:GROUP_LINE_CHARS] for cell in cells)) or "(no name)"

    for number, (_listed, _said, _at, table, tied, place) in enumerate(sorted(found, key=lambda one: one[:3])[:TIED_MOST]):
        key, columns = f"n{number:02d}", [column for column in table.columns if column.col >= 0]
        told = [f'"{named(line)}" ({_figure_text(line.cells[tied.position]) if tied.position in line.cells else "-"})' for line in tied.added]
        if len(told) > TIED_SHOWN:
            told = [*told[:TIED_FIRST], f"… {len(told) - TIED_FIRST - 3} more …", *told[-3:]]
        lists[key] = {"sheet": table.tab, "title": " | ".join(text for _place, text in table.context.titles)[:TITLE_CHARS], "columns": [_both_ends(column.name, GROUP_VALUE_CHARS) for column in columns][:GROUP_LINE_COLUMNS]}
        questions[key] = {"instructions": TIED_QUESTION.format(key=key, name=named(tied.line), figure=_figure_text(tied.line.cells[tied.position]), column=_both_ends(table.columns[tied.position].name, GROUP_VALUE_CHARS),
                                                               these="every other line" if tied.every else f"{len(tied.added)} lines" if len(tied.added) > 1 else "one line", lines="; ".join(told)),
                          "criteria": dict(TIED_OPTIONS)}
        keys[key] = (table.tab, place, frozenset((cell.row, cell.col) for cell in tied.line.cells.values()), (tied.added[0].row, tied.added[-1].row) if tied.listed else None)
    return {"lists": lists}, questions, keys


def lines_of_the_list(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple]) -> dict[str, set[tuple[int, int]]]:
    """{tab: the places of the cells of the lines set apart that the API holds likelier one more thing of the list than a total}."""
    out: dict[str, set[tuple[int, int]]] = {}
    for key, (tab, _place, cells, added) in keys.items():
        if added is None and (fields.get(key) or {}).get("beside", 0.0) > 0.5:
            out.setdefault(tab, set()).update(cells)
    return out


def lines_that_add_up(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple]) -> dict[str, dict[tuple[int, int], tuple[int, int]]]:
    """{tab: {the place of each cell of a line of the list that the API holds likelier to stand for the lines beside it together
    than to be one more of them: the first and the last row of those lines}}."""
    out: dict[str, dict[tuple[int, int], tuple[int, int]]] = {}
    for key, (tab, _place, cells, added) in keys.items():
        if added is not None and (fields.get(key) or {}).get("parts", 0.0) > 0.5:
            out.setdefault(tab, {}).update(dict.fromkeys(cells, added))
    return out


# ------------------------------------------------------------------------------------------- lone labels that head the lines under them
HEADINGS_MOST = 40        # the lone labels of a tab asked of; more are a list of names with figures here and there
HEADING_ABOVE = 2         # the lines shown above one,
HEADING_BELOW = 5         # and below it
HEADING_CELLS = 8
HEADING_CHARS = 32
HEADING_QUESTION = ('On the sheet "{tab}", line {row} holds nothing but "{text}". Is it a heading that the lines under it belong to, or is it a line of the list itself, '
                    "one more of the same kind as those lines, with nothing written beside its name?")
HEADING_OPTIONS = {"heading": "a heading: the lines under it, up to the next such line, are its items, parts, people, places or days",
                   "entry": "a line of the list: one more of the same kind of thing as the lines around it, its other cells left empty",
                   "text": "neither: a note, a title, a unit, or words that run on from the line above or into the line below"}
BLANK_QUESTION = ('On the sheet "{tab}" the lines are numbered one after another under "{head}", and line {row}, "{text}", holds nothing beside its number but marks. Does "{head}" number the things that are listed, '
                  "so that this is number {number} of them with nothing entered beside it? Or does it only count the lines of a print-out, this one left blank between the lines over it and those under it?")
BLANK_OPTIONS = {"entry": "one of the things that are numbered (a lane, a week, a seat, a room, a person's number), nothing entered beside it",
                 "blank": "a blank line of a print-out: its number only counts lines"}


def heading_record(tabs: Iterable) -> tuple[dict, dict, dict[str, tuple[str, tuple[tuple[int, int], ...], bool]]]:
    """The call about the lines of a workbook's tabs whose own words alone say what they are: the lone labels that stand
    over figures and that nothing the sheet shows sets apart, those right under a list, and, one question a table, the
    lines of marks beside their number (engine/sheet/compiler.py lone_labels, last_labels, blank_lines): (STATE, questions,
    question key -> its tab, the places of its lines there and whether they may be lines of the list); no question where
    there is none. STATE shows each such line, the first of a table's lines of marks, with the lines around it."""
    sheets, questions, keys = {}, {}, {}
    for tab in tabs:
        labels, last, blanks = lone_labels(tab), last_labels(tab), blank_lines(tab)
        labels = [*(labels if len(labels) <= HEADINGS_MOST else ()), *last]
        if not labels and not blanks:
            continue
        lines = [line for line in tab.lines if line.cells]
        at = {line.row: i for i, line in enumerate(lines)}
        about = [*(line.row for line in labels), *(marked[0][0].row for _table, marked in blanks)]
        shown = sorted({i for row in about for i in range(max(0, at[row] - HEADING_ABOVE), min(len(lines), at[row] + HEADING_BELOW + 1))} | {at[row] for table, _marked in blanks for row in table.header_rows[-1:]})
        written = {line.row: " | ".join(str(cell.raw).strip()[:HEADING_CHARS] for _at, cell in sorted(line.cells.items())[:HEADING_CELLS]) for line in (lines[i] for i in shown)}
        sheets[tab.name] = {f"line {row}": text for row, text in written.items()}
        for line in labels:
            key = f"u{len(questions):02d}"
            cell = next(iter(line.cells.values()))
            text = str(cell.raw).strip()[:GROUP_VALUE_CHARS]
            questions[key] = {"instructions": HEADING_QUESTION.format(tab=tab.name, row=line.row, text=text), "criteria": dict(HEADING_OPTIONS)}
            keys[key] = (tab.name, ((cell.row, cell.col),), line in last)
        for _table, marked in blanks:
            key, (line, column, number) = f"u{len(questions):02d}", marked[0]
            questions[key] = {"instructions": BLANK_QUESTION.format(tab=tab.name, head=_both_ends(column.name, GROUP_VALUE_CHARS), row=line.row, text=written[line.row], number=number_text(number.value)), "criteria": dict(BLANK_OPTIONS)}
            keys[key] = (tab.name, tuple((cell.row, cell.col) for _line, _column, cell in marked), True)
    return {"sheets": sheets}, questions, keys


def headings_read(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple[str, tuple[tuple[int, int], ...], bool]]) -> tuple[dict[str, frozenset[tuple[int, int]]], dict[str, frozenset[tuple[int, int]]]]:
    """({tab: the places of the lone labels the API holds likelier headings of the lines under them than not}, {tab: those of
    the texts right under a list, and of the numbers of lines of marks, that it holds likelier lines of the list})."""
    headings: dict[str, set[tuple[int, int]]] = {}
    entries: dict[str, set[tuple[int, int]]] = {}
    for key, (tab, places, listed) in keys.items():
        if (fields.get(key) or {}).get("entry" if listed else "heading", 0.0) > 0.5:
            (entries if listed else headings).setdefault(tab, set()).update(places)
    return {tab: frozenset(places) for tab, places in headings.items()}, {tab: frozenset(places) for tab, places in entries.items()}


# ------------------------------------------------------------------------------------------- lists a column's cells do not show
LISTING_COLUMNS = 12       # columns asked of in one call
LISTING_CELLS = 4          # the first different cells of a column written in parts, shown to say which
LISTING_CHARS = 120
LISTING_FLOOR = 0.9        # a column is read as lists at this probability: of 761 columns of open tables, 195 stood above it, casts,
                           # drivers, opponents and authors nearly all; a place and its state stood under .05, "Agriculture, forestry
                           # and fishing", one industry by its name, between (2026-12-25)
LISTING_MARKS = {LINE: "a line break", ",": "a comma", ";": "a semicolon", "/": "a slash", "|": "an upright bar", "&": "an ampersand"}
LISTING_QUESTION = ("The cells of column {key} are written in parts, set apart by {mark}. Is such a cell a list, each part one more thing of the same kind "
                    "(two people; three products; the languages spoken)? Or is it one thing, its parts different facts about it or pieces of one name "
                    "(a place and its state; a person and a club; one name in two languages; an address; a surname and a first name; a sentence)?")
LISTING_OPTIONS = {"list": "a list: each part is one more thing of the same kind", "one": "one thing: its parts are different facts, or pieces of one name"}


def listing_records(catalog: Catalog) -> list[tuple[dict, dict, dict[str, list[tuple[str, int, str]]]]]:
    """The calls of a workbook's loading about its lists: (STATE, questions, question key -> the columns its answer is of,
    each (tab, sheet column, mark)), LISTING_COLUMNS columns a call. One question for each text column whose cells hold
    several parts by one mark and do not show whether each is a thing of its own (engine/sheet/lists.py unsettled_mark);
    columns of one header and the same first cells, on six tabs, are asked of once. "Ann Lee", "Bo Day" on two lines of a
    cell are two medalists and "Elm", "Hall" a town and its stadium: no count of the cells tells them apart where the
    names are written once each, and "how many bronze medals were handed out" counted 13 cells for 22 players
    (WikiTableQuestions csv/204-csv/765.csv, 2026-12-25)."""
    asked: dict[tuple[str, str, tuple[str, ...]], list[tuple[str, int, str]]] = {}
    for table in catalog.tables:
        if table.kind != KIND_TABLE:
            continue
        for column in table.table.columns:
            if column.col < 0 or column.items is not None or column.kind not in (V_TEXT, MIXED):
                continue
            texts = [str(cell.raw) for line in table.table.lines if (cell := line.cells.get(column.position)) is not None and cell.row == line.row and cell.kind == V_TEXT]
            mark = unsettled_mark(texts)
            if mark is not None:
                by, _, joint = mark.partition(" ")
                parted = [text[:LISTING_CHARS] for text in dict.fromkeys(texts) if len(split_items(text, by, joint)) > 1]
                asked.setdefault((_both_ends(column.name, GROUP_HEADER_CHARS), mark, tuple(parted[:LISTING_CELLS])), []).append((table.tab, column.col, mark))
    out: list[tuple[dict, dict, dict[str, list[tuple[str, int, str]]]]] = []
    columns = list(asked.items())
    for first in range(0, len(columns), LISTING_COLUMNS):
        named = {f"c{at:02d}": held for at, held in enumerate(columns[first:first + LISTING_COLUMNS])}
        out.append(({"columns": {key: {"header": header, "cells": list(cells)} for key, ((header, _mark, cells), _of) in named.items()}},
                    {key: {"instructions": LISTING_QUESTION.format(key=key, mark=_parted_by(mark)), "criteria": dict(LISTING_OPTIONS)} for key, ((_header, mark, _cells), _of) in named.items()},
                    {key: of for key, (_body, of) in named.items()}))
    return out


def _parted_by(mark: str) -> str:
    """What sets the parts of a column's cells apart, in words: a comma, or one of a comma and the words that join parts
    beside it (engine/sheet/lists.py unsettled_mark)."""
    by, *joints = mark.split(" ")
    return " or ".join((LISTING_MARKS[by], *(f'"{joint}"' for joint in joints)))


def listing_marks(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, Sequence[tuple[str, int, str]]]) -> list[tuple[str, int, str]]:
    """(tab, sheet column, mark) of each asked column whose cells the API reads as lists at LISTING_FLOOR or more."""
    return [column for key, columns in keys.items() if (fields.get(key) or {}).get("list", 0.0) >= LISTING_FLOOR for column in columns]


# What the letters after a column's numbers say, or before them, read once at a workbook's loading: "€110.5M" and "€565K"
# stand in one column of players' values, a thousand times apart, "2.4m" is metres under "Height" and millions under
# "Viewers", and "CHF 1'200.00" is an amount where "Room 12" is a name. The column was text, or its fewer kind a stray, so
# the dearest and the total were of some of its lines, or of none (2026-12-25, those before a number 2026-12-26).
SUFFIX_COLUMNS = 12       # columns asked of in one call
SUFFIX_CELLS = 4          # the first different cells that write the letters, shown to say what they are
SUFFIX_CHARS = 40
SUFFIX_FLOOR = 0.7        # letters are read as one of the options at this probability
SUFFIX_QUESTION = ('The cells of column {key} write numbers, and "{suffix}" stands after some of them. What does "{suffix}" say of the number before it? '
                   "A magnitude: the number meant is that many times what the digits say. unit = what the number counts or measures (metres, kilograms, seconds, "
                   "points), whatever its size. none = neither: number and letters are one name or code (a round, a class, a version, a flat), or a date (a decade, a day of a month).")
PREFIX_QUESTION = ('The cells of column {key} write numbers, and "{suffix}" stands before some of them. What does "{suffix}" say of the number after it? '
                   "unit = what the number is an amount of: a currency (USD 12.50, Rs. 1,500, kr 40), or what it counts or measures. A magnitude: the number meant is "
                   "that many times what the digits say. none = neither: letters and number are one name or code (Room 12, Week 3, Table 5, Version 2, Net 30), or a date.")
SUFFIX_OPTIONS = {**WRITTEN_MAGNITUDES, "unit": "a unit: what the number counts or measures"}
SUFFIX_POWERS = {**MAGNITUDES, "unit": 0}      # option -> the power of ten


def suffix_records(catalog: Catalog) -> list[tuple[dict, dict, dict[str, tuple[str, list[tuple[str, int]]]]]]:
    """The calls of a workbook's loading about the letters beside its numbers: (STATE, questions, question key -> (the
    letters, the columns its answer is of, each (tab, sheet column))), SUFFIX_COLUMNS columns a call. One question for each
    different letters of each column whose numbers have some that the cells alone do not explain
    (engine/sheet/values.py unsettled_suffixes); columns of one header and the same first cells are asked of once."""
    asked: dict[tuple[str, tuple[tuple[str, tuple[str, ...]], ...]], list[tuple[str, int]]] = {}
    for table in catalog.tables:
        if table.kind != KIND_TABLE:
            continue
        for column in table.table.columns:
            if column.col < 0 or column.kind not in (V_TEXT, MIXED, V_NUMBER):
                continue
            cells = [cell for line in table.table.lines if (cell := line.cells.get(column.position)) is not None and cell.row == line.row]
            if not column.unit and not any(cell.kind == V_TEXT for cell in cells):     # numbers alone
                continue
            texts = [cell.raw if isinstance(cell.raw, str) else str(cell.value) for cell in cells]
            suffixes = unsettled_suffixes(texts)
            if suffixes:
                shown = tuple((suffix, tuple(text[:SUFFIX_CHARS] for text in texts[:SUFFIX_CELLS])) for suffix, texts in suffixes.items())
                asked.setdefault((_both_ends(column.name, GROUP_HEADER_CHARS), shown), []).append((table.tab, column.col))
    out: list[tuple[dict, dict, dict[str, tuple[str, list[tuple[str, int]]]]]] = []
    columns = list(asked.items())
    for first in range(0, len(columns), SUFFIX_COLUMNS):
        named = {f"c{at:02d}": held for at, held in enumerate(columns[first:first + SUFFIX_COLUMNS])}
        each = [(f"{key}_{at}", key, suffix, of, texts[0].lstrip("(+-−– ").startswith(suffix)) for key, ((_header, shown), of) in named.items() for at, (suffix, texts) in enumerate(shown)]
        out.append(({"columns": {key: {"header": header, "cells": [text for _suffix, texts in shown for text in texts]} for key, ((header, shown), _of) in named.items()}},
                    {field: {"instructions": (PREFIX_QUESTION if before else SUFFIX_QUESTION).format(key=key, suffix=suffix), "criteria": {**SUFFIX_OPTIONS, NONE: "neither: a name, a code or a date"}} for field, key, suffix, _of, before in each},
                    {field: (suffix, of) for field, _key, suffix, of, _before in each}))
    return out


def suffix_powers(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple[str, Sequence[tuple[str, int]]]]) -> list[tuple[str, int, str, int]]:
    """(tab, sheet column, letters, the power of ten they are, 0 for a unit) of the letters the API reads as one of
    SUFFIX_OPTIONS at SUFFIX_FLOOR or more."""
    out = []
    for field, (suffix, columns) in keys.items():
        read = fields.get(field) or {}
        best = max(sorted(SUFFIX_POWERS), key=lambda option: read.get(option, 0.0))
        if read.get(best, 0.0) >= SUFFIX_FLOOR:
            out += [(tab, col, suffix, SUFFIX_POWERS[best]) for tab, col in columns]
    return out


# What each mark by which a workbook's cells write a currency stands for, read once at its loading, of a workbook that holds
# a column whose cells write several ("£840.00", "€910.00"; engine/sheet/currencies.py). "$" is the dollar of one of many
# countries and "kr" the crown of three: the sheet's titles, its headers and the names on its lines say whose.
MONEY_MARKS_MOST = 12      # marks asked of in one call
MONEY_LINES = 3            # the first lines whose amounts write a mark, shown whole: a town or a firm may say whose sign it is
MONEY_QUESTION = 'Some amounts of column "{header}" of table {table} are written with "{mark}". In which currency is an amount written so in this workbook?'
MONEY_NONE = "none of these: it stands for no currency, or for one not listed"


def money_records(catalog: Catalog) -> list[tuple[dict, dict, dict[str, str]]]:
    """The calls of a workbook's loading about the currencies its amounts are written in: (STATE, questions, question key ->
    the mark it is of), MONEY_MARKS_MOST marks a call; none where no column's cells, of one tab or of tabs alike, write two
    (engine/sheet/currencies.py written_in_several). A mark is asked of once a workbook, of the first column that holds it."""
    asked: dict[str, tuple[CatalogTable, int, list[Line]]] = {}
    for table in catalog.tables:
        if table.kind in (KIND_TABLE, KIND_FAMILY):
            for position, marks in written_in_several(table.table, MONEY_LINES).items():
                for mark, lines in marks.items():
                    if mark:
                        asked.setdefault(mark, (table, position, lines))
    out: list[tuple[dict, dict, dict[str, str]]] = []
    every = list(asked.items())
    for first in range(0, len(every), MONEY_MARKS_MOST):
        tables: dict[str, dict] = {}
        questions, keys = {}, {}
        for mark, (table, position, lines) in every[first:first + MONEY_MARKS_MOST]:
            columns = table.columns[:UNIT_HEADERS_MOST]
            shown = tables.setdefault(table.id, {"table": f"T{len(tables) + 1}", **_titled(table), "headers": [_both_ends(column.name, GROUP_HEADER_CHARS) for column in columns], "lines by mark": {}})
            shown["lines by mark"][mark] = [[_cell_written(line.cells.get(column.position))[:CELL_CHARS] for column in columns] for line in lines]
            key = f"m{len(questions):02d}"
            keys[key] = mark
            questions[key] = {"instructions": MONEY_QUESTION.format(header=table.columns[position].name, table=shown["table"], mark=mark),
                              "criteria": {**{code.upper(): code.upper() for code in sorted(CURRENCY_CODES)}, NONE: MONEY_NONE}}
        out.append(({"tables": list(tables.values())}, questions, keys))
    return out


def money_codes(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, str]) -> dict[str, str]:
    """{mark: the ISO 4217 code it stands for}, the likeliest the money call holds of each; without those it holds to stand
    for none."""
    likeliest = {mark: max(sorted(fields[key]), key=fields[key].__getitem__) for key, mark in keys.items() if fields.get(key)}
    return {mark: code for mark, code in likeliest.items() if code != NONE}


# Which columns side by side hold one amount of each line between them, read once at a workbook's loading, of those of which
# each line fills one (engine/sheet/split_amounts.py): what went out of an account or came in, takings by cash or by card.
# The same is so of the medals of nations that won of one kind each, of a song's places in the charts of two countries, of
# what was sold in each year by a car that sold in one: no line's amount. Tried on 33 such lists in five languages
# (2026-12-29): the 14 of accounts, stock, takings and costs by their kind stood at 0.93 or above, the 17 of different
# measures, years, rounds and places at 0.17 or below, and between them times taken by hand or by a clock (0.67) and hours
# worked as a rule or over it (0.59).
SPLIT_ASKED_MOST = 8       # sets of columns asked of, in the workbook's order ...
SPLIT_COLUMNS_MOST = 12    # ... each of so many columns at most
SPLIT_LINES_MOST = 8       # the lines shown of each: the first two that fill each column, or the first alone where so many columns share them
SPLIT_FLOOR = 0.7
SPLIT_QUESTION = ("Each line of table {table} has a number in just one of its columns {columns}. Do these columns hold one measure of a line, "
                  "which stands in the one or in another by which way it goes or which sort it is? Or do they hold different measures?")
SPLIT_OPTIONS = {"one": ("one measure: each line has one amount, and the column it stands in says its side or its sort (paid out or paid in, a debit or a credit, received or issued, "
                         "paid in cash or by card). So the lines can be compared by it whichever column it stands in: which is the largest, which are over some amount"),
                 "more": ("different measures, or the figures of different years, rounds, places or groups, all but one of which the line leaves blank: nobody would compare a figure "
                          "of the one with a figure of another as the line's amount")}


def split_record(catalog: Catalog) -> tuple[dict, dict, dict[str, tuple[str, ...]]]:
    """(STATE, questions, question key -> their headers (split_amounts.headers_of)) of the loading's call about the columns
    that may hold one amount of each line between them (split_amounts.split_columns), beside lines that fill each; empty
    where no table, of one tab or of tabs alike, has such. Columns of the same headers on another tab are asked of once."""
    asked: dict[tuple[str, ...], tuple[CatalogTable, tuple[Column, ...]]] = {}
    for table in _data_tables(catalog):
        for columns in split_columns(table.table, len(table.members) or 1):
            if len(columns) <= SPLIT_COLUMNS_MOST and len(asked) < SPLIT_ASKED_MOST:
                asked.setdefault(headers_of(columns), (table, columns))
    tables, questions, keys = [], {}, {}
    for headers, (table, columns) in asked.items():
        called, key = f"T{len(tables) + 1}", f"s{len(keys):02d}"
        shown = [column for column in table.columns if column.col >= 0 and (column.position < UNIT_HEADERS_MOST or column in columns)]
        each = 2 if 2 * len(columns) <= SPLIT_LINES_MOST else 1
        filling = [list(islice((at for at, line in enumerate(table.table.lines) if (cell := line.cells.get(column.position)) is not None and cell.value), each)) for column in columns]
        tables.append({"table": called, **_titled(table), "headers": [_both_ends(column.name, GROUP_HEADER_CHARS) for column in shown],
                       "lines": [[_cell_written(table.table.lines[at].cells.get(column.position))[:CELL_CHARS] for column in shown] for at in sorted({at for lines in filling for at in lines})]})
        questions[key] = {"instructions": SPLIT_QUESTION.format(table=called, columns=", ".join(f'"{_both_ends(column.name, GROUP_HEADER_CHARS)}"' for column in columns)), "criteria": dict(SPLIT_OPTIONS)}
        keys[key] = headers
    return {"tables": tables}, questions, keys


def split_told(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple[str, ...]]) -> frozenset[tuple[str, ...]]:
    """The headers of the columns the split call holds to be one amount of each line between them."""
    return frozenset(headers for key, headers in keys.items() if (fields.get(key) or {}).get("one", 0.0) >= SPLIT_FLOOR)


# Whose name a column holds, read once at a workbook's loading. A person's first and last name stand in two columns of most
# lists of people, and no question that asks who can be answered by either alone (engine/sheet/full_names.py); and a line
# of another tab is asked by its name where the tab in question holds its code: "which customer spent the most" was
# answered "C201" (made-up sheets, 2026-12-25: 8 of 14 such questions wrong with no warning).
PERSON_COLUMNS_MOST = 40       # columns asked of, in the workbook's order
PERSON_CELLS = 6               # the first different cells of a column, shown to say what it holds
PERSON_CHARS = 40
PERSON_FLOOR = 0.7             # a column holds a first name, or a last name, at this probability
PERSON_QUESTION = "Column {key}: does each of its cells hold a part of a person's name, and which part? Go by the header and by the cells."
PERSON_OPTIONS = {"first": "a person's first or given name, without the last name", "last": "a person's last or family name, without the first name"}
PERSON_NONE = "neither: a whole name, or no person's name (a place, a company, a team, a product, a kind of something)"
LINE_NAME_FLOOR = 0.5          # a column names its table's lines at this probability
LINE_NAME_QUESTION = ("Each line of table {key} is one thing (a customer, a product, a city, an order). Which column holds the name people call that thing by, "
                      "and not a fact about it (its kind, its place, its address, its description)?")
LINE_NAME_NONE = "none of them: such a thing has no name, only a number, a code or a date (an order, a payment, a visit)"


def names_record(catalog: Catalog) -> tuple[dict, dict, dict[str, tuple[str, int, int]]]:
    """(STATE, questions, question key -> (table id, column position, sheet column)) of the loading's call about names:
    of each column that may hold a part of a person's name (full_names.name_parts) whether it does; and, in a workbook of
    two tables or more, of each table with a column that tells its lines apart, which column names them. The keys of the
    second questions carry no position (-1): their options are the columns' positions. Empty questions where there is
    nothing to ask."""
    tables = [table for table in catalog.tables if table.kind == KIND_TABLE]
    shown: dict[str, dict] = {}
    questions: dict[str, dict] = {}
    keys: dict[str, tuple[str, int, int]] = {}

    def show(table: CatalogTable, column) -> str:
        """A column in the state: its header and its first different cells, under "<table>.<position>"."""
        held = shown.setdefault(table.id, {"tab": table.tab, "columns": {}})["columns"]
        if str(column.position) not in held:
            cells = dict.fromkeys(text for line in table.table.lines if (cell := line.cells.get(column.position)) is not None and (text := " ".join(str(cell.value).split())))
            held[str(column.position)] = {"header": _both_ends(column.name, GROUP_HEADER_CHARS), "cells": [text[:PERSON_CHARS] for text in list(cells)[:PERSON_CELLS]]}
        return f"{table.id}.{column.position}"
    for table in tables:
        for column in name_parts(table.table):
            if len(questions) < PERSON_COLUMNS_MOST:
                at = show(table, column)
                key = f"person_{table.id}_{column.position}"
                questions[key] = {"instructions": PERSON_QUESTION.format(key=at), "criteria": {**PERSON_OPTIONS, NONE: PERSON_NONE}}
                keys[key] = (table.id, column.position, column.col)
    for table in tables if len(tables) > 1 else ():
        lines = len(table.table.lines)
        words = [column for column in table.columns if column.col >= 0 and column.kind == V_TEXT and column.items is None and 2 * column.filled > lines]
        apart = any(column.col >= 0 and column.filled == column.distinct == lines for column in table.columns)
        if lines < 2 or not words or not apart:
            continue
        for column in words[:PERSON_COLUMNS_MOST]:
            show(table, column)
        key = f"line_{table.id}"
        questions[key] = {"instructions": LINE_NAME_QUESTION.format(key=table.id),
                          "criteria": {**{f"c{column.position:02d}": f"column {table.id}.{column.position}: {_both_ends(column.name, GROUP_HEADER_CHARS)}" for column in words[:PERSON_COLUMNS_MOST]}, NONE: LINE_NAME_NONE}}
        keys[key] = (table.id, -1, -1)
    return {"tables": shown}, questions, keys


def names_read(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, tuple[str, int, int]]) -> tuple[dict[str, list[tuple[int, int]]], dict[str, int]]:
    """({table id: its pairs of sheet columns that hold a person's first and last name}, {table id: the position of the
    column that names its lines}) from the names call's answers. Where the two columns of a person share the naming
    between them ("First Name" 0.5, "Last Name" 0.45), the first of them names the lines: the whole name does then
    (CatalogTable.named_by)."""
    parts: dict[str, dict[str, list[int]]] = {}
    for key, (table, position, col) in keys.items():
        if position < 0:
            continue
        read = fields.get(key) or {}
        for part in PERSON_OPTIONS:
            if read.get(part, 0.0) >= PERSON_FLOOR:
                parts.setdefault(table, {}).setdefault(part, []).append(col)
    people = {table: pairs for table, held in parts.items() if (pairs := paired(held.get("first", ()), held.get("last", ())))}
    at = {(table, col): position for table, position, col in keys.values() if position >= 0}
    named: dict[str, int] = {}
    for key, (table, position, _col) in keys.items():
        if position >= 0:
            continue
        read = {int(option[1:]): held for option, held in (fields.get(key) or {}).items() if option != NONE}
        for first, last in people.get(table, ()):
            one, other = at[table, first], at[table, last]
            read[one] = read.get(one, 0.0) + read.pop(other, 0.0)
        best = min(read, key=lambda option: (-read[option], option), default=None)
        if best is not None and read[best] >= LINE_NAME_FLOOR:
            named[table] = best
    return people, named


# Which columns hold one sort of thing each under headings that say whose or when it is, read once at a workbook's loading.
# A rota's columns are its days, a register's its dates, a result table's the cities: "on which days", "in which cities"
# and "how many shifts" ask of all of them at once, and no program over the sheet as it lies could name a column's heading
# or read several columns as one. "In which cities did she win?" of a table with a column a city was answered with the
# winners of one (WikiTableQuestions csv/204-csv/766.csv, 2026-12-25). What a heading means tells such a column from a
# list's ("Town", "Department"), and no form of its cells does: the dishes of a week's menu are written once each.
PEER_COLUMNS = 40         # the columns of a table shown, and asked of, in one call
PEER_CELLS = 4            # the first different cells of a column, shown to say what it holds
PEER_CHARS = 50
PEER_FLOOR = 0.5          # a column is a peer above this probability: of 246 tables of WikiTableQuestions' training half and the
                          # sweep with two columns of words or more, days, years, clubs, medals and home and away stood above
                          # .75 and a name, a town, a genre, a note under .1 (2026-12-25)
PEER_QUESTION = (
    "Read the heading {heading} of column {key} and its cells beside the table's other columns. peer = other columns of this table hold the same sort of thing as this one "
    "(names of people or of teams, a mark, a result, a dish), and their headings only say whose, when, where, in which place or which part it is (days, dates, cities, people, teams, "
    "rounds, skills; winner and runner-up; home and away; gold, silver and bronze), so that the cells of all of them could stand in one column with the heading in a column beside it. "
    "own = it holds a sort of thing no other column of the table holds, or says something else of the row, as most columns of a list do (a name, a town, a department, a score, a note).")
PEER_OPTIONS = {"peer": "one of several columns holding the same sort of thing", "own": "a sort of thing of its own"}


def peer_records(tables: Iterable[Table]) -> list[tuple[dict, dict, dict[str, list[tuple[str, int, int]]]]]:
    """The calls of a workbook's loading about its peer columns, one a table with two columns of words or marks or more
    (engine/sheet/peers.py peer_candidates): (STATE, questions, question key -> the columns its answer is of, each (tab,
    the table's place in it, sheet column)). The state shows the table's columns with their first cells. Tables headed
    alike, a register's twelve months, are asked of once."""
    asked: dict[tuple, tuple[dict, dict, dict[str, list[tuple[str, int, int]]]]] = {}
    for table in tables:
        candidates = {column.position for column in peer_candidates(table)}
        columns = [column for column in table.columns if column.col >= 0 and column.filled][:PEER_COLUMNS]
        if sum(column.position in candidates for column in columns) < 2:
            continue
        headed = tuple((_both_ends(" / ".join(column.path or (column.name,)), GROUP_HEADER_CHARS), column.position in candidates) for column in columns)
        if headed not in asked:
            shown, questions = {}, {}
            for at, ((heading, among), column) in enumerate(zip(headed, columns)):
                key = f"c{at:02d}"
                cells = dict.fromkeys(" ".join(str(cell.raw).split())[:PEER_CHARS] for line in table.lines if says_something(cell := line.cells.get(column.position)) and cell.row == line.row)
                shown[key] = {"heading": heading, "cells": list(cells)[:PEER_CELLS]}
                if among:
                    questions[key] = {"instructions": PEER_QUESTION.format(key=key, heading=json.dumps(heading, ensure_ascii=False)), "criteria": dict(PEER_OPTIONS)}
            title = table.context.titles[0][1] if table.context.titles else table.tab
            asked[headed] = {"table": _both_ends(title, GROUP_HEADER_CHARS), "columns": shown}, questions, {key: [] for key in questions}
        keys = asked[headed][2]
        for at, column in enumerate(columns):
            if f"c{at:02d}" in keys:
                keys[f"c{at:02d}"].append((table.tab, table.index, column.col))
    return list(asked.values())


def peers_read(fields: Mapping[str, Mapping[str, float]], keys: Mapping[str, Sequence[tuple[str, int, int]]]) -> list[tuple[str, int, int]]:
    """(tab, the table's place in it, sheet column) of each asked column the API reads as a peer above PEER_FLOOR: one as
    likely a sort of its own is none."""
    return [column for key, columns in keys.items() if (fields.get(key) or {}).get("peer", 0.0) > PEER_FLOOR for column in columns]


# What of a table names the steps its figures follow one another by, in time or up a ladder, read once a workbook, when a
# question about the change from one step to the next first lays its tables out by change (engine/sheet/arranged.py Steps).
# Only days, months and years were steps, read by their form: of a sheet of quarters ("Q1 2021", "1. Quartal 2022"),
# seasons ("2019-20"), weeks ("KW 12"), months by name or a matchday's number no question of "how often did it fall from the
# one before" was answered (made-up sheets, 18 of 60 questions, 2026-12-27). What a column is of tells a step from a rank, a
# size or the year a shop was founded, and the sheet's own listing, which way it runs being asked too, is their order. Of
# 82 such sheets in eight languages 81 were read as a person reads them (an order's day of sending, beside the day it came
# in, was read as none), and of 24 of steps in two columns whether the smaller ones run on into the next larger one of each.
# The steps of a ladder are asked of beside those in time: "in how many grades is the number of pupils lower than in the grade before", "at
# which stage do we lose the most customers". Of 15 sheets of such, and of things that are none, 14 were read right, and 5
# where the question spoke of time alone (2026-12-27).
STEP_COLUMNS = 40        # the columns of a table shown, and asked of, in one call
STEP_CHARS = 50          # of a cell shown
STEP_CELLS = 12          # the different cells of a column shown, of more its first ones and its last
STEP_CELLS_FIRST, STEP_CELLS_LAST = 9, 3
STEP_COLUMN_QUESTION = (
    "Do the cells of column {key}, {heading}, name steps that this table's lines follow one another by, in time (days, weeks, months, quarters, years, seasons, terms, rounds, matchdays, laps, episodes) "
    "or up a ladder (the grades of a school, the stages of a sale, the floors of a house, age groups), "
    "by themselves or together with a column of larger steps (the months of several years, the rounds of several seasons)? If they do, which way does the sheet list them, from its first line down?")
STEP_COLUMN_OPTIONS = {EARLIEST: "the earliest or lowest step stands first, and what follows is later or further up", LATEST: "the latest or highest step stands first, and what follows is earlier or further down",
                       NONE: "they name no such steps (names, places, ranks, sizes, ages, codes, a year or a day that says something of each line's own thing), or stand in neither order"}
STEP_HEADING_QUESTION = ("Some of these headings of figures may name steps that follow one another across the sheet, in time (days, weeks, months, quarters, seasons, rounds) or up a ladder (the grades of a school, the stages of a sale). "
                         "Which heading is the one farthest to the {side} of them?")
STEP_ENDS = {"first": "left", "last": "right"}
STEP_HEADINGS_WAY = "Which way do the headings of figures that name steps in time, or of a ladder, run from left to right?"
STEP_SEVERAL = "several"
STEP_HEADINGS_OPTIONS = {EARLIEST: "the earliest or lowest step stands first, a heading for each step", LATEST: "the latest or highest step stands first, a heading for each step",
                         STEP_SEVERAL: "two or more of the headings name one and the same step (its sales and its costs)"}
STEP_HEADINGS_NONE = "none of them names a step in time or of a ladder"
STEP_LARGER_QUESTION = "If the lines of the table and its headings of figures both name steps in time, which step comes right after the last one of a line, or of a column of figures?"
STEP_LARGER_OPTIONS = {
    BY_LINES: "after a line's last heading comes the next line's first (a year a line: December, then January of the next line's year)",
    BY_HEADINGS: "after a column's last line comes the next column's first (a year a column: December, then January of the next column's year)",
    NONE: "only one of the two names steps in time, or each line or column is a run of steps of its own, that the next one's do not follow"}
STEP_RUN_QUESTION = "If one column's cells name smaller steps in time and another column's the larger steps they are parts of, what comes next in time after the last smaller step of a larger one?"
STEP_RUN_ON, STEP_RUN_ANEW = "on", "anew"
STEP_RUN_OPTIONS = {
    STEP_RUN_ON: "the first smaller step of the next larger one, with no break (January after the December of the year before, the first quarter after the fourth of the year before, Monday after the week before)",
    STEP_RUN_ANEW: "nothing: the smaller steps are counted anew in each larger one, which is a run of its own (the rounds of a season, the weeks of a course)",
    NONE: "no two columns name smaller and larger steps"}


@dataclass(frozen=True, slots=True)
class StepsAsked:
    """What a step call's questions are of: ``headings``, {a level of the headings over the figures: its texts, as the options
    of its questions stand}, and ``tables``, [((tab, a table's place in it), {question: sheet column})] of the tables that ask alike."""
    headings: Mapping[int, tuple[str, ...]]
    tables: list[tuple[tuple[str, int], dict[str, int]]]


def step_records(tables: Iterable[Table]) -> list[tuple[dict, dict, StepsAsked]]:
    """The calls that read what of each of ``tables`` names steps, one a table with a figure beside a column or
    headings that may (engine/sheet/arranged.py may_step): (STATE, questions, what they are of). The state shows the
    table's columns with their first and last different cells. Tables with the same headings, and the same cells in the
    columns asked about, a tab a shop, are asked of once."""
    out: dict[str, tuple[dict, dict, StepsAsked]] = {}
    for table in tables:
        may = may_step(table)
        own = [column for column in table.columns if column.col >= 0 and column.filled][:STEP_COLUMNS]
        shown, questions, of, told = {}, {}, {}, {}
        for at, column in enumerate(own):
            key, heading = f"c{at:02d}", _both_ends(" / ".join(column.path or (column.name,)), GROUP_HEADER_CHARS)
            cells = list(dict.fromkeys(" ".join(str(line.cells[column.position].raw).split())[:STEP_CHARS] for line in table.lines if column.position in line.cells))
            shown[key] = {"heading": heading, "cells": cells if len(cells) <= STEP_CELLS else [*cells[:STEP_CELLS_FIRST], "…", *cells[-STEP_CELLS_LAST:]]}
            if any(column is one for one in may.columns):
                of[f"step_{key}"], told[key] = column.col, cells
                questions[f"step_{key}"] = {"instructions": STEP_COLUMN_QUESTION.format(key=key, heading=json.dumps(heading, ensure_ascii=False)), "criteria": dict(STEP_COLUMN_OPTIONS)}
        headings = {at: texts for at, texts in may.headings.items() if len(texts) <= SAID_OPTIONS_MOST}
        for at, texts in headings.items():
            options = {f"h{place:03d}": json.dumps(_both_ends(text, GROUP_HEADER_CHARS), ensure_ascii=False) for place, text in enumerate(texts)}
            for end, side in STEP_ENDS.items():
                questions[f"step_{end}_{at}"] = {"instructions": STEP_HEADING_QUESTION.format(side=side), "criteria": {**options, NONE: STEP_HEADINGS_NONE}}
            ways = {way: text for way, text in STEP_HEADINGS_OPTIONS.items() if way != STEP_SEVERAL or may.depth == 1}     # under headings of their own two may well name one step: the first quarter of each year
            questions[f"step_way_{at}"] = {"instructions": STEP_HEADINGS_WAY if may.depth == 1 else f"{STEP_HEADINGS_WAY} Of {', '.join(list(options.values())[:STEP_CELLS])}.",
                                           "criteria": {**ways, NONE: STEP_HEADINGS_NONE}}
        if len(of) > 1:
            questions["step_run"] = {"instructions": STEP_RUN_QUESTION, "criteria": dict(STEP_RUN_OPTIONS)}
        if of and (headings or may.years):
            questions["step_larger"] = {"instructions": STEP_LARGER_QUESTION, "criteria": dict(STEP_LARGER_OPTIONS)}
        if not questions:
            continue
        alike = json.dumps([[held["heading"] for held in shown.values()], told, list(headings.items())], ensure_ascii=False)
        if alike not in out:
            title = table.context.titles[0][1] if table.context.titles else table.tab
            out[alike] = {"table": _both_ends(title, GROUP_HEADER_CHARS), "columns": shown}, questions, StepsAsked(headings, [])
        out[alike][2].tables.append(((table.tab, table.index), of))
    return list(out.values())


def steps_read(fields: Mapping[str, Mapping[str, float]], asked: StepsAsked) -> dict[tuple[str, int], Steps]:
    """{(tab, a table's place in it): its steps as a step call's answers read them}: a column's by the likelier way
    it lists them, where that is likelier than none; "" of one likelier than not to name none; and nothing of one no
    answer settles, whose days, months or years are steps as they stand unasked. Of the headings, the run from the first
    to the last of them, the earliest first."""
    def likeliest(key: str) -> str:
        best = max((option for option in fields[key] if option != NONE), key=lambda option: fields[key][option])
        return best if fields[key][best] > fields[key][NONE] else NONE
    headings = {}
    for at, texts in asked.headings.items():
        first, last, way = (likeliest(f"step_{end}_{at}") for end in (*STEP_ENDS, "way"))
        run = texts[int(first[1:]):int(last[1:]) + 1] if NONE not in (first, last) and way in (EARLIEST, LATEST) else ()
        if len(run) > 1:
            headings[at] = run if way == EARLIEST else run[::-1]
    larger = likeliest("step_larger") if "step_larger" in fields else NONE
    apart = "step_run" in fields and fields["step_run"][STEP_RUN_ANEW] > fields["step_run"][STEP_RUN_ON]
    out = {}
    for table, columns in asked.tables:
        said = {}
        for key, col in columns.items():
            way = likeliest(key)
            if way != NONE or fields[key][NONE] > 0.5:
                said[col] = way if way != NONE else ""
        out[table] = Steps(said, headings, apart, larger if larger != NONE else "")
    return out


# What the times a column writes say, read once at a workbook's loading: "4:08" is eight minutes past four under "Clock
# In", four hours and eight minutes under "Hours worked" and four minutes and eight seconds under "Finish time", and the
# cells alone do not tell. Read as one number whatever they said, no question of a timesheet could compare its hours with
# "4 hours", add them up in hours or keep the shifts that began before 8 am (2026-12-25).
TIMES_COLUMNS = 12       # columns asked of in one call
TIMES_CELLS = 4          # the first different cells of a column, shown beside its lowest and its highest
TIMES_HEADERS = 30       # the headers of the table shown, of any wider one
TIMES_FLOOR = 0.7        # what they say, and which column holds the start of what ends at them, is read at this probability
TIMES_QUESTION = 'The cells of column {key} write times, as "{example}". What does "{example}" say there?'
SINCE_QUESTION = ("Does column {key} write when something ends? If it does, which column writes when that same thing began, so that the time from the one to the other is "
                  "how long it lasted or took?")
SINCE = "_since"


def _times_options(texts: Sequence[str], highest: float) -> tuple[str, dict[str, str]]:
    """(the cell shown, what it may say) of a column's times: a time of day where none is past 24:00, a length in hours
    and, where cells write one colon alone, one in minutes."""
    paired = [text for text in texts if text.count(":") == 1]
    example = next((text for text in paired or texts if len(set(re.findall(r"[1-9]\d*", text))) > 1), (paired or texts)[0])
    parts = [int(part) for part in re.findall(r"\d+", example)[:2]]
    options = {OF_DAY: "a time of day: what the clock shows when something starts, ends, happens or is due"} if highest <= DAY_SECONDS else {}
    if paired:
        options[IN_HOURS] = f"a length of time: {parts[0]} hours and {parts[1]} minutes"
        options[IN_MINUTES] = f"a length of time: {parts[0]} minutes and {parts[1]} seconds"
    else:
        options[IN_HOURS] = "a length of time: how long something lasted, took or is for"
    return example, {**options, NONE: "no time: a score, a ratio, a verse or a code"}


def time_records(catalog: Catalog) -> list[tuple[dict, dict, list[tuple[str, dict[str, int]]]]]:
    """The calls of a workbook's loading about its columns of times: (STATE, questions, the tables they are of, each (tab,
    {column key: sheet column})), one table's first TIMES_COLUMNS such columns a call. Of each column that writes times
    and does not show what they say (compiler.times_in, Column.times) one question asks it; and of each that may hold the
    time something ends, one asks which other of the table holds the time it began: a time of day another's, and a day with
    its time (compiler.stamps_in) another such day's. Tables of the same headers, a month on each tab, are asked of once."""
    asked: dict[tuple, tuple[dict, dict, list[tuple[str, dict[str, int]]]]] = {}
    for table in catalog.tables:
        if table.kind != KIND_TABLE:
            continue
        shown: dict[int, dict] = {}
        said: dict[int, tuple[str, dict[str, str]]] = {}
        moments: list = []      # the columns that may say when something starts or ends
        stamped = [column for column in table.table.columns if column.col >= 0 and stamps_in(column, table.table.lines)]
        for column in table.table.columns:
            if column.col < 0 or len(shown) == TIMES_COLUMNS:
                continue
            held = times_in(column, table.table.lines)
            cells = [line.cells[column.position] for line in table.table.lines if line.row in held]
            if held:
                texts = list(dict.fromkeys(str(cell.value) for cell in cells))
                ordered = sorted(texts, key=lambda text: clock_seconds(text) or 0.0)
                shown[column.position] = {"header": _both_ends(column.name, GROUP_HEADER_CHARS), "cells": texts[:TIMES_CELLS], "lowest": ordered[0], "highest": ordered[-1]}
                if not column.times:
                    said[column.position] = _times_options(texts, clock_seconds(ordered[-1]) or 0.0)
                if column.times == OF_DAY or OF_DAY in said.get(column.position, ("", {}))[1]:
                    moments.append(column)
            elif len(stamped) > 1 and column in stamped:
                texts = sorted({text for text, data in zip(table.timed(column.position), table.is_data) if text is not None and data})
                shown[column.position] = {"header": _both_ends(column.name, GROUP_HEADER_CHARS), "cells": texts[:TIMES_CELLS], "lowest": texts[0], "highest": texts[-1]}
        if not shown:
            continue
        keys = {position: f"c{at:02d}" for at, position in enumerate(shown)}
        questions = {keys[position]: {"instructions": TIMES_QUESTION.format(key=keys[position], example=example), "criteria": criteria} for position, (example, criteria) in said.items()}
        for column, like in ((column, held) for held in (moments, [column for column in stamped if column.position in shown]) if len(held) > 1 for column in held):
            others = {keys[other.position]: f'"{_both_ends(other.name, GROUP_HEADER_CHARS)}"' for other in like if other is not column}
            questions[keys[column.position] + SINCE] = {"instructions": SINCE_QUESTION.format(key=keys[column.position]),
                                                        "criteria": {**others, NONE: "it writes no end, or no column writes when it began"}}
        if not questions:
            continue
        headers = [_both_ends(column.name, GROUP_HEADER_CHARS) for column in table.table.columns if column.col >= 0][:TIMES_HEADERS]
        state = {"sheet": table.tab, "headers": headers, "columns": {keys[position]: cells for position, cells in shown.items()}}
        of = (table.tab, {key: table.table.columns[position].col for position, key in keys.items()})
        same = (tuple(headers), tuple((keys[position], column["header"]) for position, column in shown.items()), json.dumps(sorted(questions)))
        asked.setdefault(same, (state, questions, []))[2].append(of)
    return list(asked.values())


def times_said(fields: Mapping[str, Mapping[str, float]], tables: Sequence[tuple[str, Mapping[str, int]]]) -> dict[str, dict[int, TimesRead]]:
    """{tab: {sheet column: what the API reads of its times}} at TIMES_FLOOR or more (model.TimesRead). A time of day and
    a length in hours are both hours and minutes: where the two reach it together, the likelier is what they say."""
    out: dict[str, dict[int, TimesRead]] = {}
    for field, read in fields.items():
        key = field.removesuffix(SINCE)
        if field == key:
            clock = max((OF_DAY, IN_HOURS), key=lambda say: read.get(say, 0.0))
            best = clock if read.get(OF_DAY, 0.0) + read.get(IN_HOURS, 0.0) >= TIMES_FLOOR else IN_MINUTES if read.get(IN_MINUTES, 0.0) >= TIMES_FLOOR else ""
        else:
            best = max(sorted(read), key=read.get, default=NONE)
            best = best if best != NONE and read[best] >= TIMES_FLOOR else ""
        for tab, columns in tables if best else ():
            held = out.setdefault(tab, {})
            held[columns[key]] = replace(held.get(columns[key], TimesRead()), **({"say": best} if field == key else {"since": columns[best]}))
    return out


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
COMPARED_QUESTION = "The question states the number {number}. What does that number say there?"
WORDED_QUESTION = "Does the question write a number as a word (two, three, a dozen, one million), and what does that number say there?"
# The options: a bound, each a comparison a condition of that number reads, the last an end of a range, which joins as a
# stated number; then what a number says that bounds no figure, none of these its fourth.
COMPARED_OPTIONS = {"c00": "a bound that a figure is above: more than, over, greater than, exceeding",
                    "c01": "a bound that a figure is below: less than, under, fewer than",
                    "c02": "a bound: that number or more (at least, no less than, a minimum of, and older)",
                    "c03": "a bound: that number or less (at most, up to, no more than, a maximum of)",
                    "c04": "one end of a range of a figure, not of years or dates: between it and another number, from it to another number"}
STATES_OPTIONS = {"c05": "what a cell holds: a figure, a code, a size, an age, a rating or a place in a ranking that is equal to it, or is not",
                  "c06": "how many things the question asks for or speaks of: the top 3, which 2, the 50 states, all 12 months",
                  "c07": "a year, a date, a time of day or a part of one, or one end of a stretch of them"}     # "a season" here read "episodes in season 2" as a time
RANGE_END = "c04"
COMPARED_OF = {"c00": GT, "c01": LT, "c02": GE, "c03": LE}
BOUND_NOTHING = ("c05", "c06", "c07", NONE)
STATES_OF = {"c00": STATES_ABOVE, "c01": STATES_BELOW, "c02": STATES_LEAST, "c03": STATES_MOST, "c04": STATES_RANGE,
             "c05": STATES_VALUE, "c06": STATES_COUNT, "c07": STATES_TIME, NONE: STATES_OTHER}     # names.SLOT_STATES
# At this share or more an option is one of a number's readings. Asked of 1,963 numbers of the benchmark's dev questions and of generated ones (2026-12-25), every number a
# right answer held a column against under more, less or a range reached it but where nobody asked the bound ("Name the 6
# foods with the least amount of protein": below 6), and none of the 26 numbers a column was held "other than" did.
STATES_SHARE = 0.1
COMPARED_MOST = 24         # a list of ten order numbers writes ten: of the first eight alone "the total of orders 2101, 2103, ... and 2126" left two out (made-up orders, 2026-12-27)
COMPARED = "compared:"
WORDED = "word"     # the field of the number written as a word: compared:word


def compared_record(question: str, scores: Mapping[str, float], digits: str | None = None) -> tuple[dict, dict, dict[str, str]]:
    """The compared call: what each number the question states says there (the first COMPARED_MOST, as the question writes
    them), and what one it writes as a word says, over the question alone: (STATE, questions, {field: the number's text, or
    WORDED}). A call of its own beside the reading call, as the tie call is. The reading's comparison question names one
    comparison for the whole question: "over 60 with cholesterol above 240" kept one bound (its one word was one
    condition's), and "a trip distance above 1.59 and a fare below 12.1" none of the second (the generated sweep,
    2026-12-23: 5 of 8 such questions wrong). Asked of each number, the answer names the comparison that number's condition
    reads, and says of a count, a year, a day or a cell's value that it bounds nothing. Every number of a question is
    asked of, one alone too: until 2026-12-25 a number that bounded nothing kept the conditions the reading built for it,
    so "which three states had the largest veteran populations as of September 30" was answered of the states whose total
    is other than 3, and its list held no line showing a state once those were left out, forty of its fifty places taken
    by bounds of 30 (fresh dev FD-0141). digits: the question with its numbers in
    plain digits (Reading.plain); as asked where None."""
    prefix = f"{SLOT_NUMBER}:"
    held = {float(name[len(prefix):]) for name, score in scores.items() if name.startswith(prefix) and score > 0}
    written = digits_stated(digits or question)
    best = [number_text(number) for number in dict.fromkeys(written) if number in held or hundredth(number) in held]     # "35%" is read as 0.35
    # a number the reading holds and the question does not write is another's form, and is not asked: "after 6 pm" is held
    # as 18 and as 1080, "in their 50s" as 50 and as 59. One written below zero is written ("colder than -5").
    best += [number_text(number) for number in sorted(held) if number < 0 and -number in written and number_text(number) not in best]
    # a number from 1900 to 2099 is read as a year and never as a number (words._YEAR): "how many products cost more
    # than 2000" built no condition and counted every line. Each such number is asked too, alone as well: a bound
    # joins as the number it is (compared_scores), a year stays the period it was read as.
    years = [number_text(int(span.start[:4])) for span in sorted(_stated_periods(scores, P_YEAR), key=lambda span: span.start or "") if span.start]
    years = [text for text in dict.fromkeys(years) if text not in best]
    mapping = {f"compared_{at}": text for at, text in enumerate((*best, *years)[:COMPARED_MOST])}
    questions = {field: {"instructions": COMPARED_QUESTION.format(number=text), "criteria": {**COMPARED_OPTIONS, **STATES_OPTIONS, NONE: "a part of a name, a header or a unit, or anything else"}}
                 for field, text in mapping.items()}
    questions["compared_word"] = {"instructions": WORDED_QUESTION, "criteria": {**COMPARED_OPTIONS, **STATES_OPTIONS, NONE: "no number is written as a word, or it says nothing of these"}}
    return {"question": question}, questions, {**mapping, "compared_word": WORDED}


def states_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]], question: str = "") -> dict[str, float]:
    """What each number the question states says there by the compared call, each reading of it at STATES_SHARE or more
    (states:<number>=<what>, names.SLOT_STATES). A number written as a word is the one the reading call reads as so written, and only
    where that call holds it alone (``worded_scores``): "which three states each had more than one million" writes two. Nor
    is it a share where the call says how many things, or when: those are whole, and the call speaks of another word ("in
    how many of the ten groups did at least half want to share" held "half" for the count of the groups, and no column
    against it; the generated sweep, 2026-12-26)."""
    out = dict(scores)
    worded = [name.split(":", 1)[1] for name in scores if name.startswith(f"{SLOT_WORDED}:")]
    for field, probabilities in fields.items():
        if not field.startswith(COMPARED) or not probabilities:
            continue
        stated = field[len(COMPARED):]
        numbers = [stated]
        if stated == WORDED:
            says = max(STATES_OF, key=lambda option: (probabilities.get(option, 0.0), option))
            numbers = worded if len(worded) == 1 and says != NONE and (STATES_OF[says] not in (STATES_COUNT, STATES_TIME) or float(worded[0]).is_integer()) else []
        elif coordinate(SLOT_NUMBER, number_text(hundredth(float(stated)))) in scores:
            numbers.append(number_text(hundredth(float(stated))))
        for number in numbers:
            for option, what in STATES_OF.items():
                if probabilities.get(option, 0.0) >= STATES_SHARE:
                    out[coordinate(SLOT_STATES, number, what)] = W
    return _with_sides_said(out, fields, question)


def _with_sides_said(scores: dict[str, float], fields: Mapping[str, Mapping[str, float]], question: str) -> dict[str, float]:
    """The ranges a question's writing alone states as groups (bands:, words.ranges_read, which reads no word) without an
    open one whose number the call reads as a bound the other way, and none where fewer than two closed ones are left: "won
    3 to 5 games, lost at most 5 and drew fewer than 3" was read as under 3, 3 to 5 and over 5, and no condition took its
    numbers (made-up sheets, 2026-12-26). A number the question writes more often than its ranges do has a place for each:
    "of the people over 18, which town has the most, and by age group: under 18, 18-30, 30-50 or over 50"."""
    below, above = (tuple(option for option, op in COMPARED_OF.items() if op in ops) for ops in ((LT, LE), (GT, GE)))
    for name in [name for name in scores if slot_of(name) == SLOT_BANDS]:
        spelled, _, unit = name.split(":", 1)[1].partition(" ")
        bands, score = bands_named(spelled), scores.pop(name)
        written = Counter(end for band in bands for end in dict.fromkeys(band[:2]) if math.isfinite(end))
        for at, ours, others in ((0, below, above), (-1, above, below)):
            low, high = bands[at][:2]
            end = low if math.isinf(high) else high
            if math.isfinite(low) and math.isfinite(high) or times_stated(question, end) > written[end]:
                continue
            asked = [field for field in fields if field.startswith(COMPARED) and field != COMPARED + WORDED and times_stated(field[len(COMPARED):], end)]
            said = fields[min(asked, key=lambda field, end=end: float(field[len(COMPARED):]) != end)] if asked else {}
            if max(said.get(option, 0.0) for option in others) >= STATES_SHARE > max(said.get(option, 0.0) for option in ours):
                bands = bands[1:] if at == 0 else (*bands[:-2], *(band._replace(apart=False) for band in bands[-2:-1]))
                if sum(math.isfinite(one) and math.isfinite(other) for one, other, *_ in bands) < 2:
                    break
        else:
            scores[coordinate(SLOT_BANDS, bands_name(bands) + (f" {unit}" if unit else ""))] = score
    return scores


def compared_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]], question: str = "") -> dict[str, float]:
    """The comparison the API holds likeliest for a stated number, where likelier than none (the fields named compared:<number>) joins
    the reading as that comparison, at W * (log p - log p(none)) unless the reading holds it higher, and as
    bounds:<number>=<comparison>, by which the decoder builds that number's conditions under its own comparison alone
    (reading_atoms); the number as a value of any column falls by the same term. Two numbers so compared, or the four ends
    of two ranges, of hours or weeks too, join as bounds:each: their conditions may read one comparison word (decoder._lent;
    "aged between 18 and 35 who earn between 400 and 700" kept the ages alone, 2026-12-26). A number written as a word is read, with its
    comparison, by the reading call; beside another number's bound it keeps its own, for that call names one comparison
    for the whole question: "above 90 in at least two subjects" was who has more than two such lines, nobody, and Cat has
    two (the review of 2026-12-26). That there is at least one bounds nothing. A number the question writes more than
    once is asked of once, and keeps each comparison the call parts its probability between: "more than 5 sick days, here
    at least 5 years" kept the first alone, and "won 3 to 5 games, lost at most 5" the range. A bounds name is no coordinate of any
    program: it scores nothing and a condition's coordinates are as they were (a fourth coordinate on every comparison
    put each behind the readings it tied with, whatever the question: the pool orders ties by their count).

    What each number says there joins too (states_scores), by which the decoder builds no comparison of a column with it but
    those that reading allows (decoder._Search.ops_of)."""
    out = states_scores(scores, fields, question)
    bound = ends = times = 0
    in_words = [name.split(":", 1)[1] for name in scores if name.startswith(f"{SLOT_WORDED}:")]
    own_of_word: tuple[str, str, float] | None = None
    # only where the reading itself, which sees the sheet, reads a comparison: "veterans aged 70 and older" over columns
    # of age groups compares no cell, and the call, which sees the question alone, says "70 or more" (fresh dev FD-0536,
    # 2026-12-23: the bound on a column of counts filled the list and the right total left it)
    if not any(scores.get(coordinate(SLOT_COMPARISON, op), 0.0) > 0 for op in (*COMPARED_OF.values(), BETWEEN)):
        return out
    for field, probabilities in fields.items():
        if not field.startswith(COMPARED) or not probabilities:
            continue
        number = field[len(COMPARED):]
        if number == WORDED:
            key = max(STATES_OF, key=lambda option: (probabilities.get(option, 0.0), option))
            term = W * (_log(probabilities.get(key, 0.0)) - math.log(max(1.0 - probabilities.get(key, 0.0), P_FLOOR)))
            if len(in_words) == 1 and key in COMPARED_OF and term > 0 and (in_words[0], key) != ("1", "c02"):
                own_of_word = in_words[0], COMPARED_OF[key], term
            continue
        if coordinate(SLOT_NUMBER, number) not in out and coordinate(SLOT_NUMBER, number_text(hundredth(float(number)))) in out:
            number = number_text(hundredth(float(number)))     # a percent is held as the share it states
        none = max(sum(probabilities.get(option, 0.0) for option in BOUND_NOTHING), P_FLOOR)
        likeliest = sorted(COMPARED_OPTIONS, key=lambda option: (probabilities.get(option, 0.0), option), reverse=True)     # the likeliest comparison alone: one number, one bound
        timed = STATES_OF[max(STATES_OF, key=lambda option: (probabilities.get(option, 0.0), option))] == STATES_TIME
        times += max(times_stated(question, float(number)), 1) if timed else 0
        valued = [name for name in out if name.startswith(f"{SLOT_VALUE}:") and name.endswith(f"={number}")]
        if (timed or likeliest[0] == RANGE_END) and out.get(coordinate(SLOT_COMPARISON, BETWEEN), 0.0) > 0:
            # a cell of the column that ends the range and is not read as a value says nothing against the range, which reads
            # its ends as cells too (language.condition_coordinates): "aged 25-34" stood behind every reading without it
            out.update({name: max(out[name], 0.0) for name in valued})
        said = [key for key in likeliest if key == likeliest[0] or probabilities.get(key, 0.0) >= STATES_SHARE][:max(times_stated(question, float(number)), 1)]
        for key in said:
            term = W * (_log(probabilities.get(key, 0.0)) - math.log(none))
            if term <= 0:
                continue
            if key == RANGE_END:     # a range's end is a stated number (the range question and decoder.ranges_stated build the range)
                out.setdefault(coordinate(SLOT_NUMBER, number), round(term, SCORE_DIGITS))
                ends += max(times_stated(question, float(number)), 1) if len(said) == 1 else 1
                continue
            bound += 1
            op = COMPARED_OF[key]
            out[coordinate(SLOT_COMPARISON, op)] = max(out.get(coordinate(SLOT_COMPARISON, op), 0.0), round(term, SCORE_DIGITS))
            out[coordinate(SLOT_BOUNDS, number, op)] = round(min(term, W), SCORE_DIGITS)
            out.setdefault(coordinate(SLOT_NUMBER, number), round(term, SCORE_DIGITS))     # a number read as a year until now
            # a bound is no cell's value: "fare below 12.1" over a column that holds a 12.1 is not the lines whose fare is 12.1;
            # where it ends a range as well, the range loses nothing by it
            out.update({name: min(out[name], 0.0 if RANGE_END in said else round(-term, SCORE_DIGITS)) for name in valued})
    if own_of_word is not None and bound and coordinate(SLOT_NUMBER, own_of_word[0]) in out:
        number, op, term = own_of_word
        bound += 1
        out[coordinate(SLOT_COMPARISON, op)] = max(out.get(coordinate(SLOT_COMPARISON, op), 0.0), round(term, SCORE_DIGITS))
        out[coordinate(SLOT_BOUNDS, number, op)] = round(min(term, W), SCORE_DIGITS)
    if bound >= 2 or max(ends, times) >= 4:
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


# The things that stand with every one of several others, each on a line of its own (language.Groups KEPT_STANDS). Of a
# register laid out by its cells "who was present every single day" had no program: a condition keeps the lines marked
# present, on some day or on all of them, and "one B and one G councillor" the lines of either (made-up sheets,
# 2026-12-25). Asked of a sheet laid out by its cells alone, so the kinds call's body is what it was for every other.
STANDS_QUESTION = ("Does the question ask for what is found with each and every one of several others, where being found with one of them is not enough? "
                   "every = with all there are, none missing (dishes sold in all the branches; clerks who signed in each morning; books every pupil has read); "
                   "named = with each of two or more things of one kind that it names (guides who speak French and also German; rooms with one adult and one child). "
                   "none if any one of them is enough (French or German), if what it names says together where to look (who is in at noon on Friday), if it asks which has the "
                   "most or how many each has, if it names one thing only, or if it asks for what is found with none.")
STANDS_OPTIONS = {"sa": "every", "sb": "named"}
STANDS_OF = {"sa": STANDS_EVERY, "sb": STANDS_NAMED}
KINDS += (("stands_with", SLOT_STANDS, STANDS_OF),)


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


# Every one of the things a question asks of, in order: "rank the players by touchdowns" was answered with the players in
# the sheet's order or with the first of them, "products from cheapest to most expensive" with the whole sheet, each very
# likely wrong, there being no form for more of a ranking than a number of its top ones (2026-12-25). Of the 2,442
# generated questions of two rounds the question reads an order in the six that ask for one, and in no other.
SORTED_QUESTION = (
    "Does the question ask for every one of the things it is about, listed in order: ranked, sorted, or put from one end to the "
    "other (rank the stores by sales; the movies from longest to shortest; every city in alphabetical order)? Choose which end "
    "comes first. Where it says only to rank or sort them, the best comes first, as such a list is read: the highest figure, the "
    "earliest date, or of finishing times or places the lowest. none if it asks for one of them or for a stated number of them "
    "(the top five; the three cheapest, cheapest first), for the place one of them takes, for a figure, or for a list without "
    "saying that it be in order.")
SORTED_OPTIONS = {"q00": "the highest, most, largest, latest or Z first", "q01": "the lowest, fewest, smallest, earliest or A first"}
SORTED_OF = {"q00": HIGHEST, "q01": LOWEST}
KINDS += (("whole_order", SLOT_SORTED, SORTED_OF),)


# A question that denies what it asks after, as one asks who expects that it is so. "Isn't there anyone in Bergen from IT?"
# and "Didn't York get more shipments than Hull?" were read by their words, as whether there is none and whether York's
# are fewer, and answered the wrong way round, very likely correct, in eleven of 32 questions so put over made-up sheets
# (2026-12-25). It reads so in French, German and Spanish too, and in none of the 2,442 generated questions of two rounds.
DENIED_QUESTION = (
    "Does the question ask whether something is so by denying it, as one does who expects that it is (\"Isn't there a later train?\", "
    "\"Didn't Ann win more often than Bo?\", \"Don't all of them close at five?\")? Yes then says that it is so, the same as if it were "
    "asked without the denial. none if it denies nothing; if the denial is what it asks after (\"Are there no later trains?\", \"Does "
    "nobody live there?\", \"Is it true that none of them closed?\", \"Is Ann not a member?\"); or if it asks for something else than a "
    "yes or no (\"Which shops didn't open?\", \"Don't count returns: how many orders are there?\").")
DENIED_OPTIONS = {"q00": "it asks whether it is so, by denying it"}


# Several figures of one thing held to one limit, a student's score in each subject or a shop's sales in each month
# (language.CompareEach). "How many students scored above 80 in every subject" was answered with those above 80 in English
# and "which students failed any subject" with those of the sheet laid out by column, each very likely wrong (made-up
# sheets, 2026-12-25). Of 54 questions in five languages 51 are read so; the columns are asked of the sheet's in a call of
# its own where the question holds several (limited_record).
LIMIT_QUESTION = (
    "Does the question hold several figures of one and the same thing to one limit: a student's score in each subject (above 80 in every "
    "subject, failed at least one test), a shop's sales in each month (over 100 in every month), a month's sales in each shop (every shop "
    "above 100), a product's profit in each quarter (a loss in any quarter: below zero is a limit too), a fund's return in each year (over "
    "5% in both years, 90 or more in two of them)? Choose how many of a thing's figures must meet it. none if it holds one figure of each "
    "thing to a limit, or each figure it names to a limit of its own, or a total or an average of them; if every or any is said only of "
    "the things it asks about (did every student pass Math, does any shop sell over 100 in March); or if it states no limit.")
LIMIT_OPTIONS = {"q00": "every one of them", "q01": "at least one of them, whichever it is", "q02": "at least so many of them, a number the question states",
                 "q03": "exactly so many of them and no more: only one, just two", "q04": "none of them",
                 "q05": "more than so many of them, a number the question states", "q06": "at most so many of them, a number the question states",
                 "q07": "fewer than so many of them, a number the question states", "q08": "more than half of them, or most of them"}
LIMIT_OF = dict(zip(LIMIT_OPTIONS, LIMITS))
KINDS += (("limit", SLOT_LIMIT, LIMIT_OF),)
LIMITED_QUESTION = 'Where the question holds several numbers of one row to one limit, each in a column of its own, is the column "{header}" one of these columns?'
LIMITED_MOST = 60           # the columns asked of
# Which number columns a question reads as one kind of figure, asked of each where the reading holds that no one column is
# what it asks. Nothing in a sheet says that Jan to Jun are months and "Altitude m" before them is not: read as one run of
# number columns, "which was the wettest month" was a rank of seven columns that the altitudes led, "which station had the
# most rain in total" added each station's height to its rain, and the live engine did the same (2026-12-26). Of 33 questions
# in four languages over eleven sheets every one names its columns, a summer's three months and a year's second half too.
READ_TOGETHER_QUESTION = (
    'Is the column "{header}" one of several columns that the question reads together: that it chooses between (which month, which subject has the most), adds up, averages or '
    "counts over (the rain over the whole year, the average mark over all subjects, in how many months)? none if the column holds another thing than they do (a rank, a year, a "
    "code, a height, the total of them all), if the question leaves it out, or if the question reads one column alone.")
READ_TOGETHER_LEAST = 3          # a table with fewer number columns has no run to tell apart
READ_ALONE = 0.5        # the reading's likeliest column at this or more is what the question asks, alone
READ_TABLE = 0.1        # a table the reading holds this likely to answer is asked of too, beside its likeliest


# Two or more figures asked for side by side. "Show total quantity and revenue for each region" was answered with each
# region's quantity, "how many orders did Ann have and what was her total revenue" with the 5, and "what are the lowest and
# highest math scores" with the 39: 20 of 25 questions so put over two made-up sheets, by the live engine and by this one
# alike (2026-12-26). Of 45 questions in six languages 42 are read as a person reads them, and of 3,631 generated ones 15
# are read so, each of which asks for several.
SEVERAL_QUESTION = (
    "Does the question ask, side by side, for two or more figures it names: the lowest and the highest price, how many orders there were and what they "
    "came to, the average age and the average pay, total costs and total sales of each shop, the average Math and Art marks, the totals for May and June? "
    "none if it asks for one figure, be it for each of many groups (sales in each region, the average of each class); if it works one figure out of two or "
    "sets one against the other (the gap between the highest and the lowest, sales less costs, is May above June); or if it asks which, who, when or whether.")
SEVERAL_OPTIONS = {"q00": "two or more figures, each to be given",
                   "q01": "who, what, which or when stands at both ends of one ranking: the oldest and the youngest, the best and the worst month"}
SEVERAL_OF = {"q00": SEVERAL_FIGURES, "q01": SEVERAL_ENDS}
KINDS += (("several", SLOT_SEVERAL, SEVERAL_OF),)
# Which figures of which columns, asked of the sheet's columns in a call of its own (several_record): of a column that
# several of them are asked of, the reader splits its probability evenly between them (_asked_of).
OF_SEVERAL_QUESTION = (
    'The question asks for several figures side by side. Which of these does it ask for of the values in the column "{header}"? Where it asks for more than one of them '
    "of this column (its lowest and its highest), each is as likely. none if it asks for no figure of this column, or only for what one line holds in it.")
_DIFFERENT = {"different": "how many different ones there are"}
OF_SEVERAL_NUMBERS = {"sum": "their total", "avg": "their average", "min": "the lowest of them", "max": "the highest of them", "median": "their median",
                      "met": "how many of them are such as the question says: below 50, above the target", **_DIFFERENT}
OF_SEVERAL_DAYS = {"min": "the earliest of them", "max": "the latest of them", **_DIFFERENT}
# and of a column whose figures are one column's over another's (TableIndex.quotients), what it is of several lines together
OF_SEVERAL_RATE = "the {header} of the rows it asks about together, or of each group of them: the total of {one} over the total of {other}"
OF_SEVERAL_READ = {"sum": SUM, "avg": AVG, "over": RATIO, "min": MIN, "max": MAX, "median": MEDIAN, "met": COUNT, "different": COUNT_DISTINCT}
SEVERAL_ROWS_QUESTION = (
    "Beside its other figures, does the question ask how many rows the sheet holds, by the name of what one row is (orders, people, visits)? none if what it counts is what "
    "one of the columns names, and may name in several rows (customers, reps, regions), if it counts only the rows whose number is as it says (below 50), or if it asks "
    "only for totals, averages, lowest or highest numbers.")
SEVERAL_MOST = 60           # the columns asked of: those of numbers first, then of days, then the others
SEVERAL_SETS_MOST = 6       # the sets of figures a table offers: the likeliest, and those that differ from it by one figure the reading is not sure of


def sorted_record(question: str) -> tuple[dict, dict]:
    """The sorted call, over the question alone: whether it asks for the whole of a list in order, and which end of it
    comes first; whether it asks by denying what it asks after (says_denied); and whether it holds several figures of one
    thing to one limit, and whether it asks for several figures side by side. A call of its own beside the kinds call, so
    that every body recorded before it is the same."""
    return {"question": question}, {"whole_order": {"instructions": SORTED_QUESTION, "criteria": {**SORTED_OPTIONS, NONE: "no whole list in order"}},
                                    "denied": {"instructions": DENIED_QUESTION, "criteria": {**DENIED_OPTIONS, NONE: "it does not"}},
                                    "limit": {"instructions": LIMIT_QUESTION, "criteria": {**LIMIT_OPTIONS, NONE: "no several figures of one thing held to one limit"}},
                                    "several": {"instructions": SEVERAL_QUESTION, "criteria": {**SEVERAL_OPTIONS, NONE: "one figure, or none"}}}


def _asked_once(columns_of: Iterable[tuple[CatalogTable, Sequence[int]]]) -> list[tuple[CatalogTable, int, list[tuple[str, int]]]]:
    """The columns a call asks of, those of tables that hold the same ones once (tabs of one layout, and the table they are
    read together as, which has a column more): (a table that holds it, its position there, every column it is of)."""
    of: dict[tuple[tuple[str, str], ...], list[tuple[CatalogTable, tuple[int, ...]]]] = {}
    for table, positions in columns_of:
        of.setdefault(tuple((table.columns[position].name, table.columns[position].kind) for position in positions), []).append((table, tuple(positions)))
    return [(held[0][0], held[0][1][at], [(table.id, positions[at]) for table, positions in held]) for held in of.values() for at in range(len(held[0][1]))]


def limited_record(question: str, catalog: Catalog, fields: Mapping[str, Mapping[str, float]]) -> tuple[dict, dict, dict[str, list[tuple[str, int]]]]:
    """The call after the sorted call, where that reads the question as holding several figures of one thing to one limit
    (``fields``): (STATE, questions, {question: the columns it is of}), whether each number column of a table with two or
    more is one of those."""
    held = fields.get("limit") or {}
    if max((held.get(option, 0.0) for option in LIMIT_OPTIONS), default=0.0) <= held.get(NONE, 1.0):
        return {}, {}, {}
    numbers = [(table, [position for position in index_of(table).written_numbers if position >= 0 and table.columns[position].role != ROW_TOTAL]) for table in catalog.tables]
    columns = _asked_once((table, held) for table, held in numbers if len(held) >= 2)[:LIMITED_MOST]
    if not columns:
        return {}, {}, {}
    headers = [table.columns[position].name[:OPTION_CHARS] for table, position, _of in columns]
    questions = {f"in_{at:02d}": {"instructions": LIMITED_QUESTION.format(header=header), "criteria": {"y": "yes", NONE: "no"}} for at, header in enumerate(headers)}
    return {"question": question, "columns": headers}, questions, {f"in_{at:02d}": of for at, (_table, _position, of) in enumerate(columns)}


def limited_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]], named: Mapping[str, Sequence[tuple[str, int]]], stated: Mapping[str, float]) -> dict[str, float]:
    """The reading with the columns of each table the limited call holds likelier than not to be held to the question's
    limit, two or more of them, as limited:<table>=<columns>: at W * (log p - log p(none)) of the least sure of them. "More
    than half of the subjects" states its half as how many of them, so none of what the word was read as is left (50, 0.5, a
    share of a half), but for a number the question writes in digits (``stated``)."""
    out, held = dict(scores), {}
    for field, columns in named.items():
        term = _over_none(fields.get(field) or {}, "y")
        for table, position in columns if term > 0 else ():
            held.setdefault(table, []).append((position, term))
    for table, of in held.items():
        if len(of) >= 2:
            out[coordinate(SLOT_LIMITED, table, peers_name(tuple(sorted(position for position, _term in of))))] = min(term for _position, term in of)
    if held and out.get(coordinate(SLOT_LIMIT, LIMIT_HALF), 0.0) > 0:
        for name in (coordinate(SLOT_NUMBER, "50"), coordinate(SLOT_NUMBER, "0.5")):
            if stated.get(name, 0.0) <= 0:
                out.pop(name, None)
        out.pop(coordinate(SLOT_STATED_SHARE, "50"), None)
    return out


def _slot_read(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], slot: str) -> dict[str, float]:
    """What a slot's question was answered, by the coordinates its options stand for; the rest is none."""
    held, mapping = fields.get(slot) or {}, record.options.get(slot) or {}
    return {name: held.get(option, 0.0) for option, name in mapping.items()}


def column_asked(record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> str:
    """The one column whose values the reading holds to be the answer, by its name ("t0.1" of "which team ..."); "" where it
    holds none likelier than not."""
    read = _slot_read(record, fields, "shown")
    likeliest = max(read, key=read.get, default="")
    column = likeliest.partition(":")[2]
    return column if likeliest and read[likeliest] >= READ_ALONE and column.rpartition(".")[2].isdigit() else ""


def together_record(question: str, catalog: Catalog, record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> tuple[dict, dict, dict[str, list[tuple[str, int]]]]:
    """The call beside the value-set call, where the reading (``record``, answered ``fields``) holds no one column as what the
    question asks, and holds that it ranks columns or takes a total, an average, a lowest or a highest: (STATE, questions,
    {question: the columns it is of}), whether each number column is one of several it reads together. Of the tables the
    reading holds likely to answer, and only of a table whose every number column is asked of."""
    if max(_slot_read(record, fields, "measure").values(), default=0.0) >= READ_ALONE:
        return {}, {}, {}
    figures = sum(held for name, held in _slot_read(record, fields, "aggregate").items() if name != coordinate(SLOT_AGGREGATE, COUNT))
    if max(figures, _slot_read(record, fields, "entity").get(coordinate(SLOT_ENTITY, ENTITY_PEER), 0.0)) < 0.5:
        return {}, {}, {}
    numbers = [(table, tuple(position for position in index_of(table).written_numbers if table.columns[position].role != ROW_TOTAL)) for table in _likely_tables(catalog, record, fields)]
    asked: list[tuple[CatalogTable, int, list[tuple[str, int]]]] = []
    for table_id, held in itertools.groupby(_asked_once((table, held) for table, held in numbers if len(held) >= READ_TOGETHER_LEAST), key=lambda column: column[0].id):
        columns = list(held)
        asked.extend(columns if len(asked) + len(columns) <= LIMITED_MOST else ())
    headers = [table.columns[position].name[:OPTION_CHARS] for table, position, _of in asked]
    questions = {f"with_{at:02d}": {"instructions": READ_TOGETHER_QUESTION.format(header=header), "criteria": {"y": "yes, one of them", NONE: "no"}} for at, header in enumerate(headers)}
    return ({"question": question, "columns": headers}, questions, {f"with_{at:02d}": of for at, (_table, _position, of) in enumerate(asked)}) if asked else ({}, {}, {})


# A figure no column holds, worked out on each line from figures several of its columns hold: which they are, asked of each
# number column, then the formula over those. The reading reads the formula well in letters ("a × b" at 0.98 of "what is the
# area of the kitchen") and names the columns only where the question does: with "Length (m)" and "Width (m)" at none it
# was their sum, 7 for 12, "Ann's take-home pay" over hours, rate and deductions 155 for 820, and "Hull's profit margin"
# over revenue and costs 0.7 for 30% (made-up sheets, 2026-12-26). Of 35 such questions in three languages over fourteen
# sheets the two calls name the formula of 32.
WORKED_RULE = (
    "The question asks for a figure that no one column holds: it is worked out on each line of the sheet from figures several of the columns hold there. "
    "Each of the questions names a column: answer yes where that figure cannot be worked out without the column's own figure.")
WORKED_QUESTION = 'Is "{header}" one of the columns the figure is worked out from?'
# The same of a question that holds two figures of a line against each other, one of them or both worked out: asked for one
# figure, "a profit above their target" named the revenue and the costs and left the target out.
AGAINST_RULE = (
    "The question holds two figures of each line of the sheet against each other. One of them, or both, no one column holds: it is worked out on the line from figures several of the columns hold there; "
    "the other may be a column as it stands. Each of the questions names a column: answer yes where it is one of the two figures, or one that either of the two is worked out from.")
AGAINST_QUESTION = 'Is "{header}" one of the two figures, or a column that either of them is worked out from?'
# Beside it, which of the two is a column as it stands. With it the other is asked for like any figure the columns of a line
# make, and how it stands to that column in a question of six options: offered as one statement each ("Revenue − Costs is above
# Target"), three columns made 156 of them and four 240, and no formula of three columns beside a target had room. Of 28
# such questions over eighteen made-up sheets in English, Spanish and French it names the column of each of the 23 that hold a
# figure against one, and none in the 5 others (2026-12-27).
ALONE_QUESTION = (
    "One of the two figures may stand in a column of its own (a target, a budget, a quota, the total a bill states), the other being worked out from the other columns. "
    "Which column holds that one? none if neither of the two stands in a column of its own.")
WORKED_COLUMN = 0.3              # a column read this likely as one of them stands in the formulas
WORKED_COLUMNS_MOST = 4          # of each table, the likeliest, of which any two or more may be those of the formula; of more columns read, all of them
WORKED_SURE = 0.9                # and this likely, one the figure is hardly worked out without
# Asked for a figure alone, "How many employees worked less than 35 hours in the week?" was given none of the formulas at
# 0.74, for it asks for a number of employees: the lines may be kept by the figure too. Of 143 formula calls over five made-up
# workbooks' sets 21 moved so, each but one of two columns as they stand to the figure its question means (2026-12-27).
WORKED_FORMULA_QUESTION = (
    "The question asks for a figure that no one column holds, or it keeps, counts or looks for lines by such a figure (more than 40 in total; an above-average profit). "
    "Which of these, worked out on each line of the sheet, is that figure? none if it is none of them.")
EACH_ALONE_MOST = 6              # the columns of which any one may stand beside the others added up, times them or over them; of more the first or the last, as a price or a rate stands beside a week's days
WRITTEN_OUT_MOST = 14            # the columns added up that an option writes out: a year's months and a figure or two beside them; of more the first two and the last
HELD_QUESTION = (
    'The question holds what "{header}" says on each line of the sheet against another figure of the line, one that no one column holds. '
    "Which of these, worked out on each line of the sheet, is that other figure? none if it is none of them.")
HELD_STANDS_QUESTION = (
    'The question holds what "{header}" says on each line of the sheet against another figure of the line, worked out from the other columns. '
    "On the lines the question keeps, counts, looks for or asks about, how does that other figure stand to it? none if the question does not say.")
TWO_STAND_QUESTION = (
    "The question holds two figures of a line of the sheet against each other, and at least one of the two no one column holds. Which of these says how they stand on the lines the question keeps, counts, looks for or asks about? "
    "none if none of them does.")
TWO_STAND_WORDS = {GT: "is above", GE: "is at least", LT: "is below", LE: "is at most", EQ: "is equal to", NE: "is not equal to"}
_SIGNS = {ast.Add: PLUS, ast.Sub: MINUS, ast.Mult: TIMES, ast.Div: OVER}


def _in_steps(formula: str) -> tuple:
    """A formula in letters with its steps: (operator, left, right), a letter standing for itself."""
    def step(node):
        return node.id if isinstance(node, ast.Name) else (_SIGNS[type(node.op)], step(node.left), step(node.right))
    return formula, step(ast.parse(formula.translate(str.maketrans("×÷−", "*/-")), mode="eval").body)


# What a line's figure can be over every one of two to six of its columns, each letter a column, as a person writes it in a
# sheet; what adds columns up or takes them off alone, and a share by a rate, _formulas puts together itself. "Ann's pay
# including overtime", hours and their rate, overtime hours and theirs, and "what do we owe Bo for the distance and the tolls",
# two readings of a meter, a rate and the tolls, had no formula to be among: 28 of 35 such questions over seven made-up sheets
# were right, the others wrong with a warning (2026-12-27).
_FORMULAS = {many: tuple(map(_in_steps, formulas)) for many, formulas in {
    2: ("a × b", "a ÷ b", "(a − b) ÷ a", "(a − b) ÷ b"),
    3: ("a × b × c", "(a × b) + c", "(a × b) − c", "c − (a × b)", "(a × b) ÷ c", "(a − b) × c", "(a − b) ÷ c", "c ÷ (a − b)"),
    4: ("(a × b) + c + d", "(a × b) − c − d", "(a × b) + c − d", "(a × b) + (c × d)", "(a × b) − (c × d)", "(a − b) × c + d", "(a − b) × c − d",
        "(a + b) × c + d", "(a + b) × c − d", "(a − b) × (c + d)", "(a − b) − (c − d)", "((a − b) − (c − d)) ÷ (c − d)", "(a ÷ b) − (c ÷ d)",
        "((a − b) ÷ a) − ((c − d) ÷ c)"),
    5: ("(a × b) + (c × d) + e", "(a × b) + (c × d) − e"),
    6: ("(a × b) + (c × d) + (e × f)",)}.items()}
# And over several of them added up, s, beside one other or two: a price times what three stores hold, by what share the
# quarters pass the budget, what a product leaves times its units in every shop; and over two parts of them, s and t, each of
# several: how many times the first half of a year the second is, and by what share it passed it.
_FORMULAS_OF_A_SUM = {many: tuple(map(_in_steps, formulas)) for many, formulas in {
    1: ("a × (s)", "(s) ÷ a", "a ÷ (s)", "(s − a) ÷ a", "(a − (s)) ÷ a", "(a − (s)) ÷ (s)"),
    2: ("(a − b) × (s)", "(s) × a + b", "(s) × a − b", "(s − a) × b", "(a − (s)) × b", "(s − a) ÷ b", "(a × b) − (s)", "s − (a × b)")}.items()}
_FORMULAS_OF_TWO_SUMS = tuple(map(_in_steps, ("(s) ÷ (t)", "((s) − (t)) ÷ (t)")))
# Two figures of a line put together alike, each over two of four columns: this year's profit and last year's, two unit prices.
_TWO_ALIKE = tuple((_in_steps(one), _in_steps(other)) for one, other in (("a − b", "c − d"), ("a × b", "c × d"), ("a ÷ b", "c ÷ d"), ("(a − b) ÷ a", "(c − d) ÷ c"), ("(a − b) ÷ b", "(c − d) ÷ d")))


def _likely_tables(catalog: Catalog, record: ReadingRecord, fields: Mapping[str, Mapping[str, float]]) -> list[CatalogTable]:
    """The tables the reading holds likely to answer, the likeliest first."""
    likely = {name.split(":", 1)[1]: held for name, held in _slot_read(record, fields, "table").items()}
    least = min(READ_TABLE, max(likely.values(), default=0.0))
    return [table for table in sorted(catalog.tables, key=lambda table: -likely.get(table.id, 0.0)) if likely.get(table.id, 0.0) >= least]


def _shown_with(table: CatalogTable, position: int) -> list[str]:
    """The first cells of a column that are not blank, as the sheet shows them."""
    return [text[:CELL_CHARS] for text in itertools.islice((text for text in table.texts[position] if text is not None), EXAMPLES)]


def _stands_alone(fields: Mapping[str, Mapping[str, float]], columns: Mapping[str, Sequence[tuple[str, int]]]) -> tuple[Col, ...]:
    """The column, of each table that holds it, the worked call reads as one of the two figures as it stands (ALONE_QUESTION),
    where that is its likeliest answer; none where each is worked out."""
    read = fields.get("alone") or {NONE: 1.0}
    best = max(read, key=lambda option: (read[option], option == NONE))
    return () if best == NONE else tuple(Col(*of) for of in columns.get(f"from_{best[1:]}", ()))


def worked_record(question: str, catalog: Catalog, record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], two: bool = False) -> tuple[dict, dict, dict[str, list[tuple[str, int]]]]:
    """The call beside the value-set call, where the lines call holds that the question is about a figure several columns of
    a line make (takes_several_columns) or holds one against another figure of its line (two_figures_stand): (STATE,
    questions, {question: the columns it is of}), whether each number column of the tables the reading (``record``, answered
    ``fields``) holds likely to answer is one of those it is worked out from; ``two``: that it, or either of two figures of
    a line held against each other, is, and which column is one of the two as it stands."""
    rule, ask = (AGAINST_RULE, AGAINST_QUESTION) if two else (WORKED_RULE, WORKED_QUESTION)
    numbers = [(table, tuple(position for position in index_of(table).number_columns if position >= 0)) for table in _likely_tables(catalog, record, fields)]
    asked: list[tuple[CatalogTable, int, list[tuple[str, int]]]] = []
    for _table_id, held in itertools.groupby(_asked_once((table, held) for table, held in numbers if len(held) >= 2), key=lambda column: column[0].id):
        columns = list(held)
        asked.extend(columns if len(asked) + len(columns) <= LIMITED_MOST else ())
    several = len({table.id for table, _position, _of in asked}) > 1
    headers = [table.columns[position].name[:OPTION_CHARS] + (f' on "{table.tab}"' if several else "") for table, position, _of in asked]
    if not asked:
        return {}, {}, {}
    state = {"rule": rule, "question": question, "columns": [{"column": header, "examples": _shown_with(table, position)} for header, (table, position, _of) in zip(headers, asked)]}
    questions = {f"from_{at:02d}": {"instructions": ask.format(header=header), "criteria": {"y": "yes", NONE: "no"}} for at, header in enumerate(headers)}
    if two:
        questions["alone"] = {"instructions": ALONE_QUESTION, "criteria": {**{f"c{at:02d}": header for at, header in enumerate(headers)}, NONE: "none of them"}}
    return state, questions, {f"from_{at:02d}": of for at, (_table, _position, of) in enumerate(asked)}


def _in_percents(index: TableIndex, column: Col) -> bool:
    """Whether the sheet writes a column's figures in percent: in its cells or its heading."""
    written = index.table.columns[column.position]
    return written.format_kind == F_PERCENT or "%" in written.unit or "%" in written.name


def _worked_over(steps, held: Mapping[str, Measure], index: TableIndex, divides: bool = False) -> Measure | None:
    """The measure a formula's steps make of the figures its letters stand for. A difference that is multiplied, divided or
    divides (``divides``), or that another one is taken from, is of the lines that hold both its sides, and is asked for the
    way round that is above nothing on some line: None the other way round. "The distance driven times the rate" of a meter
    read before and after is no loss."""
    if isinstance(steps, str):
        return held[steps]
    op, left, right = steps
    of_itself = op == OVER and isinstance(left, tuple) and left[0] == MINUS and right in left[1:]     # a margin or a change, asked of either way round
    apart = _two_differences(steps)
    one, other = _worked_over(left, held, index, apart or op in (TIMES, OVER) and not of_itself), _worked_over(right, held, index, apart or op in (TIMES, OVER))
    if one is None or other is None:
        return None
    if apart:
        return index.difference(one, other)
    if op == MINUS and divides:
        return index.difference(one, other) if (index.sides(one, other) or (False, False))[1] else None
    if op == PLUS and isinstance(one, Col) and isinstance(other, Col):     # two columns added up inside a formula are what more of them are
        return Across((one, other))
    return RowArithmetic(one, op, other)


def _two_differences(steps) -> bool:
    """Whether a formula's steps are one difference less another: "(a − b) − (c − d)"."""
    return steps[0] == MINUS and all(isinstance(side, tuple) and side[0] == MINUS for side in steps[1:])


def _terms(measure: Measure, times: int = 1) -> Counter:
    """What a line's figure adds up and takes off, each a column or a figure multiplied or divided, with how often: below
    nothing where it is taken off."""
    if isinstance(measure, Across):
        return Counter({column: times for column in measure.columns})
    if not isinstance(measure, RowArithmetic) or measure.op not in (PLUS, MINUS):
        return Counter({measure: times})
    out = _terms(measure.left, times)
    for term, count in _terms(measure.right, times if measure.op == PLUS else -times).items():
        out[term] += count
    return out


def _alike(measure: Measure):
    """What the ways of writing one figure share: "a × b" is "b × a", and "a + b − c" is "b − c + a"."""
    if isinstance(measure, Across) or isinstance(measure, RowArithmetic) and measure.op in (PLUS, MINUS):
        return PLUS, frozenset((_alike(term), count) for term, count in _terms(measure).items())
    if not isinstance(measure, RowArithmetic):
        return measure
    sides = _alike(measure.left), _alike(measure.right)
    if measure.op == OVER:
        return OVER, *sides
    return TIMES, frozenset(itertools.chain.from_iterable(side[1] if isinstance(side, tuple) and side[0] == TIMES else (side,) for side in sides))


def _added(columns: Sequence[Col]) -> Col | Across:
    """Columns of a line added up, one of them as it stands."""
    return columns[0] if len(columns) == 1 else Across(tuple(columns))


def _sum_words(names: Sequence[str]) -> str:
    """Columns added up, each written out; of more than WRITTEN_OUT_MOST the first two and the last."""
    return " + ".join(names if len(names) <= WRITTEN_OUT_MOST else (*names[:2], "…", f"{names[-1]} ({len(names)} columns)"))


def _average_words(names: Sequence[str]) -> str:
    """The average of a line's columns, written out as _sum_words writes their sum."""
    return f"the average of {', '.join(names if len(names) <= WRITTEN_OUT_MOST else (*names[:2], '…', f'{names[-1]} ({len(names)} columns)'))}"


def _parted(columns: Sequence[Col]) -> Iterable[tuple[tuple[Col, ...], tuple[Col, ...]]]:
    """The ways a line's columns part in two, each part added up: one of them from the others; of four each two from the
    other two; of more the first of them from the rest as the sheet lists them (the second half of a year against the
    first), and every other one from those between (a plan and an actual for each month). Of more than WRITTEN_OUT_MOST the
    one is the first or the last, as a target stands beside a year's weeks, and the parts are the two halves."""
    long = len(columns) > WRITTEN_OUT_MOST
    apart = lambda some: (tuple(column for column in columns if column not in some), tuple(some))     # noqa: E731
    for one in (columns[0], columns[-1]) if long else columns:
        yield apart((one,))
    if len(columns) == 4:
        yield from (apart((columns[0], other)) for other in columns[1:])
        return
    for at in (len(columns) // 2,) if long else range(2, len(columns) - 1):
        yield apart(columns[:at])
    if len(columns) > 4 and len(columns) % 2 == 0:
        yield apart(columns[::2])


def _beside_a_sum(columns: Sequence[Col]) -> Iterable[tuple[tuple[Col, ...], tuple[Col, ...]]]:
    """The ways most of three columns of a line or more stand as one figure, added up, beside one or two others: any one of
    them, of more than EACH_ALONE_MOST the first or the last, and of more than four two that stand before the rest, after
    it or on either side."""
    beside = [(one,) for one in (columns if len(columns) <= EACH_ALONE_MOST else (columns[0], columns[-1]))]
    if len(columns) > WORKED_COLUMNS_MOST:
        beside += [tuple(columns[:2]), (columns[0], columns[-1]), tuple(columns[-2:])]
    for others in beside:
        yield tuple(column for column in columns if column not in others), others


def _averages_apart(index: TableIndex, columns: Sequence[Col], names: Mapping[Col, str]) -> Iterable[tuple[str, Measure]]:
    """How an average of most of three columns of a line or more and another of its figures stand to each other: the one
    less the other, that as a share of what is taken off, and how many times the other the one is. Any one column, of more
    than EACH_ALONE_MOST the first or the last, against the average of the others ("by how many points does Tess's average
    miss her goal", "by what percentage did Q4 beat the average of the quarters before it") and against that of them all
    ("how far above its half-year average was January"); and the averages of two parts of them against each other
    (_parted), a weekend day's and a weekday's: of two parts of as many columns their totals tell the share, and how many
    times."""
    averaged = lambda held: (f"({_average_words([names[column] for column in held])})", AverageAcross(tuple(held)))     # noqa: E731

    def against(one, other, shared: bool = True) -> Iterable[tuple[str, Measure]]:
        (words, first), (others, second) = one, other
        less = index.difference(first, second)
        yield f"{words} − {others}", less
        if shared:
            yield f"({words} − {others}) ÷ {others}", RowArithmetic(less, OVER, second)
            yield f"{words} ÷ {others}", RowArithmetic(first, OVER, second)
    for column in columns if len(columns) <= EACH_ALONE_MOST else (columns[0], columns[-1]):
        alone, others = (names[column], column), averaged([other for other in columns if other != column])
        yield from against(alone, others)
        yield from against(others, alone)
        yield from against(alone, averaged(columns))
        yield from against(averaged(columns), alone, False)
    for part, rest in _parted(columns):
        if min(len(part), len(rest)) > 1:
            for one, other in ((part, rest), (rest, part)):
                yield from against(averaged(one), averaged(other), len(part) != len(rest))


def _rated(index: TableIndex, columns: Sequence[Col], names: Mapping[Col, str]) -> Iterable[tuple[str, Measure]]:
    """The shares of a line's figure by a rate it holds, the figure less them and with them: of one column, of two
    multiplied, of several added up, and of two multiplied with a fourth added or taken off ("the order with its discount
    and the shipping"). A rate is a column written in percent, or where none of those read (``names``) is any that can be one; beside three others only
    one that says so by its figures, a fraction each. Over 100 of so many in a hundred, as it is of a fraction."""
    written = [column for column in names if _in_percents(index, column)]
    for rate in columns:
        if rate not in written if written else rate.position not in index.rate_columns:
            continue
        scale, rest = index.share_scale(rate.position), [column for column in columns if column != rate]
        if scale not in (1, 100) or len(rest) > 2 and not (written or scale == 1):
            continue
        percent, share = scale == 100, f"{names[rate]} ÷ 100" if scale == 100 else names[rate]
        if percent:
            of, words = _added(rest), names[rest[0]] if len(rest) == 1 else f"({_sum_words([names[column] for column in rest])})"
            yield f"{words} × {share}", PercentOf(of, rate)
            yield f"{words} − {words} × {share}", RowArithmetic(of, MINUS, PercentOf(of, rate))
            yield f"{words} + {words} × {share}", RowArithmetic(of, PLUS, PercentOf(of, rate))
        elif len(rest) == 1:
            yield f"{names[rest[0]]} − {names[rest[0]]} × {share}", LineAmount(AMOUNT_LESS, rest[0], share=rate)
            yield f"{names[rest[0]]} + {names[rest[0]]} × {share}", LineAmount(AMOUNT_PLUS, rest[0], share=rate)
        for held in combinations(rest, 2) if len(rest) in (2, 3) else ():
            one, price = held
            gross, beside = f"({names[one]} × {names[price]})", [column for column in rest if column not in held]
            part = f"({names[one]} × {names[price]} × {share})"
            less, plus = (LineAmount(amount, price, one, rate, percent) for amount in (AMOUNT_LESS, AMOUNT_PLUS))
            if not beside:
                yield part[1:-1] if percent else " × ".join(names[column] for column in columns), LineAmount(AMOUNT_SHARE, price, one, rate, percent)
                yield f"{gross} − {part}", less
                yield f"{gross} + {part}", plus
            for other in beside:
                for sign, op in (("+", PLUS), ("−", MINUS)):
                    yield f"{gross} − {part} {sign} {names[other]}", RowArithmetic(less, op, other)
                    yield f"{gross} + {part} {sign} {names[other]}", RowArithmetic(plus, op, other)


def _formulas(index: TableIndex, columns: Sequence[Col], names: Mapping[Col, str], partial: Collection[tuple[str, str]]) -> Iterable[tuple[str, Measure]]:
    """What a line's figure can be over every one of these columns, two or more, each in letters as a person writes it,
    with the measure it is: all of them added up, their average, one part of them less the rest (_parted), each as a share of them all,
    the formulas of so many figures (_FORMULAS) and those of most of them added up beside one or two others
    (_FORMULAS_OF_A_SUM), the shares by a rate (_rated), and how an average of most of them and another figure stand to
    each other (_averages_apart). Two columns of which some line holds only one (``partial``,
    the one it holds and the other, by their names) differ by two figures: of the lines that hold both, or with a blank
    counted 0 as every sum of two cells counts it (language.RowArithmetic). And how far apart two are, whichever is the higher, of the lines that hold both: with the
    differences alone offered, "the average winning margin in games decided by at least 2 goals" was none of them at 0.85,
    and of 147 questions over ten made-up workbooks the 18 that ask for a gap either way ("within 5 of their quota") were
    given none of them (11) or one of the two differences (7). Each is this one now, at 0.48 to 0.97, and of the 129 others
    three moved, two from none to the difference they mean (2026-12-27)."""
    said = lambda held: _sum_words([names[column] for column in held])     # noqa: E731
    pair = len(columns) == 2
    yield said(columns), RowArithmetic(*columns[:1], PLUS, *columns[1:]) if pair else Across(tuple(columns))
    yield _average_words([names[column] for column in columns]), AverageAcross(tuple(columns))
    versions = lambda words, blank, both, nothing: ((f"{words}, on the rows that hold both", both), (f"{words}, a blank {blank} counted as 0", nothing))     # noqa: E731
    for one, other in permutations(columns) if pair else ():
        words, less = f"{names[one]} − {names[other]}", RowArithmetic(one, MINUS, other)
        yield from versions(words, "cell", index.difference(one, other), less) if (names[one], names[other]) in partial or (names[other], names[one]) in partial else ((words, less),)
    for part, rest in () if pair else _parted(columns):
        for one, other in ((part, rest), (rest, part)):
            off = f"({said(other)})" if len(other) > 1 and len(columns) > WORKED_COLUMNS_MOST else " − ".join(names[column] for column in other)
            yield f"{said(one)} − {off}", RowArithmetic(_added(one), MINUS, _added(other))
    seen: set = set()

    def over(formulas, letters: str, figures: Sequence[Measure], words: Sequence[str], fixed: int = 0) -> Iterable[tuple[str, Measure]]:
        for text, steps in formulas:
            whole = steps[1] if steps[0] == OVER and isinstance(steps[1], tuple) and _two_differences(steps[1]) else steps     # by what share one difference passes another
            apart = _two_differences(whole)
            paired = apart or steps[0] == MINUS and all(isinstance(side, tuple) and side[0] == OVER for side in steps[1:])
            for order in permutations(range(fixed, len(figures))):
                if paired and not _run_alike(order):
                    continue
                held = dict(zip(letters, (*range(fixed), *order)))
                measure = _worked_over(steps, {letter: figures[at] for letter, at in held.items()}, index)
                told = re.sub(r"[a-fst]", lambda letter: words[held[letter[0]]], text)     # noqa: B023
                if measure is None or (own := told if apart else _alike(measure)) in seen:     # last year's profit off this year's, or how much more the price rose than the cost: one figure, asked for in either's words
                    continue
                seen.add(own)
                less = measure.left if isinstance(measure, RowArithmetic) and measure.op == TIMES else None
                if isinstance(less, RowArithmetic) and less.op == MINUS and len(columns) == 3:     # what each unit leaves times the units, which the amount call names too
                    amount = LineAmount(AMOUNT_PROFIT, less.left, measure.right, cost=less.right)
                    yield from versions(told, names[less.right], measure, amount) if (names[less.left], names[less.right]) in partial else ((told, amount),)
                    continue
                yield told, measure
    yield from over(_FORMULAS.get(len(columns), ()), "abcdef", columns, [names[column] for column in columns])
    if len(columns) <= WRITTEN_OUT_MOST:
        yield from ((f"{names[one]} ÷ ({said(columns)})", RowArithmetic(one, OVER, Across(tuple(columns)))) for one in columns)
    for part, others in _beside_a_sum(columns) if len(columns) > 2 else ():
        yield from over(_FORMULAS_OF_A_SUM[len(others)], "sab", (_added(part), *others), [said(part), *(names[column] for column in others)], fixed=1)
    for part, rest in _parted(columns):
        if len(rest) > 1:
            for one, other in ((part, rest), (rest, part)):
                yield from over(_FORMULAS_OF_TWO_SUMS, "st", (_added(one), _added(other)), (said(one), said(other)), fixed=2)
                yield f"({said(one)}) ÷ ({said(columns)})", RowArithmetic(_added(one), OVER, Across(tuple(columns)))
    yield from _rated(index, columns, names)
    if not pair:
        yield from _averages_apart(index, columns, names)
    if pair:
        yield f"|{said(columns[:1])} − {said(columns[1:])}|, how far apart the two are, whichever is the higher", Size(index.difference(*columns))


def _run_alike(order: Sequence[int]) -> bool:
    """Whether two pairs of a line's columns stand alike in the sheet: side by side, or one pair's columns each before or
    after the other's, and each pair's own in one order."""
    a, b, c, d = order
    return (a < b) == (c < d) and (a < c) == (b < d)


@dataclass(frozen=True)
class WorkedColumns:
    """The number columns of one table the worked call reads as those a line's figure is worked out from, in the sheet's
    order: each with its name, and how likely it is one."""
    table: CatalogTable
    names: dict[Col, str]
    read: dict[Col, float]

    @property
    def likeliest(self) -> tuple[Col, ...]:
        kept = sorted(self.read, key=lambda column: (-self.read[column], column.position))[:WORKED_COLUMNS_MOST]
        return tuple(column for column in self.names if column in kept)

    @property
    def sure(self) -> tuple[Col, ...]:
        return tuple(column for column in self.names if self.read[column] >= WORKED_SURE)

    def without(self, column: Col) -> "WorkedColumns":
        return replace(self, names={held: name for held, name in self.names.items() if held != column}, read={held: share for held, share in self.read.items() if held != column})

    @property
    def wholes(self) -> tuple[tuple[Col, ...], ...]:
        """All of them, and those read surely alone where some are not, the likelier first."""
        doubted = [share for share in self.read.values() if share < WORKED_SURE]
        both = (tuple(self.names), self.sure)
        return tuple(dict.fromkeys(held for held in (both if math.prod(doubted) >= math.prod(1 - share for share in doubted) else both[::-1]) if len(held) > 2))


def _worked_from(question: str, catalog: Catalog, fields: Mapping[str, Mapping[str, float]], columns: Mapping[str, Sequence[tuple[str, int]]]) -> tuple[dict, list[WorkedColumns]]:
    """What the worked call (``fields``, each of whose questions is of ``columns``) reads, two columns of a table or more: the
    STATE of the questions over them, one for both (formula_record, stands_record), and each table's."""
    held: dict[str, dict[int, float]] = {}
    for name, of in columns.items():
        read = (fields.get(name) or {}).get("y", 0.0)
        for table, position in of if read >= WORKED_COLUMN else ():
            held.setdefault(table, {})[position] = read
    worked = [WorkedColumns(table := catalog.table(table_id), {Col(table_id, at): table.columns[at].name[:OPTION_CHARS] for at in sorted(read)}, {Col(table_id, at): share for at, share in read.items()})
              for table_id, read in held.items() if len(read) > 1]
    shown: dict[str, list[str]] = {}
    for of in worked:
        for column, name in of.names.items():
            shown.setdefault(name, _shown_with(of.table, column.position))
    return {"question": question, "columns": [{"column": name, "examples": cells} for name, cells in shown.items()]}, worked


def _made_over(worked: Iterable[WorkedColumns], made: Callable[[TableIndex, WorkedColumns, tuple[Col, ...]], Iterable[tuple[str, object]]]) -> list[dict[str, list]]:
    """What ``made`` makes of the columns the worked call reads of each table, two to four of the likeliest or all of more, by
    the words of each, in parts of as many as a question may hold: first those over the likeliest columns, that is over each
    column as likely as it is read and without each as likely as it is not. One read surely may still be no part of the figure ("how
    much does Cy still owe" read the interest rate too), so of more than four such none that leaves out two is offered:
    over a column a day, "who worked more than 40 hours this week" was given the sum of four days (2026-12-27)."""
    held: dict[str, list] = {}
    likely: dict[str, float] = {}
    for of in worked:
        index, few = index_of(of.table), of.likeliest
        sets = [columns for many in range(2, len(few) + 1) for columns in combinations(few, many)]
        for columns in (*sets, *(whole for whole in of.wholes if len(whole) > len(few))):
            left = [column for column in of.names if column not in columns]
            if index.one_money(tuple(column.position for column in columns)) or len(of.sure) > WORKED_COLUMNS_MOST and len(set(of.sure).difference(columns)) > 1:
                continue
            read = round(sum(_log(of.read[column]) for column in columns) + sum(_log(1 - of.read[column]) for column in left), SCORE_DIGITS)
            for words, one in made(index, of, columns):
                likely[words] = max(likely.get(words, -math.inf), read)
                if one not in held.setdefault(words, []):
                    held[words].append(one)
    ranked = sorted(held, key=lambda words: -likely[words])
    parts = [set(ranked[at:at + SAID_OPTIONS_MOST]) for at in range(0, len(ranked), SAID_OPTIONS_MOST)]
    return [{words: ones for words, ones in held.items() if words in part} for part in parts]


def _held_in_part(worked: Iterable[WorkedColumns]) -> set[tuple[str, str]]:
    """The pairs of columns, by their names, that some line of a table holds both of and some line the first alone."""
    return {(of.names[one], of.names[other]) for of in worked for index in (index_of(of.table),) for one, other in permutations(of.likeliest, 2)
            if index.sides(one, other) is not None and index.measured(one) & ~index.measured(other)}


def _formula_questions(question: str, catalog: Catalog, fields: Mapping[str, Mapping[str, float]], columns: Mapping[str, Sequence[tuple[str, int]]]) -> tuple[dict, list[tuple[dict, dict[str, list]]]]:
    """What the figure is over the columns of each table it is worked out from (_formulas, _made_over): the STATE, and each
    question it takes to offer them all, the likeliest formulas first, with {option: the measures it is}."""
    state, worked = _worked_from(question, catalog, fields, columns)
    partial = _held_in_part(worked)
    asked = []
    for offered in _made_over(worked, lambda index, of, held: _formulas(index, held, of.names, partial)):
        options = {f"f{at:03d}": words for at, words in enumerate(offered)}
        asked.append(({"instructions": WORKED_FORMULA_QUESTION, "criteria": {**options, NONE: "none of these"}}, dict(zip(options, offered.values()))))
    return state, asked


def formula_record(question: str, catalog: Catalog, fields: Mapping[str, Mapping[str, float]], columns: Mapping[str, Sequence[tuple[str, int]]]) -> tuple[dict, dict, dict[str, list]]:
    """The call after the worked call (``fields``, each of whose questions is of ``columns``): (STATE, questions, {option:
    the measures it is}), which of the likeliest formulas over those columns the figure is, as many as a question may hold.
    Tables whose columns are the same are asked of once."""
    state, asked = _formula_questions(question, catalog, fields, columns)
    return (state, {"formula": asked[0][0]}, asked[0][1]) if asked else ({}, {}, {})


def other_formulas_record(question: str, catalog: Catalog, fields: Mapping[str, Mapping[str, float]], columns: Mapping[str, Sequence[tuple[str, int]]]) -> tuple[dict, dict, dict[str, dict[str, list]]]:
    """The call after the formula call (formula_record, of the same arguments) where none of those it offers is the figure, of
    the formulas its question had no room for: (STATE, questions, {question: {option: the measures it is}}), nothing asked
    where it held them all. Four columns read surely make 726, of which those of all four stand first: "what were the
    average takings on trips with fewer than 12 people on board" read the adults, the children, the infants and the
    takings, was never offered the first three together, and was given none at 0.88 (made-up trips, 2026-12-28)."""
    state, asked = _formula_questions(question, catalog, fields, columns)
    left = {f"formula_{at}": one for at, one in enumerate(asked) if at}
    return (state, {name: said for name, (said, _formulas_of) in left.items()}, {name: formulas for name, (_said, formulas) in left.items()}) if left else ({}, {}, {})


def _held_against(index: TableIndex, words: str, measure: Measure, column: Col) -> Iterable[tuple[str, RowArithmetic]]:
    """A figure of a line held against a column of it, in its words: the one less the other, of the lines that hold both. One
    figure over another is held against a column written in percent in so many hundredths, a margin of 0.4 above a target
    of 35; where no sign says that such a column (TableIndex.share_scale) is in percent, as it stands too, a part of itself
    aside, which is a share by what it is and held against no column that can hold none."""
    scale, written = index.share_scale(column.position), _in_percents(index, column)
    itself = part_of_itself(measure)
    if itself and scale is None:
        return
    if not (one_over_another(measure) and scale == 100 and (written or itself)):
        yield words, RowArithmetic(measure, MINUS, column, both=True)
    if one_over_another(measure) and scale == 100:
        yield words + ("" if written else " × 100"), RowArithmetic(measure, MINUS, column, (2, 0), both=True)


def _two_alike(index: TableIndex, columns: Sequence[Col], names: Mapping[Col, str]) -> Iterable[tuple[str, Measure, str, Measure]]:
    """Two figures of a line, neither a column as it stands, that every one of these columns is in: each in letters as a
    person writes it, with the measure it is. Of four columns two put together alike (_TWO_ALIKE), of any number each part of
    them added up (_parted), and averaged where that says another thing: the parts are not of as many columns, or a line
    has a blank among them. One less another is of the lines that hold both, where some line holds one alone."""
    said = lambda held: _sum_words([names[column] for column in held])     # noqa: E731
    for (one, first), (other, second) in _TWO_ALIKE if len(columns) == 4 else ():
        for order in permutations(range(4)):
            if 0 not in order[:2] or not (_run_alike(order) if first[0] != TIMES else order[0] < order[1] and order[2] < order[3]):
                continue
            held = dict(zip("abcd", (columns[at] for at in order)))
            told = [re.sub(r"[a-d]", lambda letter: names[held[letter[0]]], text) for text in (one, other)]     # noqa: B023
            left, right = (index.difference(held[steps[1]], held[steps[2]]) if steps[0] == MINUS else _worked_over(steps, held, index) for steps in (first, second))
            yield told[0], left, told[1], right
    for part, rest in _parted(columns):
        if len(rest) > 1:
            yield said(part), _added(part), said(rest), _added(rest)
            if len(part) > 1 and (len(part) != len(rest) or not index.all_filled(columns)):
                yield (_average_words([names[column] for column in part]), AverageAcross(part), _average_words([names[column] for column in rest]), AverageAcross(rest))


def stands_record(question: str, catalog: Catalog, fields: Mapping[str, Mapping[str, float]], columns: Mapping[str, Sequence[tuple[str, int]]]) -> tuple[dict, dict, dict[tuple[tuple[str, str], ...], list[CompareFigure]]]:
    """Asked with formula_record, over the same STATE, where the lines call holds two figures of a line against each other of
    which one is worked out (two_figures_stand): (STATE, questions, {the questions and the options that say it: the
    conditions it is}), how the two stand. "Which shops made a profit above their target" keeps the shops by one thing, the
    revenue less the costs above the target; read a column, an operator and a comparison at a time, it was each two of the three
    against each other (3 of 17 such questions over nine made-up sheets right, 2026-12-27). Where one of the two is a
    column as it stands (_stands_alone), the other is asked for like any figure the other columns make, and how it stands to
    that column beside it; where neither is, the two as one statement."""
    state, worked = _worked_from(question, catalog, fields, columns)
    alone = _stands_alone(fields, columns)
    held = {of.table.id: column for of in worked for column in of.names if column in alone}
    if held:
        name, partial = next(of.names[held[of.table.id]] for of in worked if of.table.id in held), _held_in_part(worked)

        def beside(index: TableIndex, of: WorkedColumns, some: tuple[Col, ...]) -> Iterable[tuple[str, RowArithmetic]]:
            column = held[of.table.id]
            for words, measure in _formulas(index, some, of.names, partial):
                yield from _held_against(index, words, measure, column)
            if some in (tuple(of.names), of.sure):     # and the average of all that are read, itself among them: "sold more in Q4 than their own quarterly average"
                together = {**of.names, column: name}
                every = tuple(sorted((*some, column), key=lambda one: one.position))
                yield from _held_against(index, _average_words([together[one] for one in every]), AverageAcross(every), column)

        offered = next(iter(_made_over((of.without(held[of.table.id]) for of in worked if of.table.id in held), beside)), {})
        figures, ways = ({f"{key}{at:03d}": one for at, one in enumerate(ones)} for key, ones in (("h", offered), ("w", TWO_STAND_WORDS)))
        return (state, {"held": {"instructions": HELD_QUESTION.format(header=name), "criteria": {**figures, NONE: "none of these"}},
                        "stands": {"instructions": HELD_STANDS_QUESTION.format(header=name), "criteria": {**{key: f'it {TWO_STAND_WORDS[op]} "{name}"' for key, op in ways.items()}, NONE: "the question does not say"}}},
                {(("held", figure), ("stands", way)): [CompareFigure(difference, op, 0.0) for difference in offered[words]]
                 for figure, words in figures.items() for way, op in ways.items()}) if offered else ({}, {}, {})
    two: dict[str, list[CompareFigure]] = {}
    for of in worked:
        index = index_of(of.table)
        for some in of.wholes if not index.one_money(tuple(column.position for column in of.names)) else ():
            for left_words, left, right_words, right in _two_alike(index, some, of.names):
                for op, words in TWO_STAND_WORDS.items():
                    condition = CompareFigure(RowArithmetic(left, MINUS, right, both=True), op, 0.0)
                    if condition not in two.setdefault(f"{left_words} {words} {right_words}", []):
                        two[f"{left_words} {words} {right_words}"].append(condition)
    options = {f"h{at:03d}": words for at, words in enumerate(itertools.islice(two, SAID_OPTIONS_MOST))}
    return (state, {"stands": {"instructions": TWO_STAND_QUESTION, "criteria": {**options, NONE: "none of these"}}}, {(("stands", option),): two[words] for option, words in options.items()}) if two else ({}, {}, {})


def _one_condition(condition: CompareFigure) -> tuple:
    """What two wordings of how two figures of a line stand share where they are one condition: "a − b is above c" is "b + c
    is below a"."""
    terms, powers = _terms(condition.measure), condition.measure.powers
    turned = terms[min(terms, key=lambda term: [column.position for column in measure_columns(term)])] < 0
    return frozenset((_alike(term), -count if turned else count) for term, count in terms.items()), TURNED.get(condition.op, condition.op) if turned else condition.op, powers


def stands_scores(scores: Mapping[str, float], offered: Mapping[tuple[tuple[str, str], ...], Sequence[CompareFigure]], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The reading with how two figures of a line stand, each way the formula call (``fields``, its answers) holds likelier
    than none on the coordinate that names it whole (names.SLOT_CELLS), at the shares of all the wordings that are that one
    condition and in the likeliest's; and what the reading said against its columns taken back, as worked_scores takes it
    back of a figure's. Which figure it is and how it stands, where they are asked apart, hold together as likely as both
    do. A difference in it is of the lines the formula call reads that difference of, where it reads one (versions_read)."""
    out = dict(scores)
    none = 1 - math.prod(1 - fields[question].get(NONE, 0.0) for question in dict.fromkeys(question for way in offered for question, _option in way))
    ways: dict[tuple, dict[CompareFigure, float]] = {}
    for way, conditions in offered.items():
        share = math.prod(fields[question].get(option, 0.0) for question, option in way)
        for condition in conditions if share > P_FLOOR else ():
            shares = ways.setdefault((condition.column.table, *_one_condition(condition)), {})
            shares[condition] = shares.get(condition, 0.0) + share
    versions = versions_read(scores)
    for shares in ways.values():
        term = _over_none({"stands": sum(shares.values()), NONE: none}, "stands")
        if term <= 0:
            continue
        said = in_versions_read(max(shares, key=shares.get), versions)
        _raise(out, coordinate(SLOT_CELLS, said.stands), term)
        if holds_an_average(said.measure):
            _at_least_nothing(out, coordinate(SLOT_AGGREGATE, AVG))
        for column in dict.fromkeys(measure_columns(said.measure)):
            _at_least_nothing(out, coordinate(SLOT_MEASURE, column.name))
            _at_least_nothing(out, coordinate(SLOT_FILTER, column.name))
    return out


def worked_scores(scores: Mapping[str, float], offered: Mapping[str, Sequence], probabilities: Mapping[str, float]) -> dict[str, float]:
    """The reading with each formula the formula call holds likelier than none, at W * (log p - log p(none)), on the
    coordinate that names it (language.worked_name, or amount_name of a share taken off a price); and what the reading said
    against its columns and its operator taken back: it asked for a column that is what the question asks, and none is."""
    out = dict(scores)
    compares = any(name.startswith(f"{SLOT_COMPARISON}:") and score > 0 for name, score in scores.items())
    ways: dict[tuple, dict[RowArithmetic | PercentOf | Across | AverageAcross | LineAmount | Size, float]] = {}
    for option, measures in offered.items():
        for measure in measures:
            held = ways.setdefault((measure_columns(measure)[0].table, _alike(measure)), {})
            held[measure] = held.get(measure, 0.0) + probabilities.get(option, 0.0)
    for held in ways.values():     # the ways one figure is asked for, a difference's two versions among them: their shares together, on the likeliest's name
        measure = max(held, key=held.get)
        term = _over_none({"figure": sum(held.values()), NONE: probabilities.get(NONE, 0.0)}, "figure")
        if term <= 0:
            continue
        _raise(out, amount_name(measure) if isinstance(measure, LineAmount) else worked_name(measure), term)
        for column in dict.fromkeys(measure_columns(measure)):
            _at_least_nothing(out, coordinate(SLOT_MEASURE, column.name))
            if compares:
                _at_least_nothing(out, coordinate(SLOT_FILTER, column.name))
        if holds_an_average(measure):     # the reading's no to an average was of a figure of the lines
            _at_least_nothing(out, coordinate(SLOT_AGGREGATE, AVG))
        if isinstance(measure, Size):     # how far apart two are: neither is the first
            _raise(out, coordinate(SLOT_ROW_OP, MINUS), term)
        elif isinstance(measure, (Across, AverageAcross)):
            if isinstance(measure, Across):
                _raise(out, coordinate(SLOT_ROW_OP, ACROSS_OP), term)
            _raise(out, coordinate(SLOT_PEERS, measure.columns[0].table, peers_name(tuple(column.position for column in measure.columns))), term)
        elif isinstance(measure, (RowArithmetic, PercentOf)) and not worked_in_steps(measure):
            rated = isinstance(measure, PercentOf) or isinstance(measure.right, PercentOf)
            for op in ((PERCENT_OP,) if rated else ()) + ((measure.op,) if isinstance(measure, RowArithmetic) else ()):
                _raise(out, coordinate(SLOT_ROW_OP, op), term)
            if isinstance(measure, RowArithmetic) and measure.op in (MINUS, OVER):
                _raise(out, coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, measure.left.name)), term)
    return out


def _at_least_nothing(scores: dict[str, float], name: str) -> None:
    """What the reading holds against a coordinate, taken back."""
    if scores.get(name, 0.0) < 0:
        scores[name] = 0.0


def together_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]], named: Mapping[str, Sequence[tuple[str, int]]]) -> dict[str, float]:
    """The reading with the columns of each table the question reads together, those the together call holds likelier than
    not, as peers:<table>=<columns> at the log odds of the least sure of them: three or more, or two where the question
    chooses between columns (two added are row arithmetic's own)."""
    out = dict(scores)
    held: dict[str, list[tuple[int, float]]] = {}
    for field, columns in named.items():
        term = _over_none(fields.get(field) or {}, "y")
        for table, position in columns if term > 0 else ():
            held.setdefault(table, []).append((position, term))
    chooses = scores.get(coordinate(SLOT_ENTITY, ENTITY_PEER), 0.0) > 0
    for table, of in held.items():
        if len(of) >= (2 if chooses else NAMED_PEERS_LEAST):
            _raise(out, coordinate(SLOT_PEERS, table, peers_name(tuple(sorted(position for position, _term in of)))), min(term for _position, term in of))
    return out


def each_column(lines: Mapping[str, Mapping[str, float]]) -> float:
    """How far the lines call reads the question as asking a figure of each of several items that no column names: they may
    be the sheet's columns ("the average score in each subject", a subject a column). 0 where it does not."""
    by, items = lines.get("each_by") or {}, lines.get("each_item") or {}
    if not items or any(held > by.get(NONE, 0.0) for option, held in by.items() if option != NONE):
        return 0.0
    return max(_over_none(items, "ea"), 0.0)


def several_record(question: str, catalog: Catalog, several: Mapping[str, float], each: float) -> tuple[dict, dict, dict[str, list[tuple[str, int]]]]:
    """The call after the sorted and the lines calls, where the question asks for several figures side by side (``several``,
    the sorted call's answer) or for one of each of the sheet's columns (``each``: each_column): (STATE, questions,
    {question: the columns it is of}), which figures it asks for of each column, and whether how many lines there are is
    one of them. Of each column alone where only that is read."""
    together = several.get("q00", 0.0) > several.get(NONE, 1.0)
    if not together and each <= 0:
        return {}, {}, {}
    asked: list[tuple[int, str, dict, list[tuple[str, int]]]] = []
    for table, position, of in _asked_once((table, tuple(position for position in range(len(table.columns)) if table.columns[position].name)) for table in catalog.tables):
        index, header = index_of(table), table.columns[position].name[:OPTION_CHARS]
        if position in index.date_columns:
            asked.append((1, header, OF_SEVERAL_DAYS, of))
        elif position in index.number_columns:
            rate = index.quotients.get(position)
            asked.append((0, header, OF_SEVERAL_NUMBERS if rate is None else {"over": _rate_words(rate, table), **OF_SEVERAL_NUMBERS}, of))
        elif together:
            asked.append((2, header, _DIFFERENT, of))
    asked = sorted(asked, key=lambda held: held[0])[:SEVERAL_MOST]
    if not any(kind == 0 for kind, *_rest in asked) and len(asked) < 2:
        return {}, {}, {}
    questions = {f"of_{at:02d}": {"instructions": OF_SEVERAL_QUESTION.format(header=header), "criteria": {**options, NONE: "nothing of this column"}} for at, (_kind, header, options, _of) in enumerate(asked)}
    questions["rows"] = {"instructions": SEVERAL_ROWS_QUESTION, "criteria": {"y": "yes", NONE: "no"}}
    return {"question": question, "columns": [header for _kind, header, _options, _of in asked]}, questions, {f"of_{at:02d}": of for at, (_kind, _header, _options, of) in enumerate(asked)}


def _rate_words(rate: RowArithmetic, table: CatalogTable) -> str:
    """A quotient column's figure over several lines, of the two columns by their headers (OF_SEVERAL_RATE)."""
    header = lambda column: table.columns[column.position].name[:OPTION_CHARS]     # noqa: E731
    one = f'"{header(rate.left)}"' if isinstance(rate.left, Col) else f'"{header(rate.left.left)}" less "{header(rate.left.right)}"'
    return OF_SEVERAL_RATE.format(header=header(rate.held), one=one, other=f'"{header(rate.right)}"')


def _asked_of(read: Mapping[str, float]) -> dict[str, tuple[float, float]]:
    """Of the figures one question offers, how likely each is asked for, and its log odds against none. Of several that all
    are, the reader splits its probability evenly (0.49 the lowest, 0.49 the highest), so they are the set whose even split
    is nearest to what it says, and each is as likely as that many of its shares."""
    held = sorted(((probability, option) for option, probability in read.items() if option != NONE), key=lambda one: (-one[0], one[1]))
    none = read.get(NONE, 0.0)
    apart = lambda many: none * none + sum((probability - (1 / many if at < many else 0.0)) ** 2 for at, (probability, _option) in enumerate(held))     # noqa: E731
    many = min(range(1, len(held) + 1), key=lambda one: (apart(one), one), default=1)
    if (1 - none) ** 2 + sum(probability * probability for probability, _option in held) <= apart(many):
        many = 1
    out = {}
    for probability, option in held:
        asked = min(probability * many, 1 - P_FLOOR)
        out[option] = (asked, round(W * (_log(asked) - _log(none)), SCORE_DIGITS))
    return out


def several_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]], named: Mapping[str, Sequence[tuple[str, int]]], each: float, catalog: Catalog) -> dict[str, float]:
    """The reading with the figures of each table the several call reads as asked for side by side, two or more, as
    of_several:<table>=<figures> (language.figures_name): the likeliest set at the log odds of its least sure figure, and the
    sets that differ from it by one figure it is not sure of, each behind it by that figure's own odds. A column that names
    each line once counts the lines, whichever of the two is read ("how many employees", a name a line), and so does one that
    numbers them, however its numbers are counted ("how many trips were cancelled, and how much fare did they add up to" over
    trips 7001 to 7064 was the fare alone); where another column's numbers are counted by what the question says of them no
    line is counted beside them. ``each``: how far a figure of each column is asked (each_column)."""
    out = dict(scores)
    _raise(out, coordinate(SLOT_SEVERAL, SEVERAL_EACH), each)
    rows = _asked_of(fields.get("rows") or {}).get("y", (0.0, 0.0))
    held: dict[str, dict[tuple[str, int | None], tuple[float, float]]] = {}
    for field, columns in named.items():
        said = dict(fields.get(field) or {})
        if said.get("over", 0.0) > 0 and said.get("avg", 0.0) > 0:     # the average rate is the one or the other, never both
            less, more = sorted(("avg", "over"), key=lambda option: (said[option], option))
            said[more] += said.pop(less)
        for option, read in _asked_of(said).items():
            for table, position in columns:
                if option != "over" or position in index_of(catalog.table(table)).quotients:
                    held.setdefault(table, {})[OF_SEVERAL_READ[option], position] = read
    for table_id, of in held.items():
        table = catalog.table(table_id)
        index = index_of(table)
        lines = [rows, *(of.pop(figure) for figure in [*of] if figure[0] == COUNT_DISTINCT and index.groups_of_one(figure[1], table.data_mask)
                         or figure[0] == COUNT and figure[1] in index.running_columns)]
        if not any(function == COUNT and read[0] > 0.5 for (function, _position), read in of.items()):
            of[COUNT, None] = max(lines)
        chosen = {figure for figure, (asked, _term) in of.items() if asked > 0.5}
        if not chosen:
            continue
        base = min(of[figure][1] for figure in chosen)
        turned = sorted((round(W * abs(_log(asked) - _log(1 - asked)), SCORE_DIGITS), figures_name([figure]), figure) for figure, (asked, _term) in of.items())
        for cost, figures in [(0.0, chosen), *((cost, chosen ^ {figure}) for cost, _name, figure in turned)][:SEVERAL_SETS_MOST]:
            if len(figures) >= 2:
                _raise(out, coordinate(SLOT_OF_SEVERAL, table_id, figures_name(figures)), base - cost)
    return out


def says_denied(fields: Mapping[str, Mapping[str, float]]) -> bool:
    """Whether the sorted call reads the question as asking by a denial, likelier than not."""
    held = fields.get("denied") or {}
    return held.get("q00", 0.0) > held.get(NONE, 1.0)


YES_QUESTION = (
    "Which of these does Yes say, answering the question? A question that opens with a denial asks whether the thing is so: Yes to \"Isn't "
    "there a later train?\" says that there is one, and Yes to \"Didn't Ann win more often than Bo?\" that Ann won more often. A question "
    "that asks after the denial itself is answered Yes where it holds: Yes to \"Are there no later trains?\" and to \"Does nobody leave "
    "later?\" says that there is none.")


def yes_record(question: str, lines: Sequence[str]) -> tuple[dict, dict]:
    """The yes call, after the choice: what a Yes to the question says, of the check served (the first of ``lines``, the
    read-as line of each) and of what may be so of its figures instead (language.other_ways). Two readings that answer
    Yes and No by turns differ in nothing else, so the choice cannot tell them apart (decoder._one_of_each_twin), and
    the reading's own word for it, any or none, above or below, follows the question's: only where that word may be the
    question's denial is it asked (engine/program/answer.py _as_yes_says)."""
    return {"question": question}, {"yes_says": {"instructions": YES_QUESTION, "criteria": {
        **dict(zip(TWINS, told_apart([line.removeprefix("whether ") for line in lines]))), NONE: "none of these"}}}


def yes_said(fields: Mapping[str, Mapping[str, float]], ways: int) -> list[float]:
    """The yes call's probability of each of the ``ways`` it was asked of, in their order; nothing where none of them is
    the likeliest."""
    said = fields["yes_says"]
    held = [said.get(option, 0.0) for option in TWINS[:ways]]
    return held if max(held) > said.get(NONE, 0.0) else []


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


def kinds_record(question: str, catalog: Catalog, by_cell: bool = False) -> tuple[dict, dict]:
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
    or which of its columns holds the most blank cells. Of a sheet laid out by its cells (``by_cell``), where a thing
    stands on a line for each heading, whether it asks for those that stand with every one of them or with each it names."""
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
    if by_cell:
        questions["stands_with"] = {"instructions": STANDS_QUESTION, "criteria": {**STANDS_OPTIONS, NONE: "neither"}}
    return {"question": question}, questions


def one_over_groups(fields: Mapping[str, Mapping[str, float]], lines: Mapping[str, Mapping[str, float]]) -> Mapping[str, Mapping[str, float]]:
    """The kinds call's answers without the one average over the groups (PER_QUESTION) where the lines call reads that the
    question asks a figure of each item (EACH_ITEM_QUESTION): it is asked for the average within each group, over all of
    them, or over the groups' own totals, and one question asks for one of the three. "Average minutes per doctor", of Ray's
    20 and 15 and Sue's 35, asks 17.5 and 35: it was answered 35, the average of the two doctors' totals, likely correct
    (2026-12-28), where the lines call held each doctor's own figure at 0.94 and the kinds call one over their totals at
    0.92. Of 30 made-up questions the lines call holds each group's own at 0.82 or more where that is asked, and at 0.05 or
    less where one figure over them is ("the average total spend per customer", "how many visits does a doctor have on
    average")."""
    items = lines.get("each_item") or {}
    if "group_average" not in fields or items.get("ea", 0.0) <= items.get(NONE, 0.0):
        return fields
    return {field: held for field, held in fields.items() if field != "group_average"}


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
    A question about the sheet itself joins as sheet:<columns or blanks>. And listed:<one or several>, the lines told
    apart by how many items a cell lists, which the lists call reads beside the kinds call (lists_record); and
    sorted:<which end first>, the whole of a list in order, which the sorted call reads (sorted_record).
    And beside them that a ranking of several lines or groups answers with a list, whatever its cells hold: several_kept:list,
    how much likelier the reading holds a list than any one thing. A ranking's answer is typed by its cells, so the five
    newest logs, a column of names, stood ten points under every listing of the same cells (answer type list 0.98)."""
    out = dict(scores)
    if any(field in fields for field, _slot, _read in KINDS):
        listed, one = scores.get(coordinate(SLOT_ANSWER_TYPE, A_LIST), 0.0), max(scores.get(coordinate(SLOT_ANSWER_TYPE, kind), 0.0) for kind in (A_NAME, A_NUMBER, A_DATE))
        if listed > one:
            out[coordinate(SLOT_SEVERAL_KEPT, A_LIST)] = round(listed - one, SCORE_DIGITS)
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


# --------------------------------------------------------------------------------------------------- the clock call
# What a question says of times, asked of a workbook that holds some: the unit it asks a length of time in, what each
# number it states says as one, and a part of the day it names with no hour. "On 20 February how many minutes were worked"
# asks 235 of a cell that writes 3:55, "over 90 minutes" is 1.5 of a column that writes hours, "who left after 5" 17:00,
# and "how many of the missed ones were morning appointments" states no hour the kinds call could read (the generated
# sweep over uploaded files, 2026-12-25: none of 11 such questions right).
# And what it says of the calendar, asked of a workbook that holds days: the halves and quarters of a year it names, and
# a run of months it names in any other words. The reading and the written calls ask for a run by its first and last month, and
# "in the second half of 2012" counted 23 of 13, "in the second half of the year" 1 of 6, "from the start of June 1794 to
# the end of that year" every June (21 of 25), and "in Q3" of a list of one year every line (the generated sweep, 2026-12-25).
YEAR_PART, STRETCH_FIRST, STRETCH_LAST = "year_part", "stretch_first", "stretch_last"
YEAR_PART_QUESTION = ("Which halves or quarters of a year does the question name, in any words (the second half of the year, H1, the third quarter, Q4 against Q1), to keep rows by "
                      "or to set one against another? Choose each it names. none if it names none: a month, months it names one by one, a day, a whole year, every quarter one "
                      "after another, or half of something else (of a match, of the rows, of an amount).")
YEAR_PARTS = {"h1": ("the first half", 1, 6), "h2": ("the second half", 7, 12), "q1": ("the first quarter", 1, 3), "q2": ("the second quarter", 4, 6),
              "q3": ("the third quarter", 7, 9), "q4": ("the last quarter", 10, 12)}
STRETCH_QUESTION = ("Does the question keep rows by several months in a row of a year, in any words: up to the end of the year (from June to the end of that year), so many months "
                    "(the first four months, the last two months of the year), a half, a quarter, a season, or from one month through another? Choose the month they {end} with. "
                    "none if it names a single month or a day, whole years, only the time before or after one date, or no such stretch.")
STRETCH_YEARS_MOST = 3      # the years the question states whose months are offered, the first
# A sheet may keep a year of its own, whose months begin elsewhere than in January: "sales in the first quarter" of a sheet
# "FY2025 sales (April 2025 to March 2026)" was January to March, 295 for 335 (a made-up sheet, 2026-12-25). Its halves
# and quarters are offered beside the calendar's, and the state shows the sheet's days and titles.
OWN_YEAR_PART = "{text} of the sheet's own year, {first} to {last}"
CALENDAR_PART = "{text} of the calendar year"
OWN_YEAR_ASKED = (" Where STATE's sheet keeps a year of its own, begun in another month than January (a fiscal, school or season year), a half or a quarter is one of "
                  "that year unless the question says the calendar's.")
OWN_YEAR_LEAST = 11         # the months a sheet's days run over at the least for them to show a year of its own
# A stretch of a sheet's columns that a question names in words: "who sold the most in the first quarter" of a sheet with a
# column a month was answered with the total of all six months (the Fable review, 2026-12-25). The measure question asks
# which one column a figure is in and says none; the two ends of the stretch are one closed choice each over the headers.
COLUMNS_FIRST, COLUMNS_LAST = "columns_first", "columns_last"
COLUMNS_QUESTION = ("STATE's sheet has these columns next to one another. Does the question take several of them together as one stretch it names: the first quarter or half of the "
                    "year over months, from March to May, the last three, since 2019, the weekend? Choose the column that stretch {end} with. none if it names one column, names "
                    "each of its columns, takes all of them, asks which column, or asks nothing of them.")
COLUMNS_LEAST = 4           # the columns next to one another that hold a stretch at the least
COLUMNS_MOST = 60           # the columns offered
DAY_PART = "day_part"
CLOCK_NUMBERS = 4        # the numbers asked of, as the question writes them
CLOCK_COLUMNS = 8        # the columns of times shown
TIME_UNIT_QUESTION = ("Does the question ask for a length of time as a number of one unit it names: how many hours, how many minutes, a total or an average in hours? Choose the "
                      "unit. none if it names no unit for its answer (how long did it take, the average length, the longest shift), names one only to keep rows (shifts of over 8 "
                      "hours), or asks for something else: a count of rows, a time of day, a date, a name, money.")
TIME_UNIT_OPTIONS = {"u00": "a number of hours", "u01": "a number of minutes", "u02": "a number of seconds", "u03": "a number of days"}
TIME_UNIT_OF = {"u00": "hours", "u01": "minutes", "u02": "seconds", "u03": "days", "u04": "weeks", "u05": "months", "u06": "years"}
DAY_UNIT_OPTIONS = {"u03": "a number of days", "u04": "a number of weeks", "u05": "a number of months", "u06": "a number of years"}     # of a workbook that holds days
# How long lies between two dates: of one row, which the kinds call reads only of two columns of days and for a figure or a bound
# alone, or of two. "How many years old was the Woodrow Wilson Bridge when it was listed" (Built 1925, Listed 1988-11-16)
# was answered 1893, "how many days after the Michigan race is the one at Bristol" with the two races' miles, 1.0 for 4
# (the generated sweep over WikiTableQuestions' training tables, 2026-12-25), and "which order took the longest to
# arrive" with the latest order.
ROW_LENGTH, ROWS_APART = "row_length", "rows_apart"
ROW_LENGTH_QUESTION = ("Does the question turn on how long it was, on one and the same row, from one of its dates or years to another: how many days an order took to arrive, how old "
                       "a building was when it was listed, how long each member stayed? Choose what it asks of those lengths. none if it asks only when something was, keeps or "
                       "ranks rows by one date alone, asks how long lies between the dates of two different rows or from the first date of all to the last, or asks for no length of time.")
ROW_LENGTH_OPTIONS = {"l00": "the length itself: of a row it names, or the average, the longest, the shortest or the total of the rows' lengths",
                      "l01": "the rows it keeps or counts by their length, held against a number it states", "l02": "which row or which group has the longest or the shortest, or each group's own length"}
ROW_LENGTH_OF = {"l00": APART_FIGURE, "l01": APART_LINES, "l02": APART_RANKED}
ROWS_APART_QUESTION = ("Does the question ask how long lies between the dates of two different rows it names: how many days, weeks, months or years one thing came before or after another "
                       "(how many days after the Leeds match is the one in York, how long between the Smith and the Jones inspections)? none if it asks for the time between two dates of "
                       "one row, from the first date of all rows to the last, or for no time between two dates.")
ROWS_APART_OPTIONS = {"y00": "the time from one named row's date to another's"}
ROWS_APART_OF = {"y00": APART_ROWS}
# Whether two dates with a time beside each are held against each other by the day: "how many jobs ended on a later day than
# they started" was 2 for 1, a job of 8 hours counted, and "which job ended before it started" is by the hour (made-up jobs, 2026-12-26).
HELD_DAYS = "held_days"
HELD_DAYS_QUESTION = ("Rows of this workbook hold two dates, each with a time of day beside it. Does the question hold two such dates against each other, and does the hour "
                      "count? days = only the day counts, whatever the hour (on a later day than, the next day, the same day, a day early). moments = the hour counts too "
                      "(before, after, earlier or later than). none if it holds no two dates of a row against each other.")
HELD_DAYS_OPTIONS = {"days": "by the day alone", "moments": "by the day and the hour"}
# A thing with several dated rows is taken by the first or by the last of them: "which customers placed their first order in
# 2025" listed every customer with an order in 2025, "who is our newest customer" the one of the latest order, "who hasn't
# ordered for the longest time" the one of the earliest (a made-up order book, 2026-12-26)
OWN_DAY = "own_day"
OWN_DAY_QUESTION = ("Rows of this workbook hold a date, and one customer, person or thing may stand on several of them. Does the question take each of these things by the first or by "
                    "the last date it has: who is new or began when, who was last seen when, who has not been back since a day? first = by the first date each has. last = by the last date "
                    "each has. none if it takes the rows by their own dates (what happened in a month, the latest row of all), or asks for no date of anyone.")
OWN_DAY_OPTIONS = {OWN_FIRST: "each thing's first date", OWN_LAST: "each thing's last date"}
KINDS_CLOCK = frozenset({DAY_PART, ROW_LENGTH, ROWS_APART, HELD_DAYS, OWN_DAY})     # what the clock call reads for the kinds list alone: its forms are that list's
TIMED = "timed:"         # what a stated number says, beside its text: timed:90 (clock_fields)
TIMED_QUESTION = "The question writes {number}. What does {number} say there, of the times the columns in STATE hold?"
TIMED_NOTHING = "no time: how many are asked for, a day, a month or a year, an amount, a part of a name, or anything else"
APART_NUMBER_QUESTION = "The question writes {number}. Is that a length of time there, how long lies between two dates (took more than 14 days, over 90 years old), and in which unit?"
# A time whose number is a word was asked neither its unit nor its number: of projects "longer than two months" was held
# as above 2 days, of a set of songs "longer than three quarters of an hour" as above 0.75 seconds, and "longer than a
# year" as nothing, the reading call offering no number for "a" and none past twenty (made-up sheets, 2026-12-25). A time
# of day with no half of the day named ("start at eleven") is left to the column.
TIMED_WORD, WORD_NUMBER = "timed_word", "word_number"
TIMED_WORD_QUESTION = ("Does the question state a length of time (more than two hours, under a minute, half an hour, within six months, over a year) or a time of day (after nine in the "
                       "morning) whose number is written as a word, not in digits? In which unit? none if every length or time it states is in digits (4 minutes, 9:30), or it states none.")
TIMED_WORD_OPTIONS = {"hours": "a length of time in hours: two hours, an hour, half an hour", "minutes": "a length of time in minutes: ten minutes, a minute, half a minute",
                      "seconds": "a length of time in seconds: thirty seconds"}
TIMED_WORD_CLOCK = {TIMED_AM: "a time of day before noon: nine in the morning", TIMED_PM: "a time of day from noon on: five in the afternoon, nine at night"}
TIMED_WORD_NOTHING = ("no number is written as a word, or each one that is counts things (three songs, the first five), stands in a name or a date, says when things happen (in one day, in a "
                      "single year), or states no time at all")
WORD_NUMBER_QUESTION = ("Which number is it that the question writes as a word, not in digits, for a length of time (more than two hours, under a minute, half an hour, within six months, over a "
                        "year) or for a time of day (after nine in the morning)? a or an is one. none if every length or time it states is in digits (4 minutes, 9:30), if it is a time "
                        "between two full hours (half past nine), or if it states none.")
WORD_NUMBER_NOTHING = "no length of time and no time of day whose number is a word"
# A length of time stated in two parts is one number, which no slot offers: of songs, "longer than 5 and a half minutes"
# was held as above half a second (15 for 5), "under 1 hour 12 minutes" as below 12 hours (18 for 7) and "under 2 and a
# half hours" as below 2 (1 for 4) (WikiTableQuestions' training tables, 2026-12-25). What the two parts are is asked,
# in no word of any language here, and the engine adds them up (length_in_parts).
LENGTH_FIRST, LENGTH_REST = "length_first", "length_rest"
LENGTH_FIRST_QUESTION = ("Does the question state a length of time in two parts, so many of one unit and then a part of that unit or so many of a smaller one: two and a half hours, an "
                         "hour and a quarter, 6½ days, 3 hours 20 minutes, 4 min 45 s, 2 years and 3 months? Choose the number its first part states (one for an hour and a quarter). "
                         "none if each length it states is a number of one unit alone (90 minutes, 7.5 hours, half an hour, an hour), if it states two lengths that bound a range "
                         "(between 2 and 3 hours), or if it states no length of time.")
LENGTH_REST_QUESTION = ("Where the question states a length of time in two parts, so many of one unit and then a part of that unit or so many of a smaller one (two and a half hours, an "
                        "hour and a quarter, 3 hours 20 minutes, 2 years and 3 months), what does the second part add to the first? none if each length it states is a number of one unit "
                        "alone (90 minutes, 7.5 hours, half an hour), if it states two lengths that bound a range (between 2 and 3 hours), or if it states no length of time.")
LENGTH_NOTHING = "no length of time in two parts"
FIRST_PARTS = range(1, 60)     # offered beside the numbers in digits: "an hour and a half", "thirty-two and a half hours"
SHARES_OF_ONE = {"0.25": "a quarter", "0.5": "a half", "0.75": "three quarters"}
WORD_NUMBERS = {**SHARES_OF_ONE, "1": "one: an hour, a minute, a year", **{str(number): str(number) for number in (*range(2, 61), 70, 80, 90, 100)}}
SMALLER_UNITS = {"hours": ("minutes", 60), "minutes": ("seconds", 60), "years": ("months", 12), "weeks": ("days", 7)}     # a unit's next smaller one, and how many make one of it
SECOND_PARTS = {60: (5, 10, 15, 20, 30, 40, 45, 50), 12: range(1, 12), 7: range(1, 7)}     # those of it offered beside the numbers in digits: "an hour and ten minutes"
DAY_PART_QUESTION = ("Does the question keep rows by a part of the day that it names in words, with no hour: the morning, the afternoon, the evening (the morning flights, calls taken in "
                     "the evening)? none if it states the hour (before 9, after 5 pm), names the night, a day of the week or a date, or keeps no rows by the time of day.")
DAY_PART_OPTIONS = {"p00": "the morning: before noon", "p01": "the afternoon: from noon up to 6 pm", "p02": "the evening: from 6 pm on", "p03": "all of the day after noon"}
DAY_PART_OF = {"p00": (None, 12), "p01": (12, 18), "p02": (18, None), "p03": (12, None)}     # the hour each part starts at and the one it ends before, as hours a question states are read


def _holds_lengths(catalog: Catalog) -> bool:
    """Whether a line of some table holds two dates a length of time lies between: two columns of days, or one of days and
    one of years."""
    for table in catalog.tables:
        index = index_of(table)
        dated = [position for position in index.date_columns if not table.columns[position].no_year and any(table.days[position])]
        if len(dated) > 1 or dated and index.year_columns:
            return True
    return False


def _timed_options(text: str, hours: float, of_day: bool) -> dict[str, str]:
    """What a number the question writes may say as a time: ``hours`` of the clock, in either half of the day where it is
    below 13, or a length of so many hours, minutes or seconds, one written with a colon of its hours and minutes."""
    shown = text if ":" in text else f"{text}:00"
    options = {}
    if of_day and hours < 13:
        options = {TIMED_AM: f"a time of day before noon: {shown} in the morning", TIMED_PM: f"a time of day from noon on: {time_written((hours % 12 + 12) * HOUR_SECONDS)} on a clock of 24 hours"}
    elif of_day and hours <= 24:
        options = {TIMED_PM: f"a time of day: {shown}"}
    lengths = {"hours": f"a length of time: {text}, in hours and minutes"} if ":" in text else {unit: f"a length of time: {text} {unit}" for unit in ("hours", "minutes", "seconds")}
    return {**options, **lengths}


def _apart_options(text: str) -> dict[str, str]:
    """The same of how long lies between two dates of a line: so many days, weeks, months or years."""
    return {unit: f"a length of time: {text} {unit}" for unit in ("days", *DAY_UNITS)} if ":" not in text else {}


def _word_questions(times: bool, of_day: bool, dates: bool) -> tuple[dict, dict[str, dict[str, str]]]:
    """The two questions of a time whose number the question writes as a word, its unit and its number, and what each option
    of theirs names: of a workbook whose cells write ``times``, times ``of_day`` among them, and whose lines hold two
    ``dates``."""
    spans = {unit: f"a length of time in {unit}: two {unit}, a {unit[:-1]}, half a {unit[:-1]}" for unit in ("days", *DAY_UNITS)}
    units = {**(TIMED_WORD_CLOCK if of_day else {}), **(TIMED_WORD_OPTIONS if times else {}), **(spans if dates else {})}
    questions, named = {}, {}
    for field, asked, texts, nothing in ((TIMED_WORD, TIMED_WORD_QUESTION, units, TIMED_WORD_NOTHING), (WORD_NUMBER, WORD_NUMBER_QUESTION, WORD_NUMBERS, WORD_NUMBER_NOTHING)):
        named[field] = {f"o{at:02d}": name for at, name in enumerate(texts)}
        questions[field] = {"instructions": asked, "criteria": {**{option: texts[name] for option, name in named[field].items()}, NONE: nothing}}
    return questions, named


def _length_questions(question: str, units: Sequence[str]) -> tuple[dict, dict[str, dict[str, str]]]:
    """The two questions of a length of time stated in two parts and what each option of theirs names: the number of the
    first part, and of the second the unit the whole is counted in, how many of it one of the first part's is and how
    many more it adds: "hours|1|0.5" is half an hour after a number of hours, "minutes|60|12" 12 minutes after one."""
    written = [int(number) for number in dict.fromkeys(digits_stated(question)) if number == int(number)][:CLOCK_NUMBERS]
    firsts = {str(number): str(number) for number in dict.fromkeys((*written, *FIRST_PARTS))}
    rests: dict[str, str] = {}
    for unit in units:
        rests.update({f"{unit}|1|{share}": f"{words} of one {unit[:-1]}" for share, words in SHARES_OF_ONE.items()})
        if unit in SMALLER_UNITS:
            smaller, most = SMALLER_UNITS[unit]
            rests.update({f"{smaller}|{most}|{number}": f"{number} {smaller}, after a number of {unit}"
                          for number in dict.fromkeys((*(number for number in written if 0 < number < most), *SECOND_PARTS[most]))})
    questions, named = {}, {}
    for field, asked, texts in ((LENGTH_FIRST, LENGTH_FIRST_QUESTION, firsts), (LENGTH_REST, LENGTH_REST_QUESTION, rests)):
        named[field] = {f"o{at:02d}": name for at, name in enumerate(texts)}
        questions[field] = {"instructions": asked, "criteria": {**{option: texts[name] for option, name in named[field].items()}, NONE: LENGTH_NOTHING}}
    return questions, named


def _own_years(catalog: Catalog) -> list[tuple[str, CatalogTable, int]]:
    """The years of their own the workbook's sheets keep: the first month of each ("2025-04") that begins in another month
    than January, a table whose days lie in it and the column they stand in."""
    out: dict[str, tuple[CatalogTable, int]] = {}
    for table in catalog.tables:
        for held in sorted(index_of(table).calendars):
            if len(held) != 7:
                continue
            for position, days in enumerate(table.days):
                lie = [day for day in days if day]
                if lie and min(lie)[:7] == held and (int(max(lie)[:4]) - int(held[:4])) * 12 + int(max(lie)[5:7]) - int(held[5:7]) >= OWN_YEAR_LEAST - 1:
                    out.setdefault(held, (table, position))
    return [(held, *of) for held, of in sorted(out.items())]


def _columns_side_by_side(catalog: Catalog) -> list[tuple[CatalogTable, tuple[int, ...]]]:
    """The runs of COLUMNS_LEAST columns of figures or more that stand next to one another, row totals aside, one a set of
    headers: tabs of one layout hold one. A sheet laid out with its columns down the side has none that a question names
    a stretch of: what stands across it are the names of its lines."""
    out: dict[tuple[str, ...], tuple[CatalogTable, tuple[int, ...]]] = {}
    for table in catalog.tables:
        if table.layout is not None and table.layout.way in (BY_COLUMN, BY_GROUP):
            continue
        index, columns = index_of(table), table.table.columns
        run: list[int] = []
        for position in range(len(columns) + 1):
            if position < len(columns) and columns[position].col >= 0 and position in index.number_columns and columns[position].role != ROW_TOTAL:
                run.append(position)
                continue
            if len(run) >= COLUMNS_LEAST:
                out.setdefault(tuple(columns[at].name for at in run), (table, tuple(run)))
            run = []
    return list(out.values())


def _column_questions(catalog: Catalog) -> tuple[dict, dict[str, dict[str, str]]]:
    """The two questions of a stretch of columns, the column it begins with and the one it ends with, and what each option
    of theirs names: "t0|2,3,4,5|1" is the second of the columns 2 to 5 of t0."""
    named: dict[str, str] = {}
    texts: dict[str, str] = {}
    runs = _columns_side_by_side(catalog)
    for table, run in runs:
        for at, position in enumerate(run):
            if len(named) < COLUMNS_MOST:
                option = f"b{len(named):02d}"
                named[option] = f"{table.id}|{peers_name(run)}|{at}"
                texts[option] = table.columns[position].name[:OPTION_CHARS] + (f" ({table.tab[:TITLE_CHARS]})" if len(runs) > 1 else "")
    if not named:
        return {}, {}
    criteria = {**texts, NONE: "no such stretch of columns"}
    return ({COLUMNS_FIRST: {"instructions": COLUMNS_QUESTION.format(end="begins"), "criteria": criteria},
             COLUMNS_LAST: {"instructions": COLUMNS_QUESTION.format(end="ends"), "criteria": criteria}}, {COLUMNS_FIRST: named, COLUMNS_LAST: named})


def _stretch_questions(scores: Mapping[str, float], own: Sequence[str] = ()) -> tuple[dict, dict[str, dict[str, str]]]:
    """The questions of the calendar and what each option of theirs names, a period ("2025-07-01..2025-12-31") or a month
    ("2025-07"): of each year the question states, or of any year where it states none ("m07-12", "m07"); and the halves
    and quarters of each year of its ``own`` a sheet keeps, by the month it begins in."""
    years = sorted(span.name for span in _stated_periods(scores, P_YEAR))[:STRETCH_YEARS_MOST]
    parts, months, texts = {}, {}, {}
    for at, year in enumerate(years or [""]):
        for part, (text, first, last) in YEAR_PARTS.items():
            option = f"{part}{at}"
            texts[option] = f"{text} of {year}" if year else CALENDAR_PART.format(text=text) if own else text
            parts[option] = PeriodSpan(P_RANGE, period_from_name(f"{year}-{first:02d}").start, period_from_name(f"{year}-{last:02d}").end).name if year else PeriodSpan(P_RANGE, month=first, through=last).name
        for month in range(1, 13):
            option = f"m{month:02d}{at}"
            texts[option] = f"{calendar.month_name[month]} {year}".strip()
            months[option] = f"{year}-{month:02d}" if year else f"m{month:02d}"
    written = lambda month: f"{calendar.month_name[int(month[5:])]} {month[:4]}"     # noqa: E731
    for at, year in enumerate(own):
        held = list(months_of(year).values())
        for part, (text, first, last) in YEAR_PARTS.items():
            option = f"{part}y{at}"
            texts[option] = OWN_YEAR_PART.format(text=text, first=written(held[first - 1]), last=written(held[last - 1]))
            parts[option] = PeriodSpan(P_RANGE, period_from_name(held[first - 1]).start, period_from_name(held[last - 1]).end).name
    said = lambda options, nothing: {**{option: texts[option] for option in options}, NONE: nothing}     # noqa: E731
    questions = {YEAR_PART: {"instructions": YEAR_PART_QUESTION + (OWN_YEAR_ASKED if own else ""), "criteria": said(parts, "no half and no quarter of a year")},
                 STRETCH_FIRST: {"instructions": STRETCH_QUESTION.format(end="begin"), "criteria": said(months, "no such stretch")},
                 STRETCH_LAST: {"instructions": STRETCH_QUESTION.format(end="end"), "criteria": said(months, "no such stretch")}}
    return questions, {YEAR_PART: parts, STRETCH_FIRST: months, STRETCH_LAST: months}


def clock_record(question: str, catalog: Catalog, scores: Mapping[str, float], digits: str | None = None) -> tuple[dict, dict, dict[str, "str | dict[str, str]"]]:
    """The clock call: (STATE, questions, {field: the stated number it is of, or what each of its options names}), all empty
    of a workbook that holds no day and no time. Of one that writes days, the stretches of a year, unless the question
    writes a day itself, and whether it asks how long lies between two rows' dates; of one whose lines hold two dates,
    how long those lie apart, and whether the hour counts where both write one; of one whose cells write a time, the part of the day; the unit its answer is asked in;
    and, where a line holds two dates or a column times (CatalogTable.durations), which the state shows, what each
    number it states says (the first CLOCK_NUMBERS the late reading holds), one it writes as a word too, and a length of
    time it states in two parts; and of one with columns of figures side by side, which stretch of them it names. A call of
    its own beside the reading call, as the tie call is. digits: the question with
    its numbers in plain digits (Reading.plain); as asked where None."""
    digits = digits or question
    held = [(table, position) for table in catalog.tables for position in sorted(table.durations)]
    dated, lengths = _has_written_days(catalog), _holds_lengths(catalog)
    own = _own_years(catalog) if dated and not _stated_periods(scores, P_DAY) else []
    questions, named = _stretch_questions(scores, [year for year, _table, _position in own]) if dated and not _stated_periods(scores, P_DAY) else ({}, {})
    across, columns = _column_questions(catalog)
    questions.update(across)
    named.update(columns)
    if dated:
        questions[ROWS_APART] = {"instructions": ROWS_APART_QUESTION, "criteria": {**ROWS_APART_OPTIONS, NONE: "no time between two rows' dates"}}
        questions[OWN_DAY] = {"instructions": OWN_DAY_QUESTION, "criteria": {**OWN_DAY_OPTIONS, NONE: "no thing's own first or last date"}}
    if lengths:
        questions[ROW_LENGTH] = {"instructions": ROW_LENGTH_QUESTION, "criteria": {**ROW_LENGTH_OPTIONS, NONE: "no length of time from one date of a row to another"}}
    if any(sum(table.is_date_column(position) for position in table.time_columns) > 1 for table in catalog.tables):
        questions[HELD_DAYS] = {"instructions": HELD_DAYS_QUESTION, "criteria": {**HELD_DAYS_OPTIONS, NONE: "no two dates held against each other"}}
    if held or _has_times(catalog):
        questions[DAY_PART] = {"instructions": DAY_PART_QUESTION, "criteria": {**DAY_PART_OPTIONS, NONE: "no part of the day"}}
    if held or dated:
        questions["time_unit"] = {"instructions": TIME_UNIT_QUESTION, "criteria": {**(TIME_UNIT_OPTIONS if held else {}), **(DAY_UNIT_OPTIONS if dated else {}), NONE: "no unit named for its answer"}}
    if held or lengths:
        of_day = any(table.columns[position].times == OF_DAY for table, position in held)
        times = times_written(digits) if held else {}
        stated = {number: (text, hours) for number, (text, hours, marked) in times.items() if not marked and of_day}
        stated.update({number: (number_text(number), number) for number in digits_stated(digits) if number not in times})
        for at, number in enumerate([number for number in stated if scores.get(coordinate(SLOT_NUMBER, number_text(number)), 0.0) > 0][:CLOCK_NUMBERS]):
            text, hours = stated[number]
            questions[f"timed_{at}"] = {"instructions": (TIMED_QUESTION if held else APART_NUMBER_QUESTION).format(number=text),
                                        "criteria": {**(_timed_options(text, hours, of_day) if held else {}), **(_apart_options(text) if lengths else {}), TIMED_NONE: TIMED_NOTHING}}
            named[f"timed_{at}"] = number_text(number)
        for asked, names in (_word_questions(bool(held), of_day, lengths),
                             _length_questions(digits, (*(("hours", "minutes") if held else ()), *(("years", "months", "weeks", "days") if lengths else ())))):
            questions.update(asked)
            named.update(names)
    state = {"question": question, **sheets_told(catalog)} if questions else {}
    if own:
        state["sheets"] = [{**_titled(table), "days": f"{table.columns[position].name[:OPTION_CHARS]}: {min(day for day in table.days[position] if day)} to {max(day for day in table.days[position] if day)}"}
                           for _year, table, position in own]
    if held:
        state["columns"] = [{"header": table.columns[position].name[:OPTION_CHARS], "says": "a time of day" if table.columns[position].times == OF_DAY else "a length of time",
                             "cells": list(dict.fromkeys(text for text in table.texts[position] if text is not None))[:TIMES_CELLS]} for table, position in held[:CLOCK_COLUMNS]]
    return state, questions, named


def clock_fields(fields: Mapping[str, Mapping[str, float]], named: Mapping[str, "str | Mapping[str, str]"]) -> dict[str, Mapping[str, float]]:
    """The clock call's answers, each stated number's named by the number and each period's by the period."""
    out: dict[str, Mapping[str, float]] = {}
    for field, held in fields.items():
        of = named.get(field)
        if isinstance(of, Mapping):
            out[field] = {of.get(option, option): share for option, share in held.items()}
        else:
            out[field if of is None else TIMED + of] = held
    return out


def _both_read(fields: Mapping[str, Mapping[str, float]], asked: Sequence[str]) -> tuple[list[str], float]:
    """What each of two questions of one call most likely names, and W * (log p - log p(none)) of the less sure of them:
    above 0 where both are likelier than none."""
    held = [fields.get(field) or {} for field in asked]
    likeliest = [max((name for name in of if name != NONE), key=lambda name: (of[name], name), default="") for of in held]
    return likeliest, min(_over_none(of, name) if name else 0.0 for of, name in zip(held, likeliest))


def length_in_parts(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]], question: str) -> tuple[dict[str, float], dict[str, Mapping[str, float]]]:
    """The reading, and what the calls say of each number the question states, with a length of time it states in two parts
    as the one number it is, where the clock call holds each part likelier than none: 7 and a half hours are 7.5 hours, 1
    hour 12 minutes are 72 minutes. That number stands in the place of its parts, which state nothing of their own unless
    the question writes one a second time ("the 5 songs of over 5 and a half minutes"), at W * (log p - log p(none)) of
    the less sure of them; it is the bound the surer of them was read as, and says what it is counted in (SLOT_TIMED)."""
    (first, rest), term = _both_read(fields, (LENGTH_FIRST, LENGTH_REST))
    if term <= 0:
        return dict(scores), dict(fields)
    unit, times, more = rest.split("|")
    parts = (first, more)
    whole = number_text(int(first) * int(times) + float(more))
    spent = [part for part in parts if times_stated(question, float(part)) < 2]
    out = {name: score for name, score in scores.items() if name not in {coordinate(slot, part) for slot in (SLOT_NUMBER, SLOT_WORDED) for part in spent}}
    out[coordinate(SLOT_NUMBER, whole)] = term
    if worded := [score for part in parts if (score := scores.get(coordinate(SLOT_WORDED, part), 0.0)) > 0]:
        out[coordinate(SLOT_WORDED, whole)] = max(worded)
    said = {field: of for field, of in fields.items() if field not in {TIMED_WORD, *(prefix + part for prefix in (COMPARED, TIMED) for part in spent)}}
    if bounds := [fields[COMPARED + part] for part in parts if COMPARED + part in fields]:
        said[COMPARED + whole] = max(bounds, key=lambda of: max(of.get(option, 0.0) for option in COMPARED_OPTIONS))
    said[TIMED + whole] = {unit: 1.0}
    return out, said


def time_in_words(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> tuple[dict[str, float], dict[str, Mapping[str, float]]]:
    """The reading, and what the calls say of each number the question states, with the number of a time it writes as a word,
    where the clock call holds both that number and its unit likelier than none: "longer than a year" is 1, of years.
    The number joins as stated and as so written, at W * (log p - log p(none)) of the less sure of the two unless the
    reading holds it higher, and says there what the call reads of it (SLOT_TIMED). A length in two parts is no such
    number: its own is read already (length_in_parts)."""
    (_unit, number), term = _both_read(fields, (TIMED_WORD, WORD_NUMBER))
    if term <= 0:
        return dict(scores), dict(fields)
    names = [coordinate(slot, number) for slot in (SLOT_NUMBER, SLOT_WORDED)]
    return {**scores, **{name: max(term, scores.get(name, 0.0)) for name in names}}, {TIMED + number: fields[TIMED_WORD], **fields}


def stretch_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The halves and quarters of a year the clock call holds likelier than none, and the run of months from the likeliest it
    begins with to the likeliest it ends with, each a period at W * (log p - log p(none)), a run's the smaller of its
    two. A run of one month is the month the reading reads, and one of a whole year keeps nothing. So with a stretch of
    columns side by side, from the likeliest it begins with to the likeliest it ends with: a set of the table's columns
    taken together."""
    out = added_scores(scores, {name: coordinate(SLOT_PERIOD, name) for name in fields.get(YEAR_PART) or {} if name != NONE}, fields.get(YEAR_PART))
    ends, term = _both_read(fields, (COLUMNS_FIRST, COLUMNS_LAST))
    if term > 0:
        (table, run, first), (other, held, last) = (end.split("|") for end in ends)
        positions = run.split(",")[int(first):int(last) + 1]
        if (table, run) == (other, held) and 2 <= len(positions) < len(run.split(",")):
            name = coordinate(SLOT_PEERS, table, peers_name(tuple(int(position) for position in positions)))
            out[name] = max(term, out.get(name, 0.0))
    first, last = (fields.get(field) or {} for field in (STRETCH_FIRST, STRETCH_LAST))
    if not first or not last:
        return out
    one, other = (period_from_name(max((name for name in held if name != NONE), key=lambda name: (held[name], name))) for held in (first, last))
    if one.start is None:
        run = PeriodSpan(P_RANGE, month=one.month, through=other.month) if (other.month - one.month) % 12 not in (0, 11) else None
    else:
        run = PeriodSpan(P_RANGE, one.start, other.end) if one.start < other.start else None
    if run is None:
        return out
    term = min(_over_none(first, one.name), _over_none(last, other.name))
    return {**out, coordinate(SLOT_PERIOD, run.name): max(term, out.get(coordinate(SLOT_PERIOD, run.name), 0.0))} if term > 0 else out


def clock_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The unit the API holds likelier than none joins as time_unit:<unit>, at W * (log p - log p(none)), and what a
    stated number says there as timed:<number>=<what>, where it holds that at STATES_SHARE or more: no coordinate of a
    program, it says which time the decoder holds a column of times against (decoder._Search.hours_stated). A part of
    the day named with no hour joins as the hours it runs between, as the kinds call's do (hour_from:12, hour_before:18
    of the afternoon), and is given to the kinds list's reading alone."""
    out = stretch_scores(added_scores(scores, {option: coordinate(SLOT_TIME_UNIT, unit) for option, unit in TIME_UNIT_OF.items()}, fields.get("time_unit")), fields)
    for field, read in ((ROW_LENGTH, ROW_LENGTH_OF), (ROWS_APART, ROWS_APART_OF)):
        out = added_scores(out, {option: coordinate(SLOT_APART, what) for option, what in read.items()}, fields.get(field))
    for field, probabilities in fields.items():
        if field.startswith(TIMED):
            out.update({coordinate(SLOT_TIMED, field[len(TIMED):], what): W for what, share in probabilities.items() if share >= STATES_SHARE})
    out = added_scores(out, {end: coordinate(SLOT_OWN_DAY, end) for end in OWN_DAYS}, fields.get(OWN_DAY))
    if (fields.get(HELD_DAYS) or {}).get("days", 0.0) > 0.5:
        out[coordinate(SLOT_PAIR, PAIR_BY_DAY)] = W
    parts = fields.get(DAY_PART) or {}
    for part in sorted(DAY_PART_OF, key=lambda part: (-parts.get(part, 0.0), part)):     # an hour two parts share, by the likelier
        for slot, hour in zip((SLOT_HOUR_FROM, SLOT_HOUR_BEFORE), DAY_PART_OF[part]):
            out = added_scores(out, {part: coordinate(slot, hour)}, parts) if hour is not None else out
    return out


# ------------------------------------------------------------------------------------------------- the absence call
# The things no line of a table is of (language.Absent). "How many customers has never ordered anything from us" was
# answered 0, the customers whose own id is blank (17 are on no order); "which cities in Alameda County don't have a
# single Thai restaurant" with nearly every city, each holding some other restaurant; "has every customer with a sales
# rep ordered something" yes, each of them holding a rep (the generated sweep over linked tabs, 2026-12-25: 9 of 9
# wrong). The reading names both tables, and no slot of it says which one the missing lines are missing from.
ABSENCE_QUESTION = (
    "Does the question turn on things that have no row at all in one of the workbook's tables: members with no fee paid, rivers "
    "without a dam over 100 metres, names on one list and not on the other, or whether every ship has been inspected at least "
    "once? Choose the table whose rows they lack (the fees, the dams, the other list, the inspections). It may be the table that "
    "lists the things themselves, when each stands on several rows and none of those is the one asked for. none if the question "
    "keeps rows by what their own cells hold (an empty cell, a zero, a value other than the one it names) or asks for no absence.")


def absence_record(question: str, catalog: Catalog) -> tuple[dict, dict, dict[str, str]]:
    """The absence call: in which of the workbook's tables the things a question turns on have no line, over the question
    alone, each table an option by its tab, its title where another, and its first headers: (STATE, questions, option ->
    table id). A call of its own beside the reading call, as the tie call is, so every body recorded before it is the
    same."""
    tables: dict[str, str] = {}
    criteria: dict[str, str] = {}
    for table in catalog.tables:
        if not table.lines or len(tables) >= OPTIONS_MOST:
            continue
        option = f"a{len(tables):02d}"
        title = table.table.name
        named = table.tab if not title or title == table.tab else f"{table.tab} ({title[:TITLE_CHARS]})"
        criteria[option] = f"{named}: " + ", ".join(column.name[:OPTION_CHARS] for column in table.table.columns[:SCALE_HEADERS_MOST])
        tables[option] = table.id
    if not tables:
        return {}, {}, {}
    return {"question": question}, {"absence": {"instructions": ABSENCE_QUESTION, "criteria": {**criteria, NONE: "no such absence"}}}, tables


# --------------------------------------------------------------------------------------------- the size an answer is asked in
# "What is the total deal value in millions", "average exports per state in 2022, in crore", "全部城市的销售总额是多少亿元" and
# "how many million people lived in Delhi" were answered with the figure as the sheet writes it: the order call's question
# reads billions and trillions alone, since nothing in a figure says whether it already stands in thousands (2 of 20 such
# made-up questions right, 2026-12-28). What unit a sheet writes its figures in is read at its loading since 2026-12-25.
ASKED_SIZE_QUESTION = ("In which size does the question want the numbers of its answer written, so many thousands, millions and so on "
                       "(total sales in millions; how many million people live there; in any language)? none if it names no size for its "
                       "answer, if the size belongs to a number it states (which shops sold more than 2 million), or if it only says how "
                       "far to round (to the nearest thousand).")
ASKED_SIZE_OPTIONS = {f"g{power:02d}": words for power, words in STATED_SIZES.items()}


def asked_size_record(question: str) -> tuple[dict, dict]:
    """The asked-size call, over the question alone: the size it wants the numbers of its answer in: (STATE, questions). A
    call of its own: asked inside the units call it moved 17 of the 2,882 other answers of 274 recorded calls ("across all
    six subjects" was then read as a number to hold against, 2026-12-28)."""
    return {"question": question}, {"asked_size": {"instructions": ASKED_SIZE_QUESTION, "criteria": {**ASKED_SIZE_OPTIONS, NONE: "no size is named for the answer"}}}


def asked_size_scores(scores: Mapping[str, float], probabilities: Mapping[str, float] | None) -> dict[str, float]:
    """unit:<power of ten> for each size the asked-size call holds likelier than none (_units_read), in place of the unit
    the order call reads, which offers billions and trillions alone; the scores as they are where the call gave no answer."""
    if not probabilities:
        return dict(scores)
    return {**{name: score for name, score in scores.items() if slot_of(name) != SLOT_UNIT},
            **{coordinate(SLOT_UNIT, MAGNITUDES[option]): score for option, score in _units_read(probabilities).items()}}


# ----------------------------------------------------------------------------------- the part of its day an answer is asked as
# "What year was Paper Boats released?" was answered 2008-04-08, with no warning, and so were a month, a quarter and a day of
# the week (made-up albums and staff, 2026-12-28): an answer's type says it is a date, and nothing said which part of one.
ASKED_PART_QUESTION = ("If the answer is a date, which part of that date alone does the question ask for? none if it asks for the date "
                       "itself, whole (when was it sold, on which day), if its answer is no date, or if the part of a date it names is no "
                       "answer but says which lines it is about or how they are grouped (how many were sold in March, sales for each month).")
ASKED_PART_OPTIONS = {"y": "its year alone (what year was she hired; in any language)", "m": "its month together with its year (in which month and year)",
                      "n": "its month alone (which month was it)", "q": "its quarter", "w": "its week", "d": "its day of the week (which weekday was it)"}
ASKED_PARTS = {"y": GRAIN_YEAR, "m": GRAIN_MONTH, "n": GRAIN_CALENDAR_MONTH, "q": GRAIN_QUARTER, "w": GRAIN_WEEK, "d": GRAIN_WEEKDAY}


def asked_part_record(question: str, catalog: Catalog) -> tuple[dict, dict]:
    """The asked-part call, over the question alone: the part of its day an answer that is a day is asked as: (STATE,
    questions), both empty where no table holds a column whose days say one (CatalogTable.says_part). A call of its own, as
    the asked-size call is."""
    if not any(table.says_part(position, part) for table in catalog.tables for position in range(len(table.columns)) for part in ASKED_PARTS.values()):
        return {}, {}
    return {"question": question}, {"asked_part": {"instructions": ASKED_PART_QUESTION, "criteria": {**ASKED_PART_OPTIONS, NONE: "the whole date, or no part of a date"}}}


def asked_part_scores(scores: Mapping[str, float], probabilities: Mapping[str, float] | None) -> dict[str, float]:
    """day_part:<part> for each part of a day the asked-part call holds likelier than none (_units_read)."""
    return {**scores, **{coordinate(SLOT_DAY_PART, ASKED_PARTS[option]): score for option, score in _units_read(probabilities).items()}}


WHOLE_QUESTION = ('A sheet\'s column "{header}" holds "{total}" on the lines that are of all of them together, beside lines for each: '
                  "{parts}. Which of the column's lines does the question ask for?")
WHOLE_OPTIONS = {"whole": 'those of "{total}": the question says nothing of these, or asks for all of them together, so it is about the whole',
                 "parts": "those of each: the question names one or some of them, asks which of them or how many of them, compares them, or "
                          "asks for a list, a highest, a lowest or an average over them"}
WHOLE_MOST = 12            # the columns one question asks of, two of one header, total and parts as one
WHOLE_PARTS = 8            # the parts a question names


def whole_record(question: str, catalog: Catalog) -> tuple[dict, dict, dict[str, tuple[str, ...]]]:
    """The whole call, beside the reading call: of each column that holds one total of all its other values
    (CatalogTable.wholes), whether the question asks for the whole or for the parts: (STATE, questions, {question: the
    columns it is asked for}), all empty where no table holds such a column.

    "If you rank the states by what homes paid in 2020, what place is California in?" says nothing of the kinds of
    provider the sheet breaks each state's price down by. The reading held no condition on them, since none is stated,
    and California was 7th by the average of three kinds' prices, served with no warning; by the line of all of them
    it is 6th (the EIA's prices, the generated sweep, 2026-12-25). Where the parts add up the total says the same as
    their sum; a price, a rate, a percentage or a count of people in two parts does not."""
    asked: dict[tuple, list[str]] = {}
    for table in catalog.tables:
        for position, total in table.wholes.items():
            parts = tuple(dict.fromkeys(value for value, held, data in zip(table.written[position], table.folds[position], table.is_data)
                                        if data and value and held != fold(total)))
            asked.setdefault((table.table.columns[position].name, total, parts), []).append(Col(table.id, position).name)
    questions, columns = {}, {}
    for at, ((header, total, parts), names) in enumerate(list(asked.items())[:WHOLE_MOST]):
        said = {"header": header[:GROUP_HEADER_CHARS], "total": total[:GROUP_VALUE_CHARS],
                "parts": ", ".join(f'"{part[:GROUP_LINE_CHARS]}"' for part in parts[:WHOLE_PARTS]) + (f" and {len(parts) - WHOLE_PARTS} more" if len(parts) > WHOLE_PARTS else "")}
        questions[f"whole{at}"] = {"instructions": WHOLE_QUESTION.format(**said), "criteria": {option: text.format(**said) for option, text in WHOLE_OPTIONS.items()}}
        columns[f"whole{at}"] = tuple(names)
    return ({"question": question} if questions else {}), questions, columns


def whole_scores(scores: Mapping[str, float], columns: Mapping[str, tuple[str, ...]], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The reading with each column the whole call was asked of, at W * (log p(the whole) - log p(the parts))"""
    out = dict(scores)
    for name, held in columns.items():
        if name in fields:
            whole, parts = (max(fields[name].get(option, 0.0), P_FLOOR) for option in ("whole", "parts"))
            out.update({coordinate(SLOT_WHOLE, column): W * (math.log(whole) - math.log(parts)) for column in held})
    return out


# The slots whose coordinate names a column, alone or with a text one of its cells holds.
_COLUMN_SLOTS = (SLOT_SHOWN, SLOT_KEY, SLOT_MEASURE, SLOT_FILTER, SLOT_VALUE, SLOT_CONTAINS)


def absence_scores(scores: Mapping[str, float], tables: Mapping[str, str], probabilities: Mapping[str, float] | None, question: str, catalog: Catalog) -> dict[str, float]:
    """The reading with the table the absence call holds likelier than none as the one the things have no line in, at
    W * (log p - log p(none)): absent:<table>, for the kinds list alone.

    The question's one negation is then the absence. The reading call, asked for a comparison and a blank and offered no
    absence, read "never ordered" as a blank cell and "not a single customer" as a value other than one: neither is read a
    second time beside it, and no check of none is held against it. Nor is the one line an absence denies ("not a single",
    "at least once"): a 0 or a 1 the question writes in words is a number only under a comparison that says more of it
    ("more than one").

    Of a sheet laid out by its cells, where a day stands on a line for each of its cells, what the question denies is
    denied of all of them: "on which days is Ada not working" was every day someone else works, and no absence was read
    of it (a made-up rota, 2026-12-25). There the reading call's "other than" is the absence."""
    read = {table_id: term for option, table_id in tables.items() if (term := _over_none(probabilities, option)) > 0} if probabilities else {}
    denies = scores.get(coordinate(SLOT_COMPARISON, NE), 0.0)
    read.update({table.id: max(denies, read.get(table.id, 0.0)) for table in catalog.tables if table.first and denies > 0})
    out = dict(scores)
    if not read:
        return out
    out.update({coordinate(SLOT_ABSENT, table_id): term for table_id, term in read.items()})
    none = coordinate(SLOT_QUANTIFIER, NO)
    out[none] = max(out.get(none, 0.0), 0.0)
    denied = {coordinate(SLOT_BLANK, "blank")}
    if all(scores.get(coordinate(SLOT_COMPARISON, op), 0.0) <= 0 for op in (GT, LT, LE)):
        denied |= {coordinate(SLOT_NUMBER, number_text(number)) for number in (0.0, 1.0) if number not in digits_stated(question)}
    for name in scores:
        if name in denied or name.partition("@")[0] == coordinate(SLOT_COMPARISON, NE):
            out[name] = min(out[name], 0.0)
    return out


def copies_alike(scores: Mapping[str, float], catalog: Catalog) -> dict[str, float]:
    """The late reading with a column and the copies of it a key puts on other tables (Catalog.identities) read as one
    thing, as the question reads them: the options let one of them take the question's words, and which table's lines
    it is asked of is read by itself. A question that says "life expectancy" and "South America" says them of the
    countries' own lines as much as of each city's country: the cities' took both, and "the average life expectancy
    across the countries of South America" was 67.46, each country counted once a city, with no line of the countries'
    own table on the list (70.95); of "customers ranked by how many orders they placed" the customers' own name took
    "customers", and the orders were counted by the bare number they key a customer by (both the generated sweep,
    2026-12-25); of "everything they ever ordered less everything they have paid" the name was read as the order lines'
    alone. On each table the copy read highest, or else the one the fewest keys reach, takes the highest of them. What a
    key says of one line it picks (Catalog.picks) is no copy: the population of a country's capital, the goals of a
    team's captain, the job title of the person an employee reports to."""
    out = dict(scores)
    copies: dict[tuple[str, int], list[Col]] = {}
    for held, root in sorted(catalog.identities.items()):
        if not catalog.picked(*held):
            copies.setdefault(root, [Col(*root)]).append(Col(*held))
    alike = {column.name: columns for columns in copies.values() for column in columns}
    for name, score in scores.items():
        slot, _, rest = name.partition(":")
        column, stated, text = rest.partition("=")
        if slot not in _COLUMN_SLOTS or score <= 0 or column not in alike:
            continue
        held_by: dict[str, list[str]] = {}
        for copy in sorted(alike[column], key=lambda copy: len(catalog.hops(copy.table, copy.position))):
            held_by.setdefault(copy.table, []).append(f"{slot}:{copy.name}{stated}{text}")
        for held in held_by.values():
            best = max(held, key=lambda copied: scores.get(copied, float("-inf")))     # the first of those read alike, the nearest
            out[best] = max(out.get(best, score), score)
    return out


# ------------------------------------------------------------------------------------------------- the amount call
# What each row comes to, worked out from three of its columns or more (language.LineAmount). "How much has Trigen spent
# with us in total, after discounts?" was answered with the total of Unit Price, and the profit on pendants "once you
# take off the discounts and what they cost us" with a total of one column (the generated sweep over linked tabs,
# 2026-12-25): the reading call's formula question writes two columns in symbols. The API names the amount, and of each
# of its parts the column that holds it; the engine writes the formula.
AMOUNT_QUESTION = (
    "Does the answer need an amount that no column holds, worked out on each row of a table from several of its columns "
    "before the rows are added, averaged or ranked: how many units times the price of one, with a discount taken off, or "
    "less what the units cost? Choose what each row's amount is. none if one column already holds the figure the question "
    "asks for, if it asks for a count, or if one total is taken from another only at the end.")
AMOUNT_OPTIONS = {
    "m00": "units times price, with nothing taken off or added",
    "m01": "units times price (or the price alone), after a discount or another share is taken off",
    "m02": "units times price (or the price alone), with a tax or another share added",
    "m03": "the discount, the tax or the share itself, as an amount",
    "m04": "the profit: units times price, less units times cost",
    "m05": "the profit after a discount: units times the discounted price, less units times cost"}
AMOUNT_ROLES = {
    "amount_units": "Which column says how many units each row is for (pieces, hours, nights, miles), to be multiplied by the "
                    "price of one? none if the rows hold no such number or the amount needs none.",
    "amount_price": "Which column holds the price of one unit (what one piece, one hour, one night is charged), or the row's "
                    "price before anything is taken off or added? none if the amount needs none.",
    "amount_share": "Which column holds the discount, the tax or the other share of the price (a percentage or a fraction) "
                    "that the question takes off, adds or asks for? none if the amount needs none.",
    "amount_cost": "Which column holds what one unit cost, which the question takes off? none if the amount needs none."}
# Each option's amount, and the parts it reads beside the units and the price.
AMOUNTS_OF = {"m00": (AMOUNT_GROSS, ()), "m01": (AMOUNT_LESS, ("amount_share",)), "m02": (AMOUNT_PLUS, ("amount_share",)), "m03": (AMOUNT_SHARE, ("amount_share",)),
              "m04": (AMOUNT_PROFIT, ("amount_cost",)), "m05": (AMOUNT_PROFIT, ("amount_share", "amount_cost"))}
AMOUNT_COLUMNS_MOST = 2     # the likeliest columns of each part the amounts are built from


def amount_record(question: str, catalog: Catalog) -> tuple[dict, dict, dict[str, tuple[str, int]]]:
    """The amount call: what a question's row comes to where no column holds it, and which column holds each part of it,
    over the question and the number columns of the workbook's tables, a key, a year or a date none of them: (STATE,
    questions, option -> (table id, position)). A column a key copies onto other tables is one option, its own. A share
    is offered of the columns whose figures can be one (TableIndex.share_scale), and an amount only where its parts
    can be. None is asked where no table holds, of its own or through its keys, three such columns, or two of them one
    of fractions: what two others make is the reading call's formula. A call of its own beside the reading call, as the
    absence call is."""
    keys = {*catalog.parents, *((other, key) for other, key, _lines in catalog.parents.values())}
    columns: dict[tuple[str, int], None] = {}
    shares: set[tuple[str, int]] = set()
    asked = False
    for table in catalog.tables:
        index = index_of(table)
        roots = sorted({catalog.identities.get((table.id, position), (table.id, position)) for position in index.number_columns
                        if position not in index.year_columns and position not in index.date_columns and catalog.owner(table.id, position) not in keys})
        whole = {root: index_of(catalog.table(root[0])).share_scale(root[1]) for root in roots}
        asked = asked or len(roots) > 2 or len(roots) == 2 and 1 in whole.values()
        columns.update(dict.fromkeys(roots))
        shares |= {root for root in roots if whole[root] is not None}
    if not asked:
        return {}, {}, {}
    options = {f"c{at:02d}": column for at, column in enumerate(list(columns)[:OPTIONS_MOST])}
    criteria = {option: f"{catalog.table(table_id).columns[position].name[:OPTION_CHARS]} ({catalog.table(table_id).tab})" for option, (table_id, position) in options.items()}
    offered = {"amount_units": criteria, "amount_price": criteria, "amount_share": {option: words for option, words in criteria.items() if options[option] in shares}, "amount_cost": criteria}
    offered = {role: held for role, held in offered.items() if held}
    by_table: dict[str, list[str]] = {}
    for table_id, position in options.values():
        by_table.setdefault(table_id, []).append(catalog.table(table_id).columns[position].name[:OPTION_CHARS])
    state = {"question": question, "tables": [{"tab": catalog.table(table_id).tab, "number columns": names} for table_id, names in by_table.items()]}
    amounts = {option: words for option, words in AMOUNT_OPTIONS.items() if all(role in offered for role in AMOUNTS_OF[option][1])}
    questions = {"line_amount": {"instructions": AMOUNT_QUESTION, "criteria": {**amounts, NONE: "no such amount"}}}
    questions.update({role: {"instructions": AMOUNT_ROLES[role], "criteria": {**held, NONE: "none"}} for role, held in offered.items()})
    return state, questions, options


def amounts_read(columns: Mapping[str, tuple[str, int]], fields: Mapping[str, Mapping[str, float]], catalog: Catalog) -> list[tuple[float, RowArithmetic | LineAmount]]:
    """Each amount the call holds likelier than none, on each table whose lines hold its columns, at
    W * (log p - log p(none)) less what its columns fall short of the likeliest of their parts. A part's columns are
    those at least as likely as none; the units may be none, where the price is the line's own."""
    out = []
    amounts = fields.get("line_amount") or {}

    def likeliest(role: str) -> list[tuple[tuple[str, int] | None, float]]:
        """A part's likeliest columns, each with how far it falls short of the first; the units' none where it is the likeliest."""
        held = sorted(((option, p) for option, p in (fields.get(role) or {}).items() if option != NONE), key=lambda item: (-item[1], item[0]))
        none = (fields.get(role) or {}).get(NONE, 0.0)
        kept = [(columns[option], round(W * (_log(p) - _log(held[0][1])), SCORE_DIGITS)) for option, p in held[:AMOUNT_COLUMNS_MOST] if p >= none]
        return kept or ([(None, 0.0)] if role == "amount_units" else [])

    for option, (amount, parts) in AMOUNTS_OF.items():
        read = _over_none(amounts, option) if option in amounts else 0.0
        if read <= 0:
            continue
        for held in product(*(likeliest(role) for role in ("amount_units", "amount_price", *parts))):
            term = round(read + sum(short for _column, short in held), SCORE_DIGITS)
            if term <= 0:
                continue
            out += [(term, measure) for measure in _line_amounts(amount, dict(zip(("amount_units", "amount_price", *parts), (column for column, _short in held))), catalog)]
    return out


def amount_scores(scores: Mapping[str, float], columns: Mapping[str, tuple[str, int]], fields: Mapping[str, Mapping[str, float]], catalog: Catalog) -> dict[str, float]:
    """The reading with each amount the call holds (amounts_read; language.amount_name), for the kinds list alone. The
    amounts two columns make under one operator are the reading's own, but for the product, which joins on the two
    columns multiplied."""
    out = dict(scores)
    for term, measure in amounts_read(columns, fields, catalog):
        name = amount_name(measure)
        out[name] = max(out.get(name, term), term)
    return out


def _line_amounts(amount: str, parts: Mapping[str, tuple[str, int] | None], catalog: Catalog) -> list[RowArithmetic | LineAmount]:
    """An amount on each table whose lines hold its columns, at least one of them the table's own: of a column's copies
    on a table (Catalog.identities), the one the fewest keys reach. None where two columns are one, or one money in two
    currencies, where a share's column holds no share, or where two columns make the amount under one operator."""
    out = []
    for table in catalog.tables:
        placed: dict[str, Col | None] = {}
        for role, root in parts.items():
            copies = [position for position in range(len(table.columns)) if root is not None and catalog.identities.get((table.id, position), (table.id, position)) == root]
            placed[role] = Col(table.id, min(copies, key=lambda position: (len(catalog.hops(table.id, position)), position))) if copies else None
        held = [column for column in placed.values() if column is not None]
        index = index_of(table)
        if (len(held) < sum(root is not None for root in parts.values()) or len(set(held)) < len(held) or len(held) < 2 or index.one_money(tuple(column.position for column in held))
                or not any(table.columns[column.position].col >= 0 for column in held)):
            continue
        units, price, share, cost = (placed.get(role) for role in ("amount_units", "amount_price", "amount_share", "amount_cost"))
        if amount == AMOUNT_GROSS:
            if units is not None:
                first, second = sorted((units, price))
                out.append(RowArithmetic(first, TIMES, second))
            continue
        whole = index.share_scale(share.position) if share is not None else None
        if share is not None and whole is None or len(held) == 2 and (whole == 100 or amount in (AMOUNT_SHARE, AMOUNT_PROFIT)):
            continue
        out.append(LineAmount(amount, price, units, share, whole == 100, cost))
    return out


# ------------------------------------------------------------------------------------------------- the rolled call
# What the rows of one tab come to for each row of another that they name, held against a figure that row has itself: a
# budget, a target, a goal, a number of places. A key brings the budget to each expense, so "What percentage of the
# marketing budget have we used?" divided the expenses by the budget added once for each of them, 30.6% for 91.9%, and
# "How much of the travel budget is left?" was 1,534 where it is 66 over (made-up workbooks, 2026-12-28: 11 of 34 such
# questions right). With the totals typed beside the budgets the same questions ask of one tab alone, and 30 of the 34
# were. So the API says of each key which figure of its rows a question needs, and the engine works it out as a column
# of the tab that is named (engine/program/rolled.py). A question that keeps the named rows by it needs it too: "the
# average price of the products that sold more than 5 units" was the average over the orders of more than 5 units, 49.50
# for 46.33 (the linked questions of 2026-12-29). Whether a row has any of its own the key says already (language.Absent).
ROLLED_QUESTION = (
    "Each row of '{parent}' is one {name}, and the rows of '{child}' that name it under '{key}' are its own. Someone answering from the sheet may need, in '{parent}', a column more "
    "that says for each row what its own rows of '{child}' come to: how many they are, or what a column of theirs adds up to. Does this question need one, and which? It does if it sets "
    "what they come to against a figure the row of '{parent}' itself holds, a target, a budget, a goal, a limit, a number of places, for one of them, for each or for all together (who "
    "reached it, how much is left, how far off, what share of it), or asks for the two side by side, or if it asks for another figure of those rows of '{parent}' alone whose own rows of "
    "'{child}' come to more, or to less, than a number (what those pay who came over ten times). none if it asks for nothing of '{parent}' beside what the rows of '{child}' come to, or for "
    "nothing the rows of '{child}' come to, only whether there is any: then the one tab says it, or the other.")
ROLLED_ROWS, ROLLED_WORTH = "n", "w"
ROLLED_NEAR = 0.2      # of the likeliest figure's share: one less likely is no other reading of the question, only what the options leave it
ROLLED_ONLY_QUESTION = (
    "For each {name} of '{parent}' a figure is worked out of its own rows of '{child}': {what}. Read by the question, is a row of '{child}' whose \"{header}\" is {value} left out of that "
    "figure? left out = the question counts rows of another \"{header}\" alone, or says that these do not count. none if they count with the others, or if the question says nothing of the "
    "\"{header}\".")
ROLLED_LINE_QUESTION = (
    "Each row of '{child}' names one row of '{parent}' under '{key}', whose figures then go with it. Does this question need one of those figures on every single row of '{child}', before the rows are added up, counted, "
    "ranked or listed: to multiply or divide the row's own figure by it (an amount times its rate, hours times a wage), to take one from the other (sold below its list price, a claim less its excess), to hold the row's "
    "own figure against it (one reading against its limit, one month against a monthly target), or to pick the rows by it alone (the orders of products that cost over 100)? Choose which one. none if the question needs "
    "such a figure once for each row of '{parent}' instead, by itself or beside what all its rows of '{child}' come to together (how much of a budget is left, who reached a target in all, the average price of the "
    "products that sold best), or needs none of them.")
ROLLED_VALUES_MOST = 12     # a column of more different texts says what a row is, not whether it counts
ROLLED_ASKED_MOST = 60


@dataclass(frozen=True)
class Rolled:
    """What the rows of ``table`` that name a row of ``other`` under the column ``key`` come to, as a column of that other:
    how many they are (``measure`` None), or what a figure of theirs adds up to; of those alone that meet ``where``.
    ``lines``: the figures of ``other`` that are read on each of those rows too (rolled_lines)."""
    table: str
    key: int
    other: str
    measure: Measure | None = None
    where: tuple[Condition, ...] = ()
    lines: tuple[Col, ...] = ()


def brought_figures(catalog: Catalog, key: tuple[str, int]) -> list[Col]:
    """The number columns that ``key``, (a table's id, a column's position), brings onto the table's rows from the one it names."""
    return [Col(key[0], position) for position in index_of(catalog.table(key[0])).number_columns if catalog.held.get((key[0], position), (None,))[0] == key[1]]


def rolled_record(question: str, catalog: Catalog, put_in: Mapping[Col, Col] = MappingProxyType({})) -> tuple[dict, dict, dict[str, tuple[tuple[str, int], dict[str, Col | None]]]]:
    """The rolled call: of each key by which one tab's rows name another's, whether the question needs what a row's own come
    to beside that row's own figures, or to keep the rows by, and which figure: (STATE, questions, {question: (the key, {option: the column added
    up, None where the rows are counted})}). Asked of the request's own tables, where the tab that is named holds a figure
    beside its key and some row of it is named by two others: what one other row alone holds, the key brings already.
    ``put_in``: the column that holds each amount in the currency the question wants, which is what is then added up of it
    (Catalog.amounts_put); empty where it wants none. Amounts written in several currencies (TableIndex.money_apart) add up
    to none otherwise, and are not offered."""
    questions, keys = {}, {}
    tabs: dict[str, CatalogTable] = {}
    for (child_id, key), (parent_id, named, lines) in catalog.parents.items():
        child, parent = catalog.table(child_id), catalog.table(parent_id)
        figures = [position for position in index_of(parent).number_columns if position != named and position not in index_of(parent).year_columns]
        if child is parent or not figures or max(Counter(line for line in lines if line is not None).values(), default=0) < 2:
            continue
        index = index_of(child)
        apart = {position for position in index.money_apart if child.col(position) not in put_in}
        added = [position for position in index.number_columns if position not in index.year_columns and position not in apart and (child.id, position) not in catalog.parents
                 and (child.id, position) not in catalog.held and not catalog.reached(child.col(position))][:OPTIONS_MOST]
        named_so = {f"c{at:02d}": position for at, position in enumerate(added)}
        options: dict[str, Col | None] = {ROLLED_ROWS: None, **{option: put_in.get(child.col(position), child.col(position)) for option, position in named_so.items()}}
        criteria = {ROLLED_ROWS: f"how many rows of '{child.tab}' it has", **{option: f"what '{child.column_name(position)[:OPTION_CHARS]}' of its rows of '{child.tab}' adds up to" for option, position in named_so.items()}}
        if len(added) > 1 and not apart:
            criteria[ROLLED_WORTH] = f"what its rows of '{child.tab}' are worth in all, each worked out of two columns or more: a quantity times a price"
        field = f"rolled_{len(questions):02d}"
        questions[field] = {"instructions": ROLLED_QUESTION.format(parent=parent.tab, name=parent.column_name(named), child=child.tab, key=child.column_name(key)),
                            "criteria": {**criteria, NONE: "neither: the question needs no such column"}}
        keys[field] = ((child_id, key), options)
        tabs.update({child.tab: child, parent.tab: parent})
    if not questions:
        return {}, {}, {}
    return {"question": question, "tabs": {tab: [table.column_name(column.position)[:OPTION_CHARS] for column in table.columns if column.col >= 0] for tab, table in tabs.items()}}, questions, keys


def rolled_called(keys: Mapping[str, tuple[tuple[str, int], Mapping[str, Col | None]]], fields: Mapping[str, Mapping[str, float]]) -> list[tuple[tuple[str, int], str, Col | None]]:
    """The figures the rolled call holds likelier than none, of each key the likeliest and those nearly as likely: (the
    key, its option, the column added up)."""
    out = []
    for field, (key, options) in keys.items():
        p = {option: share for option, share in (fields.get(field) or {}).items() if option != NONE and _over_none(fields[field], option) > 0}
        out += [(key, option, options.get(option)) for option, share in p.items() if share >= ROLLED_NEAR * max(p.values())]
    return out


def rolled_only_record(question: str, catalog: Catalog, called: Sequence[tuple[tuple[str, int], str, Col | None]]) -> tuple[dict, dict, dict[str, tuple[tuple[str, int], str, Col, str | None]]]:
    """The questions of which of a row's own rows count ("counting only the money we have received"): of each value of the
    columns of few texts of the tab they stand on, and of a cell with nothing in it, whether the question leaves its rows
    out: (STATE, questions, {question: (the key, the figure's option, the column, the value, folded, None for a blank)})."""
    questions, asked = {}, {}
    for (child_id, key), option, column in called:
        child, (parent_id, named, _lines) = catalog.table(child_id), catalog.parents[(child_id, key)]
        parent, index = catalog.table(parent_id), index_of(child)
        what = ("how many they are" if option == ROLLED_ROWS else "what they are worth in all, each worked out of two columns or more" if column is None
                else f"what '{child.column_name(column.position)[:OPTION_CHARS]}' of them adds up to")
        for position in index.text_columns:
            values = list(dict.fromkeys(held for j, held in enumerate(child.folds[position]) if child.data_mask >> j & 1))
            if position == key or child.columns[position].col < 0 or not 1 < len(values) <= ROLLED_VALUES_MOST or index.groups_of_one(position, child.data_mask):
                continue
            for value in values:
                if len(questions) == ROLLED_ASKED_MOST:
                    break
                shown = "blank" if value is None else f'"{str(child.written[position][child.folds[position].index(value)])[:OPTION_CHARS]}"'
                field = f"only_{len(questions):02d}"
                questions[field] = {"instructions": ROLLED_ONLY_QUESTION.format(name=parent.column_name(named), parent=parent.tab, child=child.tab, what=what, header=child.column_name(position)[:OPTION_CHARS], value=shown),
                                    "criteria": {"y": "left out", NONE: "no: it counts, or the question says nothing of it"}}
                asked[field] = ((child_id, key), option, child.col(position), value)
    return {"question": question} if questions else {}, questions, asked


def rolled_only(asked: Mapping[str, tuple[tuple[str, int], str, Col, str | None]], fields: Mapping[str, Mapping[str, float]]) -> dict[tuple[tuple[str, int], str], list[Condition]]:
    """The conditions those questions keep a figure's rows by, the surest column's first: of each column of which a value is
    left out, the values that count. Where every value of a column is, the one least so counts."""
    read: dict[tuple[tuple[str, int], str, Col], dict[str | None, float]] = {}
    for field, (key, option, column, value) in asked.items():
        read.setdefault((key, option, column), {})[value] = _over_none(fields.get(field) or {}, "y")
    out: dict[tuple[tuple[str, int], str], list[tuple[float, Condition]]] = {}
    for (key, option, column), terms in read.items():
        if max(terms.values()) <= 0:
            continue
        kept = [value for value, term in terms.items() if term <= 0] or [min(terms, key=lambda value: (terms[value], str(value)))]     # noqa: B023
        left, told = sorted(value for value in terms if value not in kept and value is not None), sorted(value for value in kept if value is not None)
        named = Equals(column, told[0]) if len(told) == 1 else OneOf(column, tuple(told)) if told and len(told) <= len(left) else NotEquals(column, left[0], tuple(left[1:])) if left else None
        condition = named if None not in kept else IsBlank(column) if not told else Either(IsBlank(column), named) if named is not None else None
        if condition is None:      # the blank cells alone left out: every value counts
            condition = OneOf(column, tuple(told)) if len(told) > 1 else Equals(column, told[0])
        out.setdefault((key, option), []).append((max(terms.values()), condition))
    return {of: [condition for _term, condition in sorted(held, key=lambda pair: -pair[0])] for of, held in out.items()}


def rolled_line_record(question: str, catalog: Catalog, called: Sequence[tuple[tuple[str, int], str, Col | None]],
                       put_in: Mapping[Col, Col] = MappingProxyType({})) -> tuple[dict, dict, dict[str, tuple[tuple[str, int], dict[str, Col]]]]:
    """Of each key whose rows are added up, which figure of the tab it names the question works every single row out with,
    or picks the rows by: (STATE, questions, {question: (the key, {option: the figure as the key brings it})}). An amount of
    each payment is its rate's percent, a sale stands below its list price and a month under the monthly target, and no
    total of a thing's rows says any of it. Asked by itself, and only where the key brings a figure: none leaves every
    later call as it was. ``put_in`` as rolled_record has it: an amount is one option, whatever currency it is put in."""
    questions, asked = {}, {}
    tabs: dict[str, CatalogTable] = {}
    for key in dict.fromkeys(key for key, _option, _column in called if key in catalog.parents):
        child, parent = catalog.table(key[0]), catalog.table(catalog.parents[key][0])
        options = {f"c{at:02d}": column for at, column in enumerate([column for column in brought_figures(catalog, key) if column not in put_in.values()][:OPTIONS_MOST])}
        if not options:
            continue
        field = f"brought_{len(questions):02d}"
        questions[field] = {"instructions": ROLLED_LINE_QUESTION.format(child=child.tab, parent=parent.tab, key=child.column_name(key[1])),
                            "criteria": {**{option: parent.column_name(catalog.held[(column.table, column.position)][2])[:OPTION_CHARS] for option, column in options.items()}, NONE: "none of them on every single row"}}
        asked[field] = (key, options)
        tabs.update({child.tab: child, parent.tab: parent})
    if not questions:
        return {}, {}, {}
    return {"question": question, "tabs": {tab: [table.column_name(column.position)[:OPTION_CHARS] for column in table.columns if column.col >= 0] for tab, table in tabs.items()}}, questions, asked


def rolled_lines(asked: Mapping[str, tuple[tuple[str, int], Mapping[str, Col]]], fields: Mapping[str, Mapping[str, float]], put_in: Mapping[Col, Col] = MappingProxyType({})) -> dict[tuple[str, int], tuple[Col, ...]]:
    """The figures those questions hold likelier than none, of each key the likeliest and those nearly as likely (a price and
    its discount), each with the column that holds it in the currency the question wants."""
    out = {}
    for field, (key, options) in asked.items():
        p = {option: share for option, share in (fields.get(field) or {}).items() if option != NONE and _over_none(fields[field], option) > 0}
        read = [options[option] for option, share in p.items() if share >= ROLLED_NEAR * max(p.values())]
        out[key] = tuple(dict.fromkeys((*read, *(put_in[column] for column in read if column in put_in))))
    return out


def rolled_columns(called: Sequence[tuple[tuple[str, int], str, Col | None]], only: Mapping[tuple[tuple[str, int], str], Sequence[Condition]], worth: Sequence[tuple[float, Measure]],
                   catalog: Catalog, lines: Mapping[tuple[str, int], tuple[Col, ...]] = MappingProxyType({})) -> tuple[Rolled, ...]:
    """The columns a question needs: each figure called, of all of a row's own rows, and where the question leaves some of
    them out, of those that count: by the surest column that says so, and by all that do. A worth is the likeliest amount
    the amount call reads on that tab (``worth``: amounts_read); none where it reads none. ``lines``: of each key, what is
    read on its rows too (rolled_lines)."""
    out = []
    for key, option, column in called:
        if option == ROLLED_WORTH:
            held = [(term, measure) for term, measure in worth if measure_columns(measure)[0].table == key[0]]
            if not held:
                continue
            column = max(held, key=lambda pair: pair[0])[1]
        conditions = tuple(only.get((key, option), ()))
        out += [Rolled(key[0], key[1], catalog.parents[key][0], column, where, lines.get(key, ())) for where in dict.fromkeys(((), conditions[:1], conditions))]
    return tuple(out)


# ------------------------------------------------------------------------------------------------- the gathered call
# What several tabs each say of one thing, or of one month, side by side: sales less costs month by month, what came in of
# each part against what went out, who was billed more than they paid. Where one tab lists the things once, what the other's
# rows come to is a column of it (the rolled call). Where none does, no line holds both figures and no form of the language
# sets two tabs' totals against each other key by key. A person builds a small table for it, a line for each month or part.
# So the API says whether a question needs one, a line for each what, and what it needs of each tab's rows; the engine works
# the table out (engine/program/rolled.py gathered), and the question is read over a workbook that has it.
GATHERED_QUESTION = (
    "Someone answering this question from the workbook may first need a small table that is no tab of it: a row for each thing that several of its tabs name, or for each month or year that their dates fall in, and "
    "beside it what its own rows of one tab come to and what its own rows of another tab come to. A question needs one where it sets the rows of two tabs against each other one by one: how much is left of each, "
    "who still owes money, which month earned more than it cost, in how many that was so, or what is left of one of them. A row for each what does this question need? none if the rows of one tab say it alone, or if it sets "
    "all the rows of one tab against all the rows of another and asks for nothing of each.")
GATHERED_FIGURE_QUESTION = (
    "In that small table a column says what each one's own rows of '{tab}' come to: how many they are, or what a column of theirs adds up to. Which one does this question need of '{tab}'? What the question counts, picks "
    "or lists in the end is a matter of the small table's lines, not of this column. none if it needs nothing of the rows of '{tab}', or no such table at all.")
GATHERED_DAY_QUESTION = "The rows of '{tab}' hold several dates. By which of them does a row count in its month or year here?"
GATHERED_PERIODS = {"m": (GRAIN_MONTH, "month"), "q": (GRAIN_QUARTER, "quarter"), "y": (GRAIN_YEAR, "year"), "w": (GRAIN_WEEK, "week"), "d": ("", "day")}
GATHERED_THINGS_MOST = 12     # the most columns of things offered, those most tabs name first
GATHERED_TABS_MOST = 8        # and the most tabs asked about
GATHERED_ALIKE = 0.5          # two columns name the same things where the one of fewer has at least this share of its own in the other
GATHERED_SECOND_WITHIN = 4.0  # how far below none a tab's likeliest figure may stand and still be the second one of a table the question needs: about one chance in eight


@dataclass(frozen=True)
class Gathered:
    """A table worked out of several tabs, a line for each thing ``sides`` name, each a tab's column, (its table, its position),
    or for each period (``grain``: names.GRAIN_MONTH and the like, "" for each day) that the days of those columns fall in;
    None where they name things. ``lists``: the tab's column that lists the things once already, (its table, its position):
    then no table is made, and what the others' rows come to stands beside it."""
    sides: tuple[tuple[str, int], ...]
    grain: str | None = None
    lists: tuple[str, int] | None = None


def _tables_of_tabs(catalog: Catalog) -> list[CatalogTable]:
    """The tables that are their tab's one: two of a tab would be told alike, by its name."""
    tables = [table for table in catalog.tables if table.kind == KIND_TABLE and table.lines]
    held = Counter(table.tab for table in tables)
    return [table for table in tables if held[table.tab] == 1]


def _things_named(catalog: Catalog) -> list[Gathered]:
    """The things that several tabs of a workbook name, those of most tabs first: a tab's own column that lists each once and
    that two others name by a key, and the columns of texts, of years or of periods in which two tabs or more hold the
    same ones (GATHERED_ALIKE). Not of a tab and the one whose rows it names: the rolled call asks of these."""
    tables = _tables_of_tabs(catalog)
    listed: dict[tuple[str, int], list[tuple[str, int]]] = {}
    for (child, key), (parent, named, _lines) in catalog.parents.items():
        if child != parent and all(child != table for table, _position in listed.get((parent, named), ())):
            listed.setdefault((parent, named), []).append((child, key))
    out = [Gathered(tuple(sides), None, lists) for lists, sides in listed.items() if len(sides) > 1]
    linked = {frozenset((child, parent)) for (child, _key), (parent, _named, _lines) in catalog.parents.items()} | {frozenset((a, b)) for one in out for (a, _at), (b, _by) in combinations(one.sides, 2)}
    held = []
    for table in tables:
        index = index_of(table)
        for position in (*index.text_columns, *index.year_columns):
            if table.columns[position].col >= 0:
                things = {fold for fold, data in zip(table.folds[position], table.is_data) if fold and data}
                if len(things) > 1:
                    held.append(((table.id, position), things))
    spent: set[tuple[str, int]] = set()
    for at, (first, things) in enumerate(held):
        sides, seen = [first], set(things)
        for other, theirs in held[at + 1:]:
            if first in spent or other in spent or any(other[0] == table for table, _position in sides) or frozenset((first[0], other[0])) in linked:
                continue
            common = len(seen & theirs)
            if common > 1 and common >= GATHERED_ALIKE * min(len(seen), len(theirs)):
                sides.append(other)
                seen |= theirs
        if len(sides) > 1:
            spent.update(sides)
            out.append(Gathered(tuple(sides)))
    return sorted(out, key=lambda one: -len(one.sides))[:GATHERED_THINGS_MOST]     # stable: of as many tabs the first of the workbook


def gathered_record(question: str, catalog: Catalog, put_in: Mapping[Col, Col] = MappingProxyType({})) -> tuple[dict, dict, dict[str, dict]]:
    """The gathered call: (STATE, questions, {question: {option: what it stands for}}): of ``gathered_each`` the table each
    option makes (Gathered), of ``gathered_<at>`` the figure of a tab's rows, (its table, the column added up, None where they
    are counted, its option), and of ``when_<at>`` which of a tab's columns of dates counts. Asked where two tabs or more
    name the same things, or hold dates, and none of these lists them beside a figure of the others'. ``put_in``, and amounts
    written in several currencies: as in the rolled call."""
    things = _things_named(catalog)
    tables = _tables_of_tabs(catalog)
    families = [set(family.members) for family in catalog.tables if family.kind == KIND_FAMILY and len(family.members) > 2]
    dated = [table for table in tables if (index := index_of(table)).date_columns and any(table.columns[position].col >= 0 for position in index.date_columns) and not any(table.id in family for family in families)]
    things = [one for one in things if not any({table for table, _position in one.sides} <= family for family in families)]
    if not things and len(dated) < 2:
        return {}, {}, {}
    named = dict.fromkeys((*(table for one in things for table, _position in one.sides), *(table.id for table in dated if len(dated) > 1)))
    asked = [catalog.table(table_id) for table_id in named][:GATHERED_TABS_MOST]
    each, criteria = {}, {}
    for at, one in enumerate(things):
        first = catalog.table((one.lists or one.sides[0])[0])
        position = (one.lists or one.sides[0])[1]
        some: dict[str, str] = {}     # a few of them, one written two ways told once
        for thing, text, data in zip(first.folds[position], first.written[position], first.is_data):
            if thing and data:
                some.setdefault(thing, str(text))
            if len(some) == 3:
                break
        option = f"t{at:02d}"
        each[option] = one
        criteria[option] = f"each {first.column_name(position)[:OPTION_CHARS]} ({', '.join(text[:OPTION_CHARS] for text in some.values())}, ...), which " + " and ".join(f"'{catalog.table(table).tab}'" for table, _position in one.sides) + " name"
    if len(dated) > 1:
        for option, (grain, words) in GATHERED_PERIODS.items():
            each[option] = Gathered(tuple((table.id, next(position for position in index_of(table).date_columns if table.columns[position].col >= 0)) for table in dated), grain)
            criteria[option] = f"each {words}"
    questions = {"gathered_each": {"instructions": GATHERED_QUESTION, "criteria": {**criteria, NONE: "none: the question needs no such table"}}}
    keys: dict[str, dict] = {"gathered_each": each}
    for at, table in enumerate(asked):
        index = index_of(table)
        apart = {position for position in index.money_apart if table.col(position) not in put_in}
        added = [position for position in index.number_columns if position not in index.year_columns and position not in apart and table.columns[position].col >= 0 and (table.id, position) not in catalog.parents][:OPTIONS_MOST]
        named_so = {f"c{place:02d}": position for place, position in enumerate(added)}
        options: dict[str, Col | None] = {ROLLED_ROWS: None, **{option: put_in.get(table.col(position), table.col(position)) for option, position in named_so.items()}}
        words = {ROLLED_ROWS: f"of each, how many rows of '{table.tab}' it has", **{option: f"what '{table.column_name(position)[:OPTION_CHARS]}' of its rows of '{table.tab}' adds up to" for option, position in named_so.items()}}
        if len(added) > 1 and not apart:
            words[ROLLED_WORTH] = f"what its rows of '{table.tab}' are worth in all, each worked out of two columns or more: a quantity times a price"
        questions[f"gathered_{at:02d}"] = {"instructions": GATHERED_FIGURE_QUESTION.format(tab=table.tab), "criteria": {**words, NONE: f"none: nothing of '{table.tab}'"}}
        keys[f"gathered_{at:02d}"] = {option: (table.id, options.get(option), option) for option in words}
        days = [position for position in index.date_columns if table.columns[position].col >= 0]
        if len(days) > 1 and table in dated and len(dated) > 1:
            questions[f"when_{at:02d}"] = {"instructions": GATHERED_DAY_QUESTION.format(tab=table.tab), "criteria": {f"d{place:02d}": table.column_name(position)[:OPTION_CHARS] for place, position in enumerate(days)}}
            keys[f"when_{at:02d}"] = {f"d{place:02d}": (table.id, position) for place, position in enumerate(days)}
    tabs = {table.tab: [table.column_name(column.position)[:OPTION_CHARS] for column in table.columns if column.col >= 0] for table in asked}
    return {"question": question, "tabs": tabs}, questions, keys


def gathered_called(keys: Mapping[str, dict], fields: Mapping[str, Mapping[str, float]]) -> tuple[Gathered, list[tuple[tuple[str, int], str, Col | None]]] | None:
    """The table the gathered call holds likelier than none that the question needs, of the tabs of which it needs a figure,
    and those figures as the rolled call's are told (rolled_called): (the tab's column that names each line, the option, the
    column added up). None where it needs none, or a figure of one tab alone. A table it needs takes the figures of two
    tabs: where the call holds one tab's alone over none, the likeliest of another's that it holds within
    GATHERED_SECOND_WITHIN of none is the second. "How many classes have more than 10 places left?" held a line for each
    class at 0.97, how many people booked, and of the tab of the places none at 0.50 beside the places at 0.47
    (made-up tabs, 2026-12-29)."""
    said = fields.get("gathered_each") or {}
    each = max(sorted(keys.get("gathered_each", {})), key=lambda option: said.get(option, 0.0), default=None)
    if each is None or _over_none(said, each) <= 0:
        return None
    table: Gathered = keys["gathered_each"][each]
    days = {options[max(sorted(options), key=lambda option: (fields.get(field) or {}).get(option, 0.0))] for field, options in keys.items() if field.startswith("when_")} if table.grain is not None else set()     # noqa: B023
    sides = dict(days) | {held: position for held, position in table.sides if held not in dict(days)}
    told: dict[str, tuple[float, list[str]]] = {}     # of each tab's question the likeliest figure over none, and those held about as likely
    for field, options in keys.items():
        if field == "gathered_each" or field.startswith("when_"):
            continue
        shares = fields.get(field) or {}
        over = {option: _over_none(shares, option) for option in shares if option != NONE and options[option][0] in sides}
        if over:
            likeliest = max(sorted(over), key=lambda option: over[option])     # noqa: B023
            told[field] = over[likeliest], [option for option, score in over.items() if score > 0 and shares[option] >= ROLLED_NEAR * shares[likeliest]] or [likeliest]
    named = [field for field, (score, _options) in told.items() if score > 0]
    second = max((field for field in told if field not in named), key=lambda field: told[field][0], default=None)
    if len(named) == 1 and second is not None and told[second][0] > -GATHERED_SECOND_WITHIN:
        named.append(second)
    called = []
    for field, options in keys.items():
        for held, column, name in (options[option] for option in (told[field][1] if field in named else ())):
            called.append(((held, sides[held]), name, column))
    needed = list(dict.fromkeys(key for key, _option, _column in called))
    return (replace(table, sides=tuple(needed)), called) if len(needed) > 1 else None


# --------------------------------------------------------------------------------------------------- the lists call
# What the question makes of the items a column's cells list, asked only of a workbook holding such a column
# (CatalogTable.list_columns), in a call of its own. A cell "Day, Lee (2)" is one value to every form of the language but a
# count of items: "how many goals did Lee score?" counted the lines of some cells that hold him (7 for 13), "who has worked
# with Ann Lee?" gave the cells that name her, "how many of her cases were shared?" those of one combination (the
# generated sweep over WikiTableQuestions' and other training tables, 2026-12-25). A question about the items is asked of
# the sheet laid out by them (engine/sheet/arranged.py BY_ITEM, BY_PAIR), one that tells lines apart by how many items a
# cell lists of the lines themselves (language.CompareLength).
ITEMS_QUESTION = (
    "What does the question ask of the items the cells of the listing columns hold? each = it names, counts, ranks or adds up those items one by one, "
    "whatever cells they stand in, or asks a figure of one item or of each (who scored the most goals; every language on offer; how many goals a scorer "
    "got; the average price for each tag); beside = who or what stands in the same cell beside an item it names (who has worked with Ann; what comes in a "
    "set with the saw). none if it asks about the rows or about other columns, keeps the rows whose cell holds an item, or wants a cell as it stands.")
ITEMS_OPTIONS = {"ia": "each", "ib": "beside"}
ITEMS_WAYS = {"ia": BY_ITEM, "ib": BY_PAIR}
LISTED_QUESTION = (
    "Does the question tell rows apart by whether their cell in a listing column lists one item or several? one = it keeps, counts or looks for the rows "
    "whose cell lists one item alone (done alone; only one author; not shared); several = the rows whose cell lists more than one (shared; shared by two; "
    "together with somebody; in more than one state); both = it holds the two against each other. none if it does not, or if it states another number of "
    "items (exactly three).")
LISTED_OPTIONS = {"la": "one", "lb": "several", "lc": "both"}
KINDS += (("listed", SLOT_LISTED, {"la": LISTED_ONE, "lb": LISTED_SEVERAL, "lc": (LISTED_ONE, LISTED_SEVERAL)}),)
LISTED_CHARS = 80          # of a cell shown as a list: its items, where an example of a column is told by its start
ITEM_QUESTION = (
    "Which of these items, listed in the cells of a listing column, does the question name, so that it asks about the rows whose cell lists it, alone or beside "
    "others (how many tours had Queen; who knows Python; the dearest film with Ann Lee)? none if it names no item of these.")
ITEMS_OFFERED = 60         # the items of one column offered: all of a column that has no more, else those the question writes a word of


def item_options(question: str, catalog: Catalog) -> dict[str, tuple[str, tuple[str, ...], str]]:
    """{option -> (its text, the listing columns that list the item, the item folded)}: the items of the workbook's listing
    columns the question may name, at most ITEMS_OFFERED a column, those it writes most of first. The value question
    offers whole cells, and "how many tours had Queen" over "Queen, Abba and Kiss" named none (review, 2026-12-26)."""
    words = {*words_of(question)}
    held: dict[tuple[str, str], list[str]] = {}
    for table in catalog.tables:
        index = index_of(table)
        for position in table.list_columns:
            lines, spelled = index.item_lines(position), {}
            for items in table.items(position):
                for item in items or ():
                    spelled.setdefault(fold(item), item)
            written = {item: sum(word in words for word in own) / len(own) for item in lines if (own := words_of(item))}
            offered = sorted((item for item in written if len(written) <= ITEMS_OFFERED or written[item] > 0), key=lambda item: (-written[item], -len(lines[item]), item))
            for item in offered[:ITEMS_OFFERED]:
                held.setdefault((table.columns[position].name, spelled[item]), []).append(Col(table.id, position).name)
    return {f"t{at:03d}": (f'{header} lists "{item}"', tuple(columns), fold(item)) for at, ((header, item), columns) in enumerate(held.items())}


def item_scores(scores: Mapping[str, float], items: Mapping[str, tuple[str, tuple[str, ...], str]], fields: Mapping[str, Mapping[str, float]], catalog: Catalog) -> dict[str, float]:
    """Each item the lists call reads likelier than none joins the reading as a text the cells of its column hold (the
    decoder keeps the cells that list it: item_anchor), at W * (log p - log p(none)), where the mark tells the cells that
    list it, or its letters do: "R" joined to the others by a word stands in "Word" too, and is left to the sheet laid out by its items."""
    out = dict(scores)
    asked = fields.get("item") or {}
    for option, (_text, columns, item) in items.items():
        term = W * (_log(asked.get(option, 0.0)) - math.log(max(asked.get(NONE, 0.0), P_FLOOR)))
        for name in columns if term > 0 else ():
            table_id, _, position = name.rpartition(".")
            index, at = index_of(catalog.table(table_id)), int(position)
            if index.item_mark(at, item) is not None or index.mask(Contains(Col(table_id, at), item, ANYWHERE)) == bitmask(index.item_lines(at)[item], len(index.table.lines)):
                key = coordinate(SLOT_CONTAINS, name, item)
                out[key] = max(out.get(key, 0.0), round(term, SCORE_DIGITS))
    return out


def lists_record(question: str, catalog: Catalog) -> tuple[dict, dict, dict[str, tuple[str, tuple[str, ...], str]]]:
    """The lists call: what the question asks of the items a column's cells list, whether it tells lines apart by a cell
    listing one item or several, and which item it names (item_options, given beside the questions). Its state names each
    such column with a few of its cells that list several, and the workbook's other columns, so an item of another column
    is none of theirs. Empty where no column lists items."""
    listing: dict[tuple[str, tuple[str, ...]], None] = {}
    others: dict[str, None] = {}
    for table in catalog.tables:
        for position, column in enumerate(table.columns):
            if position in table.list_columns:
                cells = dict.fromkeys(text[:LISTED_CHARS] for text, items in zip(table.texts[position], table.items(position)) if items and len(items) > 1)
                listing[(column.name, tuple(cells)[:EXAMPLES])] = None
            elif column.name:
                others[column.name] = None
    if not listing:
        return {}, {}, {}
    state = {"question": question, "columns whose cells list several items": [{"header": header, "cells": list(cells)} for header, cells in listing],
             "other columns": list(others)[:MAX_COLUMNS]}
    named = item_options(question, catalog)
    questions = {"items": {"instructions": ITEMS_QUESTION, "criteria": {**ITEMS_OPTIONS, NONE: "the rows, other columns or whole cells"}},
                 "listed": {"instructions": LISTED_QUESTION, "criteria": {**LISTED_OPTIONS, NONE: "no"}}}
    if named:
        questions["item"] = {"instructions": ITEM_QUESTION, "criteria": {**{option: text for option, (text, _columns, _item) in named.items()}, NONE: "none of these"}}
    return state, questions, named


def items_way(fields: Mapping[str, Mapping[str, float]]) -> str | None:
    """The way of laying the sheet out by its items the question is about (engine/sheet/arranged.py), where the lists call
    holds one likelier than none."""
    asked = fields.get("items") or {}
    best = max(ITEMS_WAYS, key=lambda option: (asked.get(option, 0.0), option))
    return ITEMS_WAYS[best] if asked.get(best, 0.0) > asked.get(NONE, 1.0) else None


# --------------------------------------------------------------------------------------------------- the cells call
# What the question needs of columns that hold one sort of thing each under headings that say whose or when it is
# (peer_records), asked only of a workbook with such columns, in a call of its own. The heading of one is not a value any
# program over the sheet as it lies can return, count or keep, and the cells of several are no column of it: a question of
# either is asked of the sheet laid out by their cells (engine/sheet/arranged.py BY_CELL), and one that reads the cells
# under the one heading it names of the sheet as it lies.
CELLS_QUESTION = (
    "The table has several columns that hold the same sort of thing, each under its own heading, as the state shows. What does the question need of them? headings = it asks which of the "
    "headings something stands under, how many of them, whether something it names stands under a heading it names, or something for each heading (on which days does Ann work; does Ann "
    "work on Friday; in how many cities did she win; how many people came each day; which table does Bo sit at); cells = it takes what stands under several or all of them together, as one "
    "list: who or what it is, how often it stands there, how many there are, which stands there most, or which rows hold each of two things it names, whichever headings they stand under "
    "(how many shifts does Ann work; who won the most; how many sick days were taken; who was never absent; everyone who won; rooms with one adult and one child). none if it reads what "
    "stands under one heading it names (who works on Friday; what was Bo's mark in May), sets two headings it names against each other, or asks about the rows or the table's other columns.")
CELLS_OPTIONS = {"ga": "headings", "gb": "cells"}
CELLS_TABLES = 4          # the first groups of columns shown
CELLS_HEADINGS = 40       # and of each, the first of its headings


def cells_record(question: str, laid: Catalog) -> tuple[dict, dict]:
    """The cells call over the tables laid out by their cells (``laid``): (STATE, questions), the state each group's
    headings, a few of its cells and the headers of the table's other columns. What the question asks its things to stand with
    (STANDS_QUESTION) is asked beside: "how many states are represented by one Republican and one Democratic senator?"
    was read as a question about the rows, and 18 served for 17 by a comparison of the two columns (2026-12-25)."""
    groups = []
    for table in laid.tables[:CELLS_TABLES]:
        *heads, cell = [position for position, column in enumerate(table.columns) if column.col >= table.first]
        headings = dict.fromkeys(" ".join(table.texts[at][i] or "" for at in heads) for i in range(len(table.lines)) if table.texts[cell][i]) if heads else {table.columns[cell].name: None}
        cells = dict.fromkeys(text[:PEER_CHARS] for text in table.texts[cell] if text)
        groups.append({"headings": list(headings)[:CELLS_HEADINGS], "cells under them": list(cells)[:PEER_CELLS],
                       "other columns": [column.name for column in table.columns if 0 <= column.col < table.first][:MAX_COLUMNS]})
    return {"question": question, "tables": groups}, {"cells": {"instructions": CELLS_QUESTION, "criteria": {**CELLS_OPTIONS, NONE: "one heading it names, the rows or other columns"}},
                                                      "stands_with": {"instructions": STANDS_QUESTION, "criteria": {**STANDS_OPTIONS, NONE: "neither"}}}


def cells_way(fields: Mapping[str, Mapping[str, float]]) -> str | None:
    """The way of laying the sheet out by the cells of its peer columns, where the cells call holds the question likelier
    about their headings, about what stands under several of them, or about what stands with every one of several things,
    than not."""
    def held(field: str, options: Mapping[str, str]) -> bool:
        asked = fields.get(field) or {}
        return sum(asked.get(option, 0.0) for option in options) > asked.get(NONE, 1.0)
    return BY_CELL if held("cells", CELLS_OPTIONS) or held("stands_with", STANDS_OPTIONS) else None


# --------------------------------------------------------------------------------------------------- the marks call
# Some cells of a column have a mark the others lack ("@ Elm" and "Oak", "c. 1850" and "1862", "Ann Lee*" and "Bo Day":
# engine/sheet/values.py cell_marks), and what it says is of the row. A question names what it says, never the mark:
# "the average attendance for the road games" was answered from the lines of the two opponents the reading named for
# "road", 15,265 for 18,994 (the generated sweep over WikiTableQuestions' training tables, 2026-12-25). So each mark of the
# workbook is asked about, over the question and a few cells of either kind, in a call of its own.
MARK_QUESTION = (
    "In the column {header}, some rows' cells are written with the mark {mark} and the others without it, as the state shows. First read what the mark says of a row in such a table. "
    "Does the question tell rows apart by that, whatever words it uses? with = it is about the rows whose cell has the mark; without = about the rows whose cell does not have it; "
    "both = it sets the two kinds of rows against each other or asks about each kind. none if it is about all rows, or tells them apart by anything else.")
MARK_OPTIONS = {"ma": "with", "mb": "without", "mc": "both"}
MARK_READ = {"ma": (MARK_WITH,), "mb": (MARK_WITHOUT,), "mc": (MARK_WITH, MARK_WITHOUT)}
MARKS_MOST = 6             # the marks one call asks about, in table and column order
MARKED = f"{SLOT_MARKED}:"


def marks_record(question: str, catalog: Catalog) -> tuple[dict, dict, dict[str, list[tuple[str, str]]]]:
    """The marks call: for each mark that tells a column's cells apart (CatalogTable.marks), which of the two kinds of
    row the question is about, if either: (STATE, questions, {field: the (column, mark) pairs it asks of}). One mark of
    several tables' columns headed alike is asked about once. All empty where no column has a mark."""
    held: dict[tuple[str, str, str], tuple[list, list, list]] = {}
    for table in catalog.tables:
        for position, marks in table.marks.items():
            texts = [text for text in dict.fromkeys(table.texts[position]) if text]
            for mark, place in marks:
                columns, having, lacking = held.setdefault((table.columns[position].name, mark, place), ([], [], []))
                columns.append((Col(table.id, position).name, fold(mark)))
                for text in texts:
                    cells = lacking if without_marks(text, ((mark, place),)) == text else having
                    if len(cells) < EXAMPLES and text[:CELL_CHARS] not in cells:
                        cells.append(text[:CELL_CHARS])
    asked = list(held.items())[:MARKS_MOST]
    if not asked:
        return {}, {}, {}
    state = {"question": question, "marks": [{"column": header, "mark": mark, "cells with it": having, "cells without it": lacking} for (header, mark, _place), (_columns, having, lacking) in asked]}
    questions = {f"mark_{at}": {"instructions": MARK_QUESTION.format(header=json.dumps(header, ensure_ascii=False), mark=json.dumps(mark, ensure_ascii=False)),
                                "criteria": {**MARK_OPTIONS, NONE: "all rows, or rows told apart by something else"}} for at, ((header, mark, _place), _cells) in enumerate(asked)}
    return state, questions, {f"mark_{at}": columns for at, (_key, (columns, _having, _lacking)) in enumerate(asked)}


def marked_fields(fields: Mapping[str, Mapping[str, float]], mapping: Mapping[str, Sequence[tuple[str, str]]]) -> dict[str, Mapping[str, float]]:
    """The marks call's answers by the column and the mark each is of, marked:<column>=<mark>, as marked_scores reads them."""
    return {f"{MARKED}{column}={mark}": fields[field] for field, columns in mapping.items() if fields.get(field) for column, mark in columns}


def marked_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The kind of row a question is about by a mark of its cells joins the reading where the API holds one likelier than
    none, as marked:<column>=<with or without>=<mark> at W * (log p - log p(none)): the likeliest of the three alone, for
    both kinds two names."""
    out = dict(scores)
    for field, probabilities in fields.items():
        if not field.startswith(MARKED):
            continue
        column, _, mark = field[len(MARKED):].partition("=")
        best = max(MARK_READ, key=lambda option: (probabilities.get(option, 0.0), option))
        term = W * (_log(probabilities.get(best, 0.0)) - math.log(max(probabilities.get(NONE, 0.0), P_FLOOR)))
        if term > 0:
            out.update({coordinate(SLOT_MARKED, column, how, mark): round(term, SCORE_DIGITS) for how in MARK_READ[best]})
    return out


# ------------------------------------------------------------------------------------------------- the figures call
# A column's cells can write two figures with a dash between them ("W 27–21", "97-43", "1936–1967": CatalogTable.joined),
# and what the two say of a line together stands in no header: a margin, a tie, the share won, the years between. Each
# figure is a column of its own, "Result #1", "Result #2", and the reading and the lines call, shown those names, held one
# of them against the number, or named neither: "how many of the games were decided by a single run" was answered 1, for
# 13, and "what percentage finished as a draw" 17.39, for 28.26 (the generated sweep over WikiTableQuestions' training
# tables, 2026-12-25). So the two are asked about by the column that writes them, over a few of its cells, in a call of
# its own.
TOGETHER_QUESTION = (
    "Each cell of the column {header} writes two figures with a dash between them, as the state shows. First read what the two say of a row in such a table (one side's score and the "
    "other's, wins and losses, a first and a last year). What does the question ask of the two together? apart = how far apart they are, or by how much the one passes the other (the margin; "
    "the closest result; how long it lasted); part = one of them as a share of both added (the percentage of games won, from wins and losses); both = the two added up (the goals of both sides; "
    "games played, from wins and losses). none if it asks about one of the two alone, about which is the higher, about the cell as it stands or about other columns.")
TOGETHER_OPTIONS = {"fa": "apart", "fb": "part", "fc": "both"}
TOGETHER_KEPT_QUESTION = (
    "Each cell of the column {header} writes two figures with a dash between them, as the state shows. Does the question keep, count or look for rows by what the two say together? "
    "equal = the rows whose two figures are the same (a draw; the scores level); unequal = the rows whose two figures are not the same, whichever is the higher (no draw; somebody won); one = the rows whose two figures are exactly one apart (by a single goal; by one vote); number = the rows whose two "
    "figures are another number apart that the question states, or more or less than it (by three or fewer; by more than 20); sum = the rows whose two figures added up come to a number the question states, or to more or less "
    "than it (at least 60 points between the two teams; over 100 games played); share = the rows where one of the two is above or below a share of both that the question states (won more than 60 percent of its games). "
    "none if it keeps rows by which of the two is the higher, by one of them alone or by anything else.")
TOGETHER_KEPT_OPTIONS = {"ka": "equal", "kb": "one", "kc": "number", "kd": "sum", "ke": "share", "kf": "unequal"}
JOINED_MOST = 4            # the columns one call asks about, in table and column order
JOINED = "joined:"


def figures_record(question: str, catalog: Catalog) -> tuple[dict, dict, dict[str, list[tuple[str, tuple[int, ...]]]]]:
    """The figures call: for each column whose cells join two figures or three by a dash (CatalogTable.joined), what the
    question makes of them together, and whether it keeps lines by that: (STATE, questions, {field: the (table, figures'
    positions) it asks of}). Several tables' columns headed alike are asked about once. All empty where no column joins
    figures."""
    held: dict[str, tuple[list, list]] = {}
    others: dict[str, None] = {}
    for table in catalog.tables:
        figures = {at for joined in table.joined.values() for at in joined}
        for position, column in enumerate(table.columns):
            if position in table.joined:
                columns, cells = held.setdefault(column.name, ([], []))
                columns.append((table.id, table.joined[position]))
                cells.extend(text[:CELL_CHARS] for text in dict.fromkeys(table.texts[position]) if text)
            elif column.name and position not in figures:
                others[column.name] = None
    asked = list(held.items())[:JOINED_MOST]
    if not asked:
        return {}, {}, {}
    state = {"question": question, "columns": [{"column": header, "cells": list(dict.fromkeys(cells))[:EXAMPLES]} for header, (_columns, cells) in asked],
             "other columns": list(others)[:MAX_COLUMNS]}
    questions: dict = {}
    for at, (header, _held) in enumerate(asked):
        named = json.dumps(header, ensure_ascii=False)
        questions[f"together_{at}"] = {"instructions": TOGETHER_QUESTION.format(header=named), "criteria": {**TOGETHER_OPTIONS, NONE: "one of the two alone, the cell as it stands or something else"}}
        questions[f"kept_{at}"] = {"instructions": TOGETHER_KEPT_QUESTION.format(header=named), "criteria": {**TOGETHER_KEPT_OPTIONS, NONE: "no rows kept so"}}
    return state, questions, {f"{name}_{at}": columns for at, (_header, (columns, _cells)) in enumerate(asked) for name in ("together", "kept")}


def figures_fields(fields: Mapping[str, Mapping[str, float]], mapping: Mapping[str, Sequence[tuple[str, tuple[int, ...]]]]) -> dict[str, Mapping[str, float]]:
    """The figures call's answers by what each is asked of, joined:<question>=<table>=<the figures' positions>, as figures_scores reads them."""
    return {f"{JOINED}{field.partition('_')[0]}={table}={','.join(map(str, figures))}": fields[field] for field, columns in mapping.items() if fields.get(field) for table, figures in columns}


def figures_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """What the question makes of the figures one cell joins, where the API holds it likelier than none, at W * (log p -
    log p(none)). Lines kept by what the two say, each figure a condition's column: level or not, as one figure equal to
    the other or another than it (pair:same, pair:differ); one apart, figures:one; another number apart, their sum or one's share of them, held against a
    number the question states (kept_scores). Otherwise a figure of the two is asked for, each a measure: how far apart
    they are (pair_scores), both added, the sum of the two or all three across, or one's share of them all
    (figures:part). A question that keeps its lines by a figure asks it as well only where it is another one ("the goals
    scored in the games won by two or more")."""
    out, stated = dict(scores), _states_number(scores)
    read: dict[tuple[str, str], dict[str, float]] = {}
    for field, probabilities in fields.items():
        if field.startswith(JOINED):
            asked_of, table, positions = field[len(JOINED):].split("=")
            options = TOGETHER_OPTIONS if asked_of == "together" else TOGETHER_KEPT_OPTIONS
            best = max(options, key=lambda option: (probabilities.get(option, 0.0), option))
            term = _over_none(probabilities, best)
            if term > 0 and (stated or options[best] not in ("number", "sum", "share")):
                read.setdefault((table, positions), {})[options[best]] = term
    for (table, positions), terms in read.items():
        figures = [Col(table, int(position)).name for position in positions.split(",")]
        neither = lambda term, held=figures: {figure: (0.0, term) for figure in held}     # noqa: E731
        for said, kind, op in (("equal", PAIR_SAME, EQ), ("unequal", PAIR_DIFFER, NE)):
            if said in terms:
                for name in (coordinate(SLOT_PAIR, kind), coordinate(SLOT_COMPARISON, op), *(coordinate(SLOT_FILTER, figure) for figure in figures[:2]), coordinate(SLOT_COMPARISON, f"{op}@{figures[0]}")):
                    _raise(out, name, terms[said])
        if "one" in terms:
            _raise(out, coordinate(SLOT_FIGURES, FIGURES_ONE), terms["one"])
            for figure in figures[:2]:
                _raise(out, coordinate(SLOT_FILTER, figure), terms["one"])
        for name, op, held in (("number", MINUS, figures[:2]), ("sum", PLUS, figures), ("share", OVER, figures)):
            if name in terms:
                kept_scores(out, op, terms[name], neither(terms[name], held))
        if "apart" in terms and not {"equal", "unequal", "one", "number"} & set(terms):
            pair_scores(out, "gap", terms["apart"], neither(terms["apart"], figures[:2]))
        for name, kept, asked in (("both", "sum", coordinate(SLOT_ROW_OP, PLUS if len(figures) == 2 else ACROSS_OP)), ("part", "share", coordinate(SLOT_FIGURES, FIGURES_PART))):
            if name in terms and kept not in terms:
                _raise(out, asked, terms[name])
                _raise(out, coordinate(SLOT_PEERS, table, positions), terms[name] if name == "both" and len(figures) > 2 else 0.0)
                for figure in figures:
                    _raise(out, coordinate(SLOT_MEASURE, figure), terms[name])
    return out


# ------------------------------------------------------------------------------------------------- the units call
# A quantity a question states in a unit, and a figure it asks for in one (2026-12-25). No reading held a unit: "how many
# trips took more than an hour" counted every trip of a sheet that writes when each began and ended (100,000 for 148),
# "how many movies are longer than 3 hours" every movie of a column of minutes (85,855 for 489), "more than a mile wide"
# every tornado of a column of yards (67,035 for 98), and "what's the average trip in minutes" was answered with 2.05
# for 13.37 (the natural questions over DataBench's training tables, 2026-12-24: none of 8 right, and none of 20 over
# sheets made up for them). The API names the units, in any language; what one is worth in another is arithmetic
# (engine/program/quantities.py).
# The number a question writes in words. The reading call's own question (STATED_NUMBER_QUESTION) offers the whole numbers to
# twenty and three fractions, in the body every recorded answer rests on, so "longer than two and a half hours" was read
# at 0.5, "more than fifty kilometres" at no number, and "more than a third" at none (six made-up sheets: 48 of 60 such
# questions right, 2026-12-25). Here every whole number under a hundred, the common fractions, and one after a small whole
# number; a magnitude after it (forty thousand) is the written call's to read.
WORDED_FRACTIONS = (Fraction(1, 4), Fraction(1, 3), Fraction(1, 2), Fraction(2, 3), Fraction(3, 4))
WORDED_NUMBERS = (*range(100), *WORDED_FRACTIONS, *(whole + part for whole in range(1, 11) for part in (Fraction(1, 4), Fraction(1, 2), Fraction(3, 4))))
WORDED_NUMBER_QUESTION = (
    "Which number does the question write in words rather than in digits: how many it asks to list, or a number it compares a count, an amount, a measure or a share "
    "with (thirty: 30; a dozen: 12; half a kilo: 0.5; three and a half weeks: 3.5; in any language)? A fraction said with a whole number is part of it, and a magnitude word "
    "after it is not (forty thousand: 40; five hundred: 5). none if it writes no such number in words.")
WORDED_UNIT_QUESTION = (
    "In which unit of measure does the question write the number it writes in words (two weeks; half a kilometre; three and a half kilos; a quarter of a litre; in any "
    "language): the unit that number, whole or a fraction, counts? none if it writes no number in words, or that number counts rows, things or people, or is an amount of "
    "money, a percent, a score, a date, a year, a place in an order, or a stretch of the calendar (the last two weeks).")
UNIT_ALONE_QUESTION = (
    "Which unit of measure stands in the question with no number before it, so that it means one of it, to compare a figure of the rows with (parcels over a "
    "kilo; hikes under a kilometre; a course of at least a week; in any language)? ice = it compares a temperature with the point water freezes at, naming no "
    "number. none if each unit of the question follows its number (30 kilos, two weeks, half a kilometre, a quarter of a litre), only names what a figure is counted in or counted "
    "per (the weight in kilos, how many weeks, the price per metre, twice a year), or no unit is written.")
ASKED_UNIT_QUESTION = (
    "In which unit of measure does the question ask for its answer (the average weight in kilos; how many weeks did the longest course last; the total "
    "distance in km; in any language)? none if it names no unit for its answer, or the unit belongs to a number it states (how many parcels weigh over 30 "
    "kilos).")
EACH_UNIT_QUESTION = (
    "In which unit of measure does the question write its number {number} (written in digits or as a word: 0.5 is half, 2 is two): the unit after that "
    "number, or one written after another end of the same range that both ends share (between 2 and 5 kilos)? none if that number counts rows, things or "
    "people, or is an amount of money, a percent, a score, a date, a year, a place in an order, or a stretch of the calendar (the last 30 days).")
# The size a number is written in, every one a language counts by an option of its own: the live calls offer thousands,
# millions, billions and trillions, and "5만원" (fifty thousand won) was read as 5, "3 crore" (thirty million) as 3
# (2026-12-25). Of 78 numbers in fifteen languages the API read all, and 60 of 61 where the sizes not asked about were told
# of none ("80 lakh" as ten thousands). Digits before a sign with a value of its own (万, 億) are multiplied by rule
# (words.WrittenNumbers).
NUMBER_SIZES = {"g02": "hundreds: the number times 100", "g03": "thousands: the number times 1,000", "g04": "ten thousands: the number times 10,000",
                "g05": "hundreds of thousands: the number times 100,000", "g06": "millions: the number times 1,000,000", "g07": "ten millions: the number times 10,000,000",
                "g08": "hundred millions: the number times 100,000,000", "g09": "billions: the number times 1,000,000,000", "g12": "trillions: the number times 1,000,000,000,000"}
EACH_SIZE_QUESTION = (
    "In which size does the question write its number {number}: with a word or a letter after it that makes it that many thousands, ten thousands, millions and so on, "
    "in whatever language? none if that number is written in full, counts something, or is a place, a date or a part of a name.")
WORDED_SIZE_QUESTION = (
    "The question may write a number as a word (two, twenty, half). In which size does it write that number: with a word after it that makes it that many thousands, "
    "ten thousands, millions and so on, in whatever language? none if it writes no number as a word, or writes that number in full.")
HELD_UNIT_QUESTION = (
    'In the table "{table}", the column "{header}" holds numbers. Does each number state {kind}, and in which unit: the one its header or its table names, or, '
    "where neither names one, the one its figures can only be in? none if the column states no {bare} (a count, an amount of money, a score, a code, a year, a "
    "place in a ranking), or nothing tells the unit.")
# The groups a question sorts rows into that no column of a sheet lists (names.GROUP_GRAINS), read of the question alone
# in the same call (2026-12-25): "total amount by quarter" was answered by month, "which week had the most orders" by
# day, "how many albums came out in each decade" with a count for every year and "donors in each ten-year age band" with
# one for every age, none of 25 such questions right over sheets made up for them. The API names the groups, in any
# language; how wide each is, where the question says so; the ranges it writes out one by one are read off its own
# numbers (words.ranges_read), and which of them it means where they read more than one way.
SORTED_GROUPS_QUESTION = (
    "Into which groups that no column of a sheet lists does the question sort the rows: to give a figure for each group (sales by quarter; films per "
    "decade; donors by ten-year age group), to say which group has the most or the least (our busiest week), to count or keep groups by their figure (how "
    "many weeks had over 20 visits), or to average over them (visits per week on average)? none if it sorts them by a column's own values (by region, by "
    "age), by single days, months or years, sorts them into no groups, or names such a stretch only to keep rows (sales in the third quarter, orders last "
    "week, films of the 1980s).")
SORTED_GROUPS = {
    "g00": "quarters: three months of a year each", "g01": "weeks: seven days each", "g02": "half-years: six months each", "g03": "decades: ten years each",
    "g04": "weekdays against weekends",
    "g05": "ranges of a number, or runs of years, all equally wide, of a width the question states (ages in tens, prices in steps of 100, five-year periods)",
    "g06": "ranges of a number that the question writes out one by one (18-34, 35-54, 55 and over)",
    "g07": "ranges of a number whose width the question does not state: a group, band, bracket, class or tier of an amount, an age or a size (by age group, by price range)"}
GROUPS_READ = {"g00": GRAIN_QUARTER, "g01": GRAIN_WEEK, "g02": GRAIN_HALF, "g03": f"{GRAIN_YEARS}:10", "g04": GRAIN_WEEKEND}     # an option of one kind of groups -> the grain
GROUPS_WIDE, GROUPS_WRITTEN, GROUPS_UNSTATED = "g05", "g06", "g07"
RANGES_QUESTION = (
    "Which ranges of a number does the question list, one after another, to sort rows into: a figure for each of them, or the best of them? A number that only limits which rows count at all (of the "
    "members over 18; with at least 10 visits) ends none of the ranges it lists. none if it lists no such ranges, or keeps the rows of any of them together in one figure.")
GROUP_WIDTH_QUESTION = (
    "If the question sorts the rows into equally wide ranges of a number or runs of years (ages in tens, price buckets of 500, five-year periods), how wide "
    "is each? none if it states no width, or sorts them into no such ranges.")
GROUP_WIDTHS = (1, 2, 5, 10, 15, 20, 25, 50, 100, 200, 250, 500, 1000, 5000, 10000, 100000, 1000000)     # offered beside the numbers the question writes
WIDTH_MAGNITUDES = (1, 1000, 10000, 100000, 1000000)     # and those at the sizes a width is written in ("bands of 20k", "de 20 mille", "5만원 단위")
YEARS_WIDE = 1000     # a run of years is of whole years, and of fewer than this
UNSTATED_WIDTH = coordinate(SLOT_GRAIN, GRAIN_WIDTH)     # read where the question sorts by ranges and states no width (group_scores)
RANGES_TOLD = "how it may group rows"     # the rule's name in the STATE of the choice over such readings (choice_told)
RANGES_RULE = ("A question may name ranges of a number without their width: an age group, a price band. Where no column of the sheet holds such groups, a "
               "reading gives the ranges a round width that suits the column's numbers, and any such width answers the question.")
# Groups kept by how many different members of another group each goes with, not by its rows (2026-12-25). The kinds
# call's question asks how many rows a group has, and "how many students came to only one class" was answered with 1,
# likely correct, the students of one row, where four came to one class (five made-up sheets: 4 of 18 such questions
# wrong, 2 of them unwarned).
DIFFERENT_QUESTION = (
    "Does the question keep the members of one group (customers, shops, products) by how many different members of another each of them goes with: customers who bought in more than one shop, "
    "teachers who teach only one subject, parts that come from at least three suppliers? Choose how it states that number of different ones. none if it keeps them by how many rows, orders or "
    "events they have (customers with more than 3 orders), by an amount, or keeps nothing by such a number: it asks how many different ones each has, or which has the most.")
DIFFERENT_OPTIONS = {"k00": "more than one different one", "k01": "only one: a single one, or always the same one",
                     "k02": "another number of different ones, which it states (at least 3, exactly 2, more than 5)"}
DIFFERENT_OF = {"k00": KEPT_REPEATED, "k01": KEPT_SINGLE, "k02": COUNT}
FREEZING = "ice"               # the option of the point water freezes at: 0 degrees Celsius
FREEZING_UNIT = "degrees Celsius"
AS_WORDS_QUESTION = ("Does the question keep the rows of a table by a word, a name or letters that it states of their text? If so, how must what "
                   "it states stand in the text of a row?")
AS_A_WORD, AS_LETTERS = "w00", "w01"
AS_WORDS_OPTIONS = {AS_A_WORD: "as a word or name of its own somewhere in the text, so that a longer word that merely holds the same letters does not count "
                                   "(titles with the word love, the surname Smith, reviews that mention Paris)",
                  AS_LETTERS: "as letters anywhere in the text, inside longer words too (names containing 'ann', the letters 'ove', words that begin with th)",
                  "w02": "alone, with nothing else beside it, where other rows list it beside others (made only in France, drama and no other genre)",
                  "w03": "as the value or category a row has (people in York, paid by card, students of law, red cars)"}
# The two ends of an order, read of the question alone in the same call (2026-12-25). The order call's place question asks
# for the second to the fifth "when the items are ranked by a figure or a count", and read none of "who made the second to
# last call", "which order came right before the latest one" and "which badge was the second one ever scanned" as one
# (none at 0.95 and above). The kinds call asks for "the number of days" between a column's earliest and latest date, and
# read hours, minutes or weeks between them as no such thing (0.93, 0.92, 0.43). Each of the two below read 45 phrases of
# 45 right in four languages, at 0.92 and above.
ROW_PLACE_QUESTION = (
    "When rows stand in an order, of time or as the sheet lists them, a question may want the one that stands at a place counted from an end, other than the very first or the very last: the second to last call, "
    "the order just before the latest one, the third badge ever scanned, the second row. If this question does, which place is it? none if it wants the first or the last one, several of them at once (the last "
    "two, the first five), the one before or after an item it names (the call after Ann's), or a place or rank that a column of the sheet holds (who finished second, the second quarter, the third grade).")
ROW_PLACES = {"p02": "the second from the start: the second one, the one right after the first", "p03": "the third from the start", "p04": "the fourth from the start", "p05": "the fifth from the start",
              "q02": "the second from the end: second to last, last but one, the one right before the last or the latest, the second most recent", "q03": "the third from the end",
              "q04": "the fourth from the end", "q05": "the fifth from the end"}
ROW_PLACES_OF = {option: (LAST if option.startswith("q") else FIRST, int(option[1:])) for option in ROW_PLACES}     # an option -> the end it counts from and the place
SPAN_QUESTION = (
    "Does the question ask how much time passes from the earliest to the latest of the dates or times in one column of a sheet, in any unit: how many hours between the first call and the last one, how many weeks the "
    "sales run, how long from the first order to the most recent? none if it asks for a date or a time itself, for the time between two different columns' dates on a row (from order to delivery), for a total or an "
    "average of durations, or how many different days, weeks or months there were.")
SPAN_OPTIONS = {"s00": "yes, the time from its earliest to its latest"}
LEAST_READ = 10.0 ** -SCORE_DIGITS     # the least a coordinate the reading holds can score
UNIT_FIELDS, UNIT_OF = ("worded_unit", "unit_alone", "asked_unit"), "unit_of_"     # the call's questions that name a unit: these, and each number's own
UNIT_FLOOR = 0.1               # a question can state quantities in two units, and a column's be told by two: each held likelier than none and at least this
HELD_COLUMNS_MOST = 12         # the likeliest number columns asked which unit they count in
UNIT_CELLS = 12                # the cells of each it shows, at even steps down the column
UNIT_HEADERS_MOST = 40         # the headers of a table it names
CERTAIN = round(W * -math.log(P_FLOOR), SCORE_DIGITS)     # what the sheet itself says, no probability of it: a clock column's figures are seconds


@dataclass(frozen=True)
class UnitsRecord:
    """The units call's record: STATE, its questions, the numbers the question writes in digits, each asked which unit
    it is written in ({question: number}), those asked which size each is written in (likewise), the widths its groups can
    have ({option: width}), the number it writes in words and the period it states ({option: coordinate}, both), the ways
    its numbers read as ranges ({option: the places of their ends}, words.ranges_read), and the question with its numbers
    in plain digits."""
    state: dict
    questions: dict
    numbers: dict
    sizes: dict
    widths: dict
    words: dict
    periods: dict
    ranges: dict
    digits: str


@dataclass(frozen=True)
class HeldUnitsRecord:
    """Its second round: STATE, its questions, the number columns each asks the unit of ({question: columns}: one, or
    that column on each of the tabs alike), and the columns whose unit the sheet itself says ({column: unit})."""
    state: dict
    questions: dict
    columns: dict
    known: dict


def units_record(question: str, scores: Mapping[str, float], catalog: Catalog, digits: str | None = None, asked: AskedOn | None = None) -> UnitsRecord | None:
    """The units call, of the question alone: the number it writes in words and the unit of that number, a unit that
    stands alone in it, meaning one of it, the unit it asks its answer in, the unit of each number it writes in
    digits, and the size each number is written in (thousands, ten thousands, millions); into which groups no column
    lists it sorts the rows, how wide they are, and which ranges it lists where its numbers read as such in more ways than
    one; whether it keeps groups by how many different values of another column they hold; how a text it keeps rows by stands in theirs, as a word or as
    letters; which place counted from an end it asks for; whether it asks the time from a column's first date to its
    last; and which period it states, the reading call's own question (stated_period_question), which that call answers
    with the sheet before it. Its units are asked of a workbook holding a column of numbers or of dates, its groups no column lists of the
    same, the time between two ends of one holding a column of dates, and the number in words, the kept groups, the
    standing of a text and the place of one holding a table of two columns, in a call of its own beside the others, so
    that every body they send is the one it was; its answers join the kinds list's reading alone
    (engine/program/answer.py). digits: the question with its numbers in plain digits (Reading.plain); as asked where
    None. asked: the day the question says it is asked on, and the periods it counts from it (asked_on)."""
    counted, dated = _number_columns_most(catalog), _date_columns_most(catalog)
    if all(len(table.columns) < 2 for table in catalog.tables):
        return None
    prefix = f"{SLOT_NUMBER}:"     # at its start: a cell's own text may say "approval number: ..." too
    written = sorted((name[len(prefix):] for name, score in scores.items() if name.startswith(prefix) and score > 0), key=float)[:WRITTEN_NUMBERS_MOST]
    wide = sorted({*GROUP_WIDTHS, *(float(text) * size for text in written if float(text) > 0 for size in WIDTH_MAGNITUDES)})
    widths = {f"w{at:02d}": width for at, width in enumerate(wide)}
    words = {f"n{at:03d}": number for at, number in enumerate(WORDED_NUMBERS)}
    said = lambda number: str(number) if isinstance(number, int) or number.denominator == 3 else number_text(float(number))     # noqa: E731
    questions = {"worded_number": {"instructions": WORDED_NUMBER_QUESTION, "criteria": {**{option: said(number) for option, number in words.items()}, NONE: "no number is written in words"}},
                 "kept_different": {"instructions": DIFFERENT_QUESTION, "criteria": {**DIFFERENT_OPTIONS, NONE: "none"}},
                 "text_stands": {"instructions": AS_WORDS_QUESTION, "criteria": {**AS_WORDS_OPTIONS, NONE: "it keeps no rows by a text"}},
                 "row_place": {"instructions": ROW_PLACE_QUESTION, "criteria": {**ROW_PLACES, NONE: "no such place"}}}
    if dated:
        questions["span"] = {"instructions": SPAN_QUESTION, "criteria": {**SPAN_OPTIONS, NONE: "no"}}
    if counted or dated:
        questions |= {"groups": {"instructions": SORTED_GROUPS_QUESTION, "criteria": {**SORTED_GROUPS, NONE: "no such groups"}},
                      "group_width": {"instructions": GROUP_WIDTH_QUESTION, "criteria": {**{option: f"{width:,.10g}" for option, width in widths.items()}, NONE: "no width"}}}
    ways = ranges_read(digits or question) if counted or dated else ()
    ranges = {f"r{at:02d}": way.ends for at, way in enumerate(ways)} if len(ways) > 1 or not all(way.written for way in ways) else {}
    if ranges:
        questions["listed_ranges"] = {"instructions": RANGES_QUESTION, "criteria": {**{option: ", ".join(band_labels(way.bands)) for option, way in zip(ranges, ways)}, NONE: "none of these"}}
    numbers = {f"{UNIT_OF}{at}": text for at, text in enumerate(written)} if counted or dated else {}
    sized = {f"size_of_{at}": text for at, text in enumerate(written) if 0 < abs(float(text)) < MAGNITUDE_UNDER} if counted else {}
    if counted:
        questions |= {field: {"instructions": asked, "criteria": {**NUMBER_SIZES, NONE: "none of these"}}
                      for field, asked in (("worded_size", WORDED_SIZE_QUESTION), *((field, EACH_SIZE_QUESTION.format(number=text)) for field, text in sized.items()))}
    if counted or dated:
        units = options_of(KINDS_SAID)
        questions |= {"worded_unit": {"instructions": WORDED_UNIT_QUESTION, "criteria": {**units, NONE: "no number in words is in a unit"}},
                      "unit_alone": {"instructions": UNIT_ALONE_QUESTION, "criteria": {**units, FREEZING: "the freezing point of water", NONE: "none stands alone"}},
                      "asked_unit": {"instructions": ASKED_UNIT_QUESTION, "criteria": {**units, NONE: "no unit is named for the answer"}},
                      **{field: {"instructions": EACH_UNIT_QUESTION.format(number=text), "criteria": {**units, NONE: "that number is in no unit"}} for field, text in numbers.items()}}
    dates: dict = {}
    periods = stated_period_question(dates, scores, catalog, digits or question, asked)
    questions |= {field: asked for field, asked in dates.items() if field == "stated_period"}
    return UnitsRecord({"question": question, **sheets_told(catalog)}, questions, numbers, sized, widths, {option: coordinate(SLOT_NUMBER, number_text(float(number))) for option, number in words.items()}, periods, ranges, digits or question)


def _units_read(probabilities: Mapping[str, float] | None, floor: float = UNIT_FLOOR) -> dict[str, float]:
    """The options of one of the units call's questions the API holds likelier than none, and at least ``floor``, each
    at W * (log p - log p(none)), likeliest first."""
    probabilities = probabilities or {}
    none = probabilities.get(NONE, 0.0)
    held = [option for option, p in probabilities.items() if option != NONE and p > none and p >= floor]
    return {option: _over_none(probabilities, option) for option in sorted(held, key=lambda option: (-probabilities[option], option))}


def _worded_read(fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """The numbers the question writes in words, as _units_read reads the options of their question; where it reads none
    and the call names the unit of such a number, each against that question's none. "One to two weeks" shares the one
    question between its two ends, 0.23 and 0.22, and no number has 0.53, while the number written in words counts weeks
    at 0.91: ten loans of two weeks or more, for the nine of one to two (a made-up sheet, 2026-12-27)."""
    numbers, unit = fields.get("worded_number") or {}, fields.get("worded_unit") or {}
    return _units_read(numbers) or (_units_read({**numbers, NONE: unit.get(NONE, 0.0)}) if _units_read(unit) else {})


def held_units_record(question: str, scores: Mapping[str, float], catalog: Catalog, fields: Mapping[str, Mapping[str, float]]) -> HeldUnitsRecord | None:
    """The units call's second round, over the sheet, where its first read a unit of some kind (a time, a length): which
    unit of that kind each of the likeliest number columns (HELD_COLUMNS_MOST, by the stock reading's filter and
    measure) counts in, going by its header, its table's name and headers, and some of its cells. A column the tabs
    alike all hold is one (_columns_said), asked of the likeliest of them: a year of monthly tabs spent every place on
    copies of three, and "over all twelve months, how many deliveries took more than two hours" held minutes against 2.
    A clock column's figures are seconds by the sheet's own reading (CatalogTable.durations) and are not asked. None
    where no unit is read."""
    kinds = {TEMPERATURE if option == FREEZING else OPTIONS[option].kind
             for field, probabilities in fields.items() if field in UNIT_FIELDS or field.startswith(UNIT_OF) for option in _units_read(probabilities)}
    if not kinds:
        return None
    columns, known, places = [], {}, {table.id: at for at, table in enumerate(catalog.tables)}
    for one in _columns_said(scores, catalog):
        schemas: list[tuple[list[str], list]] = []     # the tables of one schema, not one that only stands beside them
        for table_id, position in one.held.items():
            table, name = catalog.table(table_id), Col(table_id, position).name
            index, headers = index_of(table), [column.name for column in table.columns if column.name]
            if position in index.number_columns and position in table.durations:
                known[name] = SECONDS
            elif position in index.number_columns and position not in index.year_columns:
                held = next((held for names, held in schemas if one_schema(names, headers)), None)
                if held is None:
                    schemas.append((headers, held := []))
                held.append((-max(scores.get(coordinate(slot, name), -math.inf) for slot in (SLOT_FILTER, SLOT_MEASURE)), places[table_id], position))
        columns.extend(sorted(held) for _headers, held in schemas)
    asked = sorted(columns)[:HELD_COLUMNS_MOST]     # each led by the likeliest of the columns alike, the one it is asked of
    tables = []
    for at, table in enumerate(catalog.tables):
        held = sorted(position for (_likely, of, position), *_alike in asked if of == at)
        if held:
            tables.append({"table": table.tab, "columns": [column.name for column in table.columns[:UNIT_HEADERS_MOST]],
                           "cells": {table.columns[position].name: _unit_cells(table, position) for position in held}})
    questions, of = {}, {}
    for kind in (kind for kind in KINDS_SAID if kind in kinds):
        bare = KINDS_SAID[kind].split(" ", 1)[1]
        for alike in sorted(asked, key=lambda alike: alike[0][1:]):
            (_likely, at, position), table, field = alike[0], catalog.tables[alike[0][1]], f"held_{len(questions):02d}"
            of[field] = tuple(Col(catalog.tables[where].id, there).name for _likely, where, there in sorted(alike, key=lambda item: item[1:]))
            questions[field] = {"instructions": HELD_UNIT_QUESTION.format(table=table.tab, header=table.columns[position].name, kind=KINDS_SAID[kind], bare=bare),
                                "criteria": {**options_of((kind,)), NONE: f"no {bare}"}}
    return HeldUnitsRecord({"question": question, "tables": tables}, questions, of, known)


def _unit_cells(table, position: int) -> list:
    """Some of a number column's cells, at even steps down its data lines (UNIT_CELLS): a plain number to six digits, a
    figure the sheet writes with words as written ("12 km")."""
    held = [i for i, number in enumerate(table.numbers[position]) if number is not None and table.is_data[i]]
    shown = []
    for i in held[::max(1, len(held) // UNIT_CELLS)][:UNIT_CELLS]:
        if position in table.told:
            shown.append(table.told[position][i][:CELL_CHARS])
            continue
        number, text = table.numbers[position][i], table.texts[position][i]
        shown.append(float(f"{number:.6g}") if text is None or text == number_text(number) else text[:CELL_CHARS])
    return shown


def unit_scores(scores: Mapping[str, float], units: tuple[UnitsRecord, Mapping[str, Mapping[str, float]], HeldUnitsRecord | None, Mapping[str, Mapping[str, float]]]) -> dict[str, float]:
    """What the units call reads, in the kinds list's reading: in_unit:<number>=<unit> for each number the question
    states in a unit, in_unit:1=<unit> for a unit that stands alone and 0 degrees Celsius for the freezing point,
    asked_unit:<unit> for the unit of the answer, and held_unit:<column>=<unit> for the unit a column counts in. A number
    written in digits is in the unit its own question reads, and so is that number at a magnitude ("1.5 thousand km" is
    1,500 of them); any other the reading holds, one written in words ("two hours"), in the unit that one is read in."""
    record, fields, second, held_fields = units
    out = dict(scores)
    own = {text: _units_read(fields.get(field)) for field, text in record.numbers.items()}
    sizes = {Fraction(10) ** power for power in MAGNITUDES.values()}

    def read(text: str) -> dict[str, float]:
        written = text if text in own else next((asked for asked in own if float(asked) and Fraction(text) / Fraction(asked) in sizes), None)
        return worded if written is None else own[written]
    alone, worded = _units_read(fields.get("unit_alone")), _units_read(fields.get("worded_unit"))
    for name, score in scores.items():
        text = name.partition(f"{SLOT_NUMBER}:")[2] if name.startswith(f"{SLOT_NUMBER}:") and score > 0 else ""
        for option, term in read(text).items() if text else ():
            out[coordinate(SLOT_IN_UNIT, text, OPTIONS[option].name)] = term
    for option, term in alone.items():
        name = coordinate(SLOT_IN_UNIT, 0, FREEZING_UNIT) if option == FREEZING else coordinate(SLOT_IN_UNIT, 1, OPTIONS[option].name)
        out[name] = max(out.get(name, 0.0), term)
    for option, term in _units_read(fields.get("asked_unit")).items():
        out[coordinate(SLOT_ASKED_UNIT, OPTIONS[option].name)] = term
    if second is not None:
        for field, columns in second.columns.items():
            for option, term in _units_read(held_fields.get(field)).items():
                out.update({coordinate(SLOT_HELD_UNIT, column, OPTIONS[option].name): term for column in columns})
        for column, unit in second.known.items():
            out[coordinate(SLOT_HELD_UNIT, column, unit)] = CERTAIN
    return out


def stated_period_scores(scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], units: tuple | None = None) -> dict[str, float]:
    """The period the question states, as the reading call reads it (added_scores), of the two sides of a day or a year it
    writes in digits the likelier alone (likelier_side). In the kinds list's reading, at no more than the question alone
    states it (``units``: the units call's answer to the same question; which side of a day it states is the reading
    call's and the side call's to say), and not at all where it states none: a workbook with a sheet for each month tells the reading call which month is in view, and
    "which invoice was issued first" was read as March's own (0.985) and answered with the first of that month, over the
    February invoice that stands on the March sheet (made-up workbooks, 2026-12-25: such a month in 17 of 125 questions;
    asked of the question alone, over 47 phrases in seven languages, it was read right in all)."""
    sides = lambda periods: [(kept, left) for kept, left, *_ in _side_pairs(periods)]     # noqa: E731
    out = added_scores(scores, record.periods, likelier_side(fields.get("stated_period") or {}, sides(record.periods)))
    if units is None:
        return out
    stated = dict(units[1].get("stated_period") or {})
    for pair in sides(units[0].periods) if stated else ():
        stated.update(dict.fromkeys(pair, sum(stated.get(option, 0.0) for option in pair)))
    alone = added_scores({}, units[0].periods, stated)
    return {name: score if name in scores else min(score, alone[name]) for name, score in out.items() if name in scores or name in alone}


def number_words_scores(scores: Mapping[str, float], units: tuple[UnitsRecord, Mapping[str, Mapping[str, float]], HeldUnitsRecord | None, Mapping[str, Mapping[str, float]]]) -> dict[str, float]:
    """The number the question writes in words, as the units call reads it, in the reading that holds those it writes in
    digits; nothing where it reads none."""
    record, fields = units[0], units[1]
    read = {record.words[option]: term for option, term in _worded_read(fields).items()}
    return {**read, **scores} if read else {}


def sized_scores(scores: Mapping[str, float], units: tuple[UnitsRecord, Mapping[str, Mapping[str, float]], HeldUnitsRecord | None, Mapping[str, Mapping[str, float]]], scales: Collection[int]) -> dict[str, float]:
    """Each number the question writes at the size its own question reads it in (EACH_SIZE_QUESTION; the one written in
    words, WORDED_SIZE_QUESTION), beside the number as written, as a magnitude joins (magnitude_scores). At the likeliest
    alone, but of one the question writes more than once ("between 1 lakh and 1 crore"), which stands at each: one number
    is written in one size, and a list holds a column against it at one (decoder.numbers_on), the largest its cells reach.
    "More than fifty thousand people" was read in thousands at 0.63 and in ten thousands at 0.19, and listed above 500,000
    and not above 50,000 (made-up sheets, 2026-12-26)."""
    record, fields = units[0], units[1]
    numbers, out = f"{SLOT_NUMBER}:", dict(scores)
    asked = {field: {coordinate(SLOT_NUMBER, text)} for field, text in record.sizes.items()}
    asked["worded_size"] = {record.words[option] for option in _worded_read(fields)}
    said = digits_stated(record.digits)
    for field, held in asked.items():
        own = {name: score for name, score in scores.items() if not name.startswith(numbers) or name in held}
        read = list(_units_read(fields.get(field)))
        for option in read if field in record.sizes and said.count(float(record.sizes[field])) > 1 else read[:1]:
            for name, score in magnitude_scores(own, {option: 1.0}, scales, True).items():
                out.setdefault(name, score)
    return out


def as_words_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """as_words:word, where the units call holds likelier than none that a text the question states stands in the cells it
    keeps as words of its own: at as much as that is likelier than letters inside a longer word, and the least a
    coordinate scores where it is not, so that both readings stand on the list ("titles that start with 'The '")."""
    probabilities = fields.get("text_stands") or {}
    if AS_A_WORD not in _units_read(probabilities):
        return dict(scores)
    others = max(probabilities.get(AS_LETTERS, 0.0), probabilities.get(NONE, 0.0))
    return {**scores, coordinate(SLOT_AS_WORDS, AS_WORD): max(LEAST_READ, round(W * (_log(probabilities[AS_A_WORD]) - _log(others)), SCORE_DIGITS))}


def ends_scores(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """What the units call reads of the two ends of an order. A place counted from an end, as the likeliest one it holds:
    nth:<place>, with the end it counts from (order:last and direction:highest from the end, order:first and
    direction:lowest from the start), each at least as likely as the place is. And extent:days, where the question asks
    the time from a column's first date to its last, in whichever unit."""
    out = dict(scores)
    placed = _units_read(fields.get("row_place"))
    if placed:
        option, term = next(iter(placed.items()))
        end, place = ROW_PLACES_OF[option]
        for name in (coordinate(SLOT_NTH, str(place)), coordinate(SLOT_ORDER, end), coordinate(SLOT_DIRECTION, HIGHEST if end == LAST else LOWEST)):
            out[name] = max(out.get(name, 0.0), term)
    for term in _units_read(fields.get("span")).values():
        name = coordinate(SLOT_EXTENT, EXTENT_DAYS)
        out[name] = max(out.get(name, 0.0), term)
    return out


def _spent_on_width(scores: Mapping[str, float], width: float, term: float, question: str, worded: Collection[float]) -> dict[str, float]:
    """A reading of a question whose groups it states to be ``width`` wide, read at ``term``: the number that says so,
    written once, in digits or in words (``worded``), is as much less likely a condition's or a count (number:<width>,
    in_unit:<width>=<unit>) as it is likelier than none a width. Read as both, "average minutes for each gender in each
    10-year age group" kept the lines "where Minutes is other than 10 years", at a higher score than the figure with no
    condition (2026-12-25). Written twice, each has its own."""
    out = dict(scores)
    for text in [name.partition(":")[2] for name, score in scores.items() if name.startswith(f"{SLOT_NUMBER}:") and score > 0]:
        if width in {float(text) * size for size in WIDTH_MAGNITUDES} and times_stated(question, float(text)) + (float(text) in worded) < 2:
            for name in scores:
                if name == coordinate(SLOT_NUMBER, text) or name.startswith(f"{SLOT_IN_UNIT}:{text}="):
                    out[name] = round(out[name] - term, SCORE_DIGITS)
    return out


def _stated_in(record: UnitsRecord, fields: Mapping[str, Mapping[str, float]]) -> dict[str, tuple[float, str]]:
    """What the units call reads each number the question writes in digits to be multiplied by, 0 where it is written in
    full, and the unit it is stated in, "" for none: the likeliest of each question."""
    likeliest = lambda field: next(iter(_units_read(fields.get(field))), None)     # noqa: E731
    sizes = {text: 10.0 ** MAGNITUDES[option] for field, text in record.sizes.items() if (option := likeliest(field)) is not None}
    units = {text: OPTIONS[option].name for field, text in record.numbers.items() if (option := likeliest(field)) is not None}
    return {text: (sizes.get(text, 0.0), units.get(text, "")) for text in {**sizes, **units}}


def group_scores(scores: Mapping[str, float], units: tuple[UnitsRecord, Mapping[str, Mapping[str, float]], HeldUnitsRecord | None, Mapping[str, Mapping[str, float]]], catalog: Catalog | None = None) -> dict[str, float]:
    """What the units call reads of a question's groups, in the kinds list's reading. Of those no column lists:
    grain:<groups> for each kind it holds; for ranges or runs of years of a stated width, grain:width:<width> and
    grain:years:<width>, read as surely as the less sure of the two answers; for ranges whose width it does not state,
    grain:width beside the grain:width:<width> of each number column of ``catalog`` at its own (index.own_widths); and
    bands:<ranges> for those the question writes out, by its own numbers (words.ranges_read), each in the size and the
    unit its own questions read: where it was asked which it lists those the API picks, unless in those sizes and units
    its numbers alone read as more ranges than any it was asked of. Whether they are its groups at all is then what the
    two questions say between them, the mean of their terms over none: of "how many are under 30 and how many are over
    50" the one said no groups (0.73) and the other these two ranges (0.96). One figure asked of rows so sorted is one of
    each range, by the column the question keeps rows by: "how many are under 30 and how many are over 50" is read as a
    count of rows kept by their age, and a count for each range stood low on its list. A number stated as their width is
    a condition's no more (_spent_on_width). Of those kept by how many different values of another column they hold: different:<how>, and
    what the kinds call reads of the same groups by their rows (groups:<how>) is as much less likely as this is likelier
    than none, since a question that keeps them by their rows is none here."""
    record, fields, _second, _held = units
    out = dict(scores)
    different = {DIFFERENT_OF[option]: term for option, term in _units_read(fields.get("kept_different")).items()}
    for kept, term in different.items():
        out[coordinate(SLOT_DIFFERENT, kept)] = term
    for name in [coordinate(SLOT_GROUPS, kept) for kept in DIFFERENT_OF.values()] if different else ():
        if name in out:
            out[name] = round(out[name] - max(different.values()), SCORE_DIGITS)
    read = _units_read(fields.get("groups"))
    for option, grain in GROUPS_READ.items():
        if option in read:
            out[coordinate(SLOT_GRAIN, grain)] = read[option]
    stated = _units_read(fields.get("group_width")) if GROUPS_WIDE in read else {}
    for option, term in stated.items():
        width, term = float(record.widths[option]), min(term, read[GROUPS_WIDE])
        for grain in (GRAIN_WIDTH, *((GRAIN_YEARS,) if width.is_integer() and width < YEARS_WIDE else ())):
            out[coordinate(SLOT_GRAIN, f"{grain}:{number_text(width)}")] = term
        out = _spent_on_width(out, width, term, record.digits, {float(record.words[worded].partition(":")[2]) for worded in _worded_read(fields)})
    if GROUPS_UNSTATED in read and not stated and catalog is not None:
        own = {width for table in _data_tables(catalog) for width in index_of(table).own_widths.values()}
        for name in (UNSTATED_WIDTH, *(f"{UNSTATED_WIDTH}:{number_text(width)}" for width in sorted(own))):
            out[name] = max(out.get(name, 0.0), read[GROUPS_UNSTATED])
    told = fields.get("listed_ranges") if record.ranges else None
    way = max((option for option in told or () if option != NONE), key=lambda option: (told[option], option), default=None)
    sure = (_over_none(fields.get("groups") or {}, GROUPS_WRITTEN) + _over_none(told, way)) / 2 if way is not None and told[way] >= UNIT_FLOOR else 0.0
    if GROUPS_WRITTEN in read or sure > 0:
        ways = {one.ends: one for one in ranges_read(record.digits, stated=_stated_in(record, fields))}
        picked = ways.get(record.ranges[way]) if sure > 0 else None
        unasked = next((one for one in ways.values() if one.written and not (told and one.ends in record.ranges.values())), None)
        if GROUPS_WRITTEN in read and unasked is not None and (picked is None or len(unasked.bands) > len(picked.bands)):
            picked, sure = unasked, read[GROUPS_WRITTEN]
        if told or picked is not None:     # what its writing alone reads as (words.read_question) is one of these ways
            out = {name: term for name, term in out.items() if slot_of(name) != SLOT_BANDS}
        if picked is not None:
            name = coordinate(SLOT_BANDS, picked.name)
            out[name] = max(round(sure, SCORE_DIGITS), 0.0 if told else scores.get(name, 0.0))
            if (figure := out.get(coordinate(SLOT_FORM, AGG), 0.0)) > out.get(coordinate(SLOT_FORM, BREAKDOWN), 0.0):
                out[coordinate(SLOT_FORM, BREAKDOWN)] = figure
                for key, kept in [(coordinate(SLOT_KEY, name.split(":", 1)[1]), term) for name, term in out.items() if slot_of(name) == SLOT_FILTER]:
                    out[key] = max(out.get(key, kept), kept)
    return out


# --------------------------------------------------------------------------------------------------- the cells call
# How the cells of one line stand (2026-12-25). The reading asks which column a question filters by and which value: "how
# many trips start and end in the same zone" names two columns and no value, and was answered with every trip (89,781
# for 4,543), "loans from a bank in another state" with every loan (83,656 for 50,868), "in how many counties are there
# fewer vocational nurses than needed in 2025" with every county (58 for 27); "retail loans in New York that
# defaulted" names a column of amounts by none of its cells, and the condition was dropped (1,140 for 336), as was "she
# said yes but her partner said no" of two columns of 1 and 0 (3,518 for 2,138): the natural questions over DataBench's
# training tables, 2026-12-24.
LINE_CELLS_QUESTION = (
    "Does the question keep, count or take a share of rows by how two cells of the same row stand to each other: both hold the same, they hold different things, one number is above the other, or one "
    "of two dates comes before the other? Pick the two columns and how their cells stand. None if it compares no two cells of one row: a question that keeps rows by a value it names, ranks or totals "
    "rows, or compares groups, does not.")
SAYS_QUESTION = (
    "Which rows does the question keep, count or take a share of by what one column says of them, without writing what the cell holds: the rows a yes or no column says yes (or no) of, the rows with any "
    "of what a column counts (or with none of it), or the rows where a column is filled in (or left blank)? Pick each such column with the side the question means; there may be more than one. None if no "
    "rows are kept so. A question that holds a column against a number it writes (more than 3 of them, over 100, at least 2) keeps rows by that number, not so; a question that asks a column's total, "
    "average, highest, or its figure for each group keeps no rows by it.")
# The side of zero a question takes, where one column of figures holds both: "how many withdrawals were there" over the
# signed amounts of a bank statement was answered with every line of it (96 for 58), "total of all deposits" with what
# was left over, and as many of German, French and Japanese ("Einnahmen", "sorties", "入金"): of 97 questions over ten
# sheets 23 were wrong, three with no warning, and the order call's own question of a sign (SIGN_QUESTION), which sees no
# column, read "fell" and "lost money" but no such name (made-up sheets, 2026-12-25). What stands below zero is the
# sheet's to say and no word's: on a card statement the purchases are the amounts above it. So each side is offered with
# two of its rows as the sheet writes them: of 55 questions over twelve sheets whose signs run either way 54 were read
# right so, and 44 by the side alone.
SIDE_QUESTION = (
    "A column of figures can hold some below zero and some above, the sign telling two kinds of row apart: money taken out and paid in, a loss and a profit, a fall and a rise, goods sent back and sold, "
    "early and late. Does the question keep, count, add up or rank only the rows of one such kind? Pick the column with the side of zero that kind stands on. none if it takes the rows of both kinds "
    "together (a net total, a balance, an average over all rows, the highest or lowest of the column), or if nothing in the question says which kind.")
SIDE_NONE = "no: rows of either sign, or told apart by something else"
SIDE_COLUMNS_MOST = 4          # the likeliest columns on both sides of zero that are offered
SIDE_ROWS = 2                  # the rows shown of each side
SIDE_LINES = 50                # the lines of a side they are chosen among
SIDE_CELLS = 8                 # the most cells shown of a row
# The best, the latest or the first few of every group of rows. The reading holds the question's figure, its direction and
# whether it names rows or a group of them, and asks the form of its answer as one choice, which it fills with a figure
# of each group (0.86 of "who is the highest paid employee in each department"): each department's highest salary was
# the answer, and nobody was named (made-up sheets of five kinds in three languages, 2026-12-25: none of 28 such
# questions right, three of the wrong ones with no warning). What makes the groups is asked here, of the columns that sort
# the rows into fewer groups than there are rows, and of the stretches of a column of days.
EACH_QUESTION = (
    "A question may want a winner, or a few, picked inside every group separately: the highest-paid employee of each department, each customer's latest order, the best-selling product in every region, the "
    "top three students per class. If this question does, which column or stretch of time makes those groups (the department, the customer, the region, the class), not what is picked inside them (the "
    "employee, the order)? none if it picks a winner over all the rows, or wants only a number for each group and not who or what it belongs to (the highest salary in each department, orders per customer).")
# The rows a question takes from an end of time. The reading asks what a question filters by and what it measures, and holds
# the date of "entries of the 5 newest logs" for the first (0.92) and nothing for the second (0.94), as it does "les 3
# dernières sessions" and "第一筆訂單" (the first order): the rows of one date were listed, or the first rows of the sheet
# in the order they stand in, which in an export with the newest on top are its last (made-up sheets of seven kinds in six
# languages, 2026-12-25: 8 of 72 such questions wrong, five of them with no warning). Asked of the columns that date a
# row, a day or a year.
ORDERED_QUESTION = (
    "Rows can be put in the order they came in time, by a column that dates them. Does the question pick rows from an end of that order: the latest, newest, most recent, first, earliest, oldest or last "
    "ones, one or a few, or the next to last? If it does, by which column's dates? none if it does not: it names a day or a period itself (orders on May 5, sales in the last quarter), wants a count, a "
    "total or an average, ranks by a number (the longest call, the top score), or points at a place on the sheet (the first row, the last line of the sheet).")
ORDERED_TOLD = "which rows come first or last"     # the rule's name in the STATE of the choice over such readings (choice_told)
ORDERED_RULE = ("Things that came one after another in time (orders, visits, log entries, posts) are the first, the last, the newest or the next to last by their dates, not by where their rows stand on "
                "the sheet: a sheet's rows can stand in any order.")
# The sheets alike a question asks an answer for each of. The reading call reads "average science mark of each class" of the
# class in view, as it is told that a question that names no tab asks about that one, and offers the column that names the
# tabs with no name (none 0.75, that column 0.17); and the choice, told the same, held the open sheet's one figure at 0.45
# and every sheet's at 0.30 (made-up workbooks of six kinds, 2026-12-25: three of 13 such questions over the four sheets of
# a school answered for the one in view, none with a warning). Of the question alone, 88 phrases of 88 were read right in
# six languages. Asked where a table merges tabs alike (engine/sheet/families.py), of those tabs as one option.
TABS_QUESTION = (
    "The rows of a workbook can stand on several sheets alike, one sheet for each month, branch, class or person. Does the question ask for an answer for each of those sheets apart: a figure, a name or a few rows for "
    "each of them (the total of each month, sales per branch, how many in every class)? none if it asks for one answer, about one sheet or about all of them together, for the one sheet that is highest or lowest, or "
    "for an answer for each of something else (per customer, for each product).")
TABS_TOLD = "which sheets it asks about"     # the rule's name in the STATE of the choice over such readings (choice_told)
TABS_RULE = ("A question for each of what the sheets are (each class, where every class has a sheet of its own; per month, where every month has) names no one sheet: it asks for an answer for every one of them, "
             "and not for the one in view.")
# Amounts in several currencies: a column of codes says each line's ("Currency": EUR, GBP, INR), or their cells do ("£840.00",
# "€910.00"; engine/sheet/currencies.py). The total of each currency stood first on the list of "what do the quotes add up
# to?" and the choice held it at 0.43 and none of the readings at 0.55, the supplier of each currency's lowest quote at 0.03;
# to the holding call the sheet gave no such total (0.73). Told so, over seven such questions the right answer's share is 0.94
# or more (0.03 to 0.72 before), and it is missing at 0.18 at most; of eleven questions of things those sheets do not hold,
# nine keep a share of 0.18 at most, and a sheet of quotes stays the answer to what shipping cost and one of invoices to what
# is overdue, as in one currency (made-up sheets, 2026-12-29). Beside a column of codes the lines are ranked by their numbers
# as they stand, so there the holding call is told of figures alone.
CURRENCIES_TOLD = "amounts in several currencies"     # the rule's name in STATE, in the choice over such readings (choice_told) and in the holding call (held_sheet)
CURRENCIES_RULE = "{asked} of amounts in several currencies is given for each currency"
CURRENCIES_FIGURES, CURRENCIES_ENDS = "A total or an average", "A total, an average, the highest or the lowest"
CURRENCIES_HELD = ", and that answers a question that asks for one"
EACH_PARTS = {None: "each day", GRAIN_WEEK: "each week", GRAIN_MONTH: "each month", GRAIN_QUARTER: "each quarter", GRAIN_YEAR: "each year", GRAIN_WEEKDAY: "each day of the week", GRAIN_HOUR: "each hour of the day"}
LINE_CELLS_FIELDS = ("line_cells", "says", "each", "ordered", "tabs", "side")
CELL_PAIRS_MOST = 8            # the likeliest pairs of columns offered as two cells against each other
CELL_COLUMNS_MOST = 12         # the likeliest columns of a table those pairs are made of
SAYS_COLUMNS_MOST = 8          # the likeliest columns offered as saying something of a line by themselves
EACH_COLUMNS_MOST = 12         # the likeliest columns offered as making the groups a question asks the best of
ORDERED_COLUMNS_MOST = 12      # the likeliest columns of days or years offered as the order a question takes rows from an end of
CELLS_FLOOR = 0.05             # a question can keep rows by two such conditions at once: each held likelier than none and at least this


@dataclass(frozen=True)
class LineCellsRecord:
    """The cells call's record: STATE, its questions, and what each option joins the reading as ({question: {option:
    coordinates}}: one, or one of each table that holds the columns it names, on tabs alike)."""
    state: dict
    questions: dict
    joins: dict


@dataclass(frozen=True)
class _Said:
    """One column as a call that sees the question alone can say it: by its header, and by the tabs it stands on where
    the workbook's tables stand on unlike ones (``within``). held: the columns so said, {table: position} in the
    workbook's order; score: the likeliest of them, as the reading call reads them; place: where the first of them
    stands, its table's place and its own."""
    header: str
    within: str
    score: float
    place: tuple[int, int]
    held: dict[str, int]


def _tabs_alike(catalog: Catalog) -> dict[str, tuple[str, ...]]:
    """Each tab -> the tabs alike with it, itself among them, in the workbook's order: those one table merges
    (engine/sheet/families.py), and those another merges with one of them. A tab no table merges is alone."""
    order = list(dict.fromkeys(table.tab for table in catalog.tables))
    held = {tab: (tab,) for tab in order}
    for family in catalog.tables:
        if family.kind == KIND_FAMILY:
            merged = {alike for tab in family.sheets for alike in held[tab]}
            held.update(dict.fromkeys(merged, tuple(tab for tab in order if tab in merged)))
    return held


def _columns_said(scores: Mapping[str, float], catalog: Catalog) -> list[_Said]:
    """The workbook's columns, likeliest first as the reading call reads them (what the question filters by, measures,
    groups by or shows), equal ones in the sheet's order; each header once for all the tables on tabs alike, the one
    that merges them among them. A call of the question alone knows a column by its header: offered for each month's tab
    and once more for the year, one answer was split over all of them, and "over all the weeks, how many classes were
    fully booked" lost its condition (7 of 125 questions over sheets alike, one of them with no warning, 2026-12-25).
    Which of the tables is meant is the reading call's to say. A column with no header is one of its own, but for the
    one that names each line's tab, and the headings a table's lines stand under are one more (_unheaded)."""
    slots = (SLOT_FILTER, SLOT_MEASURE, SLOT_KEY, SLOT_SHOWN)
    alike, found = _tabs_alike(catalog), {}
    several = len({alike[table.tab] for table in _data_tables(catalog)}) > 1
    for at, table in enumerate(catalog.tables):
        within = f' in "{tabs_named(alike[table.tab])}"' if several else ""
        for position in (*range(len(table.columns)), *([SECTION] if any(table.section_texts) else [])):
            header = "" if position == SECTION else table.columns[position].name
            unheaded = position == SECTION or not header and table.columns[position].role == TAB_NAME
            key = (within, (position,) if unheaded else header.casefold())
            if not (header or unheaded) or table.id in found.get(key, (None, None, {}))[2]:
                key = (within, table.id, position)
            score = max(scores.get(coordinate(slot, Col(table.id, position).name), -math.inf) for slot in slots)
            said = found.setdefault(key, [header, (at, position), {}, score])
            said[2][table.id], said[3] = position, max(said[3], score)
    columns = [_Said(header, key[0], score, place, held) for key, (header, place, held, score) in found.items()]
    return sorted(columns, key=lambda one: (-one.score, one.place))


def _holders(catalog: Catalog, columns: tuple[_Said, ...]) -> list[tuple]:
    """The tables that hold all of those columns, each with their positions there."""
    return [(catalog.table(table_id), *(one.held[table_id] for one in columns)) for table_id in columns[0].held if all(table_id in one.held for one in columns)]


def _offered(catalog: Catalog, columns: tuple[_Said, ...], options) -> list[tuple[str, tuple[str, ...]]]:
    """What the tables that hold those columns offer of them (``options`` of a table and their positions there:
    (coordinate, text)), a text that reads the same once, joined to each table's coordinate."""
    out: dict[str, tuple[str, list[str]]] = {}
    for table, *positions in _holders(catalog, columns):
        for name, text in options(table, *positions):
            out.setdefault(text.casefold(), (text + columns[0].within, []))[1].append(name)
    return [(text, tuple(names)) for text, names in out.values()]


def _pairs_said(catalog: Catalog, columns: Sequence[_Said]) -> list[tuple[_Said, _Said]]:
    """The pairs of columns some table holds, of its likeliest CELL_COLUMNS_MOST, likeliest first; the two of a pair in the
    sheet's order."""
    out = {}
    for table in catalog.tables:
        chosen = [one for one in columns if table.id in one.held][:CELL_COLUMNS_MOST]
        for pair in combinations(chosen, 2):
            first, second = sorted(pair, key=lambda one: one.place)
            out[first.place, second.place] = (first, second)
    return sorted(out.values(), key=lambda pair: (-(pair[0].score + pair[1].score), pair[0].place, pair[1].place))


def _pair_options(pair: CompareColumns, first: str, second: str) -> list[tuple[CompareColumns, str]]:
    """The ways two cells of a line can stand (TableIndex.cell_pair), each as its condition and what its option says:
    the same or not; one number above the other, or no lower; one date before the other, or no later, by the moment
    where both columns write one."""
    named = f'"{first}" and "{second}"'
    turned = replace(pair, column=pair.other, other=pair.column)
    if pair.of == CELL_TEXTS:
        return [(pair, f"{named} hold the same"), (replace(pair, op=NE), f"{named} hold different things")]
    if pair.of is None:
        return [(pair, f"{named} hold the same number"), (replace(pair, op=NE), f"{named} hold different numbers"),
                (replace(pair, op=GT), f'"{first}" is above "{second}"'), (replace(turned, op=GT), f'"{second}" is above "{first}"'),
                (replace(pair, op=GE), f'"{first}" is "{second}" or more'), (replace(turned, op=GE), f'"{second}" is "{first}" or more')]
    return [(pair, f"{named} fall on the same day"), (replace(pair, op=NE), f"{named} fall on different days"),
            (replace(pair, op=LT), f'"{first}" comes before "{second}"'), (replace(turned, op=LT), f'"{second}" comes before "{first}"'),
            (replace(pair, op=LE), f'"{first}" comes on or before "{second}"'), (replace(turned, op=LE), f'"{second}" comes on or before "{first}"')]


def _says_option(condition, header: str, table) -> str:
    """What one column says of a line by itself (TableIndex.says), as its option says it: a value as the sheet spells it."""
    if isinstance(condition, IsBlank):
        return f'"{header}" is {"filled in" if condition.filled else "left blank"}'
    if isinstance(condition, Equals):
        value = condition.value if isinstance(condition.value, str) else number_text(condition.value)
        return f'"{header}" is {table.spelling[condition.column.position].get(value, value)[:CELL_CHARS]}'
    return f'"{header}" is {SIDES_OF_ZERO[condition.op]}'


SIDES_OF_ZERO = {LT: "below zero", GT: "above zero", EQ: "zero"}


def _side_rows(condition: Compare, table) -> str:
    """Two rows of one side of zero as the sheet writes them (SIDE_ROWS), for the option that offers the side: its first,
    and of the lines after it (SIDE_LINES) the one that repeats the fewest of its texts. Of each the cells nearest the
    figure, texts before numbers (SIDE_CELLS), in the sheet's order, every cell under its header."""
    own, texts = condition.column.position, [position for position, column in enumerate(table.columns) if column.kind == V_TEXT]
    first, *later = index_of(table).side_lines(condition, SIDE_LINES)
    cell = lambda position, line: _as_told(table, position, frozenset(), table.texts[position])[line]     # noqa: E731
    repeats = lambda line: sum(table.texts[position][line] == table.texts[position][first] for position in texts)     # noqa: E731
    beside = sorted((position for position, column in enumerate(table.columns) if column.name and position != own), key=lambda position: (position not in texts, abs(position - own), position))
    row = lambda line: ", ".join(f"{table.columns[position].name}: {cell(position, line)[:CELL_CHARS]}"     # noqa: E731
                                 for position in sorted([own, *[position for position in beside if table.texts[position][line]][:SIDE_CELLS - 1]]))
    return "; ".join(map(row, [first, *sorted(later, key=lambda line: (repeats(line), line))[:SIDE_ROWS - 1]]))


def _cells_shared(table, position: int) -> bool:
    """Whether some cell of a column, or some heading, stands on two data lines at least."""
    if position == SECTION:
        return max(Counter(text for i, text in enumerate(table.section_folds) if text and table.is_data[i]).values(), default=0) > 1
    return any(sum(table.is_data[i] for i in lines) > 1 for lines in index_of(table).value_lines[position].values() if len(lines) > 1)


def _unheaded(catalog: Catalog, one: _Said) -> str:
    """What a column no header names is, with the first of its cells: the tab each line of a table that merges tabs
    alike stands on, or the heading its lines stand under, as the blocks of one tab do. "The latest sale of each
    branch", each branch a tab, was offered nothing to group by (none of 4 such questions right, 2026-12-25). Empty for
    any other."""
    held = [(catalog.table(table_id), position) for table_id, position in one.held.items()]
    if not all(position == SECTION or table.columns[position].role == TAB_NAME for table, position in held):
        return ""
    seen = list(dict.fromkeys(text for table, position in held for text in (table.section_texts if position == SECTION else table.texts[position]) if text))
    tabs = any(position != SECTION and table.merges_tabs for table, position in held)
    return f"the {'tab each row stands on' if tabs else 'heading each row stands under'} ({', '.join(repr(_clipped(text)) for text in seen[:EXAMPLES])}{', ...' if len(seen) > EXAMPLES else ''})" if seen else ""


def _each_options(table, position: int, name: str, shared: bool) -> list[tuple[str, str]]:
    """The groups one column sorts a table's data lines into, each as its coordinate (SLOT_EACH) and what its option
    says of the column (``name``): its own cells, where one of them stands on two lines at least (``shared``, here or
    on a tab alike), the stretches of a column of days, and the hours of one of times. Empty for a column no two lines
    share a cell of: every line would be a group of its own."""
    column, dated = Col(table.id, position), position != SECTION and table.is_date_column(position)
    grains = [None] * shared + [grain for grain in EACH_GRAINS if (position in table.time_columns if grain == GRAIN_HOUR else dated)]
    return [(each_coordinate(column, grain), name if grain is None and not dated else f"{name}: {EACH_PARTS[grain]}") for grain in grains]


def _tabs_options(catalog: Catalog) -> list[tuple[str, tuple[str, ...]]]:
    """The tabs alike whose lines some table merges, each such tabs as one option by the first of their names, and the
    column that names a line's tab of every table that merges them (names.SLOT_SPLIT)."""
    alike, held = _tabs_alike(catalog), {}
    for table in catalog.tables:
        if table.merges_tabs:
            held.setdefault(alike[table.tab], []).extend(coordinate(SLOT_SPLIT, Col(table.id, column.position).name) for column in table.columns if column.role == TAB_NAME)
    return [(f"each of the sheets {', '.join(repr(_clipped(tab)) for tab in tabs[:EXAMPLES])}{', ...' if len(tabs) > EXAMPLES else ''}", tuple(names)) for tabs, names in held.items()]


def line_cells_record(question: str, scores: Mapping[str, float], catalog: Catalog) -> LineCellsRecord | None:
    """The cells call, of the question alone: how two cells of a line stand to each other, over the likeliest pairs of
    columns that can be compared (CELL_PAIRS_MOST); what one column says of a line, over the likeliest columns that
    can say something (SAYS_COLUMNS_MOST); which groups it asks the best of, over the likeliest columns that make some
    (EACH_COLUMNS_MOST); which column's dates order the lines it takes from an end of time, over the likeliest
    columns of days or years (ORDERED_COLUMNS_MOST); and whether it asks an answer for each of the tabs alike a table
    merges. A column of tabs alike is offered once and joined to each of them
    (_columns_said). It is sent once the reading call has answered, beside its value-set call, for ``scores`` rank the
    columns as that call reads them: the vectors alone did not know a "PULocationID" for a zone, and the pair was not
    offered. None where the workbook holds nothing to offer. A call of its own, so every body the others send is the one
    it was; its answers join the kinds list's reading alone (engine/program/answer.py)."""
    every = _columns_said(scores, catalog)
    columns = [one for one in every if one.header]
    alone = [(one,) for one in columns]
    told: dict[str, dict[int, list]] = {table.id: {} for table in catalog.tables}
    for table in catalog.tables:
        for condition in index_of(table).says:
            told[table.id].setdefault(condition.column.position, []).append(condition)
    signed = lambda table, position: any(isinstance(condition, Compare) and condition.op == LT for condition in told[table.id].get(position, ()))     # noqa: E731

    def stands(table, a: int, b: int) -> list[tuple[str, str]]:
        pair = index_of(table).cell_pair(a, b)
        if pair is not None and pair.column.position != a:     # the two stand the other way round on this tab
            pair = replace(pair, column=pair.other, other=pair.column)
        return [] if pair is None else [(whole_coordinates(condition)[0], text) for condition, text in _pair_options(pair, table.columns[a].name, table.columns[b].name)]

    def tells(table, position: int) -> list[tuple[str, str]]:
        return [(whole_coordinates(condition)[0], _says_option(condition, table.columns[position].name, table)) for condition in told[table.id].get(position, ())
                if not (isinstance(condition, Compare) and signed(table, position))]

    def sides(one: tuple[_Said]) -> list[tuple[str, tuple[str, ...]]]:
        """Each side of zero a column stands on, once for all the tables on tabs alike that hold it, with rows of the first."""
        found: dict[str, tuple[str, list[str]]] = {}
        for table, position in _holders(catalog, one):
            for condition in told[table.id].get(position, ()) if signed(table, position) else ():
                if isinstance(condition, Compare):
                    text = f"{_says_option(condition, table.columns[position].name, table)}{one[0].within}, as on the rows {_side_rows(condition, table)}"
                    found.setdefault(condition.op, (text, []))[1].append(whole_coordinates(condition)[0])
        return [(text, tuple(names)) for text, names in found.values()]

    def groups(one: tuple[_Said]) -> list[tuple[str, tuple[str, ...]]]:
        name, shared = one[0].header or _unheaded(catalog, one[0]), any(_cells_shared(table, position) for table, position in _holders(catalog, one))
        return _offered(catalog, one, lambda table, position: _each_options(table, position, name, shared)) if name else []

    def dates(table, position: int) -> list[tuple[str, str]]:
        index = index_of(table)
        return [(order_name(Col(table.id, position)), table.columns[position].name)] if position in index.date_columns or position in index.year_columns else []
    first = lambda held, options, most: list(islice(((held_by, offered) for held_by in held if (offered := options(held_by))), most))     # noqa: E731
    chosen = ((LINE_CELLS_QUESTION, first(_pairs_said(catalog, columns), lambda pair: _offered(catalog, pair, stands), CELL_PAIRS_MOST), "no two cells of one row are compared"),
              (SAYS_QUESTION, first(alone, lambda one: _offered(catalog, one, tells), SAYS_COLUMNS_MOST), "no rows are kept by what a column says of them"),
              (EACH_QUESTION, first([(one,) for one in every], groups, EACH_COLUMNS_MOST), "it picks nothing inside each group"),
              (ORDERED_QUESTION, first(alone, lambda one: _offered(catalog, one, dates), ORDERED_COLUMNS_MOST), "it takes no rows from an end of time"))
    listed = [[option for _columns, offered in sorted(held, key=lambda item: [one.place for one in item[0]]) for option in offered] for _instruction, held, _none in chosen]     # as the sheet lists its columns
    held = first(alone, sides, SIDE_COLUMNS_MOST)
    asked = [*((instruction, options, none) for (instruction, _held, none), options in zip(chosen, listed)), (TABS_QUESTION, _tabs_options(catalog), "no: one answer, or an answer for each of something else"),
             (SIDE_QUESTION, [option for _columns, offered in sorted(held, key=lambda item: item[0][0].place) for option in offered], SIDE_NONE)]
    questions, joins = {}, {}
    for field, (instruction, options, none) in zip(LINE_CELLS_FIELDS, asked):
        if options:
            joins[field] = {f"c{number:02d}": names for number, (_text, names) in enumerate(options)}
            questions[field] = {"instructions": instruction, "criteria": {**{f"c{number:02d}": text for number, (text, _names) in enumerate(options)}, NONE: none}}
    return LineCellsRecord({"question": question}, questions, joins) if questions else None


def line_cells_scores(scores: Mapping[str, float], cells: tuple[LineCellsRecord, Mapping[str, Mapping[str, float]]], catalog: Catalog) -> dict[str, float]:
    """What the cells call reads, in the kinds list's reading: cells:<how two cells of a line stand>, says:<what one
    column says of it>, each:<the groups the best is asked of>, ordered:<the column whose dates order the lines taken from
    an end of time> and split:<the column that names the tab of a line, of the tabs an answer is asked for each of>, each
    likelier than none and at least CELLS_FLOOR, options that say one thing together. And a set of columns that holds none of the columns the question measures, at the best of its own columns' terms: read by
    nothing, it cost nothing, and "what percent of the dates were a match" had 49 of its 50 programs average a set of a
    sheet's 233 columns on the lines of a match, which left no place for the share of them (the speed dates of
    DataBench's training tables, 2026-12-25). The none of the question of a side of zero joins two answers, rows of
    either sign and no such kind named, so a side is held against half of it: "how many shipments went out of Hull" was
    read at 0.46 as those below zero and 0.50 as none, and the choice, shown both, held the shipments out at 0.87."""
    record, fields = cells
    out = dict(scores)
    for field, joins in record.joins.items():
        shares: dict[str, float] = {}
        for option, p in (fields.get(field) or {}).items():
            for name in joins.get(option, (option,)):
                shares[name] = shares.get(name, 0.0) + p
        if field == "side":
            shares[NONE] = shares.get(NONE, 0.0) / 2
        for name, term in _units_read(shares, CELLS_FLOOR).items():
            _raise(out, name, term)
    for table in catalog.tables:
        index = index_of(table)
        terms = {position: scores.get(coordinate(SLOT_MEASURE, Col(table.id, position).name), 0.0) for position in index.number_columns}
        measured = {position for position, term in terms.items() if term > 0}
        for held in index.peer_sets if measured else ():
            name = coordinate(SLOT_PEERS, table.id, peers_name(held))
            if measured.isdisjoint(held) and scores.get(name, 0.0) == 0.0:
                out[name] = min(0.0, max(terms.get(position, 0.0) for position in held))
    return out


def merged_scores(scores: Mapping[str, float], catalog: Catalog) -> dict[str, float]:
    """The reading of a question that asks an answer for each of the tables another merges (split:<the column that names
    each line's>: the sheets of a year's months, the blocks of one tab): what it says of one of them, its lines and its
    columns, it says of every one, so the merged table's take the highest term of theirs. The calls that see the sheet
    are told that a question that names no tab asks about the one in view, and read its columns: "how many students in
    each class scored more in science than in maths", a sheet a class, was read of the open sheet's two columns at 10.6
    and 10.1 and of the merged ones at 2.7 and -2.8, and no line of the list compared the two for each class (made-up
    sheets, 2026-12-26)."""
    out = dict(scores)
    for table in catalog.tables:
        if table.members and scores.get(coordinate(SLOT_SPLIT, Col(table.id, 0).name), 0.0) > 0:
            for name, term in scores.items():
                merged = as_merged(name, table)
                if merged is not None:
                    out[merged] = max(out.get(merged, term), term)
    return out


# --------------------------------------------------------------------------------------------------- the among call
# The rows a question keeps by one column, described in words and not named: "how many storms in spring" over a month's
# number was answered with March alone, "how many respondents are teenagers" with the one aged 13, "how many clients are
# in europe" with two countries of the four, "how many calls came in the morning" with every call (made-up sheets of nine
# kinds, 2026-12-25: 11 of 43 such questions right, two of the wrong ones marked likely correct). The value question is
# one choice of one value, and the value set holds the few it ranks highest; no question asked which values a word stands
# for. Here each value the column holds is asked by itself whether the question keeps its rows: a text, a number, and of a
# date its month and its year, of a clock time its hour. The words are the model's to understand, whatever the language
# and the subject; no word of a question is looked up anywhere.
AMONG_RULE = ("A question may name the values it keeps, or describe them in words: a season for its months, a continent for its countries, an "
              "age group for its ages, a kind of product for the products of that kind.")
AMONG_TOLD = "how it may keep rows"        # the rule's name in STATE, in this call and in the choice over the readings it adds (choice_record)
AMONG_QUESTION = "Does the question keep only some rows by {by}, and are the rows whose {held} among those it keeps?"
AMONG_YES = "yes"
# Two kinds set against each other, where the reading holds that the question asks for a figure worked out of two or
# whether something is so. Asked only whether a value is kept, both kinds were kept as one, or neither: "did the Asian
# countries win more medals than the European ones" had no list that compared the two (made-up sheets, 2026-12-26).
AMONG_SECOND = "second"
AMONG_SIDES = {AMONG_YES: "yes", AMONG_SECOND: "the second kind", NONE: "no"}
AMONG_SIDES_TOLD = "of two kinds set against each other"
AMONG_SIDES_RULE = ("Where the question sets two kinds of rows against each other (more on weekends than on weekdays), yes: of the kind it names first (Saturday). "
                    "the second kind: of the kind it names second (Monday). no: of neither. Where it asks about one kind alone, yes or no.")
# The words that name a heading of the sheet, read once more as a kind of what stands under it: "which three states in the
# Central Region had the most active pilots" keeps the rows the sheet lists under "Central Region--Total", and of each state
# asked whether the question keeps it the call kept twelve by what it knows of the world, Iowa to Oklahoma, where the sheet lists
# Tennessee and Kentucky there: the three of both were served, likely correct (fresh dev FD-0174, 2026-12-28; of 760 dev questions the
# kinds list's pick kept lines by such a kind beside a heading in nine, five of them wrong, and with no heading named in 16, two of
# them wrong). A kind beside a heading can be meant ("fruit sold in the North region"), and the call kept what it kept when it was
# told the sheet's headings or its columns; so it is asked outright. Over 77 questions in five languages, 21 of them of dev, those
# whose words name the heading alone hold yes at 0.23 or less, and those with other words for the rows at 0.34 or more, but for one
# of each (2026-12-28).
AMONG_HEADING_QUESTION = ("The question keeps the rows that the sheet lists under its heading \"{heading}\". Beside the words that name this heading, do other words of the question say which \"{by}\" it keeps: by their names, "
                          "by a range of them (ages 20 to 39), or by the kind they are (fruit, for the products that are fruit)? A figure, a date or a rank its rows must have (more than 50, the three highest) says nothing of which \"{by}\".")
AMONG_HEADING_WAYS = {AMONG_YES: "yes, other words name or describe some of the \"{by}\"", NONE: "no: only the words that name the heading, or a figure, a date or a rank"}
AMONG_COLUMNS_MOST = 2         # the likeliest columns a question filters by that are asked value by value
AMONG_FILTER_SHARE = 0.05      # each at least this share of the filter question: "how many morning calls did Ana take" filters by the agent, and the time has a tenth
AMONG_VALUES_MOST = 200        # the values asked in one question of a sheet, of every column together: the countries of the world
AMONG_WHOLE_MOST = 150         # a column whose whole numbers lie within this many is asked every one between its lowest and its highest, those no cell holds too: the ages of a teenager are 13 to 19
AMONG_PERIOD_SHARE = 0.95      # a month, a quarter, a day or a span of days the reading call is this sure of is the period meant: "march 2023" at 1.00, "spring 2023" read as its second quarter at 0.91
AMONG_DOUBT = 1.4              # the log odds within which a value kept or left out is in doubt, from a fifth to four fifths
AMONG_RUN_LOSS = 3.5           # on a scale with an order, the likeliest run of neighbours stands for the likeliest values where it costs at most this in log odds: one value against a clear answer
A_TEXT, A_WHOLE, A_MONTH, A_YEAR, A_CLOCK = "text", "whole", "month", "year", "clock"
# A value the question names that the sheet holds nowhere. The value question offers the values the sheet holds, and its
# none says only that the question names none of those: "is there a respondent from Peru" was answered yes, likely
# correct, of the lines whose Country is "Other", and "how many orders did Lakeside Gym place" with every order (made-up
# sheets of four kinds, 2026-12-25: 25 of 27 such questions wrong, none of 21 controls). The question's own words are the
# options, as it writes them, and what is named is read in any language.
NAMED_QUESTION = ("Does the question name one \"{by}\" whose rows it keeps, or asks about? Choose the words that are that \"{by}\" itself, whole and "
                  "as the question writes them, and no other word. none if it keeps no rows by their \"{by}\", or says which ones without naming any "
                  "(a group of them, a kind of them, all but one, the most common one).")
NAMED_WORDS = 5                # a name is a run of at most this many of the question's words


@dataclass(frozen=True)
class AmongName:
    """One column of texts none of whose values the reading call reads: the field that asks which words of the question
    name its value, and by how much that call holds none likelier than the likeliest of them, in log odds."""
    column: Col
    field: str
    unread: float


@dataclass(frozen=True)
class AmongScale:
    """One column asked value by value: what of its cells the values are (their texts, whole numbers, months, years or
    hours of the day), the values in their order, the field each is asked in, of whole numbers those its cells hold, and,
    where the question names a heading its lines stand under, the field that asks whether other words of it say which are kept."""
    column: Col
    kind: str
    values: tuple
    fields: tuple[str, ...]
    held: frozenset = frozenset()
    beside: str = ""


@dataclass(frozen=True)
class AmongRecord:
    state: dict
    questions: dict
    scales: tuple[AmongScale, ...]
    names: tuple[AmongName, ...] = ()
    spans: tuple[str, ...] = ()        # the question's own words, each an option of a naming question by its place (_span_options)


def _written_spans(question: str) -> list[str]:
    """The question's runs of one to NAMED_WORDS words, cut out as it writes them ("A-9999", "Miller & Sons"), each once
    whatever its case, the shortest first; at most SAID_OPTIONS_MOST."""
    words, seen, out = [found.span() for found in WORD.finditer(question)], set(), []
    for size in range(1, NAMED_WORDS + 1):
        for at in range(len(words) - size + 1):
            span = question[words[at][0]:words[at + size - 1][1]]
            if fold(span) not in seen:
                seen.add(fold(span))
                out.append(span)
    return out[:SAID_OPTIONS_MOST]


def _span_options(spans: Sequence[str]) -> dict[str, str]:
    return {f"w{at:03d}": span for at, span in enumerate(spans)}


def _names_its_days(scores: Mapping[str, float], fields: Mapping[str, Mapping[str, float]]) -> bool:
    """Whether the question itself names the days it keeps, a month, a quarter, a day or a span of them, as the reading
    call is sure of it (AMONG_PERIOD_SHARE): a day written in digits, a period, or both ends of a run of months."""
    def sure(field: str) -> bool:
        return max((p for option, p in (fields.get(field) or {}).items() if option != NONE), default=0.0) >= AMONG_PERIOD_SHARE
    return bool(_stated_periods(scores, P_DAY)) or sure("stated_period") or sure("written_day") or sure("run_first") and sure("run_last")


def _among_scales(table, position: int, months: bool, years: bool) -> list[tuple[str, tuple]]:
    """The scales a column can be asked on, each with its values in order. A column of days: its months, all twelve
    (where ``months``), its years (where ``years``), and its hours where its cells write a time. A column of whole
    numbers: every one from its lowest to its highest where they are few (AMONG_WHOLE_MOST), else those it holds. A
    column of texts: its different cells, unless they list several items. All of the lines that are the sheet's own: a
    printed total's 195 stood above the ages 28 to 52, and its "Total" among the runners (2026-12-26)."""
    index, column = index_of(table), table.table.columns[position]
    own = lambda cells: [cell for cell, data in zip(cells, table.is_data) if data]     # noqa: E731
    if position in index.date_columns:
        days = {day for day in own(table.days[position]) if day}
        held = tuple(sorted({int(day[:4]) for day in days}))
        return ([(A_MONTH, tuple(range(1, 13)))] if months and len({day[5:7] for day in days}) > 1 else []) + ([(A_YEAR, held)] if years and len(held) > 2 else []) + (
            [(A_CLOCK, tuple(range(24)))] if position in table.time_columns else [])
    if position in index.number_columns:
        if position in table.told:     # amounts at the day's exchange rate are no scale of whole numbers, on a day they happen to be whole either
            return []
        figures = sorted({number for number in own(table.numbers[position]) if number is not None})
        if len(figures) < 2 or not all(float(number).is_integer() for number in figures):
            return []
        low, high = int(figures[0]), int(figures[-1])
        return [(A_WHOLE, tuple(range(low, high + 1)) if high - low < AMONG_WHOLE_MOST else tuple(int(number) for number in figures))]
    if column.kind != V_TEXT or position in table.list_columns:
        return []
    texts = {}
    for folded, text in zip(own(table.folds[position]), own(table.texts[position])):
        if folded:
            texts.setdefault(folded, text)
    return [(A_TEXT, tuple(texts.values()))] if len(texts) > 1 else []


def _among_words(kind: str, header: str, value) -> str:
    """One value's question: what of the column the question would keep its rows by, and the rows that hold this value."""
    if kind == A_CLOCK:
        by, held = "the time of day of their", f"falls in the hour from {value % 12 or 12} {'am' if value < 12 else 'pm'} ({value:02d}:00 to {value:02d}:59)"
    elif kind == A_MONTH:
        by, held = "the month of their", f"falls in {MONTH_NAMES[value - 1]}"
    elif kind == A_YEAR:
        by, held = "the year of their", f"falls in {value}"
    else:
        by, held = "their", f'is "{number_text(value) if kind == A_WHOLE else " ".join(value.split())[:WHOLE_CELL_CHARS]}"'
    return AMONG_QUESTION.format(by=f'{by} "{header}"', held=f'"{header}" {held}')


def _heading_read(scores: Mapping[str, float], table: CatalogTable) -> str | None:
    """The heading a table's lines stand under that the reading reads, the likeliest, as the sheet writes it; None where it
    reads none."""
    named = coordinate(SLOT_SECTION, table.id, "")
    score, name = max(((score, name) for name, score in scores.items() if name.startswith(named)), key=lambda held: held[0], default=(0.0, ""))
    text = name[len(named):]
    return next((" ".join(band.split()) for line in table.lines for band in line.section if fold(band) == text), text) if score > 0 else None


def among_record(question: str, scores: Mapping[str, float], record: ReadingRecord, fields: Mapping[str, Mapping[str, float]], catalog: Catalog) -> AmongRecord | None:
    """The among call, of the question alone: of the likeliest columns the reading call filters by (AMONG_COLUMNS_MOST,
    each at AMONG_FILTER_SHARE or more), each value they hold, whether the question keeps its rows. It is sent once the
    reading call has answered, beside its value-set call. A scale that would take the values asked past
    AMONG_VALUES_MOST is not asked; nor a date's months where the question names its days (_names_its_days), nor its
    years where it writes one. And of each such column of texts, however many, none of whose values that call reads:
    which words of the question name its value (NAMED_QUESTION). Both know a column by its header alone, so the columns
    of one header are one, at their shares of the filter together: a value of it is asked once, and its answer joins
    each table that holds it, the likeliest first where the values are more than are asked. None where nothing is
    asked. ``scores``: the reading with that call's answers. Its answers join the kinds list's reading alone. Where the
    reading call holds that the question sets one figure against another, or asks whether something is so, each value may
    also be of the second of two kinds (AMONG_SIDES). And where it reads a heading that lines of such a column of texts stand
    under: whether the question says which of its values are kept in other words than the heading's (AMONG_HEADING_QUESTION);
    not of a column no header names, whose letter says nothing of its values."""
    shares = fields.get(SLOT_FILTER) or {}
    form = _slot_read(record, fields, SLOT_FORM)
    against = form.get(coordinate(SLOT_FORM, CALC), 0.0) + form.get(coordinate(SLOT_FORM, CHECK), 0.0) >= 0.5
    ways = AMONG_SIDES if against else {AMONG_YES: "yes", NONE: "no"}
    filtered = {name: shares.get(option, 0.0) for option, name in (record.options.get(SLOT_FILTER) or {}).items()}
    dated = _names_its_days(scores, fields)
    months, years = not dated, not dated and not _stated_periods(scores, P_YEAR)
    headers: dict[str, list[tuple[float, int, int]]] = {}
    for at, table in enumerate(catalog.tables):
        for position, held in enumerate(table.columns):
            if held.rolled:     # what another tab's rows come to is held against the number asked, not kept value by value
                continue
            headers.setdefault(" ".join(held.name.split()).casefold(), []).append((-filtered.get(coordinate(SLOT_FILTER, Col(table.id, position).name), 0.0), at, position))
    ranked = sorted((sum(share for share, _at, _position in held), min(held, key=lambda item: item[1:])[1:], sorted(held)) for held in headers.values())
    read = {name: (fields.get(SLOT_VALUE) or {}).get(option, 0.0) for option, name in (record.options.get(SLOT_VALUE) or {}).items()}
    none, spans = _log((fields.get(SLOT_VALUE) or {}).get(NONE, 0.0)), tuple(_written_spans(question))
    questions, asked, scales, names = {}, {}, [], []
    for share, (at, position), held in ranked[:AMONG_COLUMNS_MOST]:
        if -share < AMONG_FILTER_SHARE:
            continue
        header, columns = catalog.tables[at].columns[position].name, tuple(Col(catalog.tables[where].id, there) for _share, where, there in held)
        unread = none - _log(max((p for name, p in read.items() if name.startswith(tuple(coordinate(SLOT_VALUE, column.name, "") for column in columns))), default=0.0))
        texts = [column for column in columns if catalog.table(column.table).columns[column.position].kind == V_TEXT and column.position not in index_of(catalog.table(column.table)).date_columns]
        if unread > 0 and spans and texts:
            field = f"n{sum(name.startswith('n') for name in questions):03d}"
            names.extend(AmongName(column, field, unread) for column in texts)
            questions[field] = {"instructions": NAMED_QUESTION.format(by=" ".join(header.split())), "criteria": {**_span_options(spans), NONE: "none"}}
        for column in columns:
            table = catalog.table(column.table)
            for kind, values in _among_scales(table, column.position, months, years):
                said = [_among_words(kind, header, value) for value in values]
                if len(asked.keys() | {text.casefold() for text in said}) <= AMONG_VALUES_MOST:
                    for text in said:
                        if text.casefold() not in asked:
                            asked[text.casefold()] = f"v{len(asked):03d}"
                            questions[asked[text.casefold()]] = {"instructions": text, "criteria": dict(ways)}
                    scales.append(AmongScale(column, kind, values, tuple(asked[text.casefold()] for text in said), frozenset(table.numbers[column.position]) if kind == A_WHOLE else frozenset()))
    under: dict[str, str] = {}
    for at, scale in enumerate(scales):
        table = catalog.table(scale.column.table)
        heading, column = _heading_read(scores, table) if scale.kind == A_TEXT else None, table.columns[scale.column.position]
        if heading and column.path:
            by = " ".join(column.name.split())
            text = AMONG_HEADING_QUESTION.format(heading=_clipped(heading), by=by)
            if text not in under:
                under[text] = f"h{len(under):03d}"
                questions[under[text]] = {"instructions": text, "criteria": {option: words.format(by=by) for option, words in AMONG_HEADING_WAYS.items()}}
            scales[at] = replace(scale, beside=under[text])
    told = {AMONG_TOLD: AMONG_RULE, **({AMONG_SIDES_TOLD: AMONG_SIDES_RULE} if against and scales else {}), **sheets_told(catalog)}
    return AmongRecord({"question": question, **told}, questions, tuple(scales), tuple(names), spans if names else ()) if questions else None


def _likeliest_run(odds: Sequence[float]) -> tuple[float, int, int]:
    """The run of neighbours whose log odds add up to the most: that sum, its first place and the one after its last."""
    best, total, start = (-math.inf, 0, 0), 0.0, 0
    for at, odd in enumerate(odds):
        if total <= 0:
            total, start = 0.0, at
        total += odd
        if total > best[0]:
            best = (total, start, at + 1)
    return best


def _kept_values(odds: Sequence[float], kind: str) -> list[int]:
    """The places of the values a question keeps, by the log odds of each: those likelier kept than not; on a scale with
    an order (numbers, months, years, hours) the likeliest run of neighbours in their place where it costs little
    (AMONG_RUN_LOSS: "in the morning" held the hours from 6 to 11 and, alone, 1), in the run's order. A part of the day and
    a span of years are always one run. A run of numbers, months or hours may pass the scale's end ("in winter": December to
    February). Empty where none is kept, or all are: the question does not keep rows by them."""
    likeliest = [at for at, odd in enumerate(odds) if odd > 0]
    if not likeliest or len(likeliest) == len(odds) or kind == A_TEXT:
        return likeliest if len(likeliest) < len(odds) else []
    total, first, stop = _likeliest_run(odds)
    run = list(range(first, stop))
    if kind != A_YEAR:
        left_out, start, end = _likeliest_run([-odd for odd in odds])
        if 0 < start and end < len(odds) and sum(odds) + left_out > total:
            total, run = sum(odds) + left_out, [*range(end, len(odds)), *range(start)]
    if kind in (A_CLOCK, A_YEAR) or sum(odds[at] for at in likeliest) - total <= AMONG_RUN_LOSS:
        return run if len(run) < len(odds) else []
    return likeliest


def _among_condition(scale: AmongScale, kept: Sequence[int]) -> Condition | None:
    """The condition that keeps the rows of those values: a run of numbers by its ends, an end at the column's lowest or
    highest left open ("adults": 18 and up), other numbers one by one, those its cells hold. Of numbers no cell holds,
    the one kept by itself ("exactly 7 pieces" of orders of 6 and of 8): no line's. None of several."""
    column, values = scale.column, [scale.values[at] for at in kept]
    if scale.kind == A_CLOCK:
        start, end = values[0], values[-1] + 1
        return InHours(column, start or None, None if end == 24 else end)
    if scale.kind == A_MONTH:
        return InPeriod(column, PeriodSpan(P_MONTH, month=values[0]) if len(values) == 1 else PeriodSpan(P_MONTH, several=tuple(sorted(values))))
    if scale.kind == A_YEAR:
        return InPeriod(column, period_from_name(str(values[0]) if len(values) == 1 else f"{values[0]}-01-01..{values[-1]}-12-31"))
    if scale.kind == A_WHOLE and len(values) > 1 and list(kept) == list(range(kept[0], kept[-1] + 1)):
        low, high = float(values[0]), float(values[-1])
        return Compare(column, LE, high) if kept[0] == 0 else Compare(column, GE, low) if kept[-1] == len(scale.values) - 1 else Between(column, low, high)
    if scale.kind == A_WHOLE and len(values) == 1:
        return Equals(column, float(values[0]))
    values = tuple(sorted(fold(value) for value in values) if scale.kind == A_TEXT else sorted(float(value) for value in values if value in scale.held))
    return Equals(column, values[0]) if len(values) == 1 else OneOf(column, values) if values else None


def _among_sets(scale: AmongScale, shares: Sequence[float], odds: Sequence[float], doubt: float = 0.0) -> dict[str, float]:
    """The sets of values of a column kept at those shares, each by its name with its term (among_scores): the likeliest,
    and with the values in doubt and without them. ``doubt``: the log odds against any of them being meant, 0 at most."""
    kept = _kept_values(odds, scale.kind)
    share = sum(shares[at] for at in kept) / len(kept) if kept else 0.0
    out: dict[str, float] = {}
    for lean in (0.0, AMONG_DOUBT, -AMONG_DOUBT) if share > 0.5 else ():
        other = _kept_values([odd + lean for odd in odds], scale.kind)
        score = W * (_log(share) - _log(1.0 - share) - max((abs(odds[at]) for at in set(kept) ^ set(other)), default=0.0) + doubt)
        condition = _among_condition(scale, other) if other and score > 0 else None
        if condition is not None:
            out.setdefault(among_name(condition), round(score, SCORE_DIGITS))
    return out


def among_scores(scores: Mapping[str, float], among: tuple[AmongRecord, Mapping[str, Mapping[str, float]]]) -> dict[str, float]:
    """What the among call reads, in the kinds list's reading: among:<the values of a column kept> (language.among_name),
    at W times the log odds of the average share of the values it keeps. Nothing of a column whose every value is kept, or
    none: the question does not keep rows by it. Where some of its values are in doubt (AMONG_DOUBT), the set that keeps
    them too and the set that leaves them all out stand beside the likeliest, each lower by W times the highest log odds
    among the values it turns, which are in doubt together: "how many children were admitted" is the patients up to 15,
    or up to 17, and the choice decides between them, or its mark says that it could not. Of two kinds set against each
    other (AMONG_SIDES) each is such a set, and the first is what the figure is worked out from: named on a calculation's
    left at half its term. Of a column whose lines stand under a heading the question names, a set is held no likelier than
    that other words than the heading's say which are kept (AMONG_HEADING_QUESTION): W times the log odds against it is
    taken off, and a set left with nothing is none. Of a column whose value the question names in words no value was read
    by, and none of whose values is kept: the words themselves as its value, at W times the lesser of the two log odds,
    that they name it and that no value of the column was read."""
    record, fields = among
    out, keeps = dict(scores), set()
    for scale in record.scales:
        kinds, said = [], fields.get(scale.beside) or {}
        doubt = min(0.0, _log(said.get(AMONG_YES, 0.0)) - _log(said.get(NONE, 0.0))) if said else 0.0
        for side in (AMONG_YES, AMONG_SECOND):
            shares = [(fields.get(field) or {}).get(side, 0.0) for field in scale.fields]
            odds = [_log(share) - _log(1.0 - share) for share in shares]
            if any(odd > 0 for odd in odds):
                keeps.add(scale.column)
            kinds.append(_among_sets(scale, shares, odds, doubt))
        for name, term in (*kinds[0].items(), *kinds[1].items()):
            out.setdefault(name, term)
        for name, term in kinds[0].items() if kinds[1] else ():
            out.setdefault(coordinate(SLOT_CALC_LEFT, name), round(term / 2, SCORE_DIGITS))
    for name in record.names:
        named = fields.get(name.field) or {}
        option, words = max(_span_options(record.spans).items(), key=lambda item: named.get(item[0], 0.0))      # the first of equals, the shortest
        score = W * min(_log(named.get(option, 0.0)) - _log(named.get(NONE, 0.0)), name.unread)
        if score > 0 and name.column not in keeps:
            out.setdefault(among_name(Equals(name.column, words)), round(score, SCORE_DIGITS))
    return out


# -------------------------------------------------------------------------------------------------- the shared call
# The rows kept by what they share with one the question names: "who has the same manager as Ana", "what else did the
# customer of order 10057 buy", "which people joined in the same year as Hugo". The entry they share is no word of the
# question. A small sheet is shown whole, so the calls read it off the named row, and that row was served among the
# others: "which countries won as many silver medals as Norway" was Norway, Japan and Poland, likely correct. Of a large
# one no row is shown: the list held each manager of the sheet in turn, and "in the same year" kept every row. Of 46 such
# questions and their like over eight made-up sheets 35 were right and six of the others marked likely correct
# (2026-12-28). So the question is asked in which column the entry stands and which value names the row, and the entry
# is looked up in the sheet (_row_named, _entries_shared). Whether the named row is one of those meant is asked beside it.
# How people mean it: of the 11,276 annotated training questions of WikiTableQuestions, one that says "the same ... as"
# leaves the named row out in 135 of 138, one that says "other" or "else" in 32 of 35, and one that says neither in 1 of 148.
# Of 88 made-up questions in seven languages the 64 that keep rows so named their column and their row, and the 24 others
# none, as did 791 questions of 19 other sets, none at 0.95 or more (2026-12-28).
SHARED_QUESTION = (
    "Does the question look for the lines whose entry in some column is the same as that of a line it names, without saying the entry itself? Which column is it, whose entry they have to share with the named line? "
    "Who has the same manager as Ana: the manager. What else did the maker of the oat bar make: the maker. Which orders came in on the day of order 17: the day. How many people work in Ben's department: the department. "
    "none if the question says the entry itself (the people whose manager is Ana), asks what a line it names holds (who is Ana's manager), asks whether two lines it names hold the same, compares by more or less, or names no line.")
SHARED_NONE = "no entry shared with a line it names"
# Of a column of days, what of the day is shared: its year, its month in that year, or its month of any year. "Who has their
# birthday in the same month as Cleo" is of any year, "which invoices were issued in the same month as INV-100" of one:
# without the examples in their words the two stood level for the invoices (0.55 against 0.44; with them 0.85, 2026-12-28).
SHARED_PARTS = {"y": "the year of its day", "m": "the month of its day (March 2021)", "n": "the month of its day whatever the year (any March), as birthdays are"}
SHARED_WITH_QUESTION = (
    "The question looks for the lines whose entry in some column is the same as that of a line it names. Which of these names that line (Ana in \"who has the same manager as Ana\"; the oat bar in \"what else did the maker of the oat bar make\")? "
    "none if the question looks for no lines so.")
SHARED_ALONE_QUESTION = (
    "Nothing is said to be the same as itself: who has the same manager as Ana asks for the others, and so does how many shops stand in the same town as the bakery, whatever else the question asks of them. "
    "The average pay in Ana's department, or how many films the studio behind Jaws made, is asked of a whole group, Ana and Jaws in it. Which of the two is this question? "
    "others = it asks for lines that are like the named one, or that go with it, and the named one itself is left out; none if it asks of the whole group the named line belongs to, or names no line so.")
SHARED_ALONE = {"xo": "others"}
SHARED_FLOOR = 0.2             # "who shares a shift and an office with Ana" names two columns, each with half of the question's share
SHARED_TOLD = "what the line it names holds"      # the look-up's name in STATE, in the choice over the readings it adds (choice_record)


@dataclass(frozen=True)
class SharedRecord:
    """The shared call's record: STATE (the reading call's), its questions, the column each option is of with the part of
    its day that is shared ("" for the entry whole), and the column and the value by which each option names a line."""
    state: dict
    questions: dict
    columns: Mapping[str, tuple[Col, str]]
    rows: Mapping[str, tuple[Col, str]]


def _named_column(name: str) -> tuple[Col, str]:
    """The column a filter or a value coordinate names, and the value."""
    owner, _, value = name.split(":", 1)[1].partition("=")
    table, _, position = owner.rpartition(".")
    return Col(table, int(position)), value


def shared_record(record: ReadingRecord, catalog: Catalog) -> SharedRecord | None:
    """The shared call beside the reading call, over the same state: the columns that call offers a filter by, the values
    of the sheet it offers, and whether the named line is meant too. None where it offers no value or no column."""
    values = {option: _named_column(name) for option, name in record.options.get("value", {}).items()}
    held = {option: _named_column(name)[0] for option, name in record.options.get("filter", {}).items()}
    if not values or not held:
        return None
    told, columns, criteria = record.questions["filter"]["criteria"], {}, {}
    for option, column in held.items():
        if column.position < 0:
            continue
        columns[option], criteria[option] = (column, ""), told[option]
        for part, words in SHARED_PARTS.items() if catalog.table(column.table).is_date_column(column.position) else ():
            columns[option + part], criteria[option + part] = (column, part), f"{told[option]}, {words}"
    criteria = dict(islice(criteria.items(), SAID_OPTIONS_MOST))
    questions = {"shared": {"instructions": SHARED_QUESTION, "criteria": {**criteria, NONE: SHARED_NONE}},
                 "shared_with": {"instructions": SHARED_WITH_QUESTION, "criteria": {**{option: record.questions["value"]["criteria"][option] for option in values}, NONE: "none"}},
                 "shared_alone": {"instructions": SHARED_ALONE_QUESTION, "criteria": {**SHARED_ALONE, NONE: "no"}}}
    return SharedRecord(record.state, questions, {option: columns[option] for option in criteria}, values)


def _row_named(catalog: Catalog, key: Col, value: str, owner: str) -> tuple[NotEquals, list[int]] | None:
    """The data lines of a table a value names, and the condition that keeps every other: in the column the value is of,
    or, where the table is another one, in its first column of texts that holds it."""
    table = catalog.table(owner)
    index = index_of(table)
    for position in (key.position,) if key.table == owner else index.text_columns:
        lines = [i for i, data in enumerate(table.is_data) if data and (held := index.entry(position, i)) is not None and value == (held if isinstance(held, str) else number_text(held))]
        if lines:
            return NotEquals(Col(owner, position), index.entry(position, lines[0])), lines
    return None


def _entries_shared(catalog: Catalog, lines: Sequence[int], column: Col, part: str) -> Condition | None:
    """The condition that keeps the lines whose entry in a column is one that these lines hold: the values they hold, or the
    one day, month or year theirs is of. None where they hold none, more than AMONG_VALUES_MOST, numbers beside texts, or
    days of several."""
    table = catalog.table(column.table)
    index = index_of(table)
    if table.is_date_column(column.position):
        days = {day for i in lines if (day := table.days[column.position][i])}
        spans = {day[:4] if part == "y" else day[:7] if part == "m" else f"m{day[5:7]}" if part == "n" else day for day in days}
        return InPeriod(column, period_from_name(spans.pop())) if len(spans) == 1 else None
    held = {entry for i in lines if (entry := index.entry(column.position, i)) is not None}
    if not held or len(held) > AMONG_VALUES_MOST or len({isinstance(entry, str) for entry in held}) > 1:
        return None
    return Equals(column, held.pop()) if len(held) == 1 else OneOf(column, tuple(sorted(held)))


def _shared(record: SharedRecord, fields: Mapping[str, Mapping[str, float]], catalog: Catalog) -> list[tuple[Condition, float, NotEquals, list[int]]]:
    """What the shared call reads: of each column it names likelier than none, by the likeliest part of its day, and at
    SHARED_FLOOR at least, the condition that keeps the lines that share the named line's entry in it, by how much the
    column is likelier than none, the condition that keeps every line but that one, and its lines."""
    columns, rows = fields.get("shared") or {}, fields.get("shared_with") or {}
    row = max(record.rows, key=lambda option: rows.get(option, 0.0))      # the first of equals, the likeliest of the reading call's
    if rows.get(row, 0.0) <= rows.get(NONE, 0.0):
        return []
    key, value = record.rows[row]
    likeliest: dict[Col, str] = {}
    for option, (column, _part) in record.columns.items():
        if columns.get(option, 0.0) > columns.get(likeliest.get(column), 0.0):
            likeliest[column] = option
    out = []
    for column, option in likeliest.items():
        part = record.columns[option][1]
        if columns[option] <= max(columns.get(NONE, 0.0), SHARED_FLOOR) or column == key:
            continue
        named = _row_named(catalog, key, value, column.table)
        shares = _entries_shared(catalog, named[1], column, part) if named is not None else None
        if shares is not None:
            out.append((shares, W * (_log(columns[option]) - _log(columns.get(NONE, 0.0))), *named))
    return out


def shared_scores(scores: Mapping[str, float], shared: tuple[SharedRecord, Mapping[str, Mapping[str, float]]], catalog: Catalog) -> dict[str, float]:
    """What the shared call reads, in the kinds list's reading: shared:<the entry looked up on the named line>
    (language.among_name), at W times the log odds of its column against none, and that line left out, shared:!<its name>,
    at W times the log odds that the question means the others alone, where it does. Nothing where the sheet holds no
    such entry."""
    out = dict(scores)
    alone = shared[1].get("shared_alone") or {}
    apart = W * (_log(alone.get("xo", 0.0)) - _log(alone.get(NONE, 0.0)))
    for shares, term, others, _lines in _shared(*shared, catalog):
        out[among_name(shares, SLOT_SHARED)] = round(term, SCORE_DIGITS)
        if apart > 0:
            out[among_name(others, SLOT_SHARED)] = round(apart, SCORE_DIGITS)
    return out


def shared_told(shared: tuple[SharedRecord, Mapping[str, Mapping[str, float]]] | None, catalog: Catalog) -> dict[str, str]:
    """What the choice over the kinds list is told of the line the question names, by its name in STATE: its entry in each
    column it shares, as the sheet writes it. A large sheet's choice is shown the columns its readings read and not that
    line: "who has the same manager as Kira Abbott" had her manager's people at 0.33 and none of the readings at 0.66."""
    said = []
    for shares, _term, others, lines in _shared(*shared, catalog) if shared is not None else ():
        table, held, key = catalog.table(others.column.table), shares.column.position, others.column.position
        entries = dict.fromkeys(text for i in lines if (text := table.written[held][i]))
        said.append(f"{table.columns[key].name} {table.written[key][lines[0]]}: {table.columns[held].name} {', '.join(islice(entries, EXAMPLES))}")
    return {SHARED_TOLD: "; ".join(said)} if said else {}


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


PART_SIGNS_MOST = 12       # the signs of the sheets' texts offered beside the question's words
PART_SIGN_CELLS = 400      # ... read off this many of a column's texts


def cell_signs(catalog: Catalog, question: str) -> list[str]:
    """The signs the workbook's texts hold inside some of a column's cells and not inside others, the commonest first: what a
    question may name in words ("an underscore", "a percent sign", "un guion bajo"). Those it writes itself are none of them."""
    held: Counter[str] = Counter()
    for table in catalog.tables:
        for position, column in enumerate(table.columns):
            texts = [text for text in list(index_of(table).value_lines[position])[:PART_SIGN_CELLS]] if column.kind != V_NUMBER else []
            signs = Counter(sign for text in texts for sign in {letter for letter in text if not letter.isalnum() and not letter.isspace()})
            held.update({sign: 1 for sign, cells in signs.items() if cells < len(texts)})
    return [sign for sign, _columns in sorted(held.items(), key=lambda each: (-each[1], each[0])) if sign not in question][:PART_SIGNS_MOST]


def part_record(question: str, catalog: Catalog) -> tuple[dict, dict, dict[str, str]]:
    """The part call: whether the question keeps rows by a part of a text, and which of its spans is that part, over
    the question alone: (STATE, questions, {key: span}), all empty for a question with no word. A call of its own, as
    the tie call is. The language holds the condition (Contains and its anchor) and, until 2026-12-22, no reading
    proposed an anchored one, nor a text inside longer cells where some cell is exactly it (semantics.exact_wins):
    "how many foods have names starting with A" counted every line. Its spans are distinct as written (said_spans): a
    letter and a word that fold alike are each an option. After them the signs of the sheets' own texts (cell_signs), which
    a question names in words: "how many handles contain an underscore" (review, 2026-12-26)."""
    spans = said_spans(question, written=True)
    if not spans:
        return {}, {}, {}
    mapping = {f"w{at:03d}": span for at, span in enumerate((*spans, *cell_signs(catalog, question)))}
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
    stated: dict[str, float] = {}
    for key, span in mapping.items():
        if (said := term(texts, key)) > 0:            # two spans that fold alike are one text, at the likelier's term
            stated[fold(span)] = max(stated.get(fold(span), 0.0), said)
    if not anchors or not stated:
        return out
    for table in catalog.tables:
        index = index_of(table)
        for position, cells in index.value_lines.items():
            column = Col(table.id, position).name
            if table.columns[position].kind == "number" and out.get(coordinate(SLOT_FILTER, column), 0.0) <= 0:     # "a ZIP starting with 0": the digits of a number the question keeps rows by
                continue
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
# Asked which currency the answer is to be expressed in, "which supplier has the lowest quote in euros" wanted none, its answer
# being a name, nor did "orders above 500 euros": the amounts were ranked, and held to the limit, in the currency they stand in.
CONVERT_INSTRUCTIONS = (
    "STATE describes the person's spreadsheet and their question. Which currency does the question want amounts of money in: the amount it asks for, the amounts it "
    "ranks or compares, or a limit it sets (\"more than 500 euros\")? Choose that currency, whatever currency the sheet's amounts are in. Choose none when the "
    "question names no currency, when it names one only to pick the rows that are in it (\"how many orders in euros\"), or when what it names is something else (a "
    "programming language, a word written in capitals).")
CONVERT_NONE = "no conversion"
# The question's likeliest currency is offered from the first probability: its converted columns join the catalog, and the
# reading and the choice decide between an amount as held and the amount converted. From the second on the question is held
# to want it, and an answer whose amounts are in another is not served for one (engine/calculations/specifications.py).
CONVERT_OFFER, CONVERT_SURE = 0.1, 0.5


def convert_record(catalog: Catalog, question: str, targets: Sequence[str], active_sheet: str | None = None) -> tuple[dict, dict, dict[str, str]]:
    """The convert question: which of ``targets`` (currency codes, options o00, o01, ...) the question wants amounts of
    money in, or none. Returns (STATE, questions, criteria)."""
    criteria = {f"o{at:02d}": code for at, code in enumerate(targets)}
    criteria[NONE] = CONVERT_NONE
    return sheet_state(catalog, question, active_sheet), {"convert": {"instructions": CONVERT_INSTRUCTIONS, "criteria": criteria}}, criteria


# --------------------------------------------------------------------------------- the currency a column's figures are in
# Which columns hold money, and in what currency, went by English words of a header and a column headed "currency": "Salary"
# was no amount, so "what is the average salary in euros" of a sheet that names no currency was asked back; cells such as
# "$1,240.00" said no currency, so their total asked in euros was served in dollars with no word of it; and a column of codes
# headed "Devise" was none, so "le montant total en euros" added the euro lines alone (48 of 81 made-up questions that name a
# currency were asked back or refused by the engine live on 2026-12-28, 5 more answered wrong with no warning).
CURRENCY_QUESTION = (
    'In which currency are the figures of the column headed "{header}" in the table "{table}"? What tells is what the sheet says: that header or its unit, how '
    "the column's cells are written, the table's title or the lines over it, the header of another column that counts the same kind of thing, or a column "
    "beside it that gives each line's currency.")
CURRENCY_ANSWERS = {CURRENCY_OWN: "not one currency: it differs from line to line, as another column or the cells themselves give it",
                    CURRENCY_OTHER: "another currency than these, which the sheet names",
                    CURRENCY_UNSAID: "they are amounts of money, and nothing says in which currency",
                    NONE: "they are no amounts of money (a count, a length of time, a share, a score, a year, an exchange rate, a number that names something)"}
# The day an amount is exchanged on. The table's first column of days was taken for it: a hire date, a birth date or a deadline
# as readily as the day of the order.
CURRENCY_DAY = ('The amounts of money of the table "{table}" are to be exchanged, each at the exchange rate of its own day. Which of its columns says the day '
                "a line's amounts are of: the day they were paid, charged, earned, submitted, counted or written down?")
CURRENCY_DAY_NONE = ("none of these: their days are of something else (a birth, the start of a job, a deadline, an end), or the amounts are of no one day (a "
                     "yearly salary, a list price)")
CURRENCY_CELLS = 6             # the different cells shown of each column of a table asked about
CURRENCY_ASKED_MOST = 24       # the columns one call asks about; a wide workbook's in several calls side by side


def currency_record(catalog: Catalog, columns: Iterable[Col], codes: Sequence[str]) -> tuple[dict, dict, dict[str, Col], dict[str, str], dict[str, tuple[str, dict[str, int]]]]:
    """The currency call: of each of ``columns``, number columns of the workbook, which currency its figures are in as the
    sheet says it: one of ``codes`` (options c00, c01, ...), each line's own, another, none it names, or no money at all;
    and of each of their tables that has columns of days, which of them says the day its amounts are of (options d00, d01,
    ...), or none. Returns (STATE, questions, question -> column, option -> code, question -> (table, option -> position)).
    A table is shown by what stands over it and by its own columns, each with some of its cells as written and its unit
    where its header does not say it (a currency the person stated in the conversation, engine/dataset_semantics.py); not by
    those the knowledgebase added, which are facts of what a cell names (a city's country's currency) and no word of the
    sheet's about its amounts. Where a sign stands in the column or over its table, that nothing says its currency is no
    answer: "$1,240.00" can be the dollars of several countries, and was read so as often as in US dollars (2026-12-28)."""
    asked = sorted(columns)
    options = {f"c{at:02d}": code for at, code in enumerate(codes)}
    tables, questions, of, days = [], {}, {}, {}
    for table_id in dict.fromkeys(column.table for column in asked):
        table = catalog.table(table_id)
        dated = [position for position in index_of(table).date_columns if position not in table.knowledgebase and not table.columns[position].no_year]
        shown = [column for column in table.columns[:UNIT_HEADERS_MOST] if column.position not in table.knowledgebase]
        shown += [table.columns[position] for position in sorted({*dated, *(column.position for column in asked if column.table == table_id)}) if position >= UNIT_HEADERS_MOST]
        tables.append({"table": f"T{len(tables) + 1}", **_titled(table),
                       "columns": [{"header": column.name, **({"unit": column.unit} if fold(column.unit) not in fold(column.name) else {}),
                                    "cells": _cells_written(table.table, column.position, CURRENCY_CELLS)} for column in shown]})
        over = [tables[-1].get("title", ""), *tables[-1].get("lines over it", ())]
        for column in asked:
            if column.table == table_id:
                key = f"m{len(questions):02d}"
                of[key] = column
                head = table.columns[column.position]
                signed = writes_a_currency_sign("\n".join((*over, head.name, head.unit, *_cells_written(table.table, column.position, CURRENCY_CELLS))))
                questions[key] = {"instructions": CURRENCY_QUESTION.format(header=head.name, table=tables[-1]["table"]),
                                  "criteria": {**options, **{answer: text for answer, text in CURRENCY_ANSWERS.items() if not (signed and answer == CURRENCY_UNSAID)}}}
        if dated:
            key = f"d{len(days):02d}"
            days[key] = (table_id, {f"d{at:02d}": position for at, position in enumerate(dated)})
            questions[key] = {"instructions": CURRENCY_DAY.format(table=tables[-1]["table"]),
                              "criteria": {**{option: table.columns[position].name for option, position in days[key][1].items()}, NONE: CURRENCY_DAY_NONE}}
    return {"tables": tables}, questions, of, options, days


def currencies_said(fields: Mapping[str, Mapping[str, float]], of: Mapping[str, Col], options: Mapping[str, str]) -> dict[Col, str]:
    """What the currency call reads of each column: a code, CURRENCY_OWN, CURRENCY_OTHER, CURRENCY_UNSAID or NONE, the likeliest."""
    likeliest = {key: max(sorted(probabilities), key=probabilities.__getitem__) for key, probabilities in fields.items() if key in of}
    return {of[key]: options.get(answer, answer) for key, answer in likeliest.items()}


def currency_days(fields: Mapping[str, Mapping[str, float]], days: Mapping[str, tuple[str, Mapping[str, int]]]) -> dict[str, int | None]:
    """The column of days the currency call reads each table's amounts to be of, the likeliest; None for a table whose
    days are of something else."""
    return {table_id: positions.get(max(sorted(fields[key]), key=fields[key].__getitem__)) for key, (table_id, positions) in days.items() if key in fields}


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
# A list that holds what a title or a note says (Decoder.decode_kinds) is told that a reading may be that and no
# computation, and is shown the thing asked for alone as its answer: "What does ANSI stand for?" had its note at .21 and
# none at .78, and at .99 so (46 questions their notes answer: .68 on average, .91 so, 2026-12-25). Every other list is
# asked as before.
CHOICE_SAID = "An option may also give what a title or a note of the sheet says. "
WHOLE_CELLS, WHOLE_CELL_CHARS = 600, 40      # a workbook whose tables hold at most this many cells together is shown whole
READ_AS_CHARS, READ_AS_MOST = 300, 1_200
PREVIEW_ROWS, PREVIEW_CELL, PREVIEW_CHARS = 3, 40, 160


def told_apart(lines: Sequence[str]) -> list[str]:
    """Read-as lines as a question shows them beside one another: each by its first READ_AS_CHARS characters, and those that
    read alike there whole, to READ_AS_MOST. A sheet with long headings says its conditions first: "did poor fathers
    receive more child support on average than poor mothers did" offered whether theirs is above and whether it is below
    in the same three hundred characters, and the choice took the wrong one at 0.73 (sa_12s0568); so did 14 of the 115
    lists that hold a comparison two ways in 190 yes/no questions of the generated sweep, on the live engine too
    (2026-12-25)."""
    cut = [line[:READ_AS_CHARS] for line in lines]
    alike = Counter(cut)
    return [line[:READ_AS_MOST] if alike[short] > 1 else short for line, short in zip(lines, cut)]


NOTHING_SO = "nothing and nobody: no line of the sheet is so"
CELL_BLANK = "nothing is written there: blank"


def _at_days_rate(program: Program, catalog: Catalog, width: int) -> frozenset[int]:
    """The places of an answer's rows, ``width`` cells each as the question asks for them (asked_rows), that hold an amount
    of money read at the exchange rate of the day the question is asked on (CatalogTable.told), or worked out from such."""
    told = lambda column: column.position in catalog.table(column.table).told     # noqa: E731
    cells, parts = sheet_columns(program), one_by_one(program) or (program,)
    ahead = max(len(cells), 1 if len(parts) > 1 else 0)     # of several figures the columns' names stand before them
    held = {at for at, column in enumerate(cells) if column is not None and told(column)}
    held.update(at for at in range(ahead, width) if any(is_an_amount(part, told) for part in (parts if len(parts) == 1 else parts[at - ahead::width - ahead])))
    order = answer_order(program)
    return frozenset(held if order is None else (place for place, at in enumerate(order) if at in held))


def preview(rows: Sequence[Sequence], amounts: Collection[int] = ()) -> str:
    """An answer as the choice shows it: its first rows' cells, clipped, and how many rows follow; that no line is so, or
    that the cell is blank, in words. A number at one of the places ``amounts`` (_at_days_rate) stands to the cent."""
    rows = list(rows)
    if all(cell is None for row in rows for cell in row):
        return CELL_BLANK if rows else NOTHING_SO

    def told(at: int, cell) -> str:
        """A cell as the choice shows it; of a ranking of columns the column's name stands at a place of figures too."""
        amount = parse_number(str(cell)) if at in amounts and isinstance(cell, (int, float, str)) else None
        return str(cell)[:PREVIEW_CELL] if amount is None else _in_cents(amount.value)

    text = " | ".join(", ".join(told(at, cell) for at, cell in enumerate(row)) for row in rows[:PREVIEW_ROWS])
    if len(rows) > PREVIEW_ROWS:
        text += f" (and {len(rows) - PREVIEW_ROWS} more rows)"
    return text[:PREVIEW_CHARS]


def choice_told(filled: Collection[str], scores: Mapping[str, float], catalog: Catalog, likeliest: Program | None = None) -> dict[str, str]:
    """What the choice over a list is told of how the list's readings read the question, each rule by its name in STATE.
    filled: the coordinates its programs fill; scores: the reading they were built from; likeliest: the program that leads the
    list. Where that one gives its figure or its order for each currency, that amounts in several are answered so
    (CURRENCIES_RULE): of a list a ranking of plain numbers leads, the choice is told nothing of them. Where one keeps rows by values
    the question describes in words, what the among call was told of such words: the choice held "how many kids were
    admitted" to be none of the readings at 0.79 beside "Age is at most 17", and at 0.24 told so. Where one groups by
    ranges whose width the question does not state, that a width is the reading's to take: "the total of Umsatz for each
    range of Preis (50 wide)" had 0.25 for "Umsatz nach Preisklasse" and none 0.68, and 0.96 told so (over 18 such
    questions the right answers' share 0.74, and 0.93; 2026-12-25). Where one takes its lines from an end of time, that
    first and last are by the dates: over a sheet in no order of time "第一筆訂單的訂單編號" (the first order's number) had
    0.35 for the earliest order and 0.54 for the sheet's first line, and 0.98 told so (over 40 such questions the least
    share of a right answer that stood on the list 0.35, and 0.92). Where one answers for each of the sheets alike the
    question asks an answer for each of, that such a question names no one sheet: STATE says that a question that names
    none asks about the one in view (TAB_IN_VIEW_CONVENTION)."""
    ranges = scores.get(UNSTATED_WIDTH, 0.0) > 0 and any(name.startswith(f"{UNSTATED_WIDTH}:") for name in filled)
    sheets = any(coordinate(SLOT_SPLIT, column) in filled for column in catalog.tab_columns)
    read = {slot_of(name) for name in filled}
    return {**({AMONG_TOLD: AMONG_RULE} if SLOT_AMONG in read else {}), **({RANGES_TOLD: RANGES_RULE} if ranges else {}), **({ORDERED_TOLD: ORDERED_RULE} if SLOT_ORDERED in read else {}),
            **({TABS_TOLD: TABS_RULE} if sheets else {}), **({CURRENCIES_TOLD: CURRENCIES_RULE.format(asked=CURRENCIES_ENDS) + "."} if likeliest is not None and keeps_currencies_apart(likeliest) else {})}


def choice_record(catalog: Catalog, question: str, listed: Sequence[tuple[str, Sequence[Sequence]]], active_sheet: str | None = None,
                  programs: Sequence[Program] = (), told: Mapping[str, str] | None = None) -> tuple[dict, dict]:
    """(STATE, questions) of the choice over listed candidates, each (read-as sentence, rows), in decoder order: option
    r00 is the first, at most CHOOSE_K, and none. active_sheet: the client's tab in view (sheet_state). programs: the
    listed candidates' programs, in the same order; a workbook too large to show whole is shown in the columns they read
    (read_tables), and a list that holds what a title or a note says is told as such (CHOICE_SAID). A column of days whose
    cells write a time of day is shown with its times where one of the listed programs reads them (language.times_of): checked
    against lines that showed the days alone, "how many responses came in before 9 am" found its right answer 0.07 likely
    and none of them 0.91, and "how many calls came after 5 pm" none at 0.92 where the right one stood first on the list
    (2026-12-25). told: what STATE says besides of how the list's readings read the question (choice_told)."""
    shown = told_apart([read_as for read_as, _rows in listed[:CHOOSE_K]])
    days = any(table.told for table in catalog.tables)
    rated = lambda at, rows: _at_days_rate(programs[at], catalog, max(map(len, rows), default=0)) if days and at < len(programs) else ()     # noqa: E731
    criteria = {f"r{at:02d}": f"{read_as} -> answer: {preview(rows, rated(at, rows))}" for at, (read_as, (_read_as, rows)) in enumerate(zip(shown, listed))}
    criteria[NONE] = CHOICE_NONE
    times = frozenset(column for program in programs[:CHOOSE_K] for column in times_of(program) if catalog.writes_times(column))
    state = {**sheet_state(catalog, question, active_sheet, times), **(told or {})}
    whole = whole_tables(catalog, times=times)
    read = {} if whole else read_tables(catalog, programs[:CHOOSE_K], times)
    instruction = CHOICE_INSTRUCTION_WHOLE if whole else CHOICE_INSTRUCTION_READ if read else CHOICE_INSTRUCTION
    if any(says_note(program, catalog) for program in programs[:CHOOSE_K]):
        instruction = instruction.replace("Choose the reading", CHOICE_SAID + "Choose the reading", 1)
    return {**state, "lines": whole or read} if whole or read else state, {"reading": {"instructions": instruction, "criteria": criteria}}


def _data_tables(catalog: Catalog) -> list:
    return [table for table in catalog.tables if table.kind in (KIND_TABLE, KIND_FAMILY) and table.lines]


# --------------------------------------------------------------------------------------- what the titles and notes say
# A question can ask what stands around a sheet's tables and in none of them: "How many inches across does a tree need to
# be to count as growing stock?" is answered by the footnote of "Growing stock \\3", "what year is this data from" by the
# title, and each was answered with a figure of the table (sa_12s0887, ht_1061, the generated sweep, 2026-12-25). Which
# title or note says it is asked in a call of its own, of a workbook that has any, and the one it names stands on the
# kinds list beside the readings of the tables (Decoder.decode_kinds). It answers too what one row or column a note is said
# of: "Which weapon category do killings with a hammer fall under?" is "Blunt objects \\1", by "Refers to club, hammer, etc.".
# A note several rows share is their note column's (compiler._notes_told), so an option tells which of the two it is. Of 396
# questions the tables of such workbooks answer it named a note for none, nor of 15 on notes that rows share; of 48 that
# the notes answer and 22 that ask what one is said of, for all.
NOTE_QUESTION = ("The titles and notes around a sheet's tables say things that no row or column holds: the unit of the figures, the day they are as of, who published them, what a sign or a "
                 "short code stands for, what a row or a column counts and leaves out. Is the question answered by one of these titles or notes, or does it ask which one row or column a note is said "
                 "of? Choose that title or note. none if the answer is read, counted or worked out from the rows and columns of the tables, if the question asks which, or how many, of the rows share "
                 "a note that is said of several, or if no title or note says it.")
NOTE_NONE = "no title or note: the tables' rows and columns answer it, or nothing does"
NOTE_OF_ONE, NOTE_OF_SEVERAL = "said of one row or column", "said of several rows or columns"
NOTE_OPTIONS_MOST, NOTE_CHARS = 80, 240
NOTE_TABLES_MOST, NOTE_COLUMNS_MOST, NOTE_LABELS_MOST = 12, 20, 3      # what the call is shown of the tables: their headers and first labels
STATED_QUESTION = ("NOTE stands beside the tables of the person's spreadsheet and answers the question. Each option is one thing it states, in [brackets] where the note writes it. Which of them "
                   "is, alone, what the question asks for? none if the question asks for what the note says as a whole (what something means, what it counts or leaves out, why), or for more "
                   "than one of them. Of a figure given both alone and with the word after it, choose it alone, unless that word is part of the number itself, as in 14 million.")
STATED_NONE = "the note as a whole"
STATED_OF = "the one row or column the note is said of, where the question asks which one that is"
STATED_AROUND = 60      # characters of the note shown on each side of a thing it states


def note_record(question: str, catalog: Catalog) -> tuple[dict, dict, dict[str, tuple[str, int]]]:
    """The note call: which of the workbook's titles and notes says what the question asks for, over the question, the
    tables' headers and first labels: (STATE, questions, option -> (table id, line) of Catalog.said). Each different
    sentence is one option, with what carries its sign; of more than NOTE_OPTIONS_MOST, those holding the question's
    words, a word telling as much as the fewer of them hold it. Nothing is asked where a workbook says nothing beside
    its tables."""
    said: dict[str, tuple[str, int]] = {}
    for table in catalog.said:
        for at, words in enumerate(table.folds[SAID]):
            said.setdefault(words, (table.id, at))
    if len(said) > NOTE_OPTIONS_MOST:
        asked = set(question_words(question))
        held = {words: asked & set(words_of(words)) for words in said}
        holders = Counter(word for words in held.values() for word in words)
        telling = set(sorted(said, key=lambda words: -sum(1.0 / holders[word] for word in held[words]))[:NOTE_OPTIONS_MOST])
        said = {words: at for words, at in said.items() if words in telling}
    if not said:
        return {}, {}, {}
    options = {f"n{number:02d}": held for number, held in enumerate(said.values())}
    criteria = {}
    for option, (table_id, at) in options.items():
        texts = catalog.table(table_id).texts
        of = texts[SAID_OF][at]      # one thing, where the note has it among what it states (catalog._said_table)
        criteria[option] = texts[SAID][at][:NOTE_CHARS] + (f" ({NOTE_OF_ONE if of in texts[STATES] else NOTE_OF_SEVERAL}: {of})" if of else "")
    tables = [{"tab": table.tab, "columns": [column.name[:OPTION_CHARS] for column in table.columns if column.col >= 0][:NOTE_COLUMNS_MOST],
               "rows": [line.label[:WHOLE_CELL_CHARS] for line in table.table.lines[:NOTE_LABELS_MOST]]} for table in catalog.tables if table.kind == KIND_TABLE][:NOTE_TABLES_MOST]
    return {"question": question, "tables": tables}, {"note": {"instructions": NOTE_QUESTION, "criteria": {**criteria, NONE: NOTE_NONE}}}, options


def stated_record(question: str, catalog: Catalog, note: tuple[str, int]) -> tuple[dict, dict, dict[str, tuple[str, int]]]:
    """The stated call: which of the things a note states (its dates and figures, the words after its label), or whether
    the one thing it is said of, the question asks for: (STATE, questions, option -> (table id, line) of Catalog.said).
    ``note``: the line of the sentence, whose things are the lines after it. Nothing is asked of a note that has none."""
    table_id, at = note
    texts, folds = catalog.table(table_id).texts, catalog.table(table_id).folds
    text, options, criteria = texts[SAID][at], {}, {}
    for line in range(at + 1, len(folds[SAID])):
        if folds[SAID][line] != folds[SAID][at] or len(options) >= OPTIONS_MOST:
            break
        thing = texts[STATES][line]
        start = text.find(thing)
        option = f"s{len(options):02d}"
        options[option] = (table_id, line)
        criteria[option] = f"{thing}: {STATED_OF}" if thing == texts[SAID_OF][line] else f"{thing}: {text[max(0, start - STATED_AROUND):start]}[{thing}]{text[start + len(thing):start + len(thing) + STATED_AROUND]}"[:NOTE_CHARS]
    if not options:
        return {}, {}, {}
    return {"question": question, "note": text}, {"stated": {"instructions": STATED_QUESTION, "criteria": {**criteria, NONE: STATED_NONE}}}, options


def says_note(program: Program, catalog: Catalog) -> bool:
    """Whether a program gives what a title or a note says (Catalog.said), and no computation over a table."""
    return any(catalog.table(table).kind == KIND_SAID for table in tables_of(program))


def asked_rows(program: Program, rows: Sequence[Sequence], catalog: Catalog) -> Sequence[Sequence]:
    """An answer's rows as what the question asks for: of what a title or a note says, the thing alone, without the
    sentence served beside it to show where it is read. Which senator took over the seat of one who resigned had one name
    by the note and by the column of notes, at .40 and .55, for two answers (sa_12s0407, 2026-12-25). A figure asked of
    the top group stands before the group, as the answer gives it (execute.answer_order): the year with the most releases,
    2020, and how many it had, 3, are two answers, and at .50 and .45 were served as one that is .95 sure."""
    if (order := answer_order(program)) is not None:
        return [[row[at] for at in order] for row in rows]
    return [row[:1] for row in rows] if says_note(program, catalog) else rows


def note_line(probabilities: Mapping[str, float], options: Mapping[str, tuple[str, int]]) -> tuple[str, int] | None:
    """The line of Catalog.said a note call's or a stated call's answer names: the likeliest option's, where it is likelier
    than none."""
    option = max(options, key=lambda name: probabilities.get(name, 0.0))
    return options[option] if probabilities.get(option, 0.0) > probabilities.get(NONE, 0.0) else None


# ------------------------------------------------------------------------------------------------- what the sheet holds
# A question can ask what its sheet does not hold, and the reading then finds the nearest thing it does: "What is
# Smith's phone number?" of a sheet of account numbers answered an account number, "What was the median age of widowed
# men back in 2006?" of a table titled 2011 answered 2011's 70, each with no warning. Asked of the question and the
# sheet alone, beside the reading call, and only of a sheet it can be shown whole in what may hold the thing: a sheet
# of 143 columns shown as its first 60 "did not hold" the air carrier fatalities of its 71st, nor a roster shown as
# three places of work the people who work from home ("Remote"), and right answers were marked very likely wrong (10 of
# 675 dev questions, 2026-12-25). Shown whole, 8 of 1,171 generated questions their sheets answer and 15 of 1,218 dev
# questions are read as missing one of the three, against 60 of 67 their sheets do not.
HELD_TITLES_MOST = 6
HELD_CHARS_MOST = 40_000      # what is shown of a sheet: its headers, headings and line labels all of them, or it is not asked
HELD_VALUES_MOST = 300        # a text column of at most this many different values is shown with all of them, while there is room
HELD_THING = ("What the question wants to be told: the figure, name, date or other fact it asks for (a price, a phone number, how "
              "many, who won). Does the sheet give that very thing, in a column, a line, a heading or by working it out from them? held = "
              "it does, under the same or other words; missing = it gives only something else (a share where an amount is asked, an account "
              "number where a phone number is asked); none if you cannot tell what is asked, or it may be among the values of a column "
              "that lists only some of them.")
HELD_WHOSE = ("Whom or what the question asks about: the person, place, product, group or kind it names. Is each one it names in the "
              "sheet? held = each is, written the same or another way (US for United States); missing = the question names one that no "
              "line, heading or column of the sheet is; none if it names none.")
HELD_WHEN = ("The question names a time: a year, a month, a date or a period. Of what time are the figures of this sheet, by its titles, "
             "tabs, headers, headings, lines and the range of its dates and years? held = that time is one of theirs, lies within them, or is "
             "one a change they give is counted from; missing = they are of another time or other times, and that time is none of them; unsaid "
             "= nothing in the sheet says of what time they are; none if the question names no time, or asks no more than whether there is "
             "anything of that time.")


def held_sheet(catalog: Catalog) -> list[dict]:
    """A workbook as the holding call is shown it, the same for every question: each table's tab, titles, headers with
    the range of their numbers and dates, headings and totals; none for a sheet where those alone are past
    HELD_CHARS_MOST. A text column is shown with every value it holds, those of the fewest values first, while there is
    room; one that is not says how many it holds. A table that a family merges is shown as the family's. A sheet small
    enough is shown line by line (whole_tables), and one that only the parts read out of its cells take past that in the
    columns it writes: a cell shows its parts. Fifty states with two senators each, "Ann Lee (A) 2013", were shown as
    lists of values once the names, parties and years were columns too, and the votes of a state that held no election,
    "(X)", were no longer missing (2026-12-25). A column of stamps is shown with its times: by its days alone the sheet
    held no hour, and right answers to "how many responses came in before 9 am" were marked very likely wrong (2026-12-25).
    A table whose amounts are in several currencies says what a figure of them is (CURRENCIES_RULE)."""
    times = frozenset(Col(table.id, position) for table in catalog.tables for position in table.time_columns if table.is_date_column(position))
    whole = whole_tables(catalog, times=times) or whole_tables(catalog, parts=False, times=times)
    families = [table for table in catalog.tables if table.kind == KIND_FAMILY and table.lines]
    merged = {(line.tab, column.name) for family in families for line in family.lines for column in family.table.columns}
    tables, listed = [], []
    for table in catalog.tables:
        if not table.lines or table.kind == KIND_TABLE and families and all((table.tab, column.name) in merged for column in table.table.columns):
            continue
        entry = {"tab": table.tab, "lines in all": len(table.lines), "columns": []}
        if table.kind == KIND_FAMILY:
            entry["merges tabs"] = list(dict.fromkeys(line.tab for line in table.lines))
        context = getattr(table.table, "context", None)
        titles = list(dict.fromkeys(text[:TITLE_CHARS] for _address, text in context.titles))[:HELD_TITLES_MOST] if context is not None else []
        if titles:
            entry["titles"] = titles
        if index_of(table).money_apart or index_of(table).currency_column is not None:
            entry[CURRENCIES_TOLD] = CURRENCIES_RULE.format(asked=CURRENCIES_ENDS if index_of(table).money_apart else CURRENCIES_FIGURES) + CURRENCIES_HELD + "."
        for position, column in enumerate(table.columns):
            shown = {"header": column.name[:OPTION_CHARS], "kind": column.kind}
            if position in table.told:
                shown["amounts in"] = catalog.conversions[(table.id, position)].target
                entry["columns"].append(shown)
                continue
            held = [value for value in (_as_told(table, position, times, table.days[position]) if column.kind in (V_DATE, V_PERIOD) else table.numbers[position]) if value is not None]
            if held and column.kind != V_TEXT and not column.no_year:
                least, most = (str(end)[:CELL_CHARS] if column.kind != V_NUMBER else number_text(end) for end in (min(held), max(held)))
                shown.update({"from": least, "to": most})
            else:
                values = list(dict.fromkeys(text[:WHOLE_CELL_CHARS] for text in _as_told(table, position, times, table.texts[position]) if text))
                shown["examples"] = values[:EXAMPLES]
                if len(values) > EXAMPLES:
                    shown["different values"] = len(values)
                    listed.append((len(values), len(tables), position, shown, values))
            entry["columns"].append(shown)
        headings = list(dict.fromkeys(" ".join(name.split())[:WHOLE_CELL_CHARS] for line in (*table.table.lines, *table.table.printed) for name in (*line.section, *([line.label] if line.role != RECORD else [])) if name))
        if headings:
            entry["headings and totals"] = headings
        if table.id in whole:
            entry["lines"] = whole[table.id]
        tables.append(entry)
    room = HELD_CHARS_MOST - len(json.dumps(tables, ensure_ascii=False))
    if room < 0:
        return []
    if not whole:
        for count, _table, _position, shown, values in sorted(listed, key=lambda one: one[:3]):
            room -= len(json.dumps(values, ensure_ascii=False))
            if count > HELD_VALUES_MOST or room < 0:
                break
            del shown["examples"], shown["different values"]
            shown["values"] = values
    return tables


def held_record(question: str, sheet: Sequence[dict]) -> tuple[dict, dict]:
    """(STATE, questions) of the holding call: whether the sheet (held_sheet) holds the thing, the ones and the time the
    question asks about; ({}, {}) for none. Whom it asks about is asked only of a sheet shown line by line."""
    if not sheet:
        return {}, {}
    questions = {"held_thing": {"instructions": HELD_THING, "criteria": {"held": "the sheet gives it", "missing": "the sheet gives only something else", NONE: "cannot tell"}},
                 "held_when": {"instructions": HELD_WHEN, "criteria": {"held": "of the time the question names", "missing": "of another time only",
                                                                       "unsaid": "the sheet does not say", NONE: "names no time, or asks whether there is anything of it"}}}
    if any("lines" in table for table in sheet):
        questions["held_whose"] = {"instructions": HELD_WHOSE, "criteria": {"held": "each is in the sheet", "missing": "one it names is not in the sheet", NONE: "names none"}}
    return {"question": question, "tables": list(sheet)}, questions


def unheld(fields: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    """{"thing" | "whose" | "when": the probability that the sheet does not hold it} of the holding call's answer."""
    return {name: (fields.get(f"held_{name}") or {}).get("missing", 0.0) for name in ("thing", "whose", "when")}


def _table_lines(table, positions: Sequence[int], times: frozenset[Col]) -> list:
    """A table line by line in the columns at positions, each cell as the sheet wrote it (to WHOLE_CELL_CHARS), those of
    ``times`` with their time of day and an amount at the day's exchange rate to the cent (_as_told); where its lines stand
    under headings, each line as its headings, outermost first, and its cells, since a reading names them ("under ...")."""
    written = [_as_told(table, position, times, table.written[position], in_cents=True) for position in positions]
    cells = [[(column[at] or "")[:WHOLE_CELL_CHARS] for column in written] for at in range(len(table.lines))]
    if any(line.section for line in table.lines):
        return [{"under": [" ".join(band.split())[:WHOLE_CELL_CHARS] for band in line.section], "cells": row} for line, row in zip(table.lines, cells)]
    return cells


def whole_tables(catalog: Catalog, parts: bool = True, times: frozenset[Col] = frozenset()) -> dict[str, list]:
    """Each data table line by line (_table_lines), where the workbook's tables hold at most WHOLE_CELLS cells together:
    the choice checks an answer against the lines, as a reader of the sheet would. Empty for a larger workbook. parts:
    the columns read out of other columns' cells among them."""
    data = _data_tables(catalog)
    shown = {table.id: [at for at, column in enumerate(table.columns[:MAX_COLUMNS]) if parts or column.col >= 0] for table in data}
    if not data or sum(len(table.lines) * len(shown[table.id]) for table in data) > WHOLE_CELLS:
        return {}
    return {table.id: _table_lines(table, shown[table.id], times) for table in data}


def read_tables(catalog: Catalog, programs: Sequence[Program], times: frozenset[Col] = frozenset()) -> dict[str, dict]:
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
                       "lines": _table_lines(table, positions[table.id], times)} for table in data}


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


DIVISION_QUESTION = ("The question asks how many times one figure goes into another, or for one figure divided by another. Which of the "
                     "two divisions is the one it asks for? \"How many times X is Y\" asks for Y over X (how many times 5 is 20 is 4); \"X "
                     "is how many times Y\", \"how many times higher is X than Y\", \"how many times as many X as Y\" and \"the ratio of X "
                     "to Y\" ask for X over Y.")


LEFT_OUT_QUESTION = ("The question leaves one out of a ranking (\"after X\", \"other than X\", \"leaving out X\"). Which of the others does it "
                     "ask for? The first of them, where leaving X out is what the question says of the place (\"after X, which one has "
                     "the most\", \"which comes next after X\"); one below the first only where the question names that place too "
                     "(\"leaving out X, which comes second\").")
DATED_QUESTION = ("The question says one time (a year, a month, a day), and a line of the sheet writes more than one date. Which date is the time "
                  "said of? The one that dates what the question speaks of: what was sold in May by the date of its sale, what arrived in May "
                  "by the date it arrived. Of both dates only where the question says that both happened in that time (\"joined and left in "
                  "2020\", \"placed and delivered in May\").")
EITHER_OR_BOTH_QUESTION = ("The question says two things a line of the sheet may hold. Does it ask for the lines that hold both of them, or for the lines "
                           "that hold either? Both, where the two are said of the same ones (\"joined and left in 2020\", \"red ones that were "
                           "sold\"); either, where it says or, or adds up two kinds (\"late or damaged\", \"the red ones and the sold ones\").")
# A figure of what another tab holds of the things a tab's lines name, of each thing once (language.READ_ONCE) and of every line
# again. "What is the total salary of everyone who took a holiday" is the first, 141,000, and was answered 230,000, two of
# them away twice; "how much did the visits of November bring in" is the second, though the fee stands with the class
# (made-up sheets, 2026-12-29). Asked of 52 such phrases in English, German, French and Spanish, 26 of them kept back
# until the wording stood, the likelier of the two was the one meant for 51 (2026-12-30).
ONCE_QUESTION = ("Each row of '{lines}' names one {thing}, and several rows may name the same one. '{things}' says of each {thing} its {facts}. The question asks for one figure worked out of {facts}. "
                 "Is a {thing} that several rows name counted once in it, or again for every row that names it? once = the question is about the {thing}s themselves, those that the rows pick out, and "
                 "{facts} is a fact of each that no further row adds to. again = the question is about what the rows record, each a sale, a trip, a visit of its own, and every one of them adds the {facts} "
                 "of the {thing} it names. none if the question asks for no such figure.")
ONCE_OR_AGAIN = ("once, however many rows name it", "again for every row that names it")
# One reading on the lines of two tables or more: the customers counted on their own table (793) and among one region's
# orders (629), the people of three countries and of those countries' cities (7,561,900 and 2,947,140).
WHOSE_LINES_QUESTION = (
    'The figure the question asks for can be read from the lines of more than one table of the workbook. "tables" shows them: how many lines each has, its columns and its first lines. '
    "Whose lines does the question ask about? First, what one line of the table is: the table whose every line is one of the things the question counts, adds, averages or lists "
    "(customers: the table with a line a customer, not the orders that name them; people living in some countries: the table of the countries, not the cities'). But where the question "
    "asks which of those things did something, or had it done, that another table records a line at a time (customers who placed an order, products sold in May), the table that records "
    "it. Then, among tables that list the same kind of thing (a tab a region, a month, a store): the tab in view, or the tab the question names, or all of them together where it asks of "
    "all. none only if two tables that list different things fit the question alike.")
TWINS = tuple(f"q{letter}" for letter in "abcdefghijkl")     # the options of one of these questions: the lines of its readings, or the tables, in their order
TWIN_LINES = 2             # of a table the tables call shows, its first lines,
TWIN_COLUMNS = 12          # its first columns,
TWIN_CHARS = 24            # and what a cell of theirs begins with


def twins_record(question: str, listings: Sequence[tuple[Sequence[Program], Sequence[str]]], catalog: Catalog, divides: bool = True) -> tuple[dict, dict, dict[str, tuple[tuple[Program | None, ...], ...]]]:
    """The twins call, beside the choice: lines of a list that read one thing the question says two or three ways, and which
    of them it says. (STATE, questions, the twins each question settles), all empty where no list offers any. The options
    are the lines of the first such twins, so a value the question names by another word ("women") needs no matching.

    once_1, once_2, ...: a figure of the things a key of the lines names, each read once, and the same figure of every line
    (ONCE_QUESTION): one question for each fact the lists read of what a key names.

    division: a division and the same one turned round. Both stand at one score, and the choice took the figure named first
    over the one named second whatever was asked: "how many times the average age of female is the average age of male" is
    the men's over the women's, 1.09, and 0.91 was served with no warning (9 of 16 questions so worded). Only where the
    reading holds a division (``divides``).
    place: a ranking that leaves out one of what it ranks, at a place below its top and at the top. "After California, which
    state do we deliver to the most" was read as leaving California out and as the second place, and Florida was served,
    the third, for Texas (0.62 against 0.01 in the choice; the generated sweep, 2026-12-25). What the question says of the
    place, it says of every such pair ("shipment" and "city" each hold the state).
    dated: one stretch of time held on two of a line's dates, and on each of them alone. "How many root beers did we sell
    in September 2015" was counted by the date of the sale (886) and by that and the date the shop bought the bottle (209),
    0.36 and 0.35 in the choice, and 209 was served (the same sweep). It settles every such reading of those two dates.
    both: the lines holding either of two conditions of two columns, and those holding both. "How many people joined and
    left in 2020" was answered 11, the six who joined and the five who left, and nobody did both."""
    questions, pairs = {}, {}
    for name, instructions, twin_of in (*((("division", DIVISION_QUESTION, _turned_round),) if divides else ()), ("place", LEFT_OUT_QUESTION, _at_the_top), ("both", EITHER_OR_BOTH_QUESTION, _of_both)):
        for programs, lines in listings:
            offered = {program: at for at, program in enumerate(programs[:CHOOSE_K])}
            held = [(program, twin) for program in offered if (twin := twin_of(program)) is not None and twin in offered]
            if held and name not in pairs:
                pairs[name] = held[:1]
                questions[name] = {"instructions": instructions, "criteria": {**dict(zip(("qa", "qb"), told_apart([lines[offered[program]] for program in held[0]]))), NONE: "neither"}}
            if held and name != "division":
                pairs[name] = [*dict.fromkeys((*pairs[name], *held))]
    dates = None     # the two dates the first such reading holds the time on
    for programs, lines in listings:
        offered = {program: at for at, program in enumerate(programs[:CHOOSE_K])}
        for program in offered:
            columns, one, other = _on_two_dates(program)
            twins = tuple(twin if twin in offered else None for twin in (program, one, other))
            if columns is None or twins.count(None) > 1 or dates not in (None, columns):
                continue
            if dates is None:
                dates = columns
                shown = told_apart([lines[offered[twin]] for twin in twins if twin is not None])
                questions["dated"] = {"instructions": DATED_QUESTION, "criteria": {**dict(zip([option for option, twin in zip(TWINS, twins) if twin is not None], shown)), NONE: "none of these"}}
            pairs.setdefault("dated", {})[twins] = None
    facts: dict[tuple, str] = {}     # what the lists read of the things a key names -> its question
    for programs, _lines in listings:
        offered = set(programs[:CHOOSE_K])
        for program in programs[:CHOOSE_K]:
            if not (figures := figures_once(program)) or (again := read_again(program)) not in offered:
                continue
            read = (figures[0].once, tuple(dict.fromkeys(column for figure in figures for column in worked_from(figure))))
            if read not in facts:
                key, columns = read
                facts[read] = f"once_{len(facts) + 1}"
                owners = [catalog.owner(column.table, column.position) for column in (key, *columns)]
                thing, *names = (catalog.table(table).columns[position].name for table, position in owners)
                questions[facts[read]] = {"instructions": ONCE_QUESTION.format(lines=catalog.table(key.table).tab, thing=thing, things=catalog.table(owners[1][0]).tab, facts=" and ".join(f"'{name}'" for name in names)),
                                          "criteria": {**dict(zip(TWINS, ONCE_OR_AGAIN)), NONE: "neither"}}
            pairs.setdefault(facts[read], {})[(program, again)] = None
    return ({"question": question} if questions else {}), questions, {name: tuple(held) for name, held in pairs.items()}


def tables_record(question: str, listings: Sequence[Sequence[Program]], catalog: Catalog,
                  active_sheet: str | None = None) -> tuple[dict, dict, tuple[tuple[Program | None, ...], ...]]:
    """The tables call, beside the choice: where the lists hold one reading on two tables or more, whose lines the
    question asks about, each table with its first lines: (STATE, questions, each such reading on the tables offered, in
    their order), all empty where no reading stands on two. The choice's lines name a table by its tab alone: "how many
    different customers do we have in all" was counted on the first of four regions' orders (0.78), and "how many people
    live in the three Baltic countries" on the cities (0.43, 0.30 on the countries; the generated sweep, 2026-12-25)."""
    def header(column: Col) -> object:
        held = (column.table, column.position)
        owner, position = held if catalog.picked(*held) else catalog.identities.get(held, held)     # what a key picks is no other line's (Catalog.picks)
        return fold(catalog.table(owner).columns[position].name) if position >= 0 else position

    alike: dict[object, dict[str, Program]] = {}
    for programs in listings:
        for program in programs[:CHOOSE_K]:
            if len(on := tables_of(program)) == 1:
                alike.setdefault(of_any_table(program, on[0], header), {}).setdefault(on[0], program)
    several = [held for held in alike.values() if len(held) > 1]
    offered = tuple(dict.fromkeys(table_id for held in several for table_id in held))[:len(TWINS)]
    readings = tuple(tuple(held.get(table_id) for table_id in offered) for held in several if sum(table_id in held for table_id in offered) > 1)
    if not readings:
        return {}, {}, ()
    shown = {option: _table_shown(catalog.table(table_id)) for option, table_id in zip(TWINS, offered)}
    named = [held["tab"] for held in shown.values()]
    criteria = {option: held["tab"] if named.count(held["tab"]) == 1 else f'{held["tab"]}: {held.get("title", "")} ({", ".join(held["columns"])})' for option, held in shown.items()}
    in_view = tab_in_view(catalog, active_sheet)
    return ({"question": question, **({"tab in view": in_view} if in_view else {}), "tables": shown},
            {"whose_lines": {"instructions": WHOSE_LINES_QUESTION, "criteria": {**criteria, NONE: "either of them"}}}, readings)


def _table_shown(table: CatalogTable) -> dict:
    """What the tables call shows of a table: its tab or tabs, its title, how many lines it has, its first columns and lines."""
    tabs = list(dict.fromkeys(line.tab for line in table.lines)) if table.kind == KIND_FAMILY else [table.tab]
    title = next((text for _address, text in table.table.context.titles), "")
    first = [i for i, data in enumerate(table.is_data) if data][:TWIN_LINES]
    return {"tab": tabs[0] if len(tabs) == 1 else f'the {len(tabs)} tabs {", ".join(tabs[:FAMILY_TABS_LISTED])}{" ..." if len(tabs) > FAMILY_TABS_LISTED else ""} together',
            **({"title": title[:TITLE_CHARS]} if title and title != table.tab else {}), "lines": sum(table.is_data),
            "columns": [column.name[:TITLE_CHARS] for column in table.columns[:TWIN_COLUMNS]],
            "first lines": [" | ".join((_as_told(table, at, frozenset(), cells)[i] or "")[:TWIN_CHARS] for at, cells in enumerate(table.written[:TWIN_COLUMNS])) for i in first]}


def _on_two_dates(program: Program) -> tuple[tuple[Col, Col] | None, Program | None, Program | None]:
    """Of a program that holds one stretch of time on two dates of its lines: the two date columns, and the program with it
    on the first alone and on the second alone. (None, None, None) of any other."""
    where = getattr(program, "where", ())
    for at, first in enumerate(where):
        for after in range(at + 1, len(where)):
            second = where[after]
            if isinstance(first, InPeriod) and isinstance(second, InPeriod) and first.span == second.span and first.column != second.column:
                without = lambda left_out: over_lines(program, (*where[:left_out], *where[left_out + 1:]))     # noqa: E731
                return (first.column, second.column), without(after), without(at)
    return None, None, None


def _turned_round(program: Program) -> Program | None:
    """A division with its two sides changed over; None of any other program, and of the highest group's figure over the
    lowest's, which stands one way round (language.group_gap)."""
    return Calc(program.right, OVER, program.left) if isinstance(program, Calc) and program.op == OVER and group_gap(program) is None else None


def _at_the_top(program: Program) -> Program | None:
    """A ranking below its top of what it leaves one out of, at its top; None of any other program."""
    if not isinstance(program, Rank) or program.nth < 2:
        return None
    ranked = {program.key, *program.shown}
    left_out = any(isinstance(condition, NotEquals) and condition.column in ranked for condition in program.where)
    return replace(program, nth=1) if left_out else None


def _of_both(program: Program) -> Program | None:
    """A program over the lines that hold either of two conditions of two columns, over those that hold both; None of any other."""
    where = getattr(program, "where", ())
    at = next((at for at, held in enumerate(where) if isinstance(held, Either) and held.first.column != held.second.column), None)
    return None if at is None else over_lines(program, (*where[:at], where[at].first, where[at].second, *where[at + 1:]))


def settled_as_asked(probabilities: Mapping[str, float] | None, programs: Sequence[Program], pairs: Sequence[tuple[Program | None, ...]],
                     held: Mapping[str, float] | None) -> Mapping[str, float] | None:
    """The choice's probabilities over one list, what each twins' readings hold together (twins_record) split between them
    by the twins call's own odds, where it holds one likelier than none. The choice tells two divisions apart by which
    stands first, not by what is asked; and a reading the call is unsure of is marked so (0.73 against 0.25 leaves 0.74 on
    it). A list that does not hold every reading offered for them is left as it is."""
    offered = {program: f"r{at:02d}" for at, program in enumerate(programs[:CHOOSE_K])}
    odds = [held.get(option, 0.0) for option in TWINS] if held else [0.0]
    if not probabilities or max(odds) <= (held or {}).get(NONE, 0.0):
        return probabilities
    out = dict(probabilities)
    for pair in pairs:
        said = {program: own for program, own in zip(pair, odds) if program is not None}
        if all(program in offered for program in said) and sum(said.values()):
            whole = sum(probabilities.get(offered[program], 0.0) for program in said)
            out.update({offered[program]: whole * own / sum(said.values()) for program, own in said.items()})
    return out


def settled_by_table(probabilities: Mapping[str, float] | None, programs: Sequence[Program], readings: Sequence[tuple[Program | None, ...]],
                     held: Mapping[str, float]) -> Mapping[str, float] | None:
    """The choice's probabilities over one list, what one reading holds on several tables together (tables_record) split
    between them as the tables call says: by its probability of each table, and as the choice had it by that of either.
    The share of a table the list holds no such reading of is none's: what is asked is not on the list."""
    total = sum(held.values())
    if not probabilities or not total:
        return probabilities
    offered = {program: f"r{at:02d}" for at, program in enumerate(programs[:CHOOSE_K])}
    either, out = held.get(NONE, 0.0) / total, dict(probabilities)
    for reading in readings:
        said = {offered[program]: held.get(option, 0.0) / total for option, program in zip(TWINS, reading) if program in offered}
        whole = sum(probabilities.get(option, 0.0) for option in said)
        out.update({option: either * probabilities.get(option, 0.0) + own * whole for option, own in said.items()})
        out[NONE] = out.get(NONE, 0.0) + (1.0 - either - sum(said.values())) * whole
    return out


def settled_by_currency(probabilities: Mapping[str, float] | None, programs: Sequence[Program], catalog: Catalog,
                        wanted: float) -> Mapping[str, float] | None:
    """The choice's probabilities over one list, what one reading holds on amounts of money put in the currency a question
    names (Catalog.conversions) and on those amounts as they stand, on every line or on the lines in that currency, split
    between the two by the choice's odds and by those the convert question gave wanting them in it (``wanted``:
    answer.Currencies.share). It is asked before the reading and has the amounts offered put in the currency from
    CONVERT_OFFER on, and the choice was not told how likely it held that: "total amount of GBP orders in Europe" was the
    total of all the orders in Europe, each put in pounds, at 0.57 beside that of the orders in pounds at 0.37, very likely
    correct, where the convert question gave pounds 0.18 (chat.prereasoner.com, 2026-12-29). The two are taken together, and
    neither alone: it gave the euros of "split the total of the orders in euros between 4 partners" 0.47, and the choice
    left no doubt of them. A reading listed one way alone keeps what the choice gave it."""
    if not probabilities or not catalog.conversions:
        return probabilities
    read: dict[object, tuple[list[str], list[str]]] = {}
    for at, program in enumerate(programs[:CHOOSE_K]):
        form, put = _in_whatever_currency(program, catalog)
        read.setdefault(form, ([], []))[put].append(f"r{at:02d}")
    out = dict(probabilities)
    for ways in read.values():
        stand, put = (sum(probabilities.get(option, 0.0) for option in options) for options in ways)
        if stand and put:
            whole = (stand + put) / (stand * (1.0 - wanted) + put * wanted)
            out.update({option: probabilities.get(option, 0.0) * whole * odds for options, odds in zip(ways, (1.0 - wanted, wanted)) for option in options})
    return out


def _in_whatever_currency(program: Program, catalog: Catalog) -> tuple[object, bool]:
    """(A program with each amount it reads put in the currency a question names told as the amount it was put in it from, and
    without the conditions that keep the lines in that currency; whether it puts amounts in it that stand in others.)"""
    held = {(table_id, start[2]): rates.target for (table_id, position), rates in catalog.conversions.items() if (start := catalog.starts.get((table_id, position))) is not None}
    in_it = lambda condition: isinstance(condition, Equals) and fold(str(condition.value)) == fold(held.get((condition.column.table, condition.column.position), ""))     # noqa: E731
    told = lambda column: (column.table, catalog.conversions[at].amount if (at := (column.table, column.position)) in catalog.conversions else column.position)     # noqa: E731
    return (of_any_table(program, "", told, in_it),
            any((column.table, column.position) in catalog.conversions for column in columns_of(program)) and not any(map(in_it, conditions_of(program))))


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


def marked_beside(choice: AnswerChoice, later_list: bool, contested: bool) -> AnswerChoice:
    """The decision over one list with its mark read beside the other lists' (engine/program/mark.py LIST_FACTS): whether it
    is a later list's, of another program than the stock list picked, and whether another list's choice gives another answer."""
    from engine.program.mark import mark_formula
    if choice.facts is None or not (later_list or contested):
        return choice
    formula, facts = mark_formula(), {**choice.facts, "later_list": float(later_list), "contested": float(contested)}
    mark = formula.probability(facts)
    kind = marked_kind(formula, mark, choice.alike is not None)
    return replace(choice, kind=kind, sure=kind == ANSWERED and mark >= formula.sure, mark=mark, facts=facts)


def marked_kind(formula, mark: float, alike: bool) -> str:
    """The kind an answer of this mark is served as under ``formula``'s cuts: very likely wrong (ERRED) below ``erred``,
    likely wrong (WARNED) below ``flag`` or where another answer's reading reads word for word like it (``alike``),
    else ANSWERED. One rule for serving and for the formula's fit (training/marks/fit.py), which reads a candidate's
    marks through it."""
    if mark < formula.erred:
        return ERRED
    return WARNED if alike or mark < formula.flag else ANSWERED


__all__ = ["AskedOn", "asked_on", "asked_on_record", "counted_period", "without_other_years", "ORDER_QUESTION", "order_record", "order_scores", "tie_record", "kinds_record", "kinds_scores", "absence_record", "asked_part_record", "asked_part_scores", "asked_size_record", "asked_size_scores", "whole_record", "signed_record", "compared_record", "COMPARED", "weekday_record", "part_record", "ANSWERED", "CHOOSE_K", "ERRED", "W", "WARNED",
           "AnswerChoice", "ReadingRecord", "answer_key", "answer_masses", "marked_beside", "marked_kind",
           "choice_record", "choose_answer", "convert_record", "fused_reading", "reading_record", "said_record", "sheet_state", "side_record", "sided_fields",
           "value_set_question", "value_set_scores", "note_record", "stated_record", "note_line", "says_note", "asked_rows", "none_record", "none_texts", "left_record", "left_text_record", "left_texts", "leftover_record", "scale_record", "other_scale_questions", "table_scales", "group_records", "group_values", "group_line_records", "own_lines", "listing_marks", "listing_records",
           "cells_record", "cells_way", "peer_records", "peers_read", "StepsAsked", "step_records", "steps_read"]
