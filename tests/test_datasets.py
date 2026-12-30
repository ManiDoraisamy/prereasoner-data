"""The shipped datasets answer their shipped prompts. Live world Postgres.

Each directory under web/public/dataset/ is either a customer-facing example listed in
dataset.txt or a release-only evaluation dataset listed in eval.txt. This suite runs each
selected payload through the serving entry point, so a planner or grounding change that breaks
an example or release gate fails before launch. The expectations span both routes: prompts that
need a knowledgebase join (country/continent grounding, FX conversion) and prompts that must
stay on the own-data path because the column already answers them.

  Needs a synced world Postgres (docker-compose + db/sync) and KB_PG_* env vars set.
  python -m tests.test_datasets
"""

from __future__ import annotations

import ast
import csv
import io
import json
import math
import os
import re
import sys
import subprocess
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import contextmanager
from copy import deepcopy
from unittest.mock import patch
from datetime import date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from functools import lru_cache, partial
from itertools import combinations, product
from pathlib import Path
from typing import NamedTuple

DATASET_DIR = Path(__file__).resolve().parents[1] / "web" / "public" / "dataset"
EXAMPLE_MANIFEST = DATASET_DIR / "dataset.txt"
EVAL_MANIFEST = DATASET_DIR / "eval.txt"
HOME_PAGE = DATASET_DIR.parent / "index.html"


def _manifest_names(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {
        line.split(":", 1)[0].strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


# dataset directory -> expected scalar for its prompt.txt. A new dataset directory without an
# entry here fails the suite: a public demo must not ship with an unverified answer.
EXPECTED = {
    "customer-orders": (
        "world+fx",
        1126.66,
    ),  # city -> country join + ECB conversion (as-of drift tolerated)
    "complex-promotions": (
        "own-rows",
        {
            "columns": ["customer_name", "product_name"],
            "rows": [["Cara", "Beta"], ["Cara", "Alpha"], ["Bob", "Gamma"]],
        },
    ),
    "complex-category-gaps": (
        "own-rows",
        {
            "columns": ["customer_name", "category"],
            "rows": [["Ava", "Travel"]],
        },
    ),
    "complex-unsold-products": (
        "own-rows",
        {
            "columns": ["product_name"],
            "rows": [["Delta"], ["Omega"]],
        },
    ),
    "complex-promotions-xlsx": (
        "own-rows",
        {
            "columns": ["customer_name", "product_name"],
            "rows": [["Cara", "Beta"], ["Cara", "Alpha"], ["Bob", "Gamma"]],
        },
    ),
    "neartail-orders-xlsx": ("own", 5),  # the same orders table, shipped as a real workbook
    "orders-tiers": (
        "world+fx",
        1126.66,
    ),  # separate orders + tier joined discount fixture
    "customers-orders": (
        "world+fx",
        1126.66,
    ),  # same question through the two-sheet FK join
    "formfacade-leads": (
        "world",
        62000,
    ),  # country column -> continent grounding (Europe)
    "formfacade-workshops": ("own", 4),  # AVG with a value filter; no knowledge join
    "neartail-orders": ("own", 5),  # city column answers directly; no knowledge join
    "neartail-shipping": (
        "world",
        46,
    ),  # city -> country -> continent two-hop grounding
    "formesign-intake": ("own", 6),  # document-type value filter; no knowledge join
    "formesign-contracts": (
        "world+fx",
        23568,
    ),  # continent filter + four-currency ECB conversion to USD
    "formesign-hospital-transfers": (
        "world",
        32,
    ),  # hospital entity join, filtered to US hospitals; "Mayo Clinic" (14) matches no hospital and is disclosed
    "neartail-catering": (
        "world",
        9600,
    ),  # restaurant entity join, filtered to US restaurants
    "formfacade-bank-deposits": (
        "world",
        1550,
    ),  # bank entity join, filtered to Swiss banks
    "payment-commissions": (
        "own",
        1082.41,
    ),  # joined instrument rate, subtracted row by row
    "eval-formfacade-bank-marketing": ("own", 4521),
    "eval-neartail-ecommerce": ("own", 502),
    "eval-formesign-termination-xlsx": ("own", 56.30434782608695),
    "eval-neartail-supplier-report-xlsx": ("own", 2128324.96),
    "eval-formesign-assets-xls": ("own", 1509.36),
    "eval-formesign-procurement-xlsx": ("own", 1168),
}
FX_TOLERANCE = (
    0.15  # world+fx answers move with the ECB daily rate; 15% bounds a plausible drift
)

# Conversational models sometimes add a harmless copula to a standalone prompt. These are still
# serving-contract cases: the typed planner must answer them instead of treating the connector as a
# dropped user constraint.
REWRITE_EXPECTATIONS = {
    "formesign-intake": [("How many Intake Consent documents are there?", 6)],
}




@lru_cache(maxsize=1)
def _home_page_files() -> dict[str, tuple[str, ...]]:
    """The files of each demo the home page offers, in the order it sends them (web/public/index.html, DATASETS)."""
    listed = re.search(r"^const DATASETS=(\{.*?\});$", HOME_PAGE.read_text(encoding="utf-8"), re.S | re.M)
    return {name: tuple(file if file.endswith(".xlsx") else f"{file}.csv" for file in files) for name, files in ast.literal_eval(listed[1]).items()}


def _files_of(ds: Path) -> list[Path]:
    """A dataset's data files, by name."""
    return sorted(file for file in ds.iterdir() if file.suffix in (".csv", ".xlsx", ".xls"))


def _tables(ds: Path) -> list[dict]:
    """A dataset's tables as a person who opens it sends them: a demo's files in the order of the home page, one it does not
    offer in the order of their names. All were sent by name until the release of 2026-12-30, commission_rates before
    payments, and passed; the page sends the payments first, and "total commission amount for card payments" was 9.20 there
    for 9.28."""
    files = [ds / name for name in _home_page_files().get(ds.name, ())] or _files_of(ds)
    tables = {}
    for file in files:
        if file.suffix == ".csv":
            rows = list(csv.reader(io.StringIO(file.read_text(encoding="utf-8"))))
            tables[file] = [{"name": file.stem, "columns": rows[0], "rows": rows[1:]}]
    workbooks = [file for file in files if file not in tables]
    if workbooks:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("workbook_fixture.js")), *map(str, workbooks)],
            capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
        )
        for file, workbook in zip(workbooks, json.loads(result.stdout), strict=True):
            tables[file] = []
            for sheet in workbook["sheets"]:
                rows = list(csv.reader(io.StringIO(sheet["csv"])))
                name = file.stem if len(workbook["sheets"]) == 1 else sheet["name"]
                tables[file].append({"name": name, "columns": rows[0], "rows": rows[1:]})
    return [table for file in files for table in tables[file]]


def _with_each_other_tab_in_view(tables: list[dict]) -> list[list[dict]]:
    """``tables`` as the Sheets sidebar and the Excel pane send them with each tab but the first on screen: that one first,
    which is the one they name as in view, then the others as they stand."""
    return [[tables[at], *tables[:at], *tables[at + 1:]] for at in range(1, len(tables))]


def _saved_references(tables: list[dict]) -> list:
    """Two references an account might have saved for ``tables``, as engine/master.relevant_tables adds them to a request
    whose columns they join: of the first table whose lines repeat names, the two columns that hold the most different ones,
    a line for each name with a kind and an amount of its own, or a rank, a least amount and a percentage. None for a
    workbook whose lines repeat no names."""
    from engine.tables import table_from_rows

    heads = (("kind", "estimated amount"), ("rank", "minimum order", "discount percent"))
    kinds = ("Standard", "Premium", "Seasonal")
    figures = {"kind": lambda at: kinds[at % 3], "estimated amount": lambda at: 12.5 + 7 * at,
               "rank": lambda at: at + 1, "minimum order": lambda at: 250 * at, "discount percent": lambda at: 5 * (at % 4)}
    for table in tables:
        repeated = []
        for at, name in enumerate(table["columns"]):
            cells = [text for row in table["rows"] if at < len(row) and (text := str(row[at] or "").strip())]
            texts = sorted({text for text in cells if sum(map(str.isalpha, text)) * 2 > len(text)})
            if 1 < len(texts) <= 60 and len(texts) < len(cells):
                repeated.append((len(texts), name, texts))
        if repeated:
            return [table_from_rows(name, [name, *more], [[text, *(figures[head](at) for head in more)] for at, text in enumerate(texts)])
                    for (_many, name, texts), more in zip(sorted(repeated, reverse=True), heads)]
    return []


def _scalar(res):
    rows = ((res or {}).get("result") or {}).get(
        "rows"
    ) or []  # a clarify carries result: None
    if rows and rows[0]:
        try:
            return float(str(rows[0][0]).replace(",", ""))
        except (ValueError, TypeError):
            return rows[0][0]
    return None


def _eval_cases(ds: Path):
    """Parse eval.txt: ordered follow-ups, `question => expected`.

    A `~` prefix marks an FX-derived expectation, checked within FX_TOLERANCE because the ECB rate
    moves daily. Expected values are derived from the shipped CSVs independently of the engine, so a
    passing case means the answer is right, not merely reproducible.

    The direct engine gate sends non-`chat:` cases as individual calls with the same tables. It
    deliberately does not pretend to carry conversational history. ``chat:`` cases are shorthand
    cases and are verified by the orchestrator/browser release path instead.

    The literal `clarify` is the one non-numeric expectation: the question is well formed but matches
    no rows, and the engine must say so rather than present a blank as the answer. It is expressed
    here because a wrong BLANK is exactly what a numeric-only gate cannot catch.
    """
    path = ds / "eval.txt"
    if not path.exists():
        return None
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        chat_only = line.startswith("chat:")
        if chat_only:
            line = line[len("chat:") :]
        question, _, expected = line.partition("=>")
        question, expected = question.strip(), expected.strip()
        if not question or not expected:
            raise ValueError(
                f"{path}: each case must read '<question> => <expected>', got {line!r}"
            )
        if expected.lower() == "clarify":
            cases.append((question, None, False, chat_only))
            continue
        if expected.startswith("[") or expected.startswith("{"):
            cases.append((question, json.loads(expected), False, chat_only))
            continue
        fx = expected.startswith("~")
        cases.append((question, float(expected.lstrip("~")), fx, chat_only))
    return cases


def grade_answer(response, expected, *, fx=False, followup=False):
    """Shared gold comparison for direct and unmocked browser release reports.

    Keep the existing exact base / one-cent follow-up / published FX tolerances.
    A scalar gold requires a scalar result, never just the first cell of a list.
    """
    if expected is None:
        return None if response.get('clarify') else 'expected clarification'
    if response.get('error') or response.get('clarify'):
        return 'no answer: ' + str(response.get('error') or response.get('reason') or 'clarification')
    if fx:
        currency = response.get('currency') or {}
        if currency.get('status') != 'satisfied' or currency.get('realization') not in {'converted', 'identity'}:
            return ('FX result lacks verified output-currency evidence: '
                    f"status={currency.get('status')!r}, realization={currency.get('realization')!r}")
    result = response.get('result') or {}
    rows = result.get('rows') or []
    if isinstance(expected, list):
        return None if rows == expected else f'expected {expected!r}, got {rows!r}'
    if isinstance(expected, dict):
        # A table gold is checked by its values (owner, 2026-12-09: suites check values): each gold column, its
        # cells in row order, must be one of the answer's columns, whatever the answer names it. Its name in the
        # gold says what the column is; the answer may name it as the request does ("hospital → country" for
        # "country"), as the own-data path's decided reading names a column the request's links reach.
        wanted = [[row[j] for row in expected['rows']] for j in range(len(expected['columns']))]
        if not all(isinstance(row, list) for row in rows):
            return f'expected {expected["rows"]!r}, got {rows!r}'
        held = [[row[i] if i < len(row) else None for row in rows] for i in range(max(map(len, rows), default=0))]
        if len(rows) == len(expected['rows']) and all(column in held for column in wanted):
            return None
        return f'expected {expected["rows"]!r}, got {rows!r}'
    if len(rows) != 1 or not isinstance(rows[0], list) or len(rows[0]) != 1:
        return 'expected a scalar answer, not a table or empty result'
    actual = _scalar(response)
    if not isinstance(actual, float) or not math.isfinite(actual):
        return 'expected a numeric answer'
    tolerance = abs(expected) * FX_TOLERANCE if fx else (0.01 if followup else 0)
    return None if abs(actual - expected) <= tolerance else f'expected {expected}, got {actual}'


# docs/SHEETS_AS_REASONING.md: the step grammar's rank of each row-level op; shaping ends the row-level steps
# (the columns read out of the cells stand right after them, before any lookup: _reads_out)
_STEP_RANK = {"arrange": 1, "join": 2, "world_join": 3, "filter": 4, "world_filter": 4, "time_filter": 4, "convert": 5}
_READ_RANK = 2.5
# a store's name in a header, a label, an input or a cell (engine/program/store.py): a table `_t0`, a table laid out anew
# `_a0`, a line column, a stored form `c3_f`, a change's figure `c3_now`, a trail side `_t0_lookup`, SQLite's row id
_STORE_NAME = re.compile(r"(?<![A-Za-z0-9])(_[atfn]\d+(?:_\w+)?|_role|_line|_label(?:_len)?|_section(?:_text|_path)?|rowid|c\d+_(?:[tfndwo]|now|was))(?![A-Za-z0-9])")
_STAGE_TABLE_ID = re.compile(r"[at]\d+", re.IGNORECASE)     # a store table's id, a word of a stage's name or its tab
_STAGE_SIDE_ID = re.compile(r"(?<![0-9A-Za-z])_?t_\d+", re.IGNORECASE)    # a side's id: "t_1" of "t_1_calculated"
_COMPARED = re.compile(r"(=|<>|<|>|\blike|\bin\s*\(|,|\bcontains?|\bwith)\s*'[^']*'", re.IGNORECASE)    # a value a label compares: "Tier = 'Gold'", "Code contains 'a1'"
_WORDS = re.compile(r"[^0-9A-Za-z]+")
_NUMBERED = re.compile(r"(.+)_(\d+)")     # a stage numbered beside another of its step: "calculated_2"
_ECB_FIRST = "1999-01-04"     # the European Central Bank's first reference rates
# a plan's own name for a column it computes, as a whole header: a stage's figure (`value`), its order among ties or
# groups (`tied_line`, `rank_1`), a carried column (`shown_0`, `key_0`), a calculation's side (`aggregate_operand_1`)
_PLAN_NAME = re.compile(r"value(_\d+)?|rank_\d+|key_\d+|group_\d+|tied_line|shown_\d+|aggregate_operand_\d+|figure|first_line|owner")
# a numbered plan name inside a header's formula: a share's ratio was headed "value_1 / value_2"
_PLAN_TOKEN = re.compile(r"(?<![A-Za-z0-9_])(value|rank|key|group|shown|aggregate_operand)_\d+(?![A-Za-z0-9_])")


def _storage_call():
    """A call of a function the plan stores or reads a value by, inside a header's formula: orders-tiers' discount sheet
    on 00552-yej was headed "blank_zero(amount → USD) - ..." (the Chrome check of U1a.2, 2026-12-16)."""
    from engine.deterministic.service import STORAGE_FUNCTIONS

    return re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(sorted(f.lower() for f in STORAGE_FUNCTIONS)) + r")\(")


def _header(column, provenance):
    """(table chip, header) of a sheet's column as the workspace draws it (web/public/lib/workbook.js splitCol)."""
    parts = re.fullmatch(r"([A-Za-z0-9_]+)__(.+)", str(column))
    p = provenance or {}
    if parts and p.get("kind") in ("input", "reference") and p.get("table") and p.get("column"):
        return str(p["table"]), str(p["column"])
    if parts and p.get("kind") == "derived" and p.get("column"):     # a store column the engine computes, by its name
        return "", str(p["column"])
    return (parts.group(1), parts.group(2)) if parts else ("", str(column))


def _folded(cell) -> str:
    """A key's cell as two of its spellings compare: its text, trimmed and casefolded."""
    return (f"{cell.normalize():f}" if isinstance(cell, Decimal) else str(cell)).strip().casefold()


def _number(cell):
    """The figure a cell writes, a percent the fraction it is ("25%" is 0.25), None for a blank or words."""
    from decimal import Decimal, InvalidOperation

    if cell is None or cell == "":
        return None
    text = str(cell).replace(",", "").strip()
    try:
        return Decimal(text[:-1]).scaleb(-2) if text.endswith("%") else Decimal(text)
    except InvalidOperation:
        return None


_AGGREGATE = re.compile(r"(?P<function>SUM|AVERAGE|MIN|MAX|COUNT|MEDIAN|STDEV)\((?P<distinct>DISTINCT )?(?P<column>.+)\)")
# a figure of two arguments, headed as a spreadsheet writes it (engine/deterministic/service.py _formulas): a
# percentile's column and how far up its numbers it stands ("PERCENTILE(Score, 0.9)" is the 90th), a correlation's two
# columns ("CORREL(Score, Bonus)")
_PAIRED = re.compile(r"(?P<function>PERCENTILE|CORREL)\((?P<arguments>.+)\)")
_LEVEL = re.compile(r"0\.\d+")
# a key a grouping computes from a date column, headed in words (engine/deterministic/service.py DATE_KEYS): "orders
# per month" by "month of order_date" ('2026-08'), "year of order_date" (2026), "calendar month of order_date" (the
# month's name, and its place in the year where it is ranked), "day of the week of order_date" (the day's name, which its sheets show; in order Monday to Sunday), "day of order_date"
# (the day alone of a cell that writes a time beside it, which two columns are held by); or from a date or a
# number column by groups no column lists (engine/program/output.py grouped_name, 2026-12-25): "quarter of order_date"
# ('2026-Q3'), "decade of released" ('1990-1999'), "range of age (10 wide)" ('20-29'), "range of age (<30, 30-50, 50+)"
_DATE_PART = re.compile(r"(?P<part>calendar month|month|year|day of the week|day|hour of the day|quarter|half-year|week \(from Monday\)|weekday or weekend|decade|\d+-year period) of (?P<column>.+)"
                        r"|range of (?P<ranged>.+) \((?P<ends>[^()]+)\)")
_RANGE = re.compile(r"(?P<sign><=?|>)?(?P<low>-?\d+(?:(?::\d{2}){1,2}|(?:\.\d+)?%?))(?:(?P<open>\+)|(?:-| to )(?P<high>-?\d+(?:(?::\d{2}){1,2}|(?:\.\d+)?%?)))?")
_LASTED = re.compile(r"(?P<sign>-?)(?P<parts>\d+(?::\d{2}){1,2})(?P<rest>\.\d+)?")
# an ISO day with a time of day after it, a zone in marks and digits at most ("2023-01-09 18:00:35+00:00"): the
# contract's own reading, apart from the engine's (engine/program/semantics.py cell_time)
_TIMED_DAY = re.compile(r"(?P<day>\d{4}-\d{2}-\d{2})[T ](?P<hour>\d{1,2}):\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:[Zz]|[+-]\d{1,2}(?::?\d{2})?)?")
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")     # the contract's own, by date.weekday()
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
_MONTH_AT = {name[:3].casefold(): at for at, name in enumerate(_MONTHS)}     # a month's place in the year by the letters every way of writing it begins with
# a figure counted from a text column's cells, headed in words (engine/tables.py StoreNames.column): "the average length
# of a name" totals "number of characters of Name", which no sheet shows as a column of its own; the contract counts it
# from the column the sheet does show (2026-12-23: a total of lengths was a figure it could not name)
_LENGTH = re.compile(r"number of (?P<unit>characters|words) of (?P<column>.+)")
_ATOM = re.compile(r"(?P<column>.+?) (?:(?P<empty>is (?:not )?empty)|(?P<reading>is (?:not )?a (?:number|date))"
                   r"|(?P<op><=|>=|!=|<>|=|<|>) (?P<value>'(?:[^']|'')*'|\"[^\"]*\"|-?\d+(?:\.\d+)?))")
_GROUPED = re.compile(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d*)?")


def _reads_as(reading, cell):
    """Whether a cell is a number ("a number") or a date ("a date") as a filter's label says, read apart from the
    engine: a blank or a cell with no digit ("n/a", "Paris", "-") is neither; a plain decimal ("1,200", "-3.5") is a
    number and an ISO day a date. None for a cell with digits the contract does not read ("$5", "12%", "3/4/2026"):
    the engine's reading may take it, and the contract does not guess (engine/tables.py StoreNames.reading)."""
    text = "" if cell is None else str(cell).strip()
    if not any(character.isdigit() for character in text):
        return False
    if reading == "a number":     # a time of a column of times is one, held in seconds or hours
        if _CLOCK.fullmatch(text):
            return True
        plain = "," not in text or _GROUPED.fullmatch(text)
        return True if plain and _number(text) is not None else None
    try:
        date.fromisoformat(text[:10])
    except ValueError:
        return None
    return True
_RATE_STEP = re.compile(r"look up the exchange rate to (?P<target>[A-Z]{3}) on (?P<code>.+)")
UNKNOWN = object()          # what a truth cannot say: a column it reaches no row for
# How many of each recomputation the contract made, and how many it could not (a sheet past the record's first 50
# lines, a label or a header it cannot read): the suite prints it, so a check that never ran is seen not to have.
CHECKED: Counter = Counter()
UNNAMED: list[str] = []     # each total not recomputed for a column it cannot name: "<sheet>: <header>", read per answer
UNORDERED: list[str] = []   # each ordering not recomputed for a column the sheet it reads does not show: "<sheet>: <column>"


class RequestTruth:
    """What a request's own database holds for the cells a trail looked up: each currency code's rate to a target on a
    day (knowledgebase."exchange_rate", the rows the request reached) and a city's country (the column's mapping into
    the knowledgebase, then knowledgebase."city" and "country"). Read independently of the trail, which shows what
    the run looked up; UNKNOWN where the database holds nothing to say."""

    def __init__(self, database):
        self.database = database

    def rate(self, code, day, target):
        """The rate the European Central Bank published for ``code`` on ``day``, the day a trail shows beside a rate
        (engine/program/connected.py Conversion.factors). A request holds a row for each day its lines read
        (engine/prepared.py load_rates), each with its publication day in updated_at, so a rate carried to a later day
        is found by the day it was published: the request holds no row dated that day unless a line read it. None
        where the rows published that day disagree."""
        column = f"rate_to_{target.lower()}"
        try:
            rows = self.database.connection.execute(
                f'SELECT DISTINCT "{column}" FROM knowledgebase."exchange_rate" WHERE UPPER(TRIM("currency_code")) = ? '
                'AND SUBSTR(CAST("updated_at" AS TEXT), 1, 10) = ?', (str(code).strip().upper(), str(day)[:10])).fetchall()
        except Exception:      # noqa: BLE001 — no such column or table: the database cannot say
            return UNKNOWN
        if not rows:
            return UNKNOWN
        return None if len(rows) > 1 or rows[0][0] is None else Decimal(str(rows[0][0]))

    def reached(self, table, column, path, cell):
        if path != ["country"] or cell is None:
            return UNKNOWN
        from engine.prepared import MAPPING_KNOWLEDGEBASE

        mapping = self.database.mapping_of(table, column, MAPPING_KNOWLEDGEBASE)
        if mapping is None:
            return UNKNOWN
        connection = self.database.connection
        entity = connection.execute(f'SELECT "world_type", "world_key" FROM main."{mapping}" WHERE "value" = ?', (str(cell),)).fetchone()
        if entity is None or entity[0] != "city":
            return UNKNOWN
        try:
            name = connection.execute('SELECT n."name" FROM knowledgebase."city" AS c JOIN knowledgebase."country" AS n ON n."qid" = c."country" '
                                      'WHERE c."qid" = ? ORDER BY n."name" LIMIT 1', (entity[1],)).fetchone()
        except Exception:      # noqa: BLE001 — the image holds no city or country table
            return UNKNOWN
        return None if name is None else name[0]


def _key_part(head, there):
    """(its place, the part of it) of the shown column a key is worked out of by its header (_DATE_PART): None for a
    header that says no such key, or one of a column not ``there``."""
    said = _DATE_PART.fullmatch(head)
    column = said and (said.group("column") or said.group("ranged"))
    return (there[column], said.group("part") or said.group("ends")) if column in there else None


def _range_end(text, hours=False):
    """One end of a range, or a cell held against one, as the contract reads it: a number, a percent the fraction it is, a
    length of time in seconds, written h:mm:ss, or m:ss, or h:mm where ``hours`` says that the ranges are of hours, and a
    time that says its half of the day ("8:15 AM")."""
    clock = _LASTED.fullmatch(text)
    if clock is None:
        half = _CLOCK.fullmatch(text)
        return _time(text) if half is not None and half[4] else _number(text)
    parts = [int(part) for part in clock.group("parts").split(":")]
    first, second, third = parts if len(parts) == 3 else (*parts, 0) if hours else (0, *parts)
    return (Decimal(first * 3600 + second * 60 + third) + Decimal(clock.group("rest") or 0)) * (-1 if clock.group("sign") else 1)


def _in_range(part, number, labels):
    """The range a number is in, as its sheet labels it: of those written in the header ("<30, 30-50, 50+", an end two
    share the lower one's, "<30" without 30, "<=30" and "30+" with it and ">30" without; a number between one range and
    the next the lower one's where the next begins one on, "12-17, 18-34", and in neither where they stand further
    apart; a number alone, "0" before "1-5", holds only itself; UNKNOWN where the zeros they are written with leave open which it is, "0-99000, 100000-199000", or the whole
    minutes of "0:05:00-0:14:00, 0:15:00-0:29:00"), or of equally wide ones counted from 0 ("10 wide"), 20-29 of whole
    numbers and "20 to <30" of others, whichever the sheet writes."""
    if part.endswith(" wide"):
        width = Decimal(part[:-len(" wide")])
        low = (number / width).to_integral_value(ROUND_FLOOR) * width
        spelled = [f"{low.normalize():f}-{(low + width - 1).normalize():f}" if width != 1 else f"{low.normalize():f}", f"{low.normalize():f} to <{(low + width).normalize():f}"]
        return next((label for label in spelled if label in labels), spelled[0])
    ranges = [_RANGE.fullmatch(label) for label in part.split(", ")]
    hours = part.count(":") == sum(bool(end) and ":" in end for said in ranges for end in (said.group("low"), said.group("high")))     # written h:mm
    for said, after in zip(ranges, [*ranges[1:], None]):
        first, sign = _range_end(said.group("low"), hours), said.group("sign") or ""
        alone = not (said.group("high") or sign or said.group("open"))
        last = _range_end(said.group("high"), hours) if said.group("high") else first if alone or sign.startswith("<") else None
        inside = {"<": number < first, "<=": number <= first, ">": number > first}.get(sign, first <= number and (last is None or number <= last))
        if not (inside or alone) and last is not None and after is not None and last < number < (begins := _range_end(after.group("low"), hours)):
            if ":" in part:
                least, most = Decimal(60 if hours else 1), Decimal(next(size for size in (3600, 60, 1) if not last % size and not begins % size))
            else:
                least = Decimal(1).scaleb(min(end.as_tuple().exponent for end in (last, begins)))
                most = Decimal(1).scaleb(min(end.normalize().as_tuple().exponent for end in (last, begins)))
            if least < begins - last <= most:
                return UNKNOWN
            inside = begins - last <= least
        if inside:
            return said.group(0)
    return None


def _date_part(part, cell, labels=()):
    """A date cell's month ('2026-01'), year (2026), calendar month ('January', or as the sheet's ``labels`` write it:
    'Jan') or day of the week ('Monday'), as the engine's
    DatePart reads an ISO day and its sheets show it (``part`` as _DATE_PART reads a header): None for a blank, UNKNOWN
    for a cell the contract reads no ISO day in. Its hour of the day (0 to 23) where the cell shows a time after its
    day, UNKNOWN where it shows none (a sheet prints a date as its day). And the group no column lists it is in: its
    quarter, half-year, week by its Monday, weekday or weekend; its year's run of years, a plain year's too; the range
    its number is in (``labels``: those the sheet shows)."""
    text = "" if cell is None else str(cell).strip()
    if not text:
        return None
    if part[0] == "<" or part[0] in "-0123456789" and not part.endswith("-year period"):
        hours = ":" in part and not re.search(r":\d{2}:", part)
        number = _range_end(text, hours) if (":" in text) == (":" in part) else None
        return UNKNOWN if number is None else _in_range(part, number, labels)
    if part == "decade" or part.endswith("-year period"):
        years = 10 if part == "decade" else int(part.partition("-")[0])
        number = _number(cell)
        try:
            year = int(number) if number is not None else date.fromisoformat(text[:10]).year
        except ValueError:
            return UNKNOWN
        return f"{year // years * years}-{year // years * years + years - 1}"
    if part == "hour of the day":
        timed = _TIMED_DAY.fullmatch(text)
        return Decimal(int(timed.group("hour"))) if timed is not None else UNKNOWN
    if part == "decade" and re.fullmatch(r"[12]\d{3}", text):     # a year alone
        return f"{int(text) // 10 * 10}s"
    try:
        day = date.fromisoformat(text[:10])
    except ValueError:
        return UNKNOWN
    if part == "day":
        return day.isoformat()
    if part == "month":
        return f"{day.year:04d}-{day.month:02d}"
    if part == "day of the week":
        return _DAYS[day.weekday()]
    if part == "quarter":
        return f"{day.year}-Q{(day.month + 2) // 3}"
    if part == "half-year":
        return f"{day.year}-H{1 if day.month < 7 else 2}"
    if part == "week (from Monday)":
        return _cell((day - timedelta(days=day.weekday())).isoformat())
    if part == "weekday or weekend":
        return "Weekend" if day.weekday() > 4 else "Weekday"
    if part == "calendar month":
        if any(label != "None" and label.casefold()[:3] not in _MONTH_AT for label in labels):     # a month named in other words than the contract's
            return UNKNOWN
        return next((label for label in sorted(labels) if _MONTH_AT.get(label.casefold()[:3]) == day.month - 1), _MONTHS[day.month - 1])
    return Decimal(day.year)


_CODE = re.compile(r"0\d+")     # a code written in digits: "007"


class _Figure(Decimal):
    """The number a cell of an upload writes in another way than a sheet's own numbers ("5 kg", "$1,200"), and what it writes."""

    written = ""

    @classmethod
    def of(cls, number, written):
        figure = cls(number)
        figure.written = written
        return figure


class _Unread(str):
    """A cell of a column that writes numbers or days the contract does not read ("5 kg" beside "12 lb", "3/4/2025" where
    every cell reads either way round): itself as a text, and no text to order, add or hold against a number."""

    def alike(self, other):
        """Whether another cell writes the same, None where one value may stand there two ways ("5 kg" and "5.0 kg")."""
        a, b = (" ".join(str(text).split()).casefold() for text in (self, other))
        if a == b:
            return True
        parted = re.sub(r"\d+", "0", a) == re.sub(r"\d+", "0", b) and [*map(int, re.findall(r"\d+", a))] != [*map(int, re.findall(r"\d+", b))]
        return False if parted else None


def _cell(cell):
    """A cell as two sheets showing one value agree on it: blank as None, a figure as its Decimal, text as written, and
    an ISO day with a time of day after it as the day, which is how every sheet prints a date (engine/program/semantics.py
    cell_text; a column of times, 2026-12-23)."""
    if isinstance(cell, _Unread):
        return cell
    if cell is None or str(cell).strip() == "":
        return None
    timed = _TIMED_DAY.fullmatch(str(cell).strip())
    if timed is not None:
        return timed.group("day")
    number = _number(cell)
    return number if number is not None else str(cell).strip()


def _drawn(cell):
    """A cell as one line is told from another by it: _cell, a code written in digits by all of them ("007" is another than
    7, though the two add to 14)."""
    return str(cell).strip() if _CODE.fullmatch(str(cell).strip()) else _cell(cell)


def _key(cell):
    """A cell as the lines of one group share it: its words whatever their case and their spaces ("TRUE" and "true")."""
    read = _drawn(cell)
    return " ".join(read.split()).casefold() if isinstance(read, str) else read


def _length(unit, raw):
    """A text cell's number of characters, or of words, as a person counts them, its spaces cleaned; None for a blank
    or a figure, which is no text."""
    cell = _cell(raw)
    if cell is None or isinstance(cell, Decimal):
        return None
    text = " ".join(str(cell).split())
    return Decimal(len(text) if unit == "characters" else len(text.split()))


def _sheet(view):
    """(headers, rows, lines) of a view: each column's (table chip, header) as drawn, its rows (the record keeps the
    first 50) and how many lines it holds."""
    provenance = view.get("column_provenance") or []
    # A sheet the Result renames ("total amount → USD") keeps what each of its columns computes as its sheet heads it
    # (engine/deterministic/service.py overlay_result, ``sheet_columns``), and is recomputed by that: read by the drawn
    # header, every served total went unrecomputed (60 on the demos).
    columns = view.get("sheet_columns") or view.get("columns") or []
    headers = [_header(column, provenance[i] if i < len(provenance) else None) for i, column in enumerate(columns)]
    rows = [list(row) for row in view.get("rows") or []]
    return headers, rows, int(view.get("lines", len(rows)))


_NOTE = re.compile(r"[*†‡#(\[]|\w+(?: \w+)?:\s*\S|\S+(?:\s+\S+){4}")     # "* provisional", "Source: the office", five words or more
_LEFT_OUT = ((), ("note", "heading"), ("note", "heading", "heading over a heading"))     # the lines each way of _upload takes for none


def _upload(table, headless=0):
    """An upload as a sheet: its columns under its own chip, its lines that hold any cell. ``headless``, without its headings:
    a line of one cell alone, a text or the line's first, that stands over the lines of a list ("North team" over its people).
    1 takes those right over a fuller line, so that a person with nothing beside her name stands in the list where she is the
    last of her team; 2 every one, a heading over another heading too ("Europe" over "North team"). The last lines of a sheet
    head nothing: a name alone there is a line, and a sentence (_NOTE) a note under the list."""
    rows = [row for row, kind in zip(*_said_by(table)) if kind not in _LEFT_OUT[headless]]
    return [(table["name"], column) for column in table["columns"]], rows, len(rows)


HEADING = "§"     # the header of the column a sheet shows each line's heading in


def _under_headings(table):
    """An upload for a trail that shows the heading each line stands under: of a sheet that has any, that heading before its
    columns, the last row above the line that fills its first cell alone, read here apart from the engine; a heading is no
    line. Any other as it lies (_upload)."""
    headers, rows, lines = _upload(table)
    alone = [[at for at, cell in enumerate(row) if _cell(cell) is not None] == [0] for row in rows]
    if not any(alone):
        return headers, rows, lines
    held, under = [], None
    for row, heads in zip(rows, alone):
        if heads:
            under = row[0]
        else:
            held.append([under, *row])
    return [(table["name"], HEADING), *headers], held, len(held)


def _said_by(table):
    """(an upload's lines that hold any cell, but its header said again; what each line of one cell alone may be, _LEFT_OUT)."""
    rows = [list(row) for row in table["rows"] if any(str(cell).strip() for cell in row if cell is not None)]
    if len(table["columns"]) < 2:
        return rows, [""] * len(rows)
    header = [_spoken(column) for column in table["columns"]]
    rows = [row for row in rows if [_spoken(cell) for cell in row] != header]
    filled = [[at for at, cell in enumerate(row) if _cell(cell) is not None] for row in rows]
    alone = [len(cells) == 1 and (cells[0] == 0 or not isinstance(_quantity(row[cells[0]]), Decimal)) for row, cells in zip(rows, filled)]
    last = next((at for at in range(len(rows), 0, -1) if not alone[at - 1]), 0)     # the place after the last line of more than one cell
    return rows, ["" if not alone[at] else ("heading over a heading" if alone[at + 1] else "heading") if at < last
                  else "note" if _NOTE.match(_spoken(rows[at][filled[at][0]])) else "" for at in range(len(rows))]


class _Place(NamedTuple):
    """Where a line stands: its place, counted from 1; its texts; the headings right over it ("Europe", "North team"); those
    over an earlier line that may stand over it as well ("Europe", where "South team" follows alone); and every heading of its
    table the contract sees, since a line of figures may head others too ("North" over "Basic") and a label name it."""

    at: int
    texts: tuple[str, ...]
    over: tuple[str, ...]
    farther: tuple[str, ...]
    known: frozenset[str]

    def meets(self, atom):
        """Whether the line meets a label's condition on its section or its own label, None where the contract cannot tell."""
        text = _spoken(_formula(atom["text"], ())(()) if atom.re is _SOUGHT else _quoted(atom["value"]))
        if (atom["no"] or atom["how"] != "contain") if atom.re is _SOUGHT else atom["op"] != "=":
            return None
        held = lambda words: text in words if atom.re is _SOUGHT else text == words     # noqa: E731
        if atom["column"] == "line label":     # its texts, the first of them for sure
            return True if held(self.texts[0] if self.texts else "") else None if held(" ".join(self.texts)) else False
        if atom["column"] == "innermost section" and any(map(held, self.over[-1:])):
            return None     # a line of figures may stand nearer over it ("Northeast" over "New England", both under their heading)
        return True if any(map(held, self.over)) else None if any(map(held, self.farther)) or not any(map(held, self.known)) else False


def _places(rows, said=(), headless=0, beside=()) -> list[_Place]:
    """Each line's _Place, the headings ``said`` among them over the lines that follow (_said_by), the lines ``headless``
    leaves out without one; or each line's headings the cells of its columns ``beside``, where a sheet is laid out so."""
    out, over, farther, deepest = [], (), (), 0
    said = said or [""] * len(rows)
    heads = [kind.startswith("heading") for kind in said]
    spoken = [[_spoken(cell) for cell in row if _cell(cell) is not None] for row in rows]
    known = frozenset(word for row, head in zip(spoken, heads) if head for word in row) | {_spoken(row[at]) for row in rows for at in beside if at < len(row)}
    for at, (row, words, kind) in enumerate(zip(rows, spoken, said)):
        if beside:
            over = tuple(_spoken(row[column]) for column in beside if column < len(row) and _cell(row[column]) is not None)
        if kind not in _LEFT_OUT[headless]:
            out.append(_Place(len(out) + 1, tuple(_spoken(cell) for cell in row if isinstance(_cell(cell), str)), over, farther, known))
        if heads[at] and at and heads[at - 1]:     # under a heading; as deep a one as any, and nothing stands over the two
            over = (*over, *words)
            farther = () if len(over) >= deepest else farther
        elif heads[at]:
            deepest, over, farther = max(deepest, len(over)), tuple(words), (*farther, *over[:-1])
    return out


def _stack(view):
    """(the place of the column naming the sheet each line came from, those sheets) of a sheet that holds the lines of
    several of the request's own one under another, by that column's badge; (None, []) of any other."""
    for at, badge in enumerate(view.get("column_provenance") or []):
        if isinstance(badge, dict) and badge.get("operation") == "tab":
            return at, [str(name) for name in badge.get("inputs") or []]
    return None, []


def _masked(head) -> str:
    """A header as two sheets of one layout compare: "Sales 2023" and "Sales 2024" head one column."""
    return re.sub(r"\d+", "#", _folded(head))


def _stacked(view, sheet, sources) -> list[str]:
    """What a combined sheet of sheets alike breaks of them: it reads each, and holds as many lines as they do
    together, each under the name of its own sheet and that sheet's line, cell for cell on the columns both show ("the
    total of Amount on Aston and Bexley together", 125, was shown as made from Aston, whose own total is 80, and Bexley
    on no sheet: 2026-12-25)."""
    name, (headers, rows, lines), (place, stack) = view.get("name"), sheet, _stack(view)
    held = dict(sources)
    unread = [read for read in stack if read not in held]
    if unread or len(stack) < 2:
        return [f"{name}: combines {stack}, and reads no {unread or 'other sheet'}"]
    broken = []
    together = sum(held[read][2] for read in stack)
    if lines != together:
        broken.append(f"{name}: {lines} lines from the {together} of {stack}")
    strays = sorted({str(row[place]) for row in rows} - set(stack))
    if strays:
        broken.append(f"{name}: a line from {strays[0]!r}, no sheet it combines")
    for read in stack:
        read_headers, read_rows, read_lines = held[read]
        there = {_masked(head): at for at, (_chip, head) in reversed(list(enumerate(read_headers)))}
        there |= {_folded(head): at for at, (_chip, head) in reversed(list(enumerate(read_headers)))}     # its own header first: Q1, Q2 and Q3 are three columns
        pairs = [(at, there.get(_folded(head), there[_masked(head)])) for at, (_chip, head) in enumerate(headers) if at != place and _masked(head) in there]
        unshown = [head for _chip, head in read_headers if _masked(head) not in {_masked(own) for _own_chip, own in headers}]
        if unshown:
            broken.append(f"{name}: {read!r}'s columns {unshown} are not on the sheet")
        if read_lines > len(read_rows):
            CHECKED["not made: a combined sheet past 50 lines"] += 1
            continue
        CHECKED["sheets alike combined"] += 1
        own = [row for row in rows if str(row[place]) == read]
        mine, theirs = _both(own, read_rows, pairs)
        extra = Counter(mine) - Counter(theirs)
        if extra or (lines <= len(rows) and Counter(mine) != Counter(theirs)):
            broken.append(f"{name}: not {read!r}'s lines: {_first_difference(mine, theirs)}")
    return broken


def _by_head(headers):
    """{header -> its first position}, a header read without its chip (a shaping sheet's columns carry none)."""
    found: dict[str, int] = {}
    for at, (_chip, head) in enumerate(headers):
        found.setdefault(head, at)
    return found


def _lines_of(rows, positions):
    return [tuple(_drawn(row[at]) if at < len(row) else None for at in positions) for row in rows]


def _as_written(shown: set, held: set) -> dict:
    """{an upload's cell: the same cell as a derived sheet of its lines writes it, one of ``shown``}: its text with its spaces
    cleaned, a number by its digits alone ("US$57,500.00" as 57500), a time by its parts ("00:20" as "0:20"), a day as its
    ISO day, the days of one column all read in one order ("6/2/18" is 2018-06-02 beside "5/31/18")."""
    out = {}
    cleaned = {" ".join(str(cell).split()): cell for cell in shown}
    figures = {figure: cell for cell in shown if not _CODE.fullmatch(str(cell)) and isinstance(figure := _quantity(cell), Decimal)}
    times = {_time(cell): cell for cell in shown if isinstance(cell, str) and _CLOCK.fullmatch(cell)}
    for cell in held:
        figure, words = _quantity(cell), " ".join(str(cell).split())
        if words in cleaned:
            out[cell] = cleaned[words]
        elif isinstance(figure, Decimal) and figure in figures and not _CODE.fullmatch(words):
            out[cell] = figures[figure]
        elif _CLOCK.fullmatch(words) and _time(words) in times:
            out[cell] = times[_time(words)]
    orders = []
    for form in _DAY_FORMS:     # either sheet may write the ISO day: an answer writes one as the upload does, beside a sheet of its lines
        days = {day: cell for cell in shown if (day := _day_written(_spoken(cell), form) or _day_written(_spoken(cell), "%Y-%m-%d"))}
        read = {cell: _day_written(_spoken(cell), form) or _day_written(_spoken(cell), "%Y-%m-%d") for cell in held - set(out)}
        dayed = not any(len(day) > 10 for day in days)     # a sheet that shows no time of the column's days
        orders.append({cell: days[told] for cell, day in read.items() if (told := day and day[:10 if dayed else None]) in days})
    return {**max(orders, key=len, default={}), **out}


def _both(rows, read_rows, pairs):
    """(the lines ``rows`` show, those ``read_rows`` hold) on the columns of ``pairs`` ((the place in the one, in the other)), a
    cell of the second as the first writes it where they are one (_as_written): on real files each right sheet of a customer
    whose street holds two spaces, or of days written "10/1/04", was refused (2026-12-25). A day with a time is that moment
    (_at_their_times): read by its day, the answer's 21:49 written 8:15 passed (2026-12-26)."""
    rows, read_rows = _at_their_times(rows, read_rows, pairs)
    mine, theirs = _lines_of(rows, [a for a, _ in pairs]), _lines_of(read_rows, [b for _, b in pairs])
    shown = [{line[at] for line in mine} - {None} for at in range(len(pairs))]
    written = [_as_written(shown[at], {line[at] for line in theirs} - shown[at] - {None}) for at in range(len(pairs))]
    return mine, [tuple(written[at].get(cell, cell) for at, cell in enumerate(line)) for line in theirs]


def _close(shown, figure) -> bool:
    """Whether a shown figure is ``figure`` as drawn: equal, or within its own last place's rounding."""
    value = _number(shown)
    if value is None or figure is None:
        return value is None and figure is None
    exponent = value.as_tuple().exponent
    places = -exponent if isinstance(exponent, int) and exponent < 0 else 0
    return abs(value - figure) <= Decimal(5) * Decimal(10) ** (-places - 1) + abs(figure) * Decimal("1e-12")


_ROUNDED = re.compile(r"round\((?P<inner>.*?)(?:, (?P<places>-?\d+))?\)", re.S)     # a figure to its places, tens and hundreds below 0: "round([SUM(Score)], -1)"


def _rounds(shown, figure, place) -> bool:
    """Whether a cell is ``figure`` to a whole number of ``place`` (0.1, 1, 10), the nearest one."""
    value = _number(shown)
    return value is not None and value % place == 0 and abs(value - figure) <= place / 2 + abs(figure) * Decimal("1e-12")


class _Sides(NamedTuple):
    """Conditions of a label a line need not all meet: at least ``low`` and at most ``high`` of its sides, each side
    conditions that hold together ("(Score < 4 or Score > 7)" one side or both, "none of Score > 1 and Bonus > 1" none)."""

    text: str
    sides: tuple
    low: int
    high: int

    def group(self, _whole=0):
        return self.text


class _Told(NamedTuple):
    """A comparison of a label past a column and a literal: of two columns, of a column with a day or an earlier sheet's
    figure, of a calculation ("Score > Bonus", "Day >= 2024-02-01", "Score > (2 * [AVERAGE(Score)])")."""

    text: str

    def group(self, _whole=0):
        return self.text


_SEVERAL = re.compile(r"(?:none|exactly (?P<exactly>\d+)|at least (?P<least>\d+)|at most (?P<most>\d+)) of ")
_SOUGHT = re.compile(r"(?P<column>.+?) (?P<no>does not )?(?P<how>contain|start|end)s?(?: with)?(?P<words> the words?)? (?P<text>'.*'|\".*\")")
_UNSPACED = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")     # a letter of a script that sets no space between its words
_RECORDS_ONLY = " (the sheet's total and heading lines left out)"
_MARKS = (("<=", ">=", "!=", "=", "<", ">"), ("+", "-"), ("*", "/"))      # the marks of a formula, those that part it first before
_CALLED = re.compile(r"(?P<function>abs|month|day|weekday)\((?P<inner>.+)\)")
_AVERAGED = re.compile(r"average\((?P<cells>.+)\)")
_SPAN = re.compile(r"(?P<unit>second|minute|hour|day|week|month|year)s from (?P<days>.+)")
_SECONDS_IN = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800, "month": 2629800, "year": 31557600}     # a month and a year the average ones
_CLOCK = re.compile(r"(?=\d+:|.*[ap]\.?m\.?$)(\d+)(?::(\d{2}(?:\.\d+)?)(?::(\d{2}(?:\.\d+)?))?)?(?: ?([ap])\.?m\.?)?", re.IGNORECASE)     # "4:55", "0:48:10", "8:15 AM", "9 pm"
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_ISO_MONTH = re.compile(r"\d{4}-\d{2}")


_JOINING = re.compile(r" (?:and|or|<=|>=|!=|=|<|>) |, |(?:none|exactly \d+|at least \d+|at most \d+) of ")     # what joins or counts a label's conditions, or compares in one


def _joining(headers) -> tuple[str, ...]:
    """The headers of a sheet that hold a word or a mark a label joins its conditions with, the longest first: "Terms and
    conditions", "Dead or alive", "Revenue, net", "none of these" are each one column's name, and a label's conditions part
    nowhere in it (until 2026-12-26 no label over such a column was read, or the wrong lines were told to meet it)."""
    return tuple(sorted({head for _chip, head in headers if _JOINING.search(head)}, key=lambda head: (-len(head), head)))


@lru_cache(maxsize=1 << 14)
def _depth(text, names=()) -> tuple[int, ...]:
    """How many quotes, brackets and parentheses each character of a label or a formula stands in, one more in one of the
    columns' ``names`` (_joining); empty where one never closes. A mark in a word opens no quote ("Men's shoes")."""
    out, depth, quote, named = [], 0, "", set()
    for name in names:
        for found in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", text):
            if not named & {*range(*found.span())}:
                named |= {*range(*found.span())}
    for at, character in enumerate(text):
        if at in named:
            out.append(depth + 1 + bool(quote))
        elif quote:
            out.append(depth + 1)
            if character == quote:
                quote = ""
        elif character in "'\"" and not (at and text[at - 1].isalnum()):
            quote = character
            out.append(depth + 1)
        else:
            depth -= character in ")]"
            out.append(depth + (character in "()[]"))
            depth += character in "(["
    return () if quote or depth else tuple(out)


def _apart(text, *marks, names=()) -> list[str]:
    """The parts of a label at each of ``marks`` that stands outside its quotes, brackets, parentheses and ``names``."""
    depth, parts, start, at = _depth(text, names), [], 0, 0
    while at < len(depth):
        mark = next((mark for mark in marks if not depth[at] and text.startswith(mark, at)), None)
        if mark is not None:
            parts.append(text[start:at])
            start = at + len(mark)
        at += len(mark or " ")
    return [*parts, text[start:]]


def _around(text, marks):
    """(what stands before it, the mark, what stands after it) of each of ``marks`` a formula writes outside its brackets."""
    for at, depth in enumerate(_depth(text)):
        for mark in marks if at and not depth and text[at] == " " else ():
            if text.startswith(f" {mark} ", at):
                yield text[:at], mark, text[at + len(mark) + 2:]


def _conditions(label, headers=()):
    """A filter label's conditions, all of which a line it keeps meets: each a match of _ATOM or of _SOUGHT, a _Told
    comparison, or the _Sides of an "or" and of a count of conditions ("at least 2 of A, B and C"); None where the contract
    cannot read one. ``headers`` are those of the sheet it reads (_joining). Until 2026-12-26 it read a plain conjunction of
    columns against literals alone: "where (Score >= 2 and Score <= 4) or (Score >= 7 and Score <= 9)", "where Closed >
    Opened" and "where Score > [AVERAGE(Score)]" were not held to the lines their sheets keep."""
    text, names = label.removeprefix("where "), _joining(headers)
    if not text.endswith(_RECORDS_ONLY):
        return _joined(text, names)
    held = _joined(text.removesuffix(_RECORDS_ONLY), names)      # which lines those are no label says: the lines kept are held to the rest
    return held and (*held, _Told(_RECORDS_ONLY))


@lru_cache(maxsize=1 << 12)
def _joined(text, names):
    """What _conditions reads of a label's words, or of those in its parentheses."""
    if not text.strip() or not (depth := _depth(text, names)):
        return None
    several = None if depth[0] and text[0] != "(" else _SEVERAL.match(text)
    parts = _apart(text[several.end():], ", ", " and ", names=names) if several else _apart(text, " or ", names=names)
    if several or len(parts) > 1:
        sides = tuple(_joined(part, names) for part in parts)
        low = int(several["exactly"] or several["least"] or 0) if several else 1
        high = len(sides) if not several or several["least"] else int(several["most"] or low)
        return None if None in sides else (_Sides(text, sides, low, high),)
    held = []
    for part in filter(None, map(str.strip, _apart(text, " and ", names=names))):
        if part[0] == "(" and part[-1] == ")" and min(_depth(part)):
            inner = _joined(part[1:-1], names)
        else:
            read = _ATOM.fullmatch(part) or _SOUGHT.fullmatch(part) or (_Told(part) if any(_around(part, _MARKS[0])) else None)
            inner = read and (read,)
        if not inner:
            return None
        held += inner
    return tuple(held) or None


_PLACE = "row position"     # a line's place, counted from 1: a label compares it, and no sheet shows it
_PLACED = (_PLACE, "section", "innermost section", "line label")     # what a label says of a line that no column holds


def _with_places(label, headers, rows, places):
    """(a filter's label, the headers, the lines) of a sheet whose lines stand each in its place on a table (``places``): each
    line's own under "row position", "section" and "line label", and in the label the place of the one line it names in the
    name's stead ("row position > [row position where Name = 'Bob']" over Ann, Bob and Cy is "row position > 2"). As they are
    where the label says none of these; and the label as it is where it names no line, or more than one, or by a condition the
    contract cannot tell."""
    if places is None or len(places) != len(rows) or not any(word in label for word in _PLACED):
        return label, headers, rows
    rows = [[*row, *[None] * (len(headers) - len(row)), place.at, place, place, place] for row, place in zip(rows, places)]
    headers = [*headers, *(("", word) for word in _PLACED)]
    opens, names = f"[{_PLACE} where ", _joining(headers)
    while opens in label and (depth := _depth(label, names)):
        start = label.index(opens)
        end = next(at for at in range(start + 1, len(label)) if label[at] == "]" and depth[at] == depth[start])
        named = _conditions(label[start + len(opens):end], headers)
        met = [_meets(named, row, headers) for row in rows] if named else []
        if met.count(True) != 1 or None in met:
            return label, headers, rows
        label = f"{label[:start]}{places[met.index(True)].at}{label[end + 1:]}"
    return label, headers, rows


def _told(cell):
    """A cell as a formula reads it: None for a blank, a figure as its Decimal, any other as written, a day with its time."""
    read = _cell(cell)
    return str(cell).strip() if isinstance(read, str) and not isinstance(read, _Unread) else read


def _by_day(rows):
    """A sheet's lines with each cell that writes a time after its day cut to the day."""
    return [[_cell(cell) if isinstance(cell, str) and _TIMED_DAY.fullmatch(cell.strip()) else cell for cell in row] for row in rows]


def _moment(value):
    """(the ISO day, the seconds of the time written after it or None) of a day a cell or a label writes; None of any other. A
    fraction of a second is dropped, as no sheet prints one."""
    if isinstance(value, date):
        return value.isoformat(), None
    if _ISO_DAY.fullmatch(value):
        return value, None
    timed = _TIMED_DAY.fullmatch(value)
    clock = timed and re.match(r"[T ](\d{1,2}):(\d{2})(?::(\d{2}(?:[.,]\d+)?))?", value[timed.end("day"):])
    return (timed["day"], sum(Decimal((part or "0").replace(",", ".")) * unit for part, unit in zip(clock.groups(), (3600, 60, 1))) // 1) if timed else None


def _timed(cell) -> bool:
    """Whether a cell writes a time of day other than midnight after its day."""
    return isinstance(cell, str) and _TIMED_DAY.fullmatch(cell.strip()) is not None and (_moment(cell.strip()) or (None, 0))[1] > 0


def _by_moment(rows, places):
    """A sheet's lines with each day in ``places`` that writes a time as that moment, in words no other rule cuts to its day and
    _as_written tells from another's: "2021-07-19, 21:49:00"."""
    def told(cell):
        day, seconds = (_moment(cell.strip()) if isinstance(cell, str) else None) or (None, None)
        return cell if seconds is None else f"{day}, {int(seconds) // 3600:02d}:{int(seconds) // 60 % 60:02d}:{int(seconds) % 60:02d}"
    return [[told(cell) if at in places else cell for at, cell in enumerate(row)] for row in rows]


def _at_their_times(rows, read_rows, pairs):
    """The lines of a sheet and of the one it reads, each day of the columns ``pairs`` ((the place in the one, in the other)) as
    its moment where both write times after some: 21:49 and 8:15 of one day are two."""
    def writes(lines, at):
        return any(at < len(row) and (_timed(row[at]) or isinstance(row[at], _Unread) and _TIME_AFTER.fullmatch(_spoken(row[at]))) for row in lines)
    times = [(a, b) for a, b in pairs if writes(rows, a) and writes(read_rows, b)]
    return (_by_moment(rows, [a for a, _ in times]), _by_moment(read_rows, [b for _, b in times])) if times else (rows, read_rows)


def _time_lost(shown, held):
    """A day a kept line's cell shows alone where every line of the sheet it reads writes a time after that day; None where
    none does. "where Ended < Started" stood over two like days (2026-12-26)."""
    alone = {str(cell).strip() for cell in shown if cell is not None and _ISO_DAY.fullmatch(str(cell).strip())}
    timed = {_cell(cell) for cell in held if _timed(cell)} - {str(cell).strip() for cell in held if not _timed(cell)}
    return min(alone & {str(day) for day in timed}, default=None)


def _compared(mark, a, b):
    """Whether two values stand to each other as a label's mark says, None where the contract cannot tell. Numbers as
    numbers, one a text writes with a sign of money among them ("$5"), two a rounding apart not told; days as days, a day
    the label states whatever time a cell writes after it; two moments of one day by their times, not told where one writes
    none (a sheet prints a moment as its day); two times written alike as times, by the half of the day where both say it;
    any other texts the same or not, whatever their case. A text with no digit in it is no number ("n/a"), and stands to
    one in no way but to be another, which a column of numbers has no cell for."""
    if isinstance(a, _Unread) or isinstance(b, _Unread):
        alike = a.alike(b) if isinstance(a, _Unread) else b.alike(a)
        return None if alike is None or mark not in ("=", "!=", "<>") else alike == (mark == "=")
    if isinstance(a, Decimal) != isinstance(b, Decimal):
        a, b = (value if isinstance(value, Decimal) else _quantity(value) for value in (a, b))
        if not (isinstance(a, Decimal) and isinstance(b, Decimal)):
            words = b if isinstance(a, Decimal) else a
            return False if mark == "=" else None if mark in ("!=", "<>") or any(map(str.isdigit, str(words))) else False
    if isinstance(a, Decimal):
        if a != b and abs(a - b) <= Decimal("1e-15") * max(abs(a), abs(b)):
            return None
    elif (first := _moment(a)) and (second := _moment(b)):
        if first[0] != second[0] or isinstance(a, date) or isinstance(b, date) or first == second:
            a, b = first[0], second[0]
        elif None in (first[1], second[1]):
            return None
        else:
            a, b = first[1], second[1]
    elif isinstance(a, date) or isinstance(b, date):
        return None
    elif (first := _CLOCK.fullmatch(a)) and (second := _CLOCK.fullmatch(b)):
        if (first[4] is None) != (second[4] is None) or first[4] is None and (first[3] is None) != (second[3] is None):
            return None
        a, b = _time(a), _time(b)
    elif mark not in ("=", "!=", "<>"):
        return None
    else:
        a, b = (" ".join(value.split()).casefold() for value in (a, b))
    return {"=": a == b, "!=": a != b, "<>": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[mark]


def _worked(mark, a, b, columns=(True, True)):
    """Two values of a formula worked together: a number, 1 or 0 where they are compared, None where a blank leaves none.
    A blank cell added to a figure or taken off it counts 0, as a sheet counts an empty cell ("Score + Bonus" of a line with
    no bonus is its score), an earlier sheet's figure that is not there leaves none ("[SUM(Amount) where Order = 'o2'] -
    [SUM(Amount) where Order = 'o3']" of an order with no amount); UNKNOWN where the blank is itself worked out
    (``columns``: whether each of the two is a line's cell, None of an earlier sheet's figure)."""
    if a is UNKNOWN or b is UNKNOWN:
        return UNKNOWN
    if a is None or b is None:
        if mark not in _MARKS[1] or a is b:
            return None
        if not (cell := columns[a is not None]):
            return None if cell is None else UNKNOWN
        a, b = (Decimal(0) if value is None else value for value in (a, b))
    if mark in _MARKS[0]:
        verdict = _compared(mark, a, b)
        return UNKNOWN if verdict is None else Decimal(int(verdict))
    if not (isinstance(a, Decimal) and isinstance(b, Decimal)):
        return UNKNOWN
    return {"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b, "/": lambda: a / b if b else None}[mark]()


def _called(function, value):
    """What "abs(...)", "month(...)", "day(...)" or "weekday(...)" of a formula gives of a value: Monday is 1."""
    if value is None or value is UNKNOWN:
        return value
    if function == "abs":
        return abs(value) if isinstance(value, Decimal) else UNKNOWN
    day = None if isinstance(value, Decimal) else _moment(value)
    return UNKNOWN if day is None else Decimal({"month": lambda held: held.month, "day": lambda held: held.day, "weekday": date.isoweekday}[function](date.fromisoformat(day[0])))


def _averaged(cells):
    """What "average(...)" of a formula gives of a line's cells: a blank is none of them, and a line of blanks has none."""
    filled = [cell for cell in cells if cell is not None]
    if not all(isinstance(cell, Decimal) for cell in filled):
        return UNKNOWN
    return sum(filled) / len(filled) if filled else None


def _span(unit, first, last):
    """How many ``unit``s lie from one moment to another, by the time of day each cell shows. Where one is a day alone, days
    and what is longer count by the two days and what is shorter from the day's start; UNKNOWN where a cell writes no ISO day."""
    if None in (first, last):
        return None
    moments = [None if value is UNKNOWN or isinstance(value, Decimal) else _moment(value) for value in (first, last)]
    if None in moments:
        return UNKNOWN
    days = (date.fromisoformat(moments[1][0]) - date.fromisoformat(moments[0][0])).days
    timed = [time or 0 for _day, time in moments] if _SECONDS_IN[unit] < _SECONDS_IN["day"] or None not in (moments[0][1], moments[1][1]) else (0, 0)
    return (Decimal(days) * 86400 + timed[1] - timed[0]) / _SECONDS_IN[unit]


@lru_cache(maxsize=1 << 14)
def _formula(text, heads):
    """What a formula of a label or a header gives on a line, as a function of the line's cells (``heads``: the headers they
    stand under, the first of two alike), read apart from the engine: a column by its header, an earlier sheet's figure by
    its header in brackets, a number, a day, a time, a text in quotes; "year of Day", "number of words of Notes", "days from
    Opened to Closed", "abs(...)", "average(Q1, Q2, Q3)"; two of them added, multiplied or compared, 1 where the comparison
    holds and 0 where not.
    None where the contract cannot read it."""
    text = text.strip()
    depth = _depth(text)
    if not depth:
        return None
    closed = text[0] + text[-1] if min(depth) else ""
    named = text[1:-1] if closed == "[]" else text
    if named in heads:
        # the total of a group's lines that meet a condition none of them does counts 0; two totals held against each other
        # with no group beside them ("[SUM(Amount) where Order = 'o2'] - [SUM(Amount) where Order = 'o3']") have none
        none = Decimal(0) if closed == "[]" and named.startswith("SUM(") and _own_lines(named) is not None and any(head and "[" not in head and _figure_head(head) is None for head in heads) else None
        return lambda row, at=heads.index(named): none if (told := _told(row[at] if at < len(row) else None)) is None else told
    if closed == "[]":
        return None
    if closed == "()":
        return _formula(text[1:-1], heads)
    if closed in ("''", '""'):
        said = _quoted(text)
        return lambda _row: said
    if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        return lambda _row, number=Decimal(text): number
    if _ISO_DAY.fullmatch(text):
        return lambda _row, day=date.fromisoformat(text): day
    if _TIMED_DAY.fullmatch(text) or _CLOCK.fullmatch(text):
        return lambda _row: text
    for marks in _MARKS:
        for left, mark, right in _around(text, marks):
            first, second = _formula(left, heads), _formula(right, heads)
            if first is not None and second is not None:
                columns = tuple(True if side.strip() in heads else None if side.strip()[0] == "[" and side.strip()[1:-1] in heads else False for side in (left, right))
                return lambda row: _worked(mark, first(row), second(row), columns)
    keyed, (length, called, span) = _key_part(text, {head: heads.index(head) for head in heads}), (form.fullmatch(text) for form in (_LENGTH, _CALLED, _SPAN))
    if keyed is not None:
        return lambda row: _date_part(keyed[1], row[keyed[0]] if keyed[0] < len(row) else None)
    if length and length["column"] in heads:
        return lambda row, at=heads.index(length["column"]): _length(length["unit"], row[at] if at < len(row) else None)
    if called and (inner := _formula(called["inner"], heads)) is not None:
        return lambda row: _called(called["function"], inner(row))
    if averaged := _AVERAGED.fullmatch(text):
        cells = [_formula(cell, heads) for cell in _apart(averaged["cells"], ", ", names=tuple(sorted((head for head in heads if ", " in head), key=lambda head: (-len(head), head))))]
        if len(cells) > 1 and None not in cells:
            return lambda row: _averaged([cell(row) for cell in cells])
    days = _apart(span["days"], " to ") if span else []
    for cut in range(1, len(days)):
        first, last = (_formula(" to ".join(side), heads) for side in (days[:cut], days[cut:]))
        if first is not None and last is not None:
            return lambda row: _span(span["unit"], first(row), last(row))
    return None


def _figure_head(head):
    """The figure a header names, with its own lines' conditions or without; None of a header that names no figure of lines."""
    figure = (_own_lines(head) or (head,))[0]
    return figure if figure == "number of lines" or _AGGREGATE.fullmatch(figure) or _PAIRED.fullmatch(figure) else None


def _own_lines(head):
    """(the figure, the conditions of the lines it alone reads) of a total's header that states some ("SUM(Amount) where
    Status = 'Returned'"), the conditions as _conditions reads them, or as none the contract can tell; None of any other header."""
    for at, depth in enumerate(_depth(head)):
        if not depth and head.startswith(" where ", at):
            figure, said = head[:at], head[at + len(" where "):]
            if figure == "number of lines" or _AGGREGATE.fullmatch(figure) or _PAIRED.fullmatch(figure):
                return figure, _conditions(said) or (_Told(said),)
    return None


class _Blank:
    """A line of no cells, and whether a formula has asked it for one."""
    asked = False

    def __len__(self):
        self.asked = True
        return 0


def _works(text, heads):
    """_formula's function where it reads a column, None where it works figures alone together: "2019 - 2017", of two columns
    so named, is 2 on a sheet that shows neither."""
    read, line = _formula(text, heads), _Blank()
    if read is not None:
        read(line)
    return read if line.asked else None


def _quoted(value):
    """The words a condition's value says, None of a number: 'South', 'it''s', or "it's" as a value with an apostrophe is written."""
    return value[1:-1].replace("''", "'") if value.startswith("'") else value[1:-1] if value.startswith('"') else None


def _holds(atom, row, headers):
    """Whether a line meets one condition of a filter's label; None where the contract cannot tell: no shown column has its
    name, or a cell writes no more than a day where a time decides."""
    heads = tuple(head for _chip, head in headers)
    if not isinstance(atom, (_Sides, _Told)) and atom["column"] in heads and heads.index(atom["column"]) < len(row) and isinstance(row[heads.index(atom["column"])], _Place):
        return row[heads.index(atom["column"])].meets(atom)
    if isinstance(atom, _Sides):
        met = [_meets(side, row, headers) for side in atom.sides]
        sure, possible = met.count(True), len(met) - met.count(False)
        return True if atom.low <= sure and possible <= atom.high else False if possible < atom.low or sure > atom.high else None
    if isinstance(atom, _Told):
        read = _works(atom.text, heads)
        verdict = UNKNOWN if read is None else read(row)
        return None if verdict is UNKNOWN else verdict == 1      # a blank side meets none
    if atom.re is _SOUGHT:
        read, sought = _works(atom["column"], heads), _formula(atom["text"], ())
        value = UNKNOWN if read is None or sought is None else read(row)
        if value is None:
            return False
        if value is UNKNOWN or isinstance(value, Decimal) and atom["column"] not in heads:
            return None
        part, held = sought(()).casefold(), [value]
        if isinstance(value, Decimal):     # a number: as its cell writes it and by its digits, told where both say one
            cell = row[heads.index(atom["column"])]
            held = [getattr(cell, "written", str(cell)), f"{value:f}"]
        shown = [" ".join(text.split()).casefold() for text in held]
        if atom["words"]:     # as words of their own: "contains the word 'one'" of "one, two", not of "no one's"
            if any(map(_UNSPACED.search, (part, *shown))):
                return None
            part, *shown = map(_as_words, (part, *shown))
        found = {{"contain": part in words, "start": words.startswith(part), "end": words.endswith(part)}[atom["how"]] for words in shown}
        return found.pop() != bool(atom["no"]) if len(found) == 1 else None
    at = heads.index(atom.group("column")) if atom.group("column") in heads else None
    if at is None:       # a calculation, a year, a text's length: worked out from the columns the sheet shows
        read = _works(atom.group("column"), heads)
        cell = UNKNOWN if read is None else read(row)
        if cell is UNKNOWN or atom.group("reading"):
            return None
    else:
        cell = _cell(row[at] if at < len(row) else None)
    if atom.group("empty"):
        return (cell is None) == (atom.group("empty") == "is empty")
    if atom.group("reading"):
        kind = "a number" if atom.group("reading").endswith("number") else "a date"
        verdict = _reads_as(kind, row[at] if at < len(row) else None)
        return None if verdict is None else verdict != atom.group("reading").startswith("is not ")
    if cell is None:
        return False
    said = _quoted(atom.group("value"))
    value = atom.group("value") if said is None else said
    if said is not None and atom.group("op") in ("=", "!=", "<>") and at is not None and any(map(_CODE.fullmatch, (value, str(row[at]).strip()))):
        return (value == str(row[at]).strip()) == (atom.group("op") == "=")     # the codes a label names, by all their digits
    verdict = _compared(atom.group("op"), cell, _cell(value) if isinstance(cell, Decimal) and _number(value) is not None else value if said is not None else _number(value))
    if verdict is None and isinstance(cell, Decimal) and said is not None and atom.group("op") in ("!=", "<>"):
        return True     # a number of a column of codes is another than the words a label names
    return verdict


def _as_words(text) -> str:
    """A text as its words, one space before and after each: whatever is no letter, digit or mark on a letter parts them."""
    return f" {' '.join(''.join(sign if sign.isalnum() or unicodedata.category(sign)[0] == 'M' else ' ' for sign in text).split())} "


def _meets(atoms, row, headers):
    """Whether a line meets every condition of a label; None where one the contract cannot tell decides."""
    met = [_holds(atom, row, headers) for atom in atoms]
    return False if False in met else None if None in met else True


def _time(text) -> Decimal:
    """The seconds a time or a length writes, one of two parts read as minutes and seconds: "48:10" stands on a sheet for the
    0:48:10 of a column that writes its hours, and where a column writes none its lengths are told apart alike. A time that
    says its half of the day is of hours: "12:20 AM" comes before "8:15 AM", and stood after it as texts do until 2026-12-26."""
    first, second, third, half = _CLOCK.fullmatch(text).groups()
    hours = Decimal(first) if half is None else Decimal(first) % 12 + (12 if half in "pP" else 0)
    in_minutes = third is None and half is None
    return hours * (60 if in_minutes else 3600) + Decimal(second or 0) * (1 if in_minutes else 60) + Decimal(third or 0)


class _Lasting(NamedTuple):
    """A figure over a column's times: its seconds, those of two parts taken for minutes and seconds, and whether every one of
    them has two, as a column of hours and minutes writes them too ("8:15" and "9:00" are 17:15 of either)."""

    seconds: Decimal
    either: bool

    def __str__(self):
        hours, rest = divmod(self.seconds, 3600)
        return f"{hours:.0f}:{rest // 60:02.0f}:{rest % 60:05.2f}" + (", or 60 times as long" if self.either else "")


def _shows(shown, figure) -> bool:
    """Whether a sheet's cell is ``figure`` as drawn: a number to its last place (_close), a time however many of its parts
    it writes (_time), one worked out to its second or to the part of one it writes, a day, a month its cell writes alone by
    the first day it is read as ("Dec 2025"), any other text as it stands, a blank for none."""
    if isinstance(figure, Decimal):
        return _close(shown, figure)
    cell = _cell(shown)
    if isinstance(figure, _Lasting):
        clock = _CLOCK.fullmatch(cell) if isinstance(cell, str) else None
        if clock is None:
            return False
        two, near = clock[3] is None and clock[4] is None, Decimal("0.0005") if "." in cell else Decimal("0.5")
        ways = ((1, 1), (60, 60) if figure.either else (60, 1)) if two else ((1, 1), (1, 60)) if figure.either else ((1, 1),)
        return any(abs(_time(cell) * scale - figure.seconds * longer) <= near for scale, longer in ways)
    if isinstance(figure, str) and isinstance(cell, str) and _CLOCK.fullmatch(figure):
        return _CLOCK.fullmatch(cell) is not None and _time(cell) == _time(figure)
    if isinstance(figure, str) and isinstance(cell, str) and _ISO_DAY.fullmatch(figure) and figure.endswith("-01") and any(_day_written(_spoken(cell), form) == figure for form in _MONTH_FORMS):
        return True
    return cell == _cell(figure)


def _two_arguments(head, there):
    """(function, its first column's place on the sheet it reads, its second argument) of a figure of two arguments
    (_PAIRED) whose columns that sheet shows: a PERCENTILE's level as a Decimal, a CORREL's other column's place. None
    of any other head. A column's own name may hold a comma: the arguments part where both sides read."""
    match = _PAIRED.fullmatch(head)
    for cut in (found.start() for found in re.finditer(", ", match.group("arguments"))) if match else ():
        first, second = match.group("arguments")[:cut], match.group("arguments")[cut + 2:]
        if first in there and match.group("function") == "PERCENTILE" and _LEVEL.fullmatch(second):
            return "PERCENTILE", there[first], Decimal(second)
        if first in there and match.group("function") == "CORREL" and second in there:
            return "CORREL", there[first], there[second]
    return None


def _correlation(first, second):
    """Two columns' correlation over their cells, line beside line, as a spreadsheet's CORREL computes it: Pearson's,
    by each number's distance from its column's mean, over the lines holding a number in both; None of fewer than two
    such lines, or where either column holds one number on all of them; UNKNOWN over a text cell, which the contract
    does not read as a number."""
    if any(cell is not None and not isinstance(cell, Decimal) for cell in (*first, *second)):
        return UNKNOWN
    pairs = [(a, b) for a, b in zip(first, second) if a is not None and b is not None]
    if len(pairs) < 2 or len({a for a, _ in pairs}) < 2 or len({b for _, b in pairs}) < 2:
        return None
    mean_a, mean_b = sum((a for a, _ in pairs), Decimal(0)) / len(pairs), sum((b for _, b in pairs), Decimal(0)) / len(pairs)
    shared = sum(((a - mean_a) * (b - mean_b) for a, b in pairs), Decimal(0))
    spreads = sum(((a - mean_a) ** 2 for a, _ in pairs), Decimal(0)) * sum(((b - mean_b) ** 2 for _, b in pairs), Decimal(0))
    return shared / spreads.sqrt()


def _figure(function, cells, second=None):
    """An aggregate's figure over a column's cells as the sheet's function computes it; UNKNOWN over text it does not
    order or add. ``second`` is the other argument of a figure of two: a PERCENTILE's level (0.9 for the 90th), a
    CORREL's other column's cells, line beside line."""
    if function == "CORREL":
        return _correlation(cells, second)
    present = [cell for cell in cells if cell is not None]
    if function == "COUNT":
        return Decimal(len(present))
    present = [cell for cell in present if isinstance(cell, Decimal) or any(map(str.isdigit, str(cell)))]     # a text with no digit ("n/a", "-") is no number, day or time
    numbers = [cell for cell in present if isinstance(cell, Decimal)]
    if len(numbers) != len(present):
        for form, key in ((_ISO_DAY, str), (_ISO_MONTH, str), (_CLOCK, _time)) if function in ("MIN", "MAX") else ():     # the first or the last day or month, the least or the greatest length
            if all(isinstance(cell, str) and form.fullmatch(cell) for cell in present):
                return (min if function == "MIN" else max)(present, key=key)
        clocks = [None if isinstance(cell, Decimal) else _CLOCK.fullmatch(cell) for cell in present]
        if None not in clocks:     # times and lengths are added as their seconds
            figure = _figure(function, [_time(clock[0]) for clock in clocks], second)
            return figure if figure is None else _Lasting(figure, all(clock[3] is None and clock[4] is None for clock in clocks))
        return UNKNOWN
    if not numbers:
        return None
    if function == "SUM":
        return sum(numbers, Decimal(0))
    if function == "AVERAGE":
        return sum(numbers, Decimal(0)) / len(numbers)
    if function == "MEDIAN":       # the middle number, or the mean of the two middle ones of an even count
        ordered = sorted(numbers)
        middle = len(ordered) // 2
        return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    if function == "STDEV":        # the sample's, as a spreadsheet's STDEV: none of fewer than two numbers
        if len(numbers) < 2:
            return None
        mean = sum(numbers, Decimal(0)) / len(numbers)
        return (sum(((number - mean) ** 2 for number in numbers), Decimal(0)) / (len(numbers) - 1)).sqrt()
    if function == "PERCENTILE":   # as a spreadsheet's PERCENTILE: the number at position level x (count - 1) of the numbers in their order, counted from 0; between two positions, the lower one and that share of the step up
        ordered = sorted(numbers)
        position = second * (len(ordered) - 1)
        below = int(position)
        return ordered[below] if position == below else ordered[below] + (ordered[below + 1] - ordered[below]) * (position - below)
    return min(numbers) if function == "MIN" else max(numbers)


def _says_nothing(view, lines, given) -> bool:
    """Whether an answer's own sheet shows no line because nothing stands on those its step gives (``given``, None where
    not all are at hand): an answer of nothing has no row, a total over no lines or over blank cells as a list of blank
    cells, and the sheets before it say what was looked at. A count of no lines is 0, and shown."""
    nothing = bool(view.get("is_output")) and lines == 0 and bool(given) and all(cell in (None, "") for row in given for cell in row)
    if nothing:
        CHECKED["answers of nothing"] += 1
    return nothing


def _first_difference(mine, theirs):
    """A line one list of lines holds more often than the other, for the message."""
    extra = Counter(mine) - Counter(theirs)
    missing = Counter(theirs) - Counter(mine)
    return (f"shows {list(next(iter(extra)))}" if extra else "") + (" and " if extra and missing else "") + \
        (f"leaves out {list(next(iter(missing)))}" if missing else "")


def _melted(view) -> dict[str, int]:
    """{the melted view's own header ("column", "cell": engine/tables.py StoreNames.PEERS) -> its place} of a sheet of an
    upload's cells, one line per line and column, its first step a filter of them (a peer rank's, "which of Score and
    Bonus is highest"; a figure across columns read cell by cell); empty for any other sheet, a total of the cells among
    them."""
    return _own_cells(view) if view.get("op") in ("filter", "world_filter", "time_filter") else {}


def _own_cells(view) -> dict[str, int]:
    """{the header of a melted view's own column -> its place} of a sheet that shows any."""
    return {str(badge["column"]): at for at, badge in enumerate(view.get("column_provenance") or [])
            if isinstance(badge, dict) and badge.get("kind") == "derived" and badge.get("operation") == "cells" and badge.get("column")}


# a verdict said in the question's own two words ("more or less than 20"): 1 where its first side is above, -1 below
_SIDES = re.compile(r"\(.+ > .+\) - \(.+ < .+\)")


def _said(head, shown, figure):
    """The figure a verdict's word says, where its calculated sheet holds a figure under the same header: the Result reads
    Yes for its 1 and No for its 0 (engine/program/execute.py answered), and one of the question's two words for a side
    above or below, which of them no sheet says; any other cell is itself. Every served yes or no was refused, its trail
    right (2026-12-25: 18 of the census's 18; "did general support go down every year")."""
    from decimal import Decimal

    if not isinstance(figure, Decimal):
        return shown
    if _SIDES.fullmatch(head) and not isinstance(shown, Decimal):
        CHECKED["not made: which of the question's two words a verdict says"] += 1
        return figure if (shown is None) == (figure == 0) else shown
    return {"Yes": Decimal(1), "No": Decimal(0)}.get(shown, shown)


def _cells_beside_lines(view, sheet, read) -> list[str]:
    """What a sheet's cells, each beside its whole line, break of that sheet: the combined sheet of a figure read across
    columns on the lines a condition keeps ("which of Score and Bonus is highest where Name is Bob"), a line for each
    filled cell. Each line is one of the sheet's with the cell it holds in the column named, and there are as many as it
    has filled cells (2026-12-25: such a trail was refused, on a sheet as it lies and on one laid out anew)."""
    from engine.tables import StoreNames

    name, (headers, rows, lines) = view.get("name"), sheet
    read_name, (read_headers, read_rows, read_lines) = read
    own = _own_cells(view)
    column, cell = own.get(StoreNames.PEERS["_name"]), own.get(StoreNames.PEERS["_n"])
    there = {header: at for at, header in reversed(list(enumerate(read_headers)))}
    pairs = [(at, there[header]) for at, header in enumerate(headers) if at not in own.values() and header in there]
    if read_lines > len(read_rows) or not pairs:
        CHECKED["not made: a sheet of cells past 50 lines"] += 1
        return []
    CHECKED["cells beside their lines"] += 1
    filled = sum(cell is not None for row in read_rows for cell in map(_cell, row))
    if lines != filled:
        return [f"{name}: {lines} lines of cells from {read_name!r}'s {filled} filled ones"]
    by_line: dict[tuple, list] = {}
    for row in read_rows:
        by_line.setdefault(_lines_of([row], [b for _, b in pairs])[0], []).append(row)
    place = {head: at for at, (_chip, head) in reversed(list(enumerate(read_headers)))}
    for row in rows:
        of = by_line.get(_lines_of([row], [a for a, _ in pairs])[0], ())
        if not of:
            return [f"{name}: {[row[a] for a, _ in pairs]} is no line of {read_name!r}"]
        under = str(row[column]) if column is not None else None
        if under is not None and under not in place:
            return [f"{name}: {under!r} is no column of {read_name!r}"]
        if cell is not None and row[cell] is not None and not any(
                _agrees(row[cell], held) for line in of for held in ([line[place[under]]] if under is not None else line)):
            return [f"{name}: {row[cell]} is no cell of its line" + (f" under {under!r}" if under is not None else "")]
    return []


def _own_items(view) -> dict[int, str]:
    """{the place of a column that holds one item of a list a line -> the header of the list it is of}."""
    return {at: str(badge["inputs"][0]) for at, badge in enumerate(view.get("column_provenance") or [])
            if isinstance(badge, dict) and badge.get("kind") == "derived" and badge.get("operation") == "item" and badge.get("inputs")}


def _items_beside_lines(view, sheet, read) -> list[str]:
    """What a sheet with each item of a list a line breaks of the sheet it reads: each of its lines is one of that sheet's
    with an item its list writes there, a line whose list is blank has none, and what a list writes past its items is
    signs, or the one word that joins the last to the others ("English, French and German")."""
    name, (headers, rows, lines) = view.get("name"), sheet
    read_name, (read_headers, read_rows, read_lines) = read
    (at, listed), = _own_items(view).items()
    there = {header: place for place, header in reversed(list(enumerate(read_headers)))}
    pairs = [(place, there[header]) for place, header in enumerate(headers) if place != at and header in there]
    if lines > len(rows) or read_lines > len(read_rows) or not pairs:
        CHECKED["not made: a sheet of items past 50 lines"] += 1
        return []
    wrote = next((b for a, b in pairs if headers[a][1] == listed), None)
    if wrote is None:
        return [f"{name}: {headers[at][1]!r} is of {listed!r}, which the sheet does not show"]
    CHECKED["items beside their lines"] += 1
    held: dict[tuple, list[str]] = {}
    for row in rows:
        held.setdefault(_lines_of([row], [a for a, _ in pairs])[0], []).append(" ".join(str(row[at]).split()).casefold())
    times = Counter(_lines_of([row], [b for _, b in pairs])[0] for row in read_rows)
    for line in held:
        if line not in times:
            return [f"{name}: {list(line)} is no line of {read_name!r}"]
    for row in read_rows:
        line = _lines_of([row], [b for _, b in pairs])[0]
        left = " ".join(str(row[wrote]).split()).casefold() if row[wrote] is not None else ""
        items = held.get(line, [])
        if len(items) % times[line]:
            return [f"{name}: {len(items)} items of {times[line]} lines {list(line)}"]
        for item in sorted(set(items), key=len, reverse=True):
            for _ in range(items.count(item) // times[line]):
                if item not in left:
                    return [f"{name}: {item!r} is no item of {row[wrote]!r}"]
                left = left.replace(item, " ", 1)
        words = re.findall(r"[^\W_]+", left)
        if len(words) > 1 or any(word.isdigit() for word in words):
            return [f"{name}: {row[wrote]!r} lists {' '.join(words)!r} too"]
    return []


def _cells_of(view, sheet, sources) -> list[str]:
    """What a sheet of an upload's cells breaks of that upload: each column it names one the upload shows, each cell a
    number of a cell of the column it names there (of any of its columns where the sheet shows only the cells). Its lines
    are not the upload's lines, so a filter's checks on them are not made (the census of the program forms' sheets,
    2026-12-16: a peer rank's sheet showed the store's `_t0_peers_`)."""
    from engine.tables import StoreNames

    name, (_headers, rows, lines) = view.get("name"), sheet
    own = _melted(view)
    column, cell = own.get(StoreNames.PEERS["_name"]), own.get(StoreNames.PEERS["_n"])
    if not sources:
        return []
    read_name, (read_headers, read_rows, read_lines) = sources[0]
    if lines > len(rows) or read_lines > len(read_rows):
        CHECKED["not made: a sheet of cells past 50 lines"] += 1
        return []
    CHECKED["cells shown are the upload's"] += 1
    place = {head: at for at, (_chip, head) in reversed(list(enumerate(read_headers)))}
    held = Counter((head, _cell(row[at]) if at < len(row) else None) for row in read_rows for head, at in place.items())
    anywhere = Counter(figure for (_head, figure) in held.elements())
    for row in rows:
        under = str(row[column]) if column is not None else None
        if under is not None and under not in place:
            return [f"{name}: {under!r} is no column of {read_name!r}"]
        figure = _number(row[cell]) if cell is not None else None
        if figure is not None and not (held[(under, figure)] if under is not None else anywhere[figure]):
            return [f"{name}: {row[cell]} is no cell of {read_name!r}" + (f"'s {under!r}" if under is not None else "")]
    return []


def _run(name, sheet, read) -> list[str]:
    """What a longest run breaks of the sheet it reads: its one figure, headed by the condition each line of the run
    meets ("most lines in a row where Score > 3", engine/deterministic/service.py RUN), is the most lines in a row of
    that sheet, as it lists them, that meet it; a line that does not, or whose cell it cannot read, ends a run (the
    census of the program forms' sheets, 2026-12-16: a run showed "value" under "run")."""
    from engine.deterministic.service import RUN

    headers, rows, lines = sheet
    read_name, (read_headers, read_rows, read_lines) = read
    head = headers[0][1] if len(headers) == 1 else ""
    if not head.startswith(RUN):
        return [f"{name}: a longest run headed {head!r}, not by the condition its lines meet"]
    atoms = _conditions(head[len(RUN):], read_headers)
    if atoms is None or read_lines > len(read_rows) or len(rows) != 1:
        CHECKED["not made: a run whose condition or lines it cannot read"] += 1
        return []
    CHECKED["runs recomputed"] += 1
    longest = current = 0
    for row in read_rows:
        current = current + 1 if all(_holds(atom, row, read_headers) is True for atom in atoms) else 0
        longest = max(longest, current)
    return [] if _close(rows[0][0], Decimal(longest)) else [f"{name}: {rows[0][0]} where {read_name!r} holds {longest} lines in a row meeting it"]


def _calculated(view, sheet, read) -> list[str]:
    """What a sheet breaks of the columns it works out: each is headed by its formula over the columns beside it, or over
    those of the sheet it reads where it shows them no more ("Score + Bonus", "[SUM(Score)] / [SUM(Bonus)]", "abs(Score)",
    "cell < 5": 1 where it holds and 0 where not), and holds on each line what the formula gives there. No rule read them
    until 2026-12-26: a difference of 99 on a line of 7 and 2, totalled as 99, passed. A group no column lists stands beside
    the value it is of ("18-30" beside 24, "2024-Q1" beside 2024-02-11; _date_part)."""
    name, (headers, rows, _lines), provenance = view.get("name"), sheet, view.get("column_provenance") or []
    read_headers, read_rows, read_lines = read
    heads, there, broken = [head for _chip, head in headers], tuple(head for _chip, head in read_headers), []
    of_line = defaultdict(list)     # {the cells both sheets show of a line: its lines on the sheet read}
    pairs = [(at, there.index(head)) for at, head in enumerate(heads) if head in there]
    mine, theirs = _both(rows, read_rows, pairs)
    for line, row in zip(theirs, read_rows):
        of_line[line].append(row)
    for at, head in enumerate(heads):
        badge = provenance[at] if at < len(provenance) else None
        if head in there or not isinstance(badge, dict) or badge.get("kind") != "derived" or badge.get("operation") not in ("convert", "select", "group"):
            continue
        keyed = _key_part(head, {other: place for place, other in enumerate(heads) if other in there})
        if keyed is not None:
            labels = {str(row[at]) for row in rows}
            groups = [_date_part(keyed[1], row[keyed[0]], labels) for row in rows]
            CHECKED["not made: a group beside a value it cannot read" if UNKNOWN in groups else "groups beside their values"] += 1
            wrong = next(((row, group) for row, group in zip(rows, groups) if group is not UNKNOWN and _key(row[at]) != _key(group)), None)
            if wrong is not None:
                broken.append(f"{name}: {head!r} reads {wrong[0][at]!r} beside {wrong[0][keyed[0]]!r}, which is in {wrong[1]!r}")
            continue
        rounded = _ROUNDED.fullmatch(head)
        formula, place = (rounded["inner"], Decimal(1).scaleb(-int(rounded["places"] or 0))) if rounded else (head, None)
        beside = _works(formula, tuple("" if place == at else other for place, other in enumerate(heads)))
        works = beside or _works(formula, there)
        if works is None or beside is None and read_lines > len(read_rows):
            CHECKED["not made: a calculated column whose formula it cannot read"] += 1
            continue
        CHECKED["calculated columns"] += 1
        for line, row in zip(mine, rows):
            gives = [works(one) for one in ([row] if beside else of_line.get(line, ()))]
            if gives and not any(value is UNKNOWN or _shows(row[at], value) if place is None or not isinstance(value, Decimal) else _rounds(row[at], value, place) for value in gives):
                broken.append(f"{name}: {head!r} reads {row[at]!r} where its line gives {gives[0]}")
                break
    return broken


# what tells a figure from another of its name beside it: the condition or the ranking its lines were kept by, or its groups
_TOLD_BY = re.compile(r" (?:where|with|at place|for each) .+")


def _heads_as(head, own) -> bool:
    """Whether a column of a sheet that stands two others side by side is the one headed ``own`` on either: under that
    header, told from the other's of the same name ("SUM(Score) for each Name", "Amount where Name = 'Bob'"), or after its
    part of the analysis ("Top customers: SUM(line_total)")."""
    return head == own or head.startswith(own) and _TOLD_BY.fullmatch(head[len(own):]) is not None or head.endswith(f": {own}")


def _beside(view, sheet, sources) -> list[str]:
    """What a sheet that stands a second sheet's figures beside each line of a first ("beside AVERAGE(Score)") breaks of the
    two: its lines are the first's, each once beside the one line the second stands by, or once for each of the second's
    lines, each with that line's own cells. No rule read such a sheet until 2026-12-26: an average of 6.5 for 5.6 stood
    beside every line, and the lines above 6.5 were kept. Figures of several other sheets' one line each: _beside_several."""
    name, (headers, rows, lines) = view.get("name"), sheet
    if len(sources) > 2 and lines <= len(rows) and len(sources[0][1][1]) == sources[0][1][2] and all(len(shown) == held == 1 for _name, (_headers, shown, held) in sources[1:]):
        return _beside_several(name, sheet, sources)
    if len(sources) != 2 or lines > len(rows) or any(held > len(shown) for _name, (_headers, shown, held) in sources):
        CHECKED["not made: a sheet beside another past 50 lines, or of one not shown"] += 1
        return []
    CHECKED["figures beside lines"] += 1
    (first, (first_headers, first_rows, first_lines)), (second, (second_headers, second_rows, second_lines)) = sources
    if lines not in (first_lines, first_lines * second_lines) or lines and not second_lines:
        return [f"{name}: {lines} lines from {first!r}'s {first_lines} and {second!r}'s {second_lines}"]

    def placed(heads, others):
        """The place of each of some columns among another sheet's, in that sheet's order; None where one is not there."""
        places, after = [], 0
        for _chip, head in heads:
            at = next((at for at in range(after, len(others)) if _heads_as(head, others[at][1])), None)
            if at is None:
                return None
            places.append(at)
            after = at + 1
        return places

    found = []
    for cut in range(len(headers) - 1, 0, -1):     # its first columns are the first sheet's, the rest the second's: "Score where Name = 'Ann'" beside "Score where Name = 'Bob'" may be two columns of either
        own, theirs = placed(headers[:cut], first_headers), placed(headers[cut:], second_headers)
        if own is None or theirs is None:
            continue
        broken = []
        mine, held = _both(rows, first_rows, list(enumerate(own)))
        if extra := Counter(mine) - Counter(held * (lines // max(1, len(held)))):
            broken.append(f"{name}: {list(next(iter(extra)))} is no line of {first!r}")
        mine, held = _both(rows, second_rows, list(enumerate(theirs, cut)))
        if stray := [line for line in mine if line not in held]:
            broken.append(f"{name}: {list(stray[0])} is no line of {second!r}")
        elif lines == first_lines and len(set(mine)) > 1:
            broken.append(f"{name}: two lines of {second!r} stand beside {first!r}'s")
        if not broken:
            return []
        found.append(broken)
    if not found:
        CHECKED["not made: a column beside lines that neither sheet shows"] += 1
    return found[0] if found else []


def _beside_several(name, sheet, sources) -> list[str]:
    """What a sheet that stands figures of several other sheets' one line each beside the lines of a first ("beside Score
    where Name = 'Di'", with the line Bob's place is held against) breaks of them: its lines are the first's, its first
    columns that sheet's own, and each of the others the cell of the one line its heading names; a sheet whose line is only
    held against by its place shows none. Until 2026-12-29 no sheet of the census stood beside two."""
    (first, (first_headers, first_rows, first_lines)), others = sources[0], sources[1:]
    headers, rows, lines = sheet
    if lines != first_lines:
        return [f"{name}: {lines} lines from {first!r}'s {first_lines}"]
    own = next((at for at, head in enumerate(headers) if at >= len(first_headers) or not _heads_as(head[1], first_headers[at][1])), len(headers))
    mine, held = _both(rows, first_rows, [(at, at) for at in range(own)])
    broken = [f"{name}: {list(next(iter(extra)))} is no line of {first!r}" for extra in (Counter(mine) - Counter(held),) if extra]
    for at, (_chip, head) in enumerate(headers[own:], own):
        cells = []
        for _other, (heads, (line,), _lines) in others:
            for place, (_its_chip, its) in enumerate(heads):
                if _heads_as(head, its):
                    atoms = _conditions(head[len(its) + 1:], heads) if head[len(its):].startswith(" where ") else None
                    if atoms is None or all(_holds(atom, line, heads) is True for atom in atoms):
                        cells.append((line, place))
        if not cells:
            broken.append(f"{name}: {head!r} is a figure of no line beside it")
        elif not any(set(shown) <= set(right) for line, place in cells for shown, right in (_both(rows, [line], [(at, place)]),)):
            broken.append(f"{name}: {head!r} reads {rows[0][at] if rows else None!r} where its line holds {cells[0][0][cells[0][1]]!r}")
    CHECKED["figures of several lines beside lines"] += 1
    return broken


_ABSENT = re.compile(r"whose (?P<keys>.+?) (?:is|are) on no line .+")


def _absent(view, sheet, sources) -> list[str]:
    """What an absence ("whose Customer is on no line of orders") breaks of the two sheets it reads: it keeps each line of
    the first whose key no line of the second holds, and no other. The second may hold the key under another header, which
    the label does not say ("whose Name is on no line of tickets", by Ticket): some one column of it tells the lines kept
    from those left out. No rule read such a sheet until 2026-12-26."""
    name, (headers, rows, lines), label = view.get("name"), sheet, _ABSENT.fullmatch(view.get("label") or "")
    first_heads = [head for _chip, head in sources[0][1][0]]
    keys = [label["keys"]] if label and label["keys"] in first_heads else label["keys"].split(", ") if label else []
    if len(sources) != 2 or not keys or not set(keys) <= set(first_heads) or lines > len(rows) or any(held > len(shown) for _name, (_headers, shown, held) in sources):
        CHECKED["not made: an absence past 50 lines, or of a sheet not shown"] += 1
        return []
    CHECKED["absences recomputed"] += 1
    (first, (first_headers, first_rows, _first_lines)), (second, (second_headers, second_rows, _second_lines)) = sources
    mine, theirs = _both(rows, first_rows, [(at, first_heads.index(head)) for at, (_chip, head) in enumerate(headers) if head in first_heads])
    second_heads = [head for _chip, head in second_headers]
    ways = [[second_heads.index(key) for key in keys]] if set(keys) <= set(second_heads) else [[at] for at in range(len(second_heads))] if len(keys) == 1 else []
    for way in ways:
        held = {tuple(_folded(row[at]) for at in way) for row in second_rows if None not in [row[at] for at in way]}
        left = [line for line, row in zip(theirs, first_rows) if tuple(_folded(row[first_heads.index(key)]) for key in keys) not in held]
        if Counter(left) == Counter(mine):
            return []
    if not ways:
        CHECKED["not made: an absence past 50 lines, or of a sheet not shown"] += 1
        return []
    return [f"{name}: not the lines of {first!r} {label.group()!r}: no column of {second!r} leaves these {lines}"]


def _recomputed(view, sheet, sources, decided=False, places=None) -> list[str]:
    """What one sheet breaks of its step recomputed from the sheets it reads (the Accuracy review of U1, 2026-12-15: a
    trail whose lookup dropped a line, whose filter kept a Japan line under "France", whose rate read 1.2, whose total
    read 999 passed every rule on its views). A lookup, rates or calculated sheet holds exactly its input's lines, the
    columns both show cell for cell; a combined sheet holds its first table's lines, each table's columns a line of that
    table; a filter's lines are its input's lines that meet its label's conditions, those it drops do not, and it drops
    one; a total's figures are its function over the column it names on the sheet it reads, group by group; a selection
    or an ordering shows its input's lines, the top lines lines of its input, a served verdict's word its figure (_said);
    a sheet of cells beside their lines holds each filled cell of its input once (_cells_beside_lines); a column a sheet
    works out is what its formula gives (_calculated), a figure beside lines the one of its sheet (_beside), an absence the
    lines whose key the other sheet does not hold (_absent), and an answer's own sheet leaves out nothing but blanks
    (_says_nothing). A check that needs a line past the record's first 50 is not made, and is counted not made. A rearranged sheet is recomputed from the upload's own rows as they lie, not from its
    lines under its header (_rearranged). ``places``: where each line of the sheet read stands on its table, which a label may
    say (_with_places)."""
    name, op = view.get("name"), view.get("op")
    headers, rows, lines = sheet
    if not sources:
        return []
    if _melted(view):
        return _cells_of(view, sheet, sources)
    broken = []
    read_name, (read_headers, read_rows, read_lines) = sources[0]
    whole = lines <= len(rows) and read_lines <= len(read_rows)
    if op == "run":
        return _run(name, sheet, sources[0])
    if op in ("cross", "anti_join"):
        return (_beside if op == "cross" else _absent)(view, sheet, sources)
    if op in ("convert", "sort", "select", "topn"):
        broken += _calculated(view, sheet, sources[0][1])
    if op in ("world_join", "convert", "sort", "select"):
        if op in ("sort", "select"):
            there = _by_head(read_headers)
            pairs = [(at, there[head]) for at, (_chip, head) in enumerate(headers) if head in there]
        else:
            there = {header: at for at, header in reversed(list(enumerate(read_headers)))}
            pairs = [(at, there[header]) for at, header in enumerate(headers) if header in there]
        if _says_nothing(view, lines, [[row[there_at] for _, there_at in pairs] for row in read_rows] if read_lines <= len(read_rows) else None):
            return broken
        if lines != read_lines:
            broken.append(f"{name}: {lines} lines from {read_name!r}'s {read_lines}")
        if pairs:
            mine, theirs = _both(rows, read_rows, pairs)
            if op == "select" and view.get("is_output") and len(mine) == len(theirs) == 1:
                mine = [tuple(_said(headers[at][1], shown, figure) for (at, _), shown, figure in zip(pairs, mine[0], theirs[0]))]
            if whole:
                CHECKED["lines carried, whole"] += 1
                if Counter(mine) != Counter(theirs):
                    broken.append(f"{name}: not {read_name!r}'s lines on the columns both show: {_first_difference(mine, theirs)}")
            elif op != "sort":
                CHECKED["lines carried, first 50"] += 1
                for line, (a, b) in enumerate(zip(mine, theirs)):
                    if a != b:
                        broken.append(f"{name}: line {line + 1} reads {list(a)} where {read_name!r} reads {list(b)}")
                        break
            else:
                CHECKED["not made: an ordering past 50 lines"] += 1
    elif op == "join" and _own_cells(view):
        return _cells_beside_lines(view, sheet, sources[0])
    elif op == "join" and _own_items(view):
        return _items_beside_lines(view, sheet, sources[0])
    elif op == "join":
        stack = _stack(view)[1]      # the sheets alike it holds one under another
        if stack:
            broken += _stacked(view, sheet, sources)
        elif lines != read_lines:
            broken.append(f"{name}: {lines} lines from {read_name!r}'s {read_lines}")
        # a table a key reaches twice is two sides, each headed by its key ("Discount (Plan)": engine/tables.py
        # StoreNames._sides_through), and each side's columns are a line of that table by its own key: read as one,
        # the Plan's tier and the customer's were "no line of 'tiers'" (the Accuracy review's C3 and D3, 2026-12-16)
        provenance = view.get("column_provenance") or []
        through = [(provenance[at] or {}).get("through") if at < len(provenance) else None for at in range(len(headers))]
        drawn = [(chip, head.removesuffix(f" ({key})") if key else head) for (chip, head), key in zip(headers, through)]
        for source_name, (source_headers, source_rows, source_lines) in sources:
            if source_name in stack:
                continue
            there = {header: at for at, header in reversed(list(enumerate(source_headers)))}
            for key in sorted({key for at, key in enumerate(through) if drawn[at] in there}, key=lambda key: key or ""):
                pairs = [(at, there[header]) for at, header in enumerate(drawn) if header in there and through[at] == key]
                if not pairs or source_lines > len(source_rows):
                    CHECKED["not made: a combined table past 50 lines"] += 1
                    continue
                CHECKED["combined lines"] += 1
                mine, held = _both(rows, source_rows, pairs)
                held = set(held)
                stray = [line for line in mine if any(cell is not None for cell in line) and line not in held]
                if stray:
                    broken.append(f"{name}: {list(stray[0])} is no line of {source_name!r}{f' through {key}' if key else ''}")
            if not any(drawn[at] in there for at in range(len(headers))):
                CHECKED["not made: a combined table past 50 lines"] += 1
        # and each side is the line its own key names: a side's key column reads one key for each cell of the column that
        # reaches it (the provenance's reached_by), and that cell itself where the cell is one of the table's keys. A
        # side under another key's heading, or Ann's order beside Di's customers line (both North), is a line of its
        # table all the same (the Accuracy review, 2026-12-16)
        uploads_read = dict(sources)
        for at, badge in enumerate(provenance[:len(headers)]):
            reaching = (badge or {}).get("reached_by") if isinstance(badge, dict) else None
            if not reaching:
                continue
            by = [index for index, header in enumerate(headers) if header == tuple(reaching)]
            if not by:
                CHECKED["not made: a side's key without the column that reaches it"] += 1
                continue
            chip, head = drawn[at]
            table_headers, table_rows, _table_lines = uploads_read.get(chip, ([], [], 0))
            own = next((index for index, header in enumerate(table_headers) if header == (chip, head)), None)
            keys = {_folded(row[own]) for row in table_rows if own is not None and row[own] is not None}
            read: dict = {}
            CHECKED["side keys"] += 1
            for row in rows:
                cell, key = row[by[0]], row[at]
                if cell is None:
                    continue
                if key is None:
                    # a cell that is one of the table's keys has its line: a matched side erased whole, under a blank
                    # group, left the total by that group as it was (the eleventh outside review, 2026-12-17)
                    if _folded(cell) in keys:
                        broken.append(f"{name}: no {headers[at][1]!r} for the matched key {cell!r}")
                        break
                    continue
                read.setdefault(_folded(cell), set()).add(_folded(key))
                if _folded(cell) in keys and _folded(key) != _folded(cell):
                    broken.append(f"{name}: {headers[at][1]!r} reads {key!r} on a line whose {reaching[1]!r} is {cell!r}")
                    break
            mixed = sorted(cell for cell, read_as in read.items() if len(read_as) > 1)
            if mixed:
                broken.append(f"{name}: {headers[at][1]!r} reads two keys for the {reaching[1]!r} {mixed[0]!r}")
    elif op in ("filter", "world_filter", "time_filter", "topn"):
        there = _by_head(read_headers) if op == "topn" else {header: at for at, header in reversed(list(enumerate(read_headers)))}
        pairs = [(at, there[head if op == "topn" else header]) for at, header in enumerate(headers)
                 for head in [header[1]] if (head if op == "topn" else header) in there]
        mine, theirs = _both(rows, read_rows, pairs)
        if read_lines <= len(read_rows):
            CHECKED["kept lines are input lines"] += 1
            extra = Counter(mine) - Counter(theirs)
            if extra:
                broken.append(f"{name}: {list(next(iter(extra)))} is no line of {read_name!r}")
        if op != "topn" and lines >= read_lines and not view.get("is_output"):
            broken.append(f"{name}: drops no line of {read_name!r}'s {read_lines}")
        broken += [f"{name}: {headers[at][1]!r} reads {lost!r} where every such line of {read_name!r} writes a time" for at, b in pairs if op != "topn" and read_lines <= len(read_rows)
                   and (lost := _time_lost([row[at] for row in rows], [row[b] for row in read_rows])) is not None]
        label, heads_of, lines_of = _with_places(view.get("label") or "", read_headers, read_rows, places)
        atoms = _conditions(label, heads_of) if op != "topn" else None
        if op != "topn" and atoms is None:
            CHECKED["not made: a filter label it cannot read"] += 1
        if atoms:
            CHECKED["filter conditions on kept lines"] += 1
            for row in rows:
                failed = [atom.group(0) for atom in atoms if _holds(atom, row, headers) is False]
                if failed:
                    broken.append(f"{name}: keeps {row} which does not meet {failed[0]!r}")
                    break
            if whole:     # every line that surely meets the label is kept, and none that surely does not
                shown, told, wrong = Counter(mine), False, []
                for held in (lines_of, _by_day(lines_of)):     # a label says neither whether its days are held by the day or by the time after it: one way for all its lines
                    met = [_meets(atoms, row, heads_of) for row in held]
                    meeting, possible = (Counter(line for line, verdict in zip(theirs, met) if verdict in kept) for kept in ((True,), (True, None)))
                    if meeting - shown or shown - possible:
                        wrong.append(_first_difference(mine, list((possible if shown - possible else meeting).elements())))
                    else:
                        told = told or None not in met
                CHECKED["filter conditions on dropped lines" if told or len(wrong) == 2 else "not made: a filter's lines it cannot tell"] += 1
                if len(wrong) == 2:
                    broken.append(f"{name}: not the lines of {read_name!r} that meet {view.get('label')!r}: {wrong[0]}")
    elif op == "group_agg":
        there = _by_head(read_headers)
        keys, figures = [], []
        for at, (_chip, head) in enumerate(headers):
            # a figure that alone reads some of its group's lines says which after it ("SUM(Amount) where Status = 'Returned'")
            stated, (head, own) = head, _own_lines(head) or (head, None)
            match = _AGGREGATE.fullmatch(head)
            counted = _LENGTH.fullmatch(match.group("column")) if match else None
            dated = _DATE_PART.fullmatch(match.group("column")) if match and match.group("distinct") else None
            paired = _two_arguments(head, there)
            if head == "number of lines":
                figures.append((at, "LINES", None, False, None, None, own))
            elif paired is not None:     # a percentile with its level, a correlation with its other column
                figures.append((at, paired[0], paired[1], False, None, paired[2], own))
            elif match and match.group("column") in there:
                figures.append((at, match.group("function"), there[match.group("column")], bool(match.group("distinct")), None, None, own))
            elif counted is not None and counted.group("column") in there:     # a total of a text column's lengths
                figures.append((at, match.group("function"), there[counted.group("column")], bool(match.group("distinct")), counted.group("unit"), None, own))
            elif dated is not None and dated.group("column") in there:     # how many different months its days are of
                figures.append((at, match.group("function"), there[dated.group("column")], True, dated.group("part"), None, own))
            elif own is None and head in there:
                keys.append((at, there[head], None))
            elif own is None and (keyed := _key_part(head, there)) is not None:
                keys.append((at, *keyed))
            else:
                UNNAMED.append(f"{name}: {stated}")
                figures = keys = None
                break
        if figures is None:
            # a decided reading's run records what each of its columns computes (sheet_columns where the Result renames
            # it): a total it cannot name is a record missing, not a check it could not make (the fifth outside review,
            # 2026-12-15: a total of 999, its sheet_columns dropped, passed)
            if decided:
                broken.append(f"{name}: no record of what {UNNAMED[-1].split(': ', 1)[1]!r} computes")
            else:
                CHECKED["not made: a total of a column it cannot name"] += 1
            return broken
        if not whole:
            CHECKED["not made: a total past the record's lines"] += 1
            return broken
        spelled = []     # each key's cells as the total writes them, where it writes them otherwise: a day as its ISO day
        rows, read_rows = _at_their_times(rows, read_rows, [(a, b) for a, b, part in keys if part is None])     # days told apart by their times: each a group of its own
        for a, b, part in keys:
            shown, held = ({_key(row[at]) for row in lines_of} - {None} for lines_of, at in ((rows, a), (read_rows, b)))
            spelled.append(_as_written(shown, held - shown) if part is None else {})

        labels = {at: {str(row[at]) for row in rows} for at, _b, part in keys if part is not None}

        def key_of(row):
            return tuple(as_shown.get(key := _key(row[b]), key) if part is None else _date_part(part, row[b], labels[at]) for (at, b, part), as_shown in zip(keys, spelled))

        def cells_of(members, b, distinct, unit):
            column = [member[b] for member in members]
            if unit is not None:
                lengths = [_length(unit, cell) if _DATE_PART.fullmatch(f"{unit} of it") is None else _date_part(unit, cell) for cell in column]
                return list(dict.fromkeys(lengths)) if distinct else lengths
            return [_cell(cell) for cell in ({_key(cell): cell for cell in reversed(column)}.values() if distinct else column)]

        if any(cell is UNKNOWN for row in read_rows for cell in key_of(row)):
            CHECKED["not made: a date key it reads no day of"] += 1
            return broken
        CHECKED["totals recomputed"] += 1
        groups: dict[tuple, list] = {}
        for row in read_rows:
            groups.setdefault(key_of(row), []).append(row)
        if not keys:
            groups.setdefault((), [])

        def figure_of(members, function, b, distinct, unit, second, own):
            """One figure over a group's lines, over those that meet its own conditions where it states some; UNKNOWN where the
            contract cannot say of one whether it does."""
            if own is not None:
                met = [_meets(own, member, read_headers) for member in members]
                CHECKED["not made: a figure over lines it cannot tell" if None in met else "figures over their own lines"] += 1
                if None in met:
                    return UNKNOWN
                members = [member for member, held in zip(members, met) if held]
            if function == "LINES":
                return Decimal(len(members))
            return _figure(function, cells_of(members, b, distinct, unit), [_cell(member[second]) for member in members] if function == "CORREL" else second)

        expected = {key: [figure_of(members, *figure) for _at, *figure in figures] for key, members in groups.items()}
        if not keys and _says_nothing(view, lines, [*expected.values()]):
            return broken
        written = [{" ".join(str(row[b]).split()) for row in read_rows} for _a, b, _part in keys]
        actual_keys = Counter(tuple(_key(row[a]) if part is None else _cell(row[a]) for a, _, part in keys) for row in rows)
        if actual_keys != Counter(expected.keys()):
            broken.append(f"{name}: group keys or multiplicities differ from {read_name!r}")
        if lines != len(expected):
            broken.append(f"{name}: {lines} lines where {read_name!r} holds {len(expected)} groups")
        for row in rows:
            key = tuple(_key(row[a]) if part is None else _cell(row[a]) for a, _, part in keys)
            if key not in expected:
                broken.append(f"{name}: {[row[a] for a, _, _ in keys]} is no group of {read_name!r}")
                continue
            # a group stands under a name the sheet writes: "NORTH" of lines that write "north" is nobody's (a day may stand as its ISO day)
            renamed = [row[a] for (a, _b, part), as_shown, texts in zip(keys, spelled, written) if part is None and isinstance(row[a], str) and not _ISO_DAY.fullmatch(row[a].strip())
                       and _key(row[a]) not in as_shown.values() and " ".join(row[a].split()) not in texts]
            if renamed:
                broken.append(f"{name}: no line of {read_name!r} writes {renamed[0]!r}")
            for (at, function, b, _distinct, _unit, _second, own), figure in zip(figures, expected[key]):
                if figure is UNKNOWN:
                    CHECKED["not made: a total of cells it does not read"] += 1
                if figure is not UNKNOWN and not _shows(row[at], figure):
                    broken.append(f"{name}: {headers[at][1]} reads {row[at]} where {read_name!r} gives {figure}")
                elif own is None and isinstance(figure, str) and _TIMED_DAY.fullmatch(str(row[at]).strip()):     # the first or the last by its time
                    moments = [_moment(cell) for member in groups[key] if isinstance(cell := _told(member[b]), str)]
                    if any(time is None for _day, time in moments):
                        CHECKED["not made: a first or a last time the sheet it reads does not show"] += 1
                    elif _moment(row[at]) != (min if function == "MIN" else max)(moments):
                        broken.append(f"{name}: {headers[at][1]} reads {row[at]}, not the {'first' if function == 'MIN' else 'last'} of {read_name!r}")
    return broken


def _ordered(view, sheet, read, grouped=False, grouped_from=None) -> list[str]:
    """What an ordering breaks of its order recomputed from the sheet it reads (the Accuracy review's second round,
    2026-12-15: a top results sheet showing Ed's 11, the lowest, under "the highest", and a breakdown's sorted sheet
    reversed, passed every rule). The record states the order in the sheet's own headers (engine/deterministic/
    service.py _orders): each term a column it ranks by and its direction, or the line's own order (a tie's line; a
    group's first line on the sheet the grouping reads, ``grouped_from``). Its lines follow the order, line after line;
    a top results sheet keeps exactly the lines the order puts first, its limit and offset, every line tied on the
    terms whose ties it keeps. A check whose order or lines the sheets do not hold is counted not made."""
    name, order = view.get("name"), view.get("order")
    headers, rows, lines = sheet
    read_name, (read_headers, read_rows, read_lines) = read
    if not order:
        CHECKED["not made: an ordering the record does not state"] += 1
        return []
    there = _by_head(read_headers)
    # each column it ranks by, on the sheet it reads or worked out from that sheet's columns ("abs(Score)")
    reads = {str(term["by"]): _works(str(term["by"]), tuple(head for _chip, head in read_headers)) for term in order if term.get("by") is not None}
    unshown = [at for at, term in enumerate(order)
               if term.get("by") is None and not term.get("line") or term.get("by") is not None and reads[str(term["by"])] is None]
    if unshown and (not unshown[0] or int(view.get("ties") or 0) > unshown[0]):
        CHECKED["not made: an ordering by a column no sheet shows"] += 1
        UNORDERED.append(f"{name}: {', '.join(str(order[at].get('by')) for at in unshown)}")
        return []
    if unshown:     # what breaks a tie, the place of one of the upload's columns: held to the terms before it
        order = order[:unshown[0]]
    first_line = None
    if any(term.get("line") for term in order) and grouped and grouped_from is None:
        CHECKED["not made: a group's first line on a sheet not shown"] += 1
        return []
    if any(term.get("line") for term in order) and grouped:
        below_headers, below_rows, below_lines = grouped_from
        below = _by_head(below_headers)
        keys = []     # (its column on the grouped sheet, on the sheet below, the date part it groups that column by)
        for at, (_chip, head) in enumerate(read_headers):
            keyed = _key_part(head, below)
            if head in below and not _AGGREGATE.fullmatch(head):
                keys.append((at, below[head], None))
            elif keyed is not None:
                keys.append((at, *keyed))
        if below_lines > len(below_rows) or not keys:
            CHECKED["not made: a group's first line past 50 lines"] += 1
            return []
        labels = {a: {str(row[a]) for row in read_rows} for a, _b, part in keys if part is not None}
        firsts: dict[tuple, int] = {}
        grouped_rows, below_rows = _at_their_times(read_rows, below_rows, [(a, b) for a, b, part in keys if part is None])     # a list of moments stands in the order of each one's first line
        shown = [{_key(row[a]) for row in grouped_rows} - {None} for a, _, _ in keys]
        spelled = [_as_written(there, {_key(row[b]) for row in below_rows if b < len(row)} - there - {None}) if part is None else {} for there, (_, b, part) in zip(shown, keys)]     # "7/9/2021" below, 2021-07-09 on the grouping's sheet
        for at, row in enumerate(below_rows):
            cells = [row[b] if b < len(row) else None for _, b, _ in keys]
            firsts.setdefault(tuple(as_shown.get(_key(cell), _key(cell)) if part is None else _date_part(part, cell, labels[a]) for cell, (a, _, part), as_shown in zip(cells, keys, spelled)), at)
        if any(UNKNOWN in key for key in firsts):     # a month of days it does not read
            CHECKED["not made: a group's first line it cannot tell"] += 1
            return []
        first_line = [firsts.get(tuple(_key(row[a]) if part is None else _cell(row[a]) for a, _, part in keys)) for row in grouped_rows]

    def ranked(term, row):
        """What a term ranks a line by: a cell, a day of the week by its place in the week, as its ordering reads it, a month of any year by its place in the year, a
        length by its seconds ("2:00" before "11:41"), a day by the time after it too where the record says it orders by
        moments ("timed"): the first of three trips of one day, and the day itself alone where the trips stand by it."""
        value, part = reads[str(term["by"])](row), _DATE_PART.fullmatch(term["by"])
        if isinstance(value, _Unread):
            return UNKNOWN
        if not isinstance(value, str):
            return value
        if _CLOCK.fullmatch(value):
            return _time(value)
        moment = _moment(value)
        if moment is not None and term.get("timed"):
            return moment if moment[1] is not None else UNKNOWN
        if part and part.group("part") == "calendar month":
            return _MONTH_AT.get(value.casefold()[:3], UNKNOWN)
        return _DAYS.index(value) if part and part.group("part") == "day of the week" and value in _DAYS else moment[0] if moment else value

    def key(at):
        row = read_rows[at]
        return [(first_line[at] if first_line is not None else at) if term.get("line") else ranked(term, row) for term in order]

    def compare(a, b, terms):
        for term, x, y in zip(terms, a, b):
            if UNKNOWN in (x, y):      # two cells it does not read, or a time a sheet does not show
                raise TypeError
            if x == y:
                continue
            if x is None or y is None:
                return 1 if x is None else -1      # NULLS LAST, either way
            if type(x) is not type(y):
                raise TypeError
            return (1 if x > y else -1) * (-1 if term.get("descending") else 1)
        return 0

    pairs = [(at, there[head]) for at, (_chip, head) in enumerate(headers) if head in there]
    if not pairs and rows:
        # its lines show none of the columns of the sheet it reads (each top line's place alone, the census of the
        # program forms' sheets, 2026-12-16): no line of that sheet can be told for one it keeps
        CHECKED["not made: an ordering that shows none of the columns it reads"] += 1
        return []
    where: dict[tuple, list[int]] = {}
    mine, theirs = _both(rows, read_rows, pairs)
    for at, line in enumerate(theirs):
        where.setdefault(line, []).append(at)
    matched = [where[line].pop(0) for line in mine if where.get(line)]
    broken = []
    try:
        keys = {at: key(at) for at in set(matched)}
        CHECKED["ordering, line after line"] += 1
        for before, after in zip(matched, matched[1:]):
            if compare(keys[before], keys[after], order) > 0:
                broken.append(f"{name}: {read_rows[after]} follows {read_rows[before]}, against its order")
                break
        if view.get("op") != "topn" or view.get("limit") is None:
            return broken
        if read_lines > len(read_rows):
            CHECKED["not made: a top results sheet over more than 50 lines"] += 1
            return broken
        CHECKED["top results recomputed"] += 1
        everyone = {at: key(at) for at in range(len(read_rows))}
        limit, offset, ties, within = int(view["limit"]), int(view.get("offset") or 0), int(view.get("ties") or 0), int(view.get("within") or 0)
        ranking = order[:ties] if ties else order
        together = lambda at: tuple(everyone[at][:within])     # noqa: E731  # a limit inside groups: each line is ranked among its group's own

        def better(at, terms):
            return sum(1 for other in everyone if other != at and together(other) == together(at) and compare(everyone[other][:len(terms)], everyone[at][:len(terms)], terms) < 0)

        if ties and offset:     # places, each of the lines alike in what ranks them, among its group's own
            places = {at: len({tuple(repr(cell) for cell in everyone[other][:ties]) for other in everyone if together(other) == together(at) and compare(everyone[other][:ties], everyone[at][:ties], ranking) < 0}) for at in everyone}
            expected = [at for at in everyone if offset <= places[at] < offset + limit]
        elif ties:
            expected = [at for at in everyone if better(at, ranking) < limit]
        else:
            expected = None
            kept = sum(min(limit, max(0, held - offset)) for held in Counter(map(together, everyone)).values())
            if len(matched) != kept:
                broken.append(f"{name}: keeps {len(matched)} lines where its order keeps {kept}")
            for at in matched:
                level = sum(1 for other in everyone if other != at and together(other) == together(at) and compare(everyone[other], everyone[at], order) <= 0)
                if better(at, order) >= offset + limit or level < offset:
                    broken.append(f"{name}: keeps {read_rows[at]}, which its order does not put among lines {offset + 1} to {offset + limit}")
                    break
        if expected is not None and Counter(mine) != Counter(first := [theirs[at] for at in expected]):
            broken.append(f"{name}: not the lines its order puts first ({limit}, ties kept): {_first_difference(mine, first)}")
    except TypeError:
        CHECKED["not made: an ordering over text and figures together, or by times no sheet shows"] += 1
    return broken


def _looked_up(view, sheet, uploads, truth) -> list[str]:
    """What a lookup or rates sheet breaks of the knowledgebase: each rate the rate of its line's code on its day to the
    target, each reached cell the one its source cell's entity holds (``truth``, the request's own database), one
    reached value for each source cell, and each column badged by its source: a column the upload holds as the upload's,
    every other as the reference's."""
    name = view.get("name")
    headers, rows, _lines = sheet
    provenance = view.get("column_provenance") or []
    broken = []
    if view.get("op") not in _STEP_RANK:
        return broken
    for at, ((chip, head), badge) in enumerate(zip(headers, provenance)):
        # the upload a badge names: a column headed by its name alone (a check's one cell, "Score") has no chip, and
        # the workspace reads the badge's table (web/public/lib/workbook.js splitCol)
        upload = str(badge.get("table") or chip) if isinstance(badge, dict) else chip
        if isinstance(badge, dict) and badge.get("through"):     # a side of a table a key reaches twice, by its key
            head = head.removesuffix(f" ({badge['through']})")
        if isinstance(badge, dict) and badge.get("kind") == "input" and head not in uploads.get(upload, ()):
            broken.append(f"{name}: {head!r} is badged as the upload {upload!r}'s, which holds no such column")
        if " → " in head and head not in uploads.get(chip, ()) and not (isinstance(badge, dict) and badge.get("kind") in ("reference", "derived")):
            broken.append(f"{name}: {head!r} is reached, and not badged by its source")
    if view.get("op") != "world_join":
        return broken
    by_head = {header: at for at, header in reversed(list(enumerate(headers)))}
    rate_step = _RATE_STEP.fullmatch(view.get("label") or "")
    for at, ((chip, head), badge) in enumerate(zip(headers, provenance)):
        if not isinstance(badge, dict) or badge.get("kind") != "reference":
            continue
        if rate_step and head.endswith(" rate") and badge.get("source") == "European Central Bank":
            code_at = next((i for i, (_c, h) in enumerate(headers) if h == rate_step.group("code")), None)
            day_at = by_head.get((chip, head + " date"))
            if code_at is None or day_at is None or truth is None:
                CHECKED["not made: a rate whose code, day or database is not at hand"] += 1
                continue
            CHECKED["rates against the knowledgebase"] += 1
            for row in rows:
                if _cell(row[at]) is None:
                    continue
                held = truth.rate(row[code_at], row[day_at], rate_step.group("target"))
                if held is UNKNOWN or held is None or _number(row[at]) != held:
                    if held is UNKNOWN:
                        broken.append(f"{name}: {row[code_at]} on {row[day_at]} reads {row[at]}, a rate the knowledgebase does not hold")
                    else:
                        broken.append(f"{name}: {row[code_at]} on {row[day_at]} reads {row[at]} where the knowledgebase holds {held}")
                    break
            continue
        if " → " not in head or badge.get("source") == "European Central Bank":
            continue
        source, *path = head.split(" → ")
        source_at = by_head.get((chip, source))
        if source_at is None:
            continue
        CHECKED["reached cells one value each"] += 1
        values: dict = {}
        for row in rows:
            values.setdefault(_cell(row[source_at]), set()).add(_cell(row[at]))
        split = [(cell, sorted(map(str, held))) for cell, held in values.items() if len(held) > 1]
        if split:
            broken.append(f"{name}: {split[0][0]!r} reaches {split[0][1]} on different lines")
        if truth is None:
            continue
        for cell, held in values.items():
            expected = truth.reached(chip, source, path, cell)
            if expected is UNKNOWN:
                CHECKED["not made: a reached cell the database does not say"] += 1
                continue
            CHECKED["reached cells against the database"] += 1
            if next(iter(held)) != _cell(expected):
                broken.append(f"{name}: {cell!r} reaches {next(iter(held))!r} where the knowledgebase holds {expected!r}")
                break
    return broken


def _reads_out(badge) -> bool:
    """Whether a badge says its column is read out of other columns' cells (engine/tables.py StoreNames.provenance)."""
    return isinstance(badge, dict) and badge.get("kind") == "derived" and str(badge.get("operation") or "").startswith("read from ")


def _time_between(starts, ends, whole) -> list:
    """The seconds from what one column writes on each line to what another does: of two days each with its time, none where the
    end comes before; of two times of day on to the next such time, by a clock of twelve hours where no line writes 13:00 or
    0:00, which only every line of the sheet (``whole``) says. None where either writes no time."""
    texts = [[str(cell or "").strip() for cell in column] for column in (starts, ends)]
    clocks = [[_time(text) * (60 if re.fullmatch(r"\d+:\d+", text) else 1) if _CLOCK.fullmatch(text) else None for text in column] for column in texts]
    told = [seconds for column in clocks for seconds in column if seconds is not None]
    twelve = bool(told) and 3600 <= min(told) and max(told) < 13 * 3600
    out = []
    for first, last, start, end in zip(*texts, *clocks):
        (began, since), (ended, until) = (_moment(text) or (None, None) for text in (first, last))
        if None not in (since, until):
            seconds = (date.fromisoformat(ended) - date.fromisoformat(began)).days * 86400 + until - since
            out.append(seconds if seconds >= 0 else None)
        elif None in (start, end):
            out.append(None)
        else:
            out.append(end - start if end >= start else UNKNOWN if twelve and not whole else end - start + (43200 if twelve else 86400))
    return out


# the signs money is written by, and the ISO 4217 codes each may stand for: one, or that of one of several countries
_SIGNS = {"€": "EUR", "£": "GBP", "₹": "INR", "₩": "KRW", "₺": "TRY", "₽": "RUB", "₴": "UAH", "₪": "ILS", "₫": "VND", "฿": "THB", "₱": "PHP", "₦": "NGN", "zł": "PLN", "R$": "BRL",
          "¥": "JPY CNY", "kr": "SEK NOK DKK ISK", "$": "USD CAD AUD NZD SGD HKD TWD MXN"}
_SIGN = re.compile(r"R\$|(?<![^\W\d_])(?:zł|kr)(?![^\W\d_])|[$€£₹₩₺₽₴₪₫฿₱₦¥]")


def _currency_said(text, heads=False) -> tuple[str, ...]:
    """The currencies a cell, or a header (``heads``), may say its amount is in, by the ISO 4217 code or the sign it writes ("€1,200",
    "950 kr", "Fee (USD)"); none where it writes neither. A header's code is in capitals: "All sales" is in no Albanian lek."""
    from engine.sheet.values import CURRENCY_CODES
    codes = tuple(word.upper() for word in re.findall(r"[^\W\d_]+", str(text)) if word.casefold() in CURRENCY_CODES and (word.isupper() or not heads))
    sign = _SIGN.search(str(text))
    return codes or (tuple(_SIGNS[sign.group()].split()) if sign else ())


def _as_shown(table):
    """An upload with each number as its cell's format shows it, which its digits leave out ("$85" of an 85 shown as "$85.00";
    engine/tables.py table_grid "besideNumbers"); itself where the formats show nothing beside a number."""
    grid = table.get("grid") or {}
    if not grid.get("besideNumbers"):
        return table
    filled = [at for at, row in enumerate(grid["rows"]) if any(str(cell).strip() for cell in row if cell is not None)]
    line_of = {at: line for line, at in enumerate(filled[-len(table["rows"]):])}     # {a row of the grid, its blank ones counted: the table's line}
    rows = [list(row) for row in table["rows"]]
    for column, before, after, runs in grid["besideNumbers"]:
        for row in (rows[line_of[at]] for first, run in runs for at in range(first, first + run) if at in line_of):
            row[column] = f"{before}{row[column]}{after}"
    return {**table, "rows": rows}


def _as_uploaded(view, sheet, at, uploads) -> list[list]:
    """What the uploads (``uploads``, each as a sheet of its own) write in the column at a place of a sheet: for each of its lines,
    the cells there of the lines of its own upload that say what it says in every column of that upload the sheet shows, one cell but
    where lines are alike. A line of several sheets read together is the line of the one it names (_stack)."""
    (headers, rows, _lines), (tab, _together) = sheet, _stack(view)
    chip, by_upload, out = headers[at][0], defaultdict(list), [[] for _row in rows]
    for line, row in enumerate(rows):
        by_upload[chip if chip in uploads or tab is None else str(row[tab])].append(line)
    for upload, lines in by_upload.items():
        own_headers, own_rows, _held = uploads.get(upload) or ([], [], 0)
        there = {_masked(head): place for place, (_chip, head) in reversed(list(enumerate(own_headers)))}
        there |= {_folded(head): place for place, (_chip, head) in reversed(list(enumerate(own_headers)))}
        pairs = [(place, there.get(_folded(head), there.get(_masked(head)))) for place, (of, head) in enumerate(headers) if of == chip and _masked(head) in there]
        if at not in dict(pairs):
            continue
        shown, written = _both([rows[line] for line in lines], own_rows, pairs)
        cells = defaultdict(list)
        for read, row in zip(written, own_rows):
            cells[read].append(row[dict(pairs)[at]])
        for line, read in zip(lines, shown):
            out[line] = cells.get(read, [])
    return out


def _in_their_currencies(view, sheet, at, amount, uploads) -> list[str]:
    """What a sheet breaks of a column that says which currency each line's amount is in (engine/sheet/currencies.py): the one the
    amount's own cell writes in its upload (_as_uploaded), or, of a number alone, its header, and "not stated" where neither writes one;
    and one sign stands for one currency on every line. Of two tabs, one in euros and one in dollars, each with an amount of 100,
    the euro line does not show dollars because the other tab holds a 100 of them."""
    from engine.sheet.currencies import UNSAID
    (headers, rows, _lines), stands = sheet, {}
    for row, cells in zip(rows, _as_uploaded(view, sheet, amount, uploads)):
        shown = str("" if row[at] is None else row[at]).strip()
        if _cell(row[amount]) is None:
            continue
        for cell in cells:
            text = cell if _currency_said(cell) else headers[amount][1]
            said, sign = _currency_said(text, heads=text is not cell), _SIGN.search(str(text))
            if shown == UNSAID if not said else shown in said and (sign is None or stands.setdefault(sign.group(), shown) == shown):
                break
            if not said and shown and shown in str(cell):     # a mark read to stand for no currency, which keeps its own words
                break
        else:
            return [f"{view.get('name')}: {headers[at][1]!r} reads {row[at]!r} where {headers[amount][1]} reads {row[amount]!r}, written {', '.join(map(repr, cells)) or 'on no line of its upload'}"]
    return []


def _read_out(view, sheet, said, uploads, carried=()) -> list[str]:
    """What a sheet breaks of the columns it reads out of others' cells: the figure "60" of "45 kW (60 hp)", a person's first
    and last name as one, what a footnote says of a cell, the time from one to another ("Ended − Started", _time_between), the one
    amount of a line that stands in one of several columns ("read from Debit or Credit"). The cells
    each is read from stand on the sheet, and each of its own is a figure or the words its line's cells there write, both names
    of a person whole, the one of a line's cells that is more or less than 0, or, of a noted cell, words the uploads say
    (``said``: every text of them). An amount's currency is what its
    own cell writes in the upload (``uploads``, _in_their_currencies), which the sheet shows as the figure alone. A column of
    ``carried``, the headers of the sheet it reads, was read out there. Until 2026-12-25 the
    hp of an engine was "looked up" in the European Central Bank's rates by its sheet, and until the day after each right length was
    refused, as no words of the two moments it lies between."""
    from engine.sheet.currencies import UNSAID
    from engine.sheet.values import CURRENCY_CODES
    name, (headers, rows, lines) = view.get("name"), sheet
    broken = []
    for at, badge in enumerate(view.get("column_provenance") or []):
        if at >= len(headers) or not _reads_out(badge) or headers[at] in carried:
            continue
        head, sources = headers[at][1], list(badge.get("inputs") or ())
        places = [next((i for i, (_chip, other) in enumerate(headers) if other == source and i != at), None) for source in sources]
        if not sources or None in places:
            broken.append(f"{name}: {head!r} is read from {sources}, which the sheet does not show")
            continue
        noted = str(badge["operation"]).endswith(" and the sheet's notes")
        CHECKED["cells read out of others"] += 1
        if any(str(row[at]) == UNSAID or str(row[at]).isupper() and str(row[at]).casefold() in CURRENCY_CODES for row in rows):
            broken += [one for place in places for one in _in_their_currencies(view, sheet, at, place, uploads)]
            continue
        if len(sources) == 2 and head == " − ".join(sources):
            for row, length in zip(rows, _time_between([row[places[1]] for row in rows], [row[places[0]] for row in rows], lines <= len(rows))):
                text = str(row[at] or "").strip()
                if length is not UNKNOWN and length != (_time(text) * (60 if text.count(":") == 1 else 1) if _CLOCK.fullmatch(text) else text or None):
                    broken.append(f"{name}: {head!r} reads {row[at]!r} from {row[places[1]]!r} to {row[places[0]]!r}")
                    break
            continue
        if len(sources) > 1 and badge["operation"] == "read from " + " or ".join(sources):
            for row in rows:
                read = _quantity(row[at])
                held = [amount for amount in (_quantity(row[i]) for i in places) if isinstance(amount, Decimal) or amount and amount == read]     # words are no amount ("-", "none"), but for one typed with its unit ("40 kg")
                own = [amount for amount in held if amount] or held[:1]
                if read != (own[0] if len(own) == 1 else None):
                    broken.append(f"{name}: {head!r} reads {row[at]!r} where {' and '.join(sources)} read {[row[i] for i in places]}")
                    break
            continue
        for row in rows:
            if row[at] in (None, ""):
                continue
            shown = " ".join(str(row[at]).split()).casefold()
            cells = " ".join(" ".join(str(row[i]).split()) for i in places if row[i] is not None).casefold()
            figure = _quantity(row[at])
            if noted:
                right = bool(cells) and shown in said
            elif len(sources) > 1:
                right = shown == cells
            elif isinstance(figure, Decimal):     # a figure among the cell's, a percent or an amount in millions by its digits
                held = [Decimal(text.replace(",", "")) for text in re.findall(r"\d[\d,]*(?:\.\d+)?|\.\d+", cells)]
                right = any(abs(figure) == one.scaleb(power) for one in held for power in (-2, 0, 3, 6, 9, 12))
            else:
                right = shown in cells
            if not right:
                broken.append(f"{name}: {head!r} reads {row[at]!r} where {' and '.join(sources)} reads {cells!r}")
                break
    return broken


def _written_day(cell) -> date | int | None:
    """The day a cell writes, or the year alone (a number); None where it writes neither."""
    text = str("" if cell is None else cell).strip()
    try:
        return date.fromisoformat(text[:10]) if re.match(r"\d{4}-\d\d-\d\d", text) else int(re.sub(r"\.0$", "", text)) if re.fullmatch(r"\d{4}(?:\.0)?", text) else None
    except ValueError:
        return None


_ROLLED = re.compile(r'the (?:number of|total of (?P<figure>.+?) over) the rows of "(?P<tab>.+?)" whose (?P<key>.+?) (?:is its own|(?P<falls>falls in it))(?:, of those where (?P<where>.+))?')
_KEPT = re.compile(r'(?P<column>.+?) is (?P<other>other than )?"(?P<value>[^"]*)"')


_PERIOD_OF = {"day": lambda day: day.isoformat(), "week": lambda day: (day - timedelta(days=day.weekday())).isoformat(), "month": lambda day: day.isoformat()[:7],
              "quarter": lambda day: f"{day.year}-q{(day.month + 2) // 3}", "year": lambda day: str(day.year)}


def _in_periods(cells, header) -> list[str | None]:
    """The period, of the kind ``header`` names, the day each cell of an upload's column falls in, as a sheet's own column
    of them writes it; None of a cell with no day. A day is written as 2026-03-20, or in figures with its year last: the
    month first, unless a cell of the column can only be read with the day first."""
    figures = [re.match(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)", str("" if cell is None else cell).strip()) for cell in cells]
    day_first = any(held and int(held[1]) > 12 for held in figures)
    written = [cell if held is None else f"{held[3]}-{int(held[2 if day_first else 1]):02d}-{int(held[1 if day_first else 2]):02d}" for cell, held in zip(cells, figures)]
    return [_PERIOD_OF[_spoken(header)](day) if isinstance(day, date) and _spoken(header) in _PERIOD_OF else None for day in map(_written_day, written)]


def _gathered_out(view, sheet, tables) -> list[str]:
    """What a sheet breaks that gathers several tabs, a line for each thing they name or for each month or other period the
    days of their rows fall in (engine/program/rolled.py gathered): its one column is headed by what its label says each line
    is and badged as gathered from those tabs; no line stands twice; each is of a row of one of them; and in each tab some
    column's every row stands on one, in the first the column so headed where the lines are things."""
    name, (headers, rows, lines) = view.get("name"), sheet
    said = re.fullmatch(f"each (?P<by>.+) in {re.escape(' and '.join(table['name'] for table in tables))} a line", view.get("label") or "")
    heads, badges = [head for _chip, head in headers], view.get("column_provenance") or []
    if said is None or len(heads) != 1 or _spoken(heads[0]) != _spoken(said["by"]):
        return [f"{name}: {view.get('label')!r} is no way of gathering {[table['name'] for table in tables]}, or its one column is not of it: {heads}"]
    if [(badge.get("kind"), badge.get("operation"), list(badge.get("inputs") or [])) for badge in badges] != [("derived", "gathered", [table["name"] for table in tables])]:
        return [f"{name}: {heads[0]!r} is not badged as gathered from {[table['name'] for table in tables]}"]
    CHECKED["sheets gathered from several tabs against their rows"] += 1
    shown, whole = [_spoken(row[0]) for row in rows], lines <= len(rows)
    broken = [f"{name}: {text!r} stands on two lines" for text, times in Counter(shown).items() if times > 1 or not text]
    periods, reached = _spoken(heads[0]) in _PERIOD_OF and all(_spoken(heads[0]) != _spoken(column) for column in tables[0]["columns"]), set()
    for at, table in enumerate(tables):
        columns = [_in_periods(cells, heads[0]) if periods else [_spoken(cell) for cell in cells] for cells in zip(*table["rows"])]
        held = [{text for text in cells if text} for column, cells in zip(table["columns"], columns) if periods or at or _spoken(column) == _spoken(heads[0])]
        stand = [texts for texts in held if texts and (texts <= set(shown) or not whole and texts & set(shown))]
        if not stand:
            broken.append(f"{name}: leaves out what the rows of {table['name']!r} are of")
        reached |= set().union(*stand)
    return broken + [f"{name}: no row of {[table['name'] for table in tables]} is of {text!r}" for text in shown if text not in reached][:1]


def _rolled_out(view, sheet, uploads, beside, carried=()) -> list[str]:
    """What a sheet breaks of the columns it works out for each of its lines from the rows of another tab that name it, or
    whose days fall in the month or other period it is, as their badges say them: how many they are, or what a figure of
    theirs, one column or one times another, adds up to, of all of them or of those a column's one value keeps. Each is
    added up anew off the upload that holds those rows, or, where no cell of it holds the figure (an amount in the currency
    the question wants), off the sheet that shows it beside every one of them. The sheet names the one or the other after
    the sheet whose lines it shows: ``beside``, {each it so names: (the uploads whose lines stand there, its sheet)}. A line
    none of them names has 0. A condition of another sort is counted, not worked out. A column of ``carried``, the headers
    of the sheet it reads, was worked out there, and is held to its lines with every other."""
    name, (headers, rows, _lines) = view.get("name"), sheet
    broken = []
    for at, badge in enumerate(view.get("column_provenance") or []):
        said = _ROLLED.fullmatch(str(badge.get("operation") or "")) if at < len(headers) and isinstance(badge, dict) and badge.get("kind") == "derived" else None
        if said is None or headers[at] in carried:
            continue
        head, source, kept = headers[at][1], uploads.get(said["tab"]), _KEPT.fullmatch(said["where"] or "")
        named = next((i for i, (_chip, other) in enumerate(headers) if [other] == list(badge.get("inputs") or [])), None)
        figures = (said["figure"] or "").split(" times ") if said["figure"] else []
        read = [said["key"], *figures, *([kept["column"]] if kept else [])]
        of = [(one, there) for one, (stand, there) in beside.items() if said["tab"] in stand]
        if source is not None and not of:
            broken.append(f"{name}: {head!r} is of the rows of {said['tab']!r}, and the sheet names neither them nor a sheet of them: {view.get('inputs')}")
            continue
        if source is not None and of[0][0] != said["tab"] and of[0][1][2] == len(of[0][1][1]) == len(source["rows"]):     # every line of it, each beside what is added up
            source = {"columns": [other for _chip, other in of[0][1][0]], "rows": of[0][1][1]}
        if source is None or named is None or any(column not in source["columns"] for column in read):
            broken.append(f"{name}: {head!r} is added up from {[said['tab'], *read]}, which nobody sent, or the sheet shows no {badge.get('inputs')}")
            continue
        if said["where"] and kept is None:
            CHECKED["totals of another tab under other conditions, not worked out"] += 1
            continue
        CHECKED["totals of another tab worked out from its rows"] += 1
        text = lambda cell: " ".join(str(cell if cell is not None else "").split()).casefold()     # noqa: E731
        place = [source["columns"].index(column) for column in read]
        totals: dict[str, Decimal] = {}
        keys = [row[place[0]] for row in source["rows"]]
        for own, row in zip(_in_periods(keys, headers[named][1]) if said["falls"] else map(text, keys), source["rows"]):
            if kept and (text(row[place[-1]]) == text(kept["value"])) == bool(kept["other"]):
                continue
            held = [_number(str(row[position]).lstrip("$€£")) for position in place[1:1 + len(figures)]]
            if None not in held:
                totals[own] = totals.get(own, Decimal(0)) + math.prod(held, start=Decimal(1))
        for row in rows:
            right, figure = totals.get(text(row[named]), Decimal(0)), _number(row[at])
            if row[named] not in (None, "") and (figure is None or abs(figure - right) > Decimal("0.000001")):
                broken.append(f"{name}: {head!r} of {row[named]!r} is {row[at]!r}, and its rows of {said['tab']!r} come to {right}")
                break
    return broken


# a day as an upload may write it ("9/8/1991" either way round, "Sep 8, 1991", "November 09 2021"), which every sheet
# prints as an ISO day; its marks between the parts read as dashes
_DAY_FORMS = ("%Y-%m-%d", "%m-%d-%Y", "%d-%m-%Y", "%m-%d-%y", "%d-%m-%y", "%B-%d-%Y", "%b-%d-%Y", "%d-%B-%Y", "%d-%b-%Y", "%d-%b-%y", "%b-%d-%y")
_MONTH_FORMS = ("%b-%Y", "%B-%Y", "%m-%Y")     # a month alone, which its sheets rank by its first day: "Mar 2025", "3/2025"
_MONTH_NAMED = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DAYISH = re.compile(rf".*(?:{_MONTH_NAMED},?[- ]'?\d|\d(?:st|nd|rd|th)?[- ]{_MONTH_NAMED}).*|\d{{1,2}}/\d{{1,2}}\W*")     # a day or a month a cell writes in some way: "March 4", "4-Mar", "Mar 2025", "3/4"
_DAY = re.compile(r"\d{1,4}([-/])\d{1,2}\1\d{2,4}|[a-z]{3,9} \d{1,2},? \d{4}|\d{1,2}([- ])[a-z]{3,9}\2\d{2,4}")
_MONEY = "[" + "".join(re.escape(chr(code)) for code in range(0x10000) if unicodedata.category(chr(code)) == "Sc") + "]"     # any sign of money
_PRICED = rf"(?:(?:[a-z]{{1,3}} ?)?{_MONEY})"          # one before a figure, up to three letters before it saying whose, casefolded: "US$57,500.00", "₹1,200"
_QUANTITY = re.compile(rf"(?P<open>\(?)(?P<sign>[-+]?){_PRICED}? ?(?P<after>[-+]?)(?P<digits>\d[\d,]*(?:\.\d*)?|\.\d+)(?:e(?P<power>[-+]?\d+))? ?(?:(?P<percent>%)|{_MONEY})?(?P<last>-?)(?P<close>\)?)")
_LETTERED = re.compile(rf"(?P<number>{_PRICED}?[^a-z]*\d) ?[^\W\d_]+\.?(?: ?{_MONEY})?(?: ?\([^()]*\))?")     # a number with letters after it, casefolded: "€110.5M", "$1.2 billion", "18th (q)"
_LEADING = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")     # the number a cell begins with: "3,240 (4,200)", "60.76 m"
_HEADING = re.compile(r"Heading \d+")                 # a column of the headings the lines stand under, a level each
_LETTER = re.compile(r"(Column )?[A-Z]{1,2}")         # the letter a column with no header is called by
_STEPPED = re.compile(r"(?P<figure>.+): change from the (?P<before>.+) before")
_STEP_HEADING = re.compile(r"Column heading(?: [1-9]\d*)?")     # a column of the headings over the figures that name steps in time, a level each
_UNDER = re.compile(r"(?P<name>(?P<over>.+): heading|Column heading|Year)(?: (?P<nth>[1-9]\d*))?")     # a column of the words over each cell of a sheet laid out by its cells, a level each


def _spoken(cell) -> str:
    """A cell's words, as a header or a line's name is told by them: 2010.0 is "2010"."""
    return " ".join(re.sub(r"^(\d+)\.0$", r"\1", word) for word in str("" if cell is None else cell).split()).casefold()


@lru_cache(maxsize=1 << 16)
def _quantity(cell):
    """The figure a cell writes, however it writes it ("$1,200", "US$1,200" and "1,200 €" are 1200, "21.9%" is 0.219,
    "(5)", "–5" and "5-" are -5), its words where it writes none, None for a blank."""
    words = re.sub("[−–]", "-", _spoken(cell))
    match = _QUANTITY.fullmatch(words)
    if match is None or bool(match["open"]) != bool(match["close"]):
        return words or None
    number = Decimal(match["digits"].replace(",", "")).scaleb(int(match["power"] or 0) - (2 if match["percent"] else 0))
    return -number if match["open"] or "-" in (match["sign"], match["after"], match["last"]) else number


@lru_cache(maxsize=1 << 16)
def _spellings(cell) -> frozenset[str]:
    """The words a cell is found by: its own; those without the dots that lead to or from them ("..Rape", "total ....");
    a figure's plain number ("$0" by "0"); each day a date may write ("11/9/2021"), as its ISO day."""
    words, figure, found = _spoken(cell), _quantity(cell), set()
    timed = _TIMED_DAY.fullmatch(words.upper())
    day = timed["day"] if timed else words
    for form in _DAY_FORMS if _DAY.fullmatch(day) else ():
        try:
            found.add(datetime.strptime(re.sub("[,/ ]+", "-", day), form).date().isoformat())
        except ValueError:
            continue
    return frozenset({words, words.strip(".… "), *found, *((f"{figure.normalize():f}",) if isinstance(figure, Decimal) else ())} - {""})


@lru_cache(maxsize=1 << 16)
def _figures(cell) -> tuple[Decimal, ...]:
    """The figures a cell may write: its own (_quantity), its thousands apart by spaces ("627 848"), its decimals after a
    comma ("4,02"), and of a number with letters after it that number and a thousand, a million, a billion and a trillion
    times it ("€110.5M", "1.88m"). Which of them the letters say the cell does not tell: the workbook's loading asks
    (engine/program/closed.py suffix_records)."""
    words = re.sub(r"(?<=\d) (?=\d{3}(?!\d))", "", _spoken(cell))
    lettered = _LETTERED.fullmatch(words)
    number = _quantity(re.sub(r"(?<=\d),(?=(\d{1,2}|\d{4,})(?!\d)[^,.]*$)", ".", lettered["number"] if lettered else words))
    return tuple(number.scaleb(power) for power in ((0, 3, 6, 9, 12) if lettered else (0,))) if isinstance(number, Decimal) else ()


_UNIT_AFTER = re.compile(r"(?P<number>.*\d)(?:\. ?| ?(?P<unit>[^\W\d_]+\.?))")     # "45 kg", "1st", and "1." of a place
_TIME_AFTER = re.compile(r"(?P<day>.*[^\s,]),? (?P<time>\d{1,2}(?::\d{2}){1,2}(?: ?[ap]\.?m\.?)?)")     # "3/4/2025 9:15 am"
_MULTIPLES = {"k", "m", "b", "t", "bn", "mn", "tn", "mm", "mio", "mrd", "thousand", "million", "billion", "trillion", "lakh", "crore"}     # "850,000" beside "1.2M" is no 850,000 of its unit


def _day_written(words, form) -> str | None:
    """The ISO day a cell's words write in one form (_DAY_FORMS, _MONTH_FORMS), the time after it kept; None where they write
    none. A weekday before it, the ending of its number and the mark of a short year say no more: "tue, sept. 4th '25"."""
    timed = _TIME_AFTER.fullmatch(words)
    plain = re.sub(r"^(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,? |(?<=\d)(?:st|nd|rd|th)\b|['’]|(?<=\bsep)t\b", "", timed["day"] if timed else words)
    try:
        day = datetime.strptime(re.sub("[,./ ]+", "-", plain).strip("-"), form).date().isoformat()
    except ValueError:
        return None
    if timed is None:
        return day
    clock = _CLOCK.fullmatch(timed["time"])
    seconds = int(_time(clock[0])) * (1 if clock[3] or clock[4] else 60)
    return f"{day} {seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def _column_read(cells) -> dict:
    """{a cell: the number, or the ISO day, it writes} of an upload's column whose cells write theirs in another way than a
    sheet's own do, all of them in one: with a sign of money or a unit, in brackets below zero, with a comma before the
    decimals, as a place ("1st"), or as a day of the calendar. Empty where they are plain, and where the column writes words;
    and each cell _Unread where they write numbers of two units ("1.2M" beside "850,000"), or days that read either way round
    or name no year, whose order no sheet says ("9/14" before "5/30" of a season). Until 2026-12-26 the contract read each
    cell alone, "$1,200.50" and "3/4/2025" as texts: it refused the right line as the highest ("9,99 €" stands after
    "1.234,50 €"), and held no total of such a column to its cells."""
    filled = list(dict.fromkeys(str(cell).strip() for cell in cells if cell is not None and str(cell).strip()))
    texts = [text for text in filled if any(map(str.isdigit, text))]
    comma = any(re.search(r"\d\.\d{3},\d", text) or "." not in text and re.search(r"\d,(?:\d{1,2}|\d{4,})\D*$", text) for text in texts)
    if not comma and all(isinstance(read := _cell(text), Decimal) or _moment(read) or _CLOCK.fullmatch(read) for text in texts):
        return {}
    words = {text: re.sub("[−–]", "-", _spoken(text)) for text in texts}
    days = {tuple(_day_written(words[text], form) for text in texts) for form in (*_DAY_FORMS, *_MONTH_FORMS)
            if all(_day_written(words[text], form) for text in texts)}
    if days or 2 * sum(bool(_DAYISH.fullmatch(held) or _DAY.fullmatch(held)) for held in words.values()) > len(texts):
        return dict(zip(texts, days.pop())) if len(days) == 1 else {text: _Unread(text) for text in texts}
    numbers, units = {}, []
    for text in texts:
        held = re.sub(r"(?<=\d) (?=\d{3}(?!\d))|(?<=[\d%)])[*†‡]+$", "", words[text])     # its thousands set apart, a note's mark after it
        held = held.replace(".", "").replace(",", ".") if comma else held
        number, after = _quantity(held), _UNIT_AFTER.fullmatch(held)
        if not isinstance(number, Decimal) and after:
            number = _quantity(after["number"])
            units.append("th" if after["unit"] in ("st", "nd", "rd", "th", None) else after["unit"].strip("."))
        if isinstance(number, Decimal):
            numbers[text] = number
    few = 2 * len(numbers) < len(filled)     # a column of words, with "1000 wool" and "100% wool" among them, writes no numbers
    figured = [text for text in texts if text not in numbers and re.match(r"\W*\d", words[text])]     # "3 of 5", "~12"; "A12" is a word
    if any(map(_CODE.fullmatch, texts)) or few and 2 * len(figured) <= len(filled):
        return {}
    alike = not few and len({*units}) < 2 and (len(units) in (0, len(numbers)) or units[0] not in _MULTIPLES)
    return {**{text: _Figure.of(number, text) for text, number in numbers.items()}, **{text: _Unread(text) for text in (figured if alike else texts)}}


def _columns_read(headers, rows) -> dict:
    """{(an upload, its column): what its cells write (_column_read)} of an upload, or of a sheet that lays one out anew."""
    return {header: _column_read([row[at] if at < len(row) else None for row in rows]) for at, header in enumerate(headers)}


def _as_read(sheet, written):
    """A sheet with each cell of an upload's column that ``written`` reads as the number or the day it writes. A column is an
    upload's by its header, or by one that tells it from another of the same name (_heads_as, "Discount (Plan)"); one that
    two uploads read apart is left as it stands."""
    headers, rows, lines = sheet
    reads = []
    for chip, head in headers:
        own = {column: read for (upload, column), read in written.items() if chip in ("", upload) and column == head}
        named = [read for (upload, column), read in written.items() if chip in ("", upload)
                 and (column == head if own else _heads_as(head, column) or head.startswith(f"{column} ("))]
        merged = {}
        for read in named:
            merged.update(read)
        reads.append(merged if all(merged[text] == value for read in named for text, value in read.items()) else {})
    if not any(reads):
        return sheet
    return headers, [[reads[at].get(str(cell).strip(), cell) if at < len(reads) and cell is not None else cell for at, cell in enumerate(row)] for row in rows], lines


def _agrees(shown, held) -> bool:
    """Whether a sheet's cell is the upload's: a figure to its eleven first digits, one of those the cell may write
    (_figures), anything else by its words, and a cell of several lines with a mark between them too ("Ann Lee; Bo Day",
    an item to a line of the upload's cell)."""
    a, b = _quantity(shown), _quantity(held)
    if isinstance(a, Decimal) and _spoken(shown) != _spoken(held) and (figures := _figures(held)):
        return any(abs(a - figure) <= abs(figure) * Decimal("1e-11") for figure in figures)
    lines = [_spoken(line) for line in str(held).splitlines() if _spoken(line)] if isinstance(held, str) else []
    return a == b or bool(_spellings(shown) & _spellings(held)) or len(lines) > 1 and re.fullmatch(r"[^\w\s]? ".join(map(re.escape, lines)), _spoken(shown)) is not None


def _placed(table) -> dict:
    """An upload's cells by the words that name their places, read apart from the engine: its rows as they lie (its grid,
    title and header lines among them, else its header and its lines); ``cells``, {words: [(row, column, the next filled
    cell's column)]}; and what _over and _rows_named have found by a name."""
    rows = (table.get("grid") or {}).get("rows")
    rows = [list(row) for row in (rows if rows is not None else [table["columns"], *table["rows"]])]
    held = {"rows": rows, "width": max(map(len, rows), default=0), "cells": {}, "over": {}, "named": {}}
    for at, row in enumerate(rows):
        filled = [column for column, cell in enumerate(row) if _spoken(cell)]
        for column, after in zip(filled, [*filled[1:], held["width"]]):
            for words in _spellings(row[column]):
                held["cells"].setdefault(words, []).append((at, column, after))
    return held


def _parts(name, held):
    """(how many words ``name`` has, [(row, column, the next filled cell's column, first word, word after)] of each cell
    of the upload that holds some of them on end)."""
    words = _spoken(name).split()
    return len(words), sorted((*place, first, last) for first in range(len(words)) for last in range(first + 1, len(words) + 1)
                              for place in held["cells"].get(" ".join(words[first:last]), ()))


def _over(name, held) -> dict[int, int]:
    """{column: the row by which the cells over it have spelled ``name``}, read from the top down, a cell standing over
    the blank ones on its right too ("Total" over "Number" and "Percent": "Total Percent")."""
    if name not in held["over"]:
        count, parts = _parts(name, held)
        spelled: dict[int, dict[int, int]] = {}
        for row, column, after, first, last in parts:
            for at in range(column, after):
                reached = spelled.setdefault(at, {0: -1})
                if first in reached and reached[first] < row:
                    reached.setdefault(last, row)
        held["over"][name] = {at: reached[count] for at, reached in spelled.items() if count in reached}
    return held["over"][name]


def _columns_named(name, held) -> dict[int, int]:
    """The columns a header names, as _over gives them: a repeated header's own letter ("Power [F]") is no word of it, and
    the letter of a column with no header ("D", "Column D") may be any."""
    name = re.sub(r"(?<=.) \[[A-Z]{1,2}\]$", "", str(name))
    letter = _LETTER.fullmatch(name)
    return _over(name, held) if letter is None or letter[1] and _over(name, held) else dict.fromkeys(range(held["width"] + 1), -1)


def _rows_named(name, held) -> list[int]:
    """The rows a name names: each that holds it as a cell, else each whose cells its words are ("Heart 2021")."""
    if name not in held["named"]:
        rows = {row for words in _spellings(name) for row, _column, _after in held["cells"].get(words, ())}
        if not rows:
            count, parts = _parts(name, held)
            spelled: dict[int, set[int]] = {}
            for row, _column, _after, first, last in sorted(parts, key=lambda part: (part[0], part[3])):
                if first in spelled.setdefault(row, {0}):
                    spelled[row].add(last)
            rows = {row for row, reached in spelled.items() if count in reached}
        held["named"][name] = sorted(rows)
    return held["named"][name]


def _rows_under(heading, headings, held, lines=(), below=False, within=None) -> set[int]:
    """The rows that stand under ``heading``: from each of its own on to the next that holds another of ``headings``, itself
    a line under this one too ("Private", a line of "Total" and a heading after it). ``lines``: rows that part nothing, a
    line's own name there ("Total" under "Male") being a heading elsewhere. ``below``: the heading is the total of the
    lines over it and stands below them. ``within``: the rows of the heading it stands under itself."""
    own = {row for row in _rows_named(heading, held) if row not in lines and (within is None or row in within)}
    others = sorted({row for name in headings if name != heading for row in _rows_named(name, held)} - own - set(lines))
    if below:
        return {row for place in own for row in range([0, *others][bisect_left(others, place)], place + 1)}
    return {row for place in own for row in range(place, 1 + [*others, len(held["rows"]) - 1][bisect_right(others, place)])}


def _rows_under_all(stands, names, held, below, placed):
    """The rows under each of a line's headings, ``stands`` ({depth: heading}), of all its sheet names at each depth
    (``names``): first with no row a line was ``placed`` on ({depth: rows}) read as another heading, then with any.
    ``below``: whether every heading stands below its lines, or {(depth, words)} of those that do."""
    for lines in (placed, {}):
        rows = set(range(len(held["rows"])))
        for depth, heading in stands.items():
            rows &= _rows_under(heading, names[depth], held, lines.get(depth, ()), below if isinstance(below, bool) else (depth, _spoken(heading)) in below, rows)
        yield rows


def _totals_below(paths, held) -> set[tuple[int, str]]:
    """The headings, each (depth, words), that stand below the lines under them, as their total does: a line of the sheet
    itself after the first of those, or on no row over it. ``paths``: each line's (headings, own name), in order."""
    first, own, out = {}, {}, set()
    for at, (headings, label) in enumerate(paths):
        for depth, heading in enumerate(headings):
            stands, lines = _rows_named(heading, held), _rows_named(label, held)
            if first.setdefault((depth, _spoken(heading)), at) == at and stands and lines and stands[0] > lines[-1]:
                out.add((depth, _spoken(heading)))
        own.setdefault((len(headings), _spoken(label)), at)
    return out | {key for key, at in own.items() if at > first.get(key, at)}


def _line_at(name, places, cells, held, taken=()):
    """((the first of the rows ``places`` that holds every one of ``cells``, the columns it holds them in), None), each
    cell (what heads it, what the sheet shows, the columns that names); or (None, what the likeliest row does not hold).
    A row ``taken`` by an earlier line is no place, and a line whose cells are all blank needs none."""
    best = None
    for row in places:
        cells_there = held["rows"][row]
        found = [next((column for column, over in columns.items() if over < row and _agrees(shown, cells_there[column] if column < len(cells_there) else None)), None)
                 for _head, shown, columns in cells]
        if None not in found:
            if (row, *found) not in taken:
                return (row, *found), None
        elif best is None or found.count(None) < best[0]:
            best = (found.count(None), row, found.index(None))
    if best is None:
        stray = next(((head, shown) for head, shown, _columns in cells if _quantity(shown) is not None), None)
        return None, stray and f"{name!r} reads {stray[1]!r} for {stray[0]!r}, a place the upload does not have"
    _missing, row, at = best
    head, shown, columns = cells[at]
    there = [held["rows"][row][column] for column, over in columns.items() if over < row and column < len(held["rows"][row])]
    return None, f"{name!r} reads {shown!r} for {head!r} where the upload holds {there[0] if there else None!r}"


def _one_column(cells, held, beside, columns=True, lines=False, headings=frozenset()) -> list[str]:
    """``cells``: (a name, first what it is called by, the columns it names, a row, the cell shown there): the cells of a
    name are one column's, and no other name's. Nothing beside them is left out: no column of figures between those the
    sheet shows, or, where it shows every one (``columns``), next to them, but one that numbers its lines (1, 2, 3), holds
    words too, or names the lines (``beside``); and where it shows every line (``lines``) no row with a figure in those
    columns, from the row over its first line, where that heads none of them, to the one under its last, but one that
    holds the name of one of the sheet's ``headings`` alone (the spenders of "$0")."""
    of: dict = {}
    for name, named, row, shown in cells:
        of.setdefault(name, (named, []))[1].append((row, shown))
    fits = {name: [column for column in named if all(_agrees(cell, _at(held, row, column)) for row, cell in shown)] for name, (named, shown) in of.items()}
    taken: dict[int, int] = {}     # each column the sheet shows, and the row by which its name was spelled over it
    for name in sorted(fits, key=lambda name: len(fits[name])):
        own = next((column for column in fits[name] if column not in taken), None)
        if own is None:
            return [f"{name[0]!r} reads cells of {'a column shown twice' if fits[name] else 'more than one column'}"]
        taken[own] = of[name][0][own]
    shown = sorted({row for _name, _named, row, _cell in cells})
    for column in range(min(taken) - 1, max(taken) + 1 + columns) if taken else ():
        there = [cell for row in shown if _spoken(cell := _at(held, row, column))] if column not in taken and column not in beside else []
        if there and all(isinstance(_quantity(cell), Decimal) for cell in there) and [_quantity(cell) for cell in there] != list(range(1, len(there) + 1)):
            return [f"the upload's column of {there[0]!r} is left out"]
    for row in range(shown[0] - 1, shown[-1] + 2) if shown and lines else ():
        if row not in shown and row not in taken.values() and any(isinstance(_quantity(_at(held, row, column)), Decimal) for column in taken):
            filled = [*filter(_spoken, held["rows"][row])]
            if len(filled) > 1 or not any(_spellings(filled[0]) & _spellings(name) for name in headings):
                return [f"the upload's line {filled[0]!r} is left out"]
    return []


def _at(held, row, column):
    """The upload's cell at a place, None past its edge."""
    line = held["rows"][row] if 0 <= row < len(held["rows"]) else ()
    return line[column] if 0 <= column < len(line) else None


def _named_in(name, row, held) -> set[int]:
    """The columns of the upload's ``row`` whose cell is ``name``: where the names of its lines stand."""
    return {column for column, cell in enumerate(held["rows"][row]) if _spellings(name) & _spellings(cell)}


def _cuts(name):
    """The ways a name parts in two at a ": ", its headings before and the rest after."""
    return [(name[:at.start()], name[at.end():]) for at in re.finditer(": ", name)]


def _line_readings(name, held, nth=1) -> list[tuple[tuple[str, ...], str, int]]:
    """The ways a header names a line of the upload, each (its headings, its own name, which line of that name it is):
    "Male: Total" is the "Total" under "Male", "Total (2)" the second "Total"."""
    out = [((), name, nth)] if _rows_named(name, held) else []
    for before, after in _cuts(name):
        if _rows_named(before, held):
            out += [((before, *headings), label, number) for headings, label, number in _line_readings(after, held, nth)]
    numbered = re.search(r" \((\d+)\)(?= |$)", name)
    return out or (_line_readings(name[:numbered.start()] + name[numbered.end():], held, int(numbered[1])) if numbered and nth == 1 else [])


def _heads_names(head, cells, held) -> bool:
    """Whether ``head`` can head the names in ``cells``: a column of the upload, "Year" over years that stood in none, or
    "Column heading" over headings of its columns."""
    return (bool(_columns_named(head, held)) or head == "Year" and all(re.fullmatch(r"[12]\d{3}", _spoken(cell)) for cell in cells)
            or _STEP_HEADING.fullmatch(head) is not None and all(_over(cell, held) for cell in cells))


def _columns_as_lines(heads, rows, held, whole, by_group) -> list[str]:
    """By column: each header names a line of the upload, in the upload's order, and each line one of its columns, beside
    whose name the levels of its header may stand, each in a column of its own. ``by_group``: each line names a group of
    its columns and each header a line and a column of the group ("male: from"), the same columns after each line's name.
    ``whole``: the record holds every line of the sheet, each column of the upload."""
    def columns(row, part):
        return _columns_named(" ".join(filter(None, (str(row[0]), part))), held)

    first = next((at for at, head in enumerate(heads[1:], 1) if not (_HEADING.fullmatch(head) or head == "Year")), len(heads))
    said = [set(_spoken(row[0]).split()) for row in rows]
    for row, words in zip(rows, said) if first > 1 else ():
        levels, named = [str(cell) for cell in row[1:first] if _spoken(cell)], set(columns(row, ""))
        for level in levels:
            if not named & set(_columns_named(level, held)):
                return [f"{level!r} stands over no column that {row[0]!r} names"]
        if missing := words - set(_spoken(" ".join(levels)).split()) - set.intersection(*said):
            return [f"{sorted(missing)} of {row[0]!r} stands in no column of its header's levels"]
    heads, rows = [heads[0], *heads[first:]], [[row[0], *row[first:]] for row in rows]
    if not _heads_names(heads[0], [row[0] for row in rows], held):
        return [f"{heads[0]!r} names no column of the upload"]
    if not all(_spoken(row[0]) for row in rows):
        return ["a line has no name"]
    parts = {part for part in {part for head in heads[1:] for _before, part in _cuts(head)} if by_group and all(columns(row, part) for row in rows)}
    readings = [[(reading, part) for before, part in _cuts(head) if part in parts for reading in _line_readings(before, held)] if by_group else
                [(reading, "") for reading in _line_readings(head, held)] for head in heads[1:]]
    sides = defaultdict(set)
    for before, part in (cut for head in heads[1:] for cut in _cuts(head) if cut[1] in parts):
        sides[before].add(part)
    if short := next(((before, part) for before, shown in sides.items() for part in sorted(parts - shown)), None):
        return [f"{short[0]!r} stands without its {short[1]!r}"]
    paths = [(headings, label) for found in readings for (headings, label, _nth), _part in found]
    names, placed, last, block, cells, beside, broken = defaultdict(set), defaultdict(set), {}, [-1, 0], [], set(), []
    for headings, _label in paths:
        for depth, heading in enumerate(headings):
            names[depth].add(heading)
    below = _totals_below(paths, held)
    for at, (head, found) in enumerate(zip(heads[1:], readings), 1):
        numbered = re.fullmatch(r"line (\d+)", head) if not found else None     # a line of no words, by its place on the upload
        wrong = f"{head!r} names no line of the upload"
        for (headings, label, nth), part in [(((), head, 1), "")] if numbered else found:
            before, counted = last.get((headings, label, part), (-1, 0))
            if nth <= counted:
                wrong = f"{head!r} stands after the {counted} of its name"
                continue
            stands, line = dict(enumerate(headings)), [(str(row[0]), row[at], columns(row, part)) for row in rows]
            own = {int(numbered[1]) - 1} if numbered else set(_rows_named(label, held))
            tries = [under & own for under in _rows_under_all(stands, names, held, below, placed)]
            if not numbered and any(_spoken(row[at]) for row in rows):     # or a line under it that no words name
                where = {column for words in _spellings(label) for _row, column, _after in held["cells"].get(words, ())}
                tries += [{row for row in under if not any(isinstance(_quantity(cell), str) for column, cell in enumerate(held["rows"][row]) if column in where)}
                          for under in _rows_under_all({**stands, len(headings): label}, names, held, below, placed) if where]
            tried = []
            for places in tries:
                tried.append(_line_at(head, sorted(row for row in places if row > before), line, held))
                if tried[-1][1] is None:
                    break
            place, wrong = tried[-1] if tried[-1][1] is None else tried[0]
            if wrong is None:
                if place is not None:
                    last[(headings, label, part)] = place[0], nth
                    block = [place[0], block[1] + (place[0] < block[0])]     # blocks of columns side by side
                    cells += [((name, part, block[1], index), named, place[0], shown) for index, (name, shown, named) in enumerate(line)]
                    beside |= _named_in(label, place[0], held)
                    for depth in stands:
                        placed[depth].add(place[0])
                break
        if wrong:
            broken.append(wrong)
    return broken or _one_column(cells, held, beside, columns=whole, lines=True)


def _headings_as_lines(heads, rows, held, below) -> list[str]:
    """By heading: each line names a heading of the upload (its levels in the first columns), and each header a line that
    stands under it and a column ("White: Number"), or a column of the heading's own line ("Number")."""
    under = [[(label, figure) for label, figure in _cuts(head) if _rows_named(label, held) and _columns_named(figure, held)] for head in heads]
    labels, figures = {label for found in under for label, _figure in found}, {figure for found in under for _label, figure in found}
    levels = [at for at, head in enumerate(heads) if not under[at] and head not in figures]
    if not figures or not levels or levels != list(range(len(levels))):
        return [f"{heads[at]!r} names no line and column of the upload" for at in levels[1:] or [0]]
    names = {at: {str(row[at]) for row in rows if _spoken(row[at])} for at in levels}
    cells, beside, broken, taken = [], set(), [], set()
    for row in rows:
        groups: dict = {}
        for at in range(len(levels), len(heads)):
            label, figure = under[at][0] if under[at] else (None, heads[at])
            groups.setdefault(label, []).append((figure, row[at], _columns_named(figure, held)))
        for label, line in groups.items():
            stands = {at: str(row[at]) for at in levels if _spoken(row[at])}
            label = stands.popitem()[1] if label is None and stands else label or ""
            for parting in (names, {at: own - labels for at, own in names.items()}):     # "Total", a heading here and a line's own name there, parts nothing
                places = sorted(next(_rows_under_all(stands, parting, held, below, {})).intersection(_rows_named(label, held)))
                place, wrong = _line_at(": ".join([*stands.values(), label]), places, line, held, taken)
                if wrong is None or len(places) > 1 and not any(_spoken(shown) for _figure, shown, _columns in line):
                    break
            else:
                broken.append(wrong)
            if wrong is None and place is not None:
                taken.add(place)
                cells += [((figure,), columns, place[0], shown) for figure, shown, columns in line]
                beside |= _named_in(label, place[0], held)
    return broken or _one_column(cells, held, beside)


def _lines_as_they_lie(heads, rows, held, whole) -> list[str]:
    """With headings (``whole``: every line of the table), or the main lines: each line is a line of the upload, in its
    order (a block of columns after another where they stand side by side), the headings it stands under before its own
    cells."""
    levels = [at for at, head in enumerate(heads) if _HEADING.fullmatch(head)]
    columns = {at: _columns_named(head, held) for at, head in enumerate(heads) if at not in levels and any(_spoken(row[at]) for row in rows)}
    unnamed = next((heads[at] for at, named in columns.items() if not named), None)
    if unnamed is not None or not all(any(_spoken(row[at]) for at in columns) for row in rows):
        return ["a line holds nothing" if unnamed is None else f"{unnamed!r} names no column of the upload"]
    names = {at: {str(row[at]) for row in rows if _spoken(row[at])} for at in levels}
    stands = [{at: str(row[at]) for at in levels if _spoken(row[at])} for row in rows]
    below = _totals_below([(tuple(path.values()), row[at]) for path, row in zip(stands, rows) for at in columns if _spoken(row[at])], held)
    placed, taken, last, block, cells, broken = defaultdict(set), set(), -1, 0, [], []
    for path, row in zip(stands, rows):
        line = [(heads[at], row[at], named) for at, named in columns.items()]
        for under in _rows_under_all(path, names, held, below, placed):
            place, wrong = _line_at(next((str(row[at]) for at in columns if _spoken(row[at])), ""), sorted(under, key=lambda at: (at <= last, at)), line, held, taken)
            if wrong is None:
                break
        else:
            broken.append(wrong)
            continue
        if place is not None:
            block, last = block + (place[0] < last), place[0]
            taken.add(place)
            for depth in path:
                placed[depth].add(last)
            cells += [((head, block), named, last, shown) for head, shown, named in line]
    return broken or _one_column(cells, held, set(), lines=whole, headings=set().union(*names.values()))


def _rows_of_names(heads, rows, held, below) -> list[set[int]]:
    """For each line, the rows of the upload its names (``rows``, under ``heads``) stand on: each cell in a column its
    header names, or, of a header that is no column's ("Heading 1", "Year", the letter of a blank one), a cell of the row
    or a heading over it; a row that holds several of them ("2006", "2007") heads columns and no lines."""
    columns = [_over(head, held) for head in heads]
    names = [{str(row[at]) for row in rows if _spoken(row[at])} for at in range(len(heads))]
    across = [{row for row, count in Counter(row for name in own for row in _rows_named(name, held)).items() if count > 1} for own in names]
    found: dict = {}
    for at, own in enumerate(names):
        for name in own:
            places = {(row, column) for words in _spellings(name) for row, column, _after in held["cells"].get(words, ())
                      if not columns[at] or columns[at].get(column, row) < row}
            same = {row for row, column in places if str(held["rows"][row][column]).split() == name.split()}     # "Best Life" and "BEST LIFE" two lines
            places = same or {row for row, _column in places}
            found[(at, name)] = places if columns[at] else places - across[at] | _rows_under(name, own, held, across[at], below)
    out = []
    for row in rows:
        stands = [found[(at, str(cell))] for at, cell in enumerate(row) if _spoken(cell)]
        blank = [columns[at] for at, cell in enumerate(row) if not _spoken(cell) and columns[at]]
        out.append({place for place in (set.intersection(*stands) if stands else range(len(held["rows"])))
                    if all(any(over < place and not _spoken(held["rows"][place][column] if column < len(held["rows"][place]) else None)
                               for column, over in named.items()) for named in blank)})
    return out


def _period_columns(periods, held) -> dict[int, dict[str, set[int]]]:
    """{column: {period: the rows it stands on there}} of the upload's columns that hold the most of ``periods``, which are
    cells of one."""
    found: dict = defaultdict(lambda: defaultdict(set))
    for period in dict.fromkeys(periods):
        for words in _spellings(period):
            for row, column, _after in held["cells"].get(words, ()):
                found[column][period].add(row)
    return {column: on for column, on in found.items() if len(on) == max(map(len, found.values()))}


def _entities(heads, rows, held, below):
    """A reader of whose the lines of a sheet by period or by change are: of a line, by its place, and the upload's column of
    periods, each set of rows that may be its entity's, likeliest first. Those all its names stand on; then, as a name that
    only says something of the entity is the latest of it (the "Domicile State" of an insurer that moved, 2026-12-25), those
    the others stand on, a period each, where the last to write a name left out holds it."""
    of = {(): _rows_of_names(heads, rows, held, below)}
    ways = [left for count in range(1, len(heads)) for left in combinations([at for at, head in enumerate(heads) if _over(head, held)], count)]

    def read(line, column):
        yield of[()][line]
        for left in ways if column is not None else ():
            if left not in of:
                kept = [at for at in range(len(heads)) if at not in left]
                of[left] = _rows_of_names([heads[at] for at in kept], [[row[at] for at in kept] for row in rows], held, below)
            periods = {row: cell for row in sorted(of[left][line]) if _spoken(cell := _at(held, row, column))}
            numbers = all(isinstance(_quantity(cell), Decimal) for cell in periods.values())
            run = sorted(periods, key=lambda row: _quantity(periods[row]) if numbers else row)
            last = lambda other: next((cell for row in reversed(run) if _spoken(cell := _at(held, row, other))), None)
            if len(set(map(_spoken, periods.values()))) == len(run) and all(any(_agrees(rows[line][at], last(other)) for other in _over(heads[at], held)) for at in left):
                yield set(run)
    return read


def _first_right(stands, read):
    """What ``read`` makes of the first of ``stands`` it finds nothing wrong with, else of the first of them: (what is wrong
    there, what it found)."""
    first = None
    for stand in stands:
        wrong, found = read(stand)
        if not wrong:
            return wrong, found
        first = first or (wrong, found)
    return first


def _periods_as_columns(heads, rows, held, below, figure) -> list[str]:
    """By period: each line names what lines of the upload are of, and each header one of its figures and a period
    ("Members 2021"; of the one figure the label names, ``figure``, the period alone), whose cell stands on the line of
    both."""
    def cut(head):
        words = head.split()
        for of, period in [(figure, head)] if figure else [(" ".join(words[:at]), " ".join(words[at:])) for at in range(1, len(words))]:
            if _over(of, held) and any(row > min(_over(of, held).values()) for row in _rows_named(period, held)):
                return of, period

    cuts = [cut(head) for head in heads]
    first = max((at + 1 for at, found in enumerate(cuts) if found is None), default=0)
    if not 0 < first < len(heads):
        return [f"{heads[max(first - 1, 0)]!r} names no figure and period of the upload"]
    figures = {column for of, _period in cuts[first:] for column in _over(of, held)}
    whose, best = _entities(heads[:first], [row[:first] for row in rows], held, below), None

    def cells_of(row, on, taken, stand):
        """(what is wrong, [(its place, its cells)]) of a line of the periods ``on``, its entity's rows being ``stand``."""
        name = ", ".join(str(cell) for cell in row[:first] if _spoken(cell))
        wrongs, found = [] if stand else [f"{name!r} names no line of the upload"], []
        for period, places in on.items() if stand else ():
            line = [(of, row[at], _over(of, held)) for at, (of, told) in enumerate(cuts[first:], first) if told == period]
            place, wrong = _line_at(f"{name}, {period}", sorted(stand & places), line, held, taken)
            if wrong:
                wrongs.append(wrong)
            elif place is not None:
                found.append((place, line))
        return wrongs, found

    for column, on in _period_columns([period for _of, period in cuts[first:]], held).items():
        if column in figures:
            continue
        cells, broken, taken = [], [], set()
        for at, row in enumerate(rows):
            wrongs, found = _first_right(whose(at, column), partial(cells_of, row, on, taken))
            broken += wrongs
            for place, line in found:
                taken.add(place)
                cells += [((of,), columns, place[0], shown) for of, shown, columns in line]
        broken = broken or _one_column(cells, held, {column})
        best = broken if best is None or len(broken) < len(best) else best
    return ["its periods stand in no one column of the upload"] if best is None else best


def _led_by(cell) -> tuple[Decimal, ...]:
    """The figures a change may be taken from a cell by: those it writes (_figures), else the number it begins with."""
    leads = _LEADING.match(_spoken(cell))
    return _figures(cell) or ((Decimal(leads[0].replace(",", "")),) if leads else ())


def _steps_as_lines(heads, rows, held, below) -> list[str]:
    """By change: each line names a step in time of what the upload's figures are of, and shows each figure there, the one of
    the step before it, their difference and, where the sheet has it, that as a share of the one before. A step is a year or
    another period, or what a cell or a heading over the figures calls one ("Q1 2021", matchday 3, "Jan"), the last column's
    alone, each of what stands before it having a run of its own, or a larger step's and a smaller's together (January of
    2022 after December of 2021)."""
    steps = [(match["figure"], match["before"], at) for at, head in enumerate(heads) if (match := _STEPPED.fullmatch(head))]
    first = steps[0][2] - 2 if steps else 0
    shares = len(heads) == first + 4 * len(steps)
    told = heads[:first] + [head for of, before, _at in steps for head in (
        of, f"{of}, the {before} before", f"{of}: change from the {before} before", *([f"{of}: percent change from the {before} before"] if shares else []))]
    if first < 1 or told != heads or not _heads_names(heads[first - 1], [row[first - 1] for row in rows], held):
        return ["its columns are not whose each figure is, its period, and each figure beside the one before it and their change"]
    before_it = {before for _of, before, _at in steps}
    if len(before_it) > 1 or not before_it <= {"year", "line", "column", heads[first - 1]}:
        return [f"its steps are of no one size: {sorted(before_it)}"]
    broken = ["a line has no period"] * any(not _spoken(row[first - 1]) for row in rows)
    for row in rows:
        for of, _before, at in steps:
            pairs = [(now, was) for now in _led_by(row[at - 2]) for was in _led_by(row[at - 1])]
            change, share = _quantity(row[at]), _quantity(row[at + 1]) if shares else None
            if change is None:     # no step where one of the two is no figure
                right = share is None and not all(isinstance(_quantity(cell), Decimal) for cell in row[at - 2:at])
            else:
                right = isinstance(change, Decimal) and any(
                    abs(change - (now - was)) <= max(abs(now), abs(was)) * Decimal("1e-11")
                    and (not shares or (share is None if not was else isinstance(share, Decimal) and abs(share - change / abs(was)) <= abs(change / was) * Decimal("1e-5")))
                    for now, was in pairs)
            if not right:
                broken.append(f"{of!r} changes by {row[at]!r}{f' ({row[at + 1]!r})' if shares else ''} from {row[at - 1]!r} to {row[at - 2]!r}")
    if broken:
        return broken
    best = None
    for count in range(1, first + 1):     # the step is the last column's alone, or the columns' before it too
        if count > 1 and (steps[0][1] == "year" or not _heads_names(heads[first - count], [row[first - count] for row in rows], held)):
            break
        broken = _steps_of(heads, rows, held, below, steps, first, first - count)
        best = broken if best is None or len(broken) < len(best) else best
        if not best:
            break
    return best


def _steps_of(heads, rows, held, below, steps, first, start) -> list[str]:
    """What is wrong with a sheet by change whose lines' steps the columns from ``start`` up to ``first`` name, those before
    them whose they are: each figure, and the one before it, is the upload's at its step, which stands in a column of the
    upload or over its figures, a larger one in the one and a smaller in the other too."""
    whose = _entities(heads[:start], [row[:start] for row in rows], held, below)
    broken, last, earlier = [], {}, []     # each line's step before: the year before, or that of its line before
    for row in rows:
        step, key = tuple(str(cell) for cell in row[start:first]), tuple(map(_spoken, row[:start]))
        before_it = (str(int(step[0]) - 1),) if steps[0][1] == "year" and step[0].isdigit() else last.get(key)
        if last.get(key, before_it) != before_it:
            broken.append(f"{', '.join(str(cell) for cell in row[:first] if _spoken(cell))!r} follows {last[key][0]}, and {before_it[0]} is left out")
        earlier.append(before_it)
        last[key] = step
    if broken:
        return broken
    names = [sorted({str(row[start + at]) for row in rows} | {step[at] for step in earlier if step is not None}) for at in range(first - start)]
    on = [dict(zip(own, _rows_of_names([heads[start + at]], [[name] for name in own], held, below))) for at, own in enumerate(names)]     # the rows each step's name stands on
    columns, best = _period_columns(names[-1], held), None
    column = next((place for place in _over(heads[first - 1], held) if place in columns), next(iter(columns), None))

    def step_of(line_at, across, taken, stand):
        """(what is wrong, its place) of a line whose entity's rows are ``stand``, the steps that stand ``across`` the upload being headings of its figures."""
        wrongs, own, row, prior = [], None, rows[line_at], earlier[line_at]
        for back, step in enumerate((tuple(str(cell) for cell in row[start:first]), prior)):
            places, over = stand, dict.fromkeys(range(held["width"]), -1)
            for at, name in enumerate(step or ()):
                if across[at]:
                    named = _over(name, held)
                    over = {place: max(top, named[place]) for place, top in over.items() if place in named}
                else:
                    places = places & on[at][name]
            line = [(of, row[at - 2 + back], {place: max(top, _over(of, held).get(place, -1)) for place, top in over.items()
                                              if place in _over(of, held) or any(across) and not _over(of, held)}) for of, _before, at in steps]
            place, wrong = _line_at(", ".join(str(cell) for cell in row[:first] if _spoken(cell)) + (f", the {steps[0][1]} before" if back else ""), sorted(places), line, held,
                                    () if back else taken)
            if wrong:
                wrongs.append(wrong)
            elif not back:
                own = place
        return wrongs, own

    for across in product((False, True), repeat=first - start):     # each step stands in a column or over the lines, else over the figures' own columns
        broken, taken = [], set()
        for at in range(len(rows)):
            wrongs, place = _first_right(whose(at, None if across[-1] else column), partial(step_of, at, across, taken))
            broken += wrongs
            taken.add(place)
        best = broken if best is None or len(broken) < len(best) else best
        if not best:
            break
    return best


def _written(text, item):
    """Each place a cell's ``text`` writes ``item``: where it begins, where it ends with the brackets after it, and what those
    hold, None where there are none. A figure is found however the cell writes it ("1,500" is 1500)."""
    words, figure = _spoken(item), _quantity(item)
    found = list(re.finditer(rf"(?<!\w){re.escape(words)}(?!\w)".replace("\\ ", r"\s+"), text)) if words else []
    if not found and isinstance(figure, Decimal):
        found = [match for match in re.finditer(r"[-+$€£]*\d[\d,.]*(?<=\d)%?", text) if _quantity(match[0]) == figure]
    after = [re.compile(r"\s*\(([^()]*)\)").match(text, match.end()) for match in found]
    return [(match.start(), held.end() if held else match.end(), held and held[1].strip()) for match, held in zip(found, after)]


def _items_as_lines(heads, rows, held, listed, paired, whole, written) -> list[str]:
    """By item and by pair: each line is a line of the upload, in its order and under its headings, with an item its
    ``listed`` cell writes in that cell's place. By item each item stands once, as the cell writes them, beside the number in
    the brackets after it: an item with none beside 1 where the numbers start at 2, as a tally leaves the single one
    unwritten, else beside a blank; with such a 1 among them the column is no more the upload's (``written``: whether it is
    badged so). By pair it stands beside each other item of the cell, one alone beside none. What a cell holds past the
    items shown is marks and one word that joins the last to the others ("Ann Lee, Bo Day and Cy Fox"): any more is an item
    left out, of the last cell too where the sheet shows all its lines (``whole``)."""
    beside = f"Other {listed}" if paired else f"{listed}: number in brackets"
    if listed not in heads or paired and beside not in heads:
        return [f"no column of the items of {listed!r}"]
    at, by = heads.index(listed), heads.index(beside) if beside in heads else None
    levels = [place for place, head in enumerate(heads) if _HEADING.fullmatch(head)]
    names = {place: {str(line[place]) for line in rows if _spoken(line[place])} for place in levels}
    lists = _columns_named(listed, held)
    columns = {place: _columns_named(head, held) for place, head in enumerate(heads) if place not in (at, by, *levels) and any(_spoken(line[place]) for line in rows)}
    unnamed = next((heads[place] for place, named in [(at, lists), *columns.items()] if not named), None)
    if unnamed is not None:
        return [f"{unnamed!r} names no column of the upload"]
    unlisted = {_spoken(name) for spoken in names.values() for name in spoken} | {_spoken(_at(held, over, column)) for column, over in lists.items()}

    def cell(row):
        """What the upload's line ``row`` lists, "" where it lists nothing: a heading's line, a header said again."""
        words = ("\n".join(map(_spoken, str(text).splitlines())) for column, over in lists.items() if over < row and _spoken(text := _at(held, row, column)))
        return next((text for text in words if text not in unlisted), "")

    def stands(row, shown, line):
        """Where the upload's ``row`` writes this line's item, after those ``shown`` of it; None where the line is not of it."""
        item, other = line[at], line[by] if paired else None
        found = [span for span in _written(cell(row), item) if paired or not shown or span[0] >= shown[-1][2][1]]
        if not found or _line_at(str(item), [row], [(heads[place], line[place], named) for place, named in columns.items()], held)[1] is not None:
            return None
        return None if paired and ((item, other) in [pair[:2] for pair in shown] or not (_written(cell(row), other) if other is not None else not shown)) else found[0]

    # each line of the upload shown: its row, the (item, what stands beside it, where the cell writes it) of each of its
    # lines here, and the first of these
    kept: list[tuple[int, list, list]] = []
    for line in rows:
        row, shown, _line = kept[-1] if kept else (-1, [], [])
        if not kept or stands(row, shown, line) is None:
            later = next((later for later in range(row + 1, len(held["rows"])) if stands(later, [], line) is not None), None)
            if later is None:
                return [f"{line[at]!r}{f' beside {line[by]!r}' if paired else ''} is no item of {listed!r} on its line of the upload"]
            skipped = next((between for between in range(row + 1, later) if kept and cell(between)), None)
            if skipped is not None:
                return [f"the upload's line of {cell(skipped)!r} is left out"]
            row, shown = later, []
            kept.append((row, shown, line))
        shown.append((line[at], None if by is None else line[by], stands(row, shown, line)))

    joints = set()
    for row, shown, _line in kept:
        cut = not whole and row == kept[-1][0]     # the sheet goes on past the lines shown
        if cut and paired:
            continue
        text, taken = cell(row), [] if paired else [span for _item, _other, span in shown]
        for name in sorted({name for pair in shown for name in pair[:2] if name is not None}, key=len, reverse=True) if paired else ():
            free = [span for span in _written(text, name) if all(span[1] <= first or last <= span[0] for first, last, _held in taken)]
            if not free:
                return [f"{name!r} is no item of its own in {text!r}"]
            taken += free
        taken.sort()
        between = [text[last:first] for last, first in zip([0, *(last for _first, last, _held in taken)], [*(first for first, _last, _held in taken), len(text)])]
        joint = re.fullmatch(r"\W*(\w+) ", between[-2]) if len(taken) > 1 else None
        joints |= {joint[1]} if joint else set()
        over = re.findall(r"\w+", " ".join([*between[:-2], *([] if joint else between[-2:-1]), *([] if cut else between[-1:])]))
        if over or len(joints) > 1:
            return [f"{(over or [joint[1]])[0]!r} of {text!r} is left out"]
        items = list(dict.fromkeys(item for item, _other, _span in shown))
        if paired and {pair[:2] for pair in shown} != ({(one, other) for one in items for other in items if one != other} or {(items[0], None)}):
            return [f"{text!r} has other pairs than {[pair[:2] for pair in shown]}"]
    numbers = [(item, other, Decimal(span[2]) if (span[2] or "").isdecimal() else None) for _row, shown, _line in kept for item, other, span in shown] if not paired else []
    counted = [number for _item, _other, number in numbers if number is not None]
    if counted and by is None:
        return [f"the numbers in the brackets after the items of {listed!r} stand in no column"]
    single = {1} if counted and min(counted) == 2 else {None}
    for item, other, number in numbers if by is not None else ():
        if _quantity(other) not in ({number} if number is not None else single if whole else {1, None}):
            return [f"{item!r} reads {other!r} for {beside!r} where the upload's brackets hold {number}"]
    tallied = next((item for item, other, number in numbers if number is None and other not in (None, "")), None) if by is not None else None
    if tallied is not None and written or whole and tallied is None and not written:
        return [f"{beside!r} is badged {'the upload' if written else 'computed'} where {'a 1 beside ' + repr(tallied) + ' is no cell of it' if written else 'each number of it is a cell of it'}"]

    astray = None
    for below in (False, True) if levels else ():     # headings over their lines, else totals under them
        placed, astray = defaultdict(set), None
        for row, _shown, line in kept:
            path = {depth: str(line[depth]) for depth in levels if _spoken(line[depth])}
            if astray is None and not any(row in under for under in _rows_under_all(path, names, held, below, placed)):
                astray = f"the upload's line of {cell(row)!r} does not stand under {list(path.values())}"
            for depth in path:
                placed[depth].add(row)
        if astray is None:
            break
    return [astray] if astray else _one_column([((heads[place],), named, row, line[place]) for row, _shown, line in kept for place, named in columns.items()], held, set(lists))


def _cells_as_lines(heads, rows, held, way, whole, written) -> list[str]:
    """By cell, and by the items of the cells of a sheet laid out so. The upload is laid out by its cells here too, from its
    rows as they lie: for each row under the headings the sheet's lines name, a line for every cell there that holds a word,
    a figure or a sign, beside the words over it and the row's other cells, and one beside none where no cell does. The
    sheet's lines are lines of that, as _lines_as_they_lie and _items_as_lines read them, in its order, and none between two
    of them is left out: no cell of a row shown, no cell with a word in it of a row between, no column of words between two
    of those laid out. ``whole``: the record holds every line of the sheet, the last row's last cell too."""
    from engine.sheet.arranged import BY_CELL, BY_PAIR

    cell = len(heads) - (way != BY_CELL and heads[-1] in (f"Other {heads[-2]}", f"{heads[-2]}: number in brackets")) - 1
    levels = _UNDER.fullmatch(heads[cell - 1]) if cell else None
    first = cell - int(levels["nth"] or 1) if levels else cell
    if first < 0 or levels and levels["nth"] and heads[first:cell] != [f"{levels['name']} {at}" for at in range(1, cell - first + 1)]:
        return [f"its columns of headings are not numbered from the outermost: {heads}"]
    over = [levels["over"]] if levels and levels["over"] else [] if levels else [heads[cell]]
    paths = dict.fromkeys(tuple(str(row[at]) for at in range(first, cell) if _spoken(row[at])) for row in rows if _spoken(row[cell]))
    named = {path: _columns_named(" ".join([*over, *path]), held) for path in paths}
    stray = next((path for path, columns in named.items() if not columns or not (path or over)), None)
    if stray is not None or not named:
        return [f"{' '.join(stray or ())!r} heads no column of the upload"]
    spelled = Counter(row for columns in named.values() for row in set(columns.values()))
    head = min(spelled, key=lambda row: (-spelled[row], row))
    group = {column: path for path, columns in named.items() for column, row in columns.items() if row == head}
    if any(path not in group.values() for path in named):
        return ["its headings stand in no one row of the upload"]

    def says(text) -> bool:
        return any(unicodedata.category(mark)[0] in "LNS" for mark in str("" if text is None else text))

    lines, of = [], []      # the upload laid out by its cells, and the row and the column of each line's cell
    for at in range(len(held["rows"])):
        others = [None if column in group else _at(held, at, column) for column in range(held["width"])]
        there = [column for column in sorted(group) if at > head and says(_at(held, at, column))]
        for column in there or [None]:
            path = () if column is None else group[column]
            words = heads[first:cell] if at == head else [*path, *[None] * (cell - first - len(path))]
            lines.append([*others, *words, heads[cell] if at == head else None if column is None else _at(held, at, column)])
            of.append((at, column))
    laid = _placed({"grid": {"rows": lines}})
    broken = _lines_as_they_lie(heads, rows, laid, False) if way == BY_CELL else _items_as_lines(heads, rows, laid, heads[cell], way == BY_PAIR, whole, written)
    if broken:
        return broken
    own = {at: _columns_named(name, laid) for at, name in enumerate(heads[:cell + (way == BY_CELL)]) if not _HEADING.fullmatch(name) and any(_spoken(row[at]) for row in rows)}

    def left_out(places, beside):
        """The first cell of the upload laid out so at ``places`` that the sheet leaves out: any one of its rows ``beside``, one with a word in it of another."""
        for row, column in (of[at] for at in places):
            text = _at(held, row, column) if column is not None else None
            if text is not None and _spoken(text) != _spoken(_at(held, head, column)) and (row in beside or re.search(r"[^\W\d_]", str(text))):
                return [f"the upload's cell {str(text)!r} under {' '.join(group[column]) or heads[cell]!r} is left out"]
        return []

    last, shown = None, set()
    for line in rows if way == BY_CELL else (rows[0], rows[-1]):      # by item _items_as_lines has read what lies between
        place = next((at for at in range(0 if last is None else last + (way == BY_CELL), len(lines))
                      if _line_at("", [at], [(heads[column], line[column], names) for column, names in own.items()], laid)[1] is None), None)
        if place is None:       # a block of lines beside another: the order begins again
            last = None
            continue
        row = of[place][0]
        if broken := left_out((at for at in range(last + 1 if last is not None else 0, place) if last is not None or of[at][0] == row), {row} | ({of[last][0]} if last is not None else set())) if way == BY_CELL or last is None else []:
            return broken
        last = place
        shown.add(row)
    if whole and last is not None and (broken := left_out((at for at in range(last + 1, len(lines)) if of[at][0] <= of[last][0] + (way == BY_CELL)), {of[last][0]})):
        return broken
    beside = {column for name in heads[:first] for column in _columns_named(name, held)}
    left = next((text for column in range(min(group), max(group)) if column not in group and column not in beside
                 for row in sorted(shown) if re.search(r"[^\W\d_]", str(text := _at(held, row, column) or ""))), None)
    return [] if left is None else [f"the upload's column of {left!r} is left out"]


def _rearranged(view, sheet, table) -> list[str]:
    """What a rearranged sheet breaks of the upload it lays out anew (docs/SHEETS_AS_REASONING.md SR22). Its label says one
    way of laying that upload out (engine/sheet/arranged.py SAID): of the table, by its place in the tab where the tab holds
    several, or of its main lines laid out again. Each cell it shows is the upload's cell at the place its line and its
    column name, found apart from the engine on the upload's rows as they lie; by change, each change is the difference of
    the two figures beside it, and those two are the upload's. A figure under another heading, two cells exchanged, a name
    of another line are refused. Each column is badged the upload's, a change computed, and so the number beside each item
    where a 1 no cell writes stands among them. By column and with headings the sheet holds every line and column of the
    table, and one left out is refused, as a column between two of the main lines' is, by change a period between two
    others, by cell a cell or a column of them, and by item and by pair an item or a line that lists one, of a column of
    the upload or of its cells laid out so; the other ways leave some out on purpose (the lines under a main line, an
    entity with one period), and which ones the upload does not say: counted not made."""
    from engine.sheet.arranged import BY_CELL, BY_CHANGE, BY_COLUMN, BY_GROUP, BY_HEADING, BY_ITEM, BY_PAIR, BY_PERIOD, LIST_WAYS, SAID, WITH_HEADINGS

    name, (headers, rows, lines) = view.get("name"), sheet
    way = figure = listed = None
    by_cells = False     # by the items of the cells of a sheet laid out by its cells
    for one, said in SAID.items():
        before, after = map(re.escape, said.split("{}"))
        match = re.fullmatch(f"{before}(?:(?P<listed>.+) in |(?P<cells>the cells of ))?(?:the main lines of )?(?:table [1-9]\\d* of )?{re.escape(table['name'])}{after}(?: of (?P<figure>.+))?", view.get("label") or "")
        if match and (match["figure"] is None or one == BY_PERIOD) and bool(match["listed"] or match["cells"]) == (one in LIST_WAYS):
            way, figure, listed, by_cells = one, match["figure"], match["listed"], match["cells"] is not None
    if way is None:
        return [f"{name}: {view.get('label')!r} is no way of laying out {table['name']!r}"]
    heads, held = [head for _chip, head in headers], _placed(table)
    if by_cells:
        listed = next((heads[-2] for beside in ("Other {}", "{}: number in brackets") if len(heads) > 1 and heads[-1] == beside.format(heads[-2])), heads[-1])
    levels = [head for head in heads if _HEADING.fullmatch(head)]
    if len(set(heads)) < len(heads) or levels != [f"Heading {at}" for at in range(1, len(levels) + 1)]:
        return [f"{name}: two columns of one name, or headings not numbered from the outermost: {heads}"]
    if not rows or len(heads) < 2:
        return [f"{name}: shows no figure of {table['name']!r} beside what it is of"]
    tallied = False
    for (chip, head), badge in zip(headers, view.get("column_provenance") or [{}] * len(headers)):
        computed = way == BY_CHANGE and re.search(r": (percent )?change from the .+ before$", head)
        if way == BY_ITEM and head == f"{listed}: number in brackets" and badge.get("kind") == "derived" and badge.get("operation") == "tally":
            tallied = True
        elif not (badge.get("kind") == "derived" and badge.get("operation") == "change" if computed else badge.get("kind") == "input" and chip == table["name"]):
            return [f"{name}: {head!r} is not badged {'computed' if computed else 'the upload'}"]
    CHECKED["rearranged sheets against their upload"] += 1
    broken = None
    for below in (False, True):     # headings over their lines, else totals under them
        found = (_cells_as_lines(heads, rows, held, way, lines <= len(rows), not tallied) if way == BY_CELL or by_cells
                 else _columns_as_lines(heads, rows, held, lines <= len(rows), way == BY_GROUP) if way in (BY_COLUMN, BY_GROUP) else _headings_as_lines(heads, rows, held, below) if way == BY_HEADING
                 else _periods_as_columns(heads, rows, held, below, figure) if way == BY_PERIOD else _steps_as_lines(heads, rows, held, below) if way == BY_CHANGE
                 else _items_as_lines(heads, rows, held, listed, way == BY_PAIR, lines <= len(rows), not tallied) if way in LIST_WAYS
                 else _lines_as_they_lie(heads, rows, held, way == WITH_HEADINGS and lines <= len(rows)))
        broken = found if broken is None or len(found) < len(broken) else broken
        if not broken or way not in (BY_HEADING, BY_PERIOD, BY_CHANGE):
            break
    if way not in (BY_COLUMN, BY_GROUP, WITH_HEADINGS, BY_CELL, *LIST_WAYS) or lines > len(rows):
        CHECKED["not made: the lines a rearranged sheet leaves out"] += 1
    return [f"{name}: {line}" for line in broken]


class Evidence(list):
    """What ran for one answer: each execution's record before overlay_result (the list), and ``retries``, each retry
    query as it ran on the retry's copies and its rows when it was run there again ({sql, columns, rows})."""

    def __init__(self):
        super().__init__()
        self.retries = []


@contextmanager
def observe_execution():
    """Capture the result and stage values before overlay_result mutates the presentation record, and run each retry
    query again on the copies it ran on (engine/retry.py _run): a retried answer runs neither deterministic emitter,
    and the rows it shows are checked against its own query's (the eleventh outside review, 2026-12-17).

    Local to a single synchronous evaluation. No extra rows or diagnostics go on the wire.
    The values describe what ran. CSV expectations and RequestTruth still check its meaning.
    """
    from engine import retry as retry_module
    from engine.deterministic import service

    original, ran = service.overlay_result, retry_module._run
    evidence = Evidence()

    def observe(record, columns, rows, order=None):
        evidence.append(deepcopy({
            "views": record.get("views", []),
            "kept_whole": record.get("kept_whole", []),
            "owed": record.get("owed"),
            "columns": list(columns),
            "rows": [list(row) for row in rows],
            "order": order,
        }))
        return original(record, columns, rows, order)

    def observe_retry(connection, sql, names):
        answered = ran(connection, sql, names)
        connection.execute("PRAGMA query_only = ON")
        try:
            cursor = connection.execute(sql)
            rows = cursor.fetchmany(retry_module.ROW_LIMIT)
            columns = [str(column[0]) for column in cursor.description or ()]
        finally:
            connection.execute("PRAGMA query_only = OFF")
        evidence.retries.append({"sql": sql, "columns": columns, "rows": [list(row) for row in rows]})
        return answered

    with patch.object(service, "overlay_result", observe), patch.object(retry_module, "_run", observe_retry):
        yield evidence


def _same_retry_cell(shown, ran) -> bool:
    """A retried answer's cell as shown beside the cell its query returns: a blank as an empty cell, a number to nine
    places (the answer prints a float to its twelve significant digits)."""
    if ran is None:
        return shown in ("", None)
    number = (int, float)
    if isinstance(ran, number) and isinstance(shown, number) and not isinstance(ran, bool) and not isinstance(shown, bool):
        return math.isclose(shown, ran, rel_tol=1e-9, abs_tol=1e-9)
    return shown == ran


def _check_retry(response, evidence) -> list[str]:
    """A retried answer with rows: its query, run last on the retry's copies, and the rows it shows are the rows that
    query returns there."""
    result = response.get("result")
    if result is None:
        return []
    sql = response.get("sql")
    if not sql:
        return ["the retried answer carries no query"]
    runs = [run for run in getattr(evidence, "retries", ()) if run["sql"] == sql]
    if not runs:
        return [f"the retried answer's query was not run on its workbook: {sql[:80]!r}"]
    CHECKED["retried rows against their own query"] += 1
    ran, columns, rows = runs[-1], list(result.get("columns") or []), [list(row) for row in result.get("rows") or []]
    if columns != ran["columns"] or len(rows) != len(ran["rows"]) or any(
            len(shown) != len(cells) or not all(_same_retry_cell(a, b) for a, b in zip(shown, cells))
            for shown, cells in zip(rows, ran["rows"])):
        return ["the retried answer's rows are not the rows its query returns"]
    return []


def _check_execution(response, evidence):
    """Compare the returned workbook to a separate pre-overlay snapshot of this execution."""
    if evidence is None:
        return []  # structural-only probes construct a trail directly
    if (response.get("check") or {}).get("state") == "retried":
        return _check_retry(response, evidence)
    if not evidence:
        if response.get("views") or (response.get("deterministic") or {}).get("owed") is not None:
            return ["no pre-overlay evidence for this workbook"]
        return []
    if len(evidence) != 1:
        return [f"cannot identify a unique execution for the answer ({len(evidence)} recorded)"]
    before = evidence[0]
    shown = response.get("views") or []
    expected = before["views"]
    # A renamed intermediate must still use the name of the selected output it supplies.
    # The computation header alone does not tell us what the person actually sees.
    output = next((v for v in expected if v.get("is_output")), {})
    keys = output.get("columns") or []
    if before.get("order") is not None:     # the top group's figure stands before the group in the Result
        keys = [keys[at] for at in before["order"]]
    renamed = {}
    if len(keys) == len(before["columns"]):
        for key, title in zip(keys, before["columns"]):
            if key != str(title) and "__" not in str(key):
                renamed[key] = str(title)
    errors = []
    record = response.get("deterministic") or {}
    if record.get("owed") != before["owed"] or (record.get("kept_whole") or []) != before["kept_whole"]:
        errors.append("the declared stages or filters kept whole differ from the execution")
    if [v.get("name") for v in expected] != [v.get("name") for v in shown]:
        errors.append("the list of stages differs from the execution")
    else:
        for prior, view in zip(expected, shown):
            step = prior["name"]
            for field in ("inputs", "op", "logical_name", "label", "order", "limit", "offset", "ties", "is_output",
                          "computes", "section", "section_label", "section_question", "section_inputs"):
                if prior.get(field) != view.get(field):
                    errors.append(f"{step}: {field} differs from the execution")
            if not prior.get("is_output"):
                if prior.get("lines") != view.get("lines") or prior.get("rows") != view.get("rows"):
                    errors.append(f"{step}: rows differ from the execution")
                if prior.get("columns") != view.get("sheet_columns", view.get("columns")):
                    errors.append(f"{step}: computation headers differ from the execution")
                headings = [renamed.get(head, head) for head in prior.get("columns") or []]
                if (view.get("columns") or []) != headings:
                    errors.append(f"{step}: displayed headings differ from the selected output")
                # Provenance decoration can fill an absent list. A complete, already attributed
                # input must retain its source, even when the visible derived heading is renamed.
                badges = prior.get("column_provenance") or []
                if badges and len(badges) == len(headings) and all(isinstance(item, dict) and item.get("kind") for item in badges):
                    shown_badges = view.get("column_provenance") or []
                    keys_to_keep = ("kind", "source", "table", "operation", "release_id", "through", "reached_by")
                    if len(shown_badges) != len(badges) or any(
                            not isinstance(now, dict) or any(then.get(k) != now.get(k) for k in keys_to_keep)
                            for then, now in zip(badges, shown_badges)):
                        errors.append(f"{step}: a column source differs from the execution")
    result = response.get("result") or {}
    if "columns" not in result or list(result["columns"] or []) != before["columns"]:
        errors.append("Result headings differ from the selected answer before presentation")
    if "rows" not in result or [list(r) for r in result["rows"] or []] != before["rows"]:
        errors.append("Result rows differ from the selected answer before presentation")
    CHECKED["workbooks compared to the execution"] += 1
    return errors


def _names_a_store_table(text, names: list[str], compared: bool) -> bool:
    """Whether a tab's name or label names a store table: a word that is or begins a table id ("t0", "T1",
    "t0calculated") or a side's id ("t_1_calculated", "t_0 calculated"). A word of the upload's table and column names
    (``names``) is the person's, and so, in a label (``compared``), is a value it compares ("where Code = 't_1'", a cell
    or the question's own "t7"); a quoted id it compares nothing with ("'t0' calculated") and an id beside a compared
    value ("t0 where Currency = 't0'") are not (the Accuracy review of 40f606bb, finding 3)."""
    text = str(text or "")
    if compared:
        text = _COMPARED.sub(lambda match: match.group(1), text)
    words = {word for name in names for word in _WORDS.split(name)}
    if any(_STAGE_TABLE_ID.match(word) and word.lower() not in words for word in _WORDS.split(text)):
        return True
    return any(not any(match.group(0).lower().lstrip("_") in name for name in names) for match in _STAGE_SIDE_ID.finditer(text))


def sheet_contract(response, tables, truth=None, *, evidence=None, headless=0) -> list[str]:
    """What the reasoning sheets of one served answer break of docs/SHEETS_AS_REASONING.md (owner, 2026-12-15, after
    the release showed one filtered sheet of `_t0___role`, a fold and a row id for "total amount in France in US
    dollars"): the row-level steps in the grammar's order (a calculated sheet first only for a filter that reads its
    column); no store name (`_t0`, `_role`, `c3_f`, `rowid`) in a header, a table, a label, an input or a cell; every
    column a filter's label names shown on an earlier sheet or an upload; every row-level sheet over an upload
    carrying every column of that upload; each converted line's amount times its rate equal to its converted
    amount, exactly; and the Result the declared output sheet, row for row.

    The outside review of U1 (2026-12-15) took a right trail and broke it nine ways; the contract let each pass. Each
    is now its own rule: an answer with a Result shows its sheets (a retried answer, the retry's one written query,
    shows none: it carries that query, and its rows are the rows the query returns on the copies the retry read,
    _check_retry); every sheet reads an upload or an earlier sheet, so a step left out leaves its reader reading nothing
    shown; a column the knowledgebase supplies first appears on a lookup sheet and an amount times its rate on a
    calculated one; each rate's day is one the European Central Bank published (1999-01-04 to today).

    The sheets a decided reading owes are declared from its program and the request's links, not from the views the
    trail emits (engine/program/lowering.py owed, carried by the run's record): a lookup sheet for a column the links
    reach, rates and calculated sheets for a converted amount, a combined sheet reading each table a key reaches, a
    rearranged sheet for each table read laid out another way than the sheet lies ("each column of Table 20 a line",
    SR22), and none for a table read as it lies. A trail of the total alone, its input re-pointed at the upload, broke no
    rule the views alone could state. A sheet over a rearranged one carries that sheet's columns, where a line of the
    upload is a column (FD-0250, 2026-12-25: "Year" and "All clinical trials R&D" stood on no sheet a person had seen).

    Every sheet is its step recomputed from the sheet it reads (_recomputed: the Accuracy review of U1, 2026-12-15,
    broke a right trail thirteen ways the rules above let pass), each lookup and rate is what the request's own
    database holds (_looked_up, with ``truth``: RequestTruth over the request database), every sheet shows its first
    RECORD_LINES lines of the ``lines`` it holds, and an answer's sheets come with the record of the run that made
    them. The checks made and not made are tallied in CHECKED.

    A heading over some lines ("North team"), or a note under them, is a line of the sheet and none of its list: where the
    sheets do not follow from an upload's lines as they lie, they are read again without those (``headless``, _upload), all of
    an answer's sheets one way."""
    from engine.deterministic.service import RECORD_LINES
    from engine.program.lowering import NUMBERED_STEPS

    tallied = CHECKED.copy()
    views = response.get("views") or []
    if response.get("error"):
        return []
    compared = _check_execution(response, evidence)
    if not views:
        retried = (response.get("check") or {}).get("state") == "retried"
        shown = (response.get("result") or {}).get("rows")
        decided = (response.get("deterministic") or {}).get("owed") is not None
        return compared if retried or (not decided and not shown) else compared + ["an answer with a Result shows no sheet"]
    broken = compared
    record = response.get("deterministic")
    owed = (record or {}).get("owed")
    if record is None:
        # a decided reading's sheets come with the record of the run that made them, which declares what it owes; an
        # answer without one could leave any sheet out unseen (the Accuracy review of U1, 2026-12-15)
        broken.append("the answer's sheets carry no record of the run that made them")
    elif owed is None and not response.get("decomposition"):
        broken.append("the run's record declares no sheets its reading owes")
    logical = [str(view.get("logical_name") or "") for view in views]
    for sheets in (owed or {}).get("stacked") or ():
        if not any(view.get("op") == "join" and _stack(view)[1] == list(sheets) for view in views):
            broken.append(f"the reading reads {sheets} together; no combined sheet reads each")
    for stage in (owed or {}).get("stages") or ():
        if not any(name == stage or name.endswith("_" + stage) for name in logical):
            broken.append(f"the reading owes a {stage} sheet; none is shown")
    for table in (owed or {}).get("combined") or ():
        joins = [view for view in views if view.get("op") == "join" and table in (view.get("inputs") or ())]
        if not joins:
            broken.append(f"the reading reads {table!r} through a key; no combined sheet reads it")
        # and shows, for each key it reads the table through, the column that reaches it: a side whose key column lost
        # it was read by no key check (the eleventh outside review, 2026-12-17)
        for view in joins:
            badges = [badge for badge in view.get("column_provenance") or () if isinstance(badge, dict) and badge.get("table") == table]
            through = {badge.get("through") for badge in badges}
            if (view.get("inputs") or [None])[0] == table and len(through) > 1:     # the table's own lines, beside those a key into the same table reaches
                through.discard(None)
            reached = {badge.get("through") for badge in badges if badge.get("reached_by")}
            if not through or through - reached:
                broken.append(f"{view.get('name')}: shows no key reaching {table!r}")
    # a table the reading reads laid out anew is a sheet of its own, and none is shown of a reading of the sheet as it lies
    laid = sorted(str(view.get("label")) for view in views if view.get("op") == "arrange")
    if owed is not None and laid != sorted(owed.get("arranged") or ()):
        broken.append(f"the reading reads its upload laid out as {sorted(owed.get('arranged') or ())}; the sheets show {laid}")
    # one step's sheets are numbered in the order their tabs show, "calculated" then "calculated 2": the conversion's
    # sheet, first, read "calculated 2" beside the question's own "calculated" after it (the Accuracy review of U1a.1)
    # a group with no bare name ("calculated_2", "calculated_3") is refused too (the Accuracy review of U1a.2, finding 6).
    # Only the trail's own stages are numbered so (lowering.py NUMBERED_STEPS): an absence's "absent_1", an anchor's
    # "anchored_1" and a merge's own id ("growth_2024", "top_5") are named, not numbered (the Accuracy review of
    # 40f606bb, finding 2)
    for stem in sorted({match.group(1) for match in map(_NUMBERED.fullmatch, logical)
                        if match and match.group(1).rsplit("_", 1)[-1] in NUMBERED_STEPS}):
        group = [name for name in logical if name == stem or ((match := _NUMBERED.fullmatch(name)) and match.group(1) == stem)]
        if group != [stem, *(f"{stem}_{number}" for number in range(2, len(group) + 1))]:
            broken.append(f"the {stem.replace('_', ' ')} sheets are numbered against the order of their tabs: {group}")
    names = {table["name"] for table in tables}
    # a word of the upload's own names (a table or a column "T1") is the person's, never a store table's id; so is a value
    # a label compares ("where Code = 't2'"). A cell anywhere is not: a cell "t0" let the tab "t0 calculated" pass (the
    # Accuracy review of U1a.2, finding 6)
    names_own = [str(text).lower() for table in tables for text in (table["name"], *table["columns"])]
    earlier: set[str] = set()
    uploads = {table["name"]: list(table["columns"]) for table in tables}
    seen = {column for columns in uploads.values() for column in columns}
    rowed: dict[str, tuple[str, float]] = {}     # {a sheet of the upload's lines, each branch's own: (its step, its rank)}
    headed = any(head == HEADING for view in views for _chip, head in _sheet(view)[0])
    drawn = {table["name"]: _under_headings(table) if headed else _upload(table, headless) for table in tables}
    for name, (headers, _rows, _lines) in drawn.items():
        if headers[0][1] == HEADING:     # its heading rows: a sheet that shows a heading of an upload with none is refused
            uploads[name] = [HEADING, *uploads[name]]
            seen.add(HEADING)
    written = {header: read for headers, rows, _lines in drawn.values() for header, read in _columns_read(headers, rows).items()}
    told = {name: _as_read(sheet, written) for name, sheet in drawn.items()}     # each sheet with its cells the numbers and the days they write
    # every text the uploads say, their titles and notes with their cells
    said = " ".join(" ".join(str(cell).split()) for table in tables for row in [*((table.get("grid") or {}).get("rows") or []), table["columns"], *table["rows"]]
                    for cell in row if cell is not None).casefold()
    views_by: dict[str, dict] = {}
    places = {table["name"]: _places(*_said_by(table), 2 if headed else headless) for table in tables}     # where each line of a sheet stands on its table
    whole = {table["name"]: table for table in tables}
    # {sheet: {upload: its columns there, (chip, header)}}: of an upload its own, and of a sheet over one laid out anew the
    # rearranged sheet's, where a line of the upload is a column
    as_uploaded = {upload: [(upload, column) for column in columns] for upload, columns in uploads.items()}
    stands = {upload: {upload: columns} for upload, columns in as_uploaded.items()}
    for view in views:
        op, name = view.get("op"), view.get("name")
        sheet = _sheet(view)
        read = list(view.get("inputs") or [])
        for chip in {str(badge.get("table")) for badge in view.get("column_provenance") or () if isinstance(badge, dict) and badge.get("kind") == "input"} - set(as_uploaded):
            # several sheets alike go by one name on the sheet that combines them and on each after it: together they hold every column of each
            stack = _stack(view)[1]
            as_uploaded[chip] = [(chip, column) for own_chip, column in sheet[0] if own_chip == chip
                                 and any(_masked(column) in map(_masked, uploads.get(one, ())) for one in stack)] if op == "join" else []
        stands[name] = {}
        for upload, columns in (item for one in read for item in stands.get(one, {}).items()):
            stands[name][upload] = list(dict.fromkeys([*stands[name].get(upload, ()), *columns]))
        if op == "arrange":
            if len(read) > 1 and all(one in whole for one in read):
                broken += _gathered_out(view, sheet, [whole[one] for one in read])
                stands[name] = {read[0]: sheet[0]}
                names_own += [str(head).lower() for _chip, head in sheet[0]]
            elif len(read) == 1 and read[0] in whole:
                broken += _rearranged(view, sheet, whole[read[0]])
                stands[name] = {read[0]: sheet[0]}
                names_own += [str(head).lower() for _chip, head in sheet[0]]
            else:
                broken.append(f"{name}: lays out {read}, not one upload")
        columns_of = {**as_uploaded, **stands[name]}
        held: dict[str, list[str]] = {}     # chip -> the headers it may show
        for chip, head in (header for columns in columns_of.values() for header in columns):
            held.setdefault(chip, []).append(head)
        if "sheet_columns" in view and len(view.get("sheet_columns") or []) != len(view.get("columns") or []):
            broken.append(f"{name}: incomplete calculation headers")
        if len(sheet[1]) != min(sheet[2], RECORD_LINES):
            broken.append(f"{name}: shows {len(sheet[1])} lines where it holds {sheet[2]}")
        if op == "arrange" or _stack(view)[1]:
            written.update(_columns_read(*sheet[:2]))
        told[name] = _as_read(sheet, written)
        alone = _melted(view) or _own_cells(view) or _own_items(view)     # a sheet of single cells: as the upload writes each
        broken += _recomputed(view, sheet if alone else told[name], [(read, (drawn if alone else told)[read]) for read in view.get("inputs") or [] if read in drawn],
                              decided=owed is not None, places=places.get(read[0]) if read else None)
        if op == "arrange" or op in ("cross", "convert", "world_join") and read and read[0] in places:
            places[name] = _places(sheet[1], beside=[at for at, (_chip, head) in enumerate(sheet[0]) if re.fullmatch(r"Heading \d+", head)]) if op == "arrange" else places[read[0]]
        broken += _looked_up(view, sheet, held, truth)
        if op == "convert":
            carried = [head for one in read if one in drawn for head in drawn[one][0]]
            broken += _read_out(view, sheet, said, {upload: _upload(shown, headless) if (shown := _as_shown(table)) is not table else drawn[upload] for upload, table in whole.items()}, carried)
            broken += _rolled_out(view, sheet, whole, {one: (stands.get(one, {}), drawn[one]) for one in read[1:] if one in drawn}, carried)
        if op in ("sort", "topn") and (view.get("inputs") or [None])[0] in drawn:
            ordered = view["inputs"][0]
            grouping = views_by.get(ordered)
            while grouping is not None and grouping.get("op") in ("convert", "filter", "cross") and (grouping.get("inputs") or [None])[0] in views_by:
                grouping = views_by[grouping["inputs"][0]]      # a figure worked out for each group, the groups that hold one kept
            below = (grouping.get("inputs") or [None])[0] if grouping is not None and grouping.get("op") == "group_agg" else None
            while (things := views_by.get(below)) is not None:     # the groups of a sheet of things each once stand in the order of the lines that name them, which that sheet's own rows do not
                while things is not None and things.get("op") in ("convert", "filter", "cross"):
                    things = views_by.get((things.get("inputs") or [None])[0])
                if things is None or things.get("op") != "group_agg":
                    break
                below = (things.get("inputs") or [None])[0]
            broken += _ordered(view, told[name], (ordered, told[ordered]), grouping is not None and grouping.get("op") == "group_agg", told.get(below))
        drawn[name] = sheet
        views_by[name] = view
        columns, provenance = view.get("columns") or [], view.get("column_provenance") or []
        headers = [_header(column, provenance[i] if i < len(provenance) else None) for i, column in enumerate(columns)]
        texts = [view.get("label") or "", *map(str, view.get("inputs") or []), *(chip for chip, _ in headers), *(head for _, head in headers)]
        texts += [cell for row in view.get("rows") or [] for cell in row if isinstance(cell, str)]
        named = sorted({match.group(1) for text in texts for match in _STORE_NAME.finditer(text)})
        if named:
            broken.append(f"{name}: a store name on the sheet: {named}")
        # the sheet's tab is its stage's name with the underscores as spaces, or, for a step the client names by its
        # label (a conversion's calculated sheet), the label itself: "t0 calculated" showed the orders table's id
        # (engine/program/lowering.py trail's named; the Chrome gate on U1a, 2026-12-16). Both are held: the contract
        # read the stage's name alone, and a label "t0 calculated" passed (the Accuracy review of U1a.1)
        for shown, compared in ((view.get("logical_name"), False), (view.get("label"), True)):
            if _names_a_store_table(shown, names_own, compared):
                broken.append(f"{name}: the sheet's tab names a store table: {shown!r}")
                break
        if not view.get("inputs"):
            # the client names a step's sources by its inputs, else by the tables its SQL reads: the store's own
            broken.append(f"{name}: names no input")
        unseen = [read for read in view.get("inputs") or [] if read not in names and read not in earlier]
        if unseen:
            broken.append(f"{name}: reads {unseen}, neither an upload nor an earlier sheet")
        earlier.add(name)
        for at, ((_chip, head), p) in enumerate(zip(headers, provenance)):
            if not isinstance(p, dict) or p.get("kind") != "reference":
                continue
            step = "convert" if p.get("operation") == "amount × rate" else "world_join"
            if head not in seen and op != step:
                broken.append(f"{name}: {head!r} first appears on a {op} sheet, not on the {step} that supplies it")
            days = [row[at] for row in view.get("rows") or [] if row[at] not in (None, "")]
            # the day each rate was published: within the ECB's series and never a Saturday or a Sunday, on which it
            # publishes none (Found 3, 2026-12-17: the trail showed the day a rate was looked up, a Sunday on formesign-contracts)
            if p.get("source") == "European Central Bank" and str(head).endswith(" rate date") and \
                    any(not (_ECB_FIRST <= str(day)[:10] <= date.today().isoformat())
                        or date.fromisoformat(str(day)[:10]).weekday() >= 5 for day in days):
                broken.append(f"{name}: {head!r} holds a day the European Central Bank published no rate on")
        # an upload's own column may be called "value" (formesign-contracts): only a header no upload holds is the plan's
        planned = sorted({head for chip, head in headers if (_PLAN_NAME.fullmatch(str(head)) or _PLAN_TOKEN.search(str(head)))
                          and head not in held.get(chip, ())})
        if planned:
            broken.append(f"{name}: a plan's own name heads a column: {planned}")
        stored = sorted({head for chip, head in headers if _storage_call().search(str(head)) and head not in held.get(chip, ())})
        if stored:
            broken.append(f"{name}: a formula names a function only the engine has: {stored}")
        if op in _STEP_RANK and all(one in rowed or one in names for one in read):
            # a side of a table a key reaches twice is headed by its key ("Discount (Plan)"), each side the upload's columns
            badges = [provenance[at] if at < len(provenance) and isinstance(provenance[at], dict) else {} for at in range(len(headers))]
            reads = op == "convert" and any(_reads_out(badge) and head not in seen for (_chip, head), badge in zip(headers, badges))
            rowed[name] = (op, _READ_RANK if reads else _STEP_RANK[op])
            # a step follows those it reads: of two branches, one that filters the customers and one that combines the
            # orders with them, neither comes before the other ("has every customer ordered", 2026-12-25)
            for before, previous in (rowed[one] for one in read if one in rowed):
                if rowed[name][1] < previous and not (before == "convert" and op in ("filter", "world_filter")):
                    broken.append(f"{name}: {op} after {before}, out of the grammar's order")
            shown = {(chip, head.removesuffix(f" ({badge['through']})") if badge.get("through") else head)
                     for (chip, head), badge in zip(headers, badges)}
            for upload, upload_columns in columns_of.items():
                if any(chip == upload for chip, _head in headers):
                    missing = [header[1] for header in upload_columns if header not in shown and header[1] != HEADING]
                    if missing:
                        broken.append(f"{name}: the upload {upload!r}'s columns {missing} are not on the sheet")
        label = view.get("label") or ""
        if op in ("filter", "world_filter", "time_filter"):
            for other in sorted({head for chip, head in headers if head and head in label}):
                if other not in seen and other not in _melted(view):     # a sheet of cells names its own two
                    broken.append(f"{name}: its label reads {other!r}, which no earlier sheet shows")
        if op == "convert":
            by_head = {head: i for i, (_chip, head) in enumerate(headers)}
            for i, p in enumerate(provenance):
                if not (p and p.get("operation") == "amount × rate"):
                    continue
                converted = headers[i][1]
                path = converted.rsplit(" → ", 1)[0]     # "Amount", or through a key "Rep → Quota", reps' "Quota"
                amount, rate = by_head.get(path, by_head.get(path.split(" → ")[-1])), by_head.get(f"{converted} rate")
                if amount is None or rate is None:
                    broken.append(f"{name}: {converted!r} is not shown beside its amount and its rate")
                    continue
                for row in told[name][1]:
                    a, r, c = _number(row[amount]), _number(row[rate]), _number(row[i])
                    if (c is None) != (a is None or r is None) or (c is not None and a * r != c):
                        broken.append(f"{name}: {row[amount]} × {row[rate]} is not {row[i]}")
                        break
        seen.update(head for _chip, head in headers)
    # Each condition a decided reading states runs as a filtered sheet or, keeping every line it read, is recorded with
    # its condition (engine/deterministic/service.py ``kept_whole``), which every line it read must meet: a trail that
    # left the filter out, its total and Result changed together to the upload's 5,160 for Ann's 100, passed every rule
    # on the views (the fifth outside review, 2026-12-15).
    kept_whole = (record or {}).get("kept_whole") or []
    for entry in kept_whole:
        stage, reads = entry.get("stage"), list(entry.get("reads") or [])
        if len(reads) != 1 or reads[0] not in drawn:
            broken.append(f"{stage}: said to keep every line of {reads!r}, which no sheet shows")
            continue
        read_headers, read_rows, read_lines = told[reads[0]]
        if entry.get("lines") != read_lines:
            broken.append(f"{stage}: said to keep every line of {reads[0]!r}, {entry.get('lines')} of its {read_lines}")
            continue
        if not entry.get("label"):
            broken.append(f"{stage}: kept every line of {reads[0]!r}, its condition not recorded")
            continue
        label, heads_of, lines_of = _with_places(entry["label"], read_headers, read_rows, places.get(reads[0]))
        atoms = _conditions(label, heads_of)
        if atoms is None:
            CHECKED["not made: a filter kept whole whose label it cannot read"] += 1
            continue
        if read_lines > len(read_rows):
            CHECKED["not made: a filter kept whole past the record's lines"] += 1
            continue
        verdicts = [[_holds(atom, row, heads_of) for atom in atoms] for row in lines_of]
        failed = next(((row, atom.group(0)) for row, line in zip(read_rows, verdicts)
                       for atom, verdict in zip(atoms, line) if verdict is False), None)
        if failed:
            broken.append(f"{stage}: said to keep every line of {reads[0]!r}, but {failed[0]} does not meet {failed[1]!r}")
        elif any(verdict is None for line in verdicts for verdict in line):
            CHECKED["not made: a filter kept whole on a cell it cannot read"] += 1
        else:
            CHECKED["filters kept whole on every line"] += 1
    if owed is not None:
        from engine.deterministic.service import RECORD_GUARD

        filtered = [view for view in views if view.get("op") in ("filter", "world_filter", "time_filter")
                    and view.get("label") != RECORD_GUARD]
        if len(filtered) + len(kept_whole) < int(owed.get("filters") or 0):
            broken.append(f"the reading keeps lines by {owed['filters']} conditions; {len(filtered)} filtered sheets show "
                          f"them and {len(kept_whole)} kept every line")
    # A column the Result renames is headed by the words of what its sheet says it computes: a total of 165 headed
    # "average" on the sheet and the Result together passed (the fifth outside review, 2026-12-15).
    from engine.deterministic.service import _SHEET_FUNCTIONS
    from engine.program.names import COLUMN_COUNT, COUNT_DISTINCT
    from engine.program.output import _AGG_WORDS, _DAY_WORDS, RANK_WORD, ordinal
    from engine.tables import StoreNames

    function_of = {sheet: program.lower() for program, sheet in _SHEET_FUNCTIONS.items()}
    for view in views:
        for at, (shown, computed) in enumerate(zip(view.get("columns") or [], view.get("sheet_columns") or [])):
            match = _AGGREGATE.fullmatch(str(computed)) or _PAIRED.fullmatch(str(computed))
            if match is None or shown == computed:
                continue
            own = any(match.groupdict().get("column") in held for held in uploads.values())
            if match.group("function") == "SUM" and not own and any(_around(match.group("column"), _MARKS[0])):     # the lines a test holds on, each its 1: "number of lines" over SUM(cell < 5)
                if not str(shown).startswith("number of "):
                    broken.append(f"{view.get('name')}: {shown!r} heads {computed!r}")
                continue
            if match.group("function") == "COUNT" and str(shown) == RANK_WORD:
                continue     # a place is a count: the lines or groups that stand before the named one, and itself
            if match.group("function") == "COUNT" and (match.group("column"), str(shown)) == (StoreNames.PEERS["_name"], _AGG_WORDS[COLUMN_COUNT]):
                continue     # the sheet's own columns, a line each, counted by their names
            word = _AGG_WORDS.get(COUNT_DISTINCT if match.groupdict().get("distinct") else function_of.get(match.group("function")))
            cells = [str(row[at]).strip() for row in view.get("rows") or [] if at < len(row) and str("" if row[at] is None else row[at]).strip()]
            if match.group("function") in ("MIN", "MAX") and all(_moment(cell) or _DAYISH.fullmatch(_spoken(cell)) for cell in cells):     # a day is the earliest or the latest, no lowest
                day = _DAY_WORDS[function_of[match.group("function")]]
                word = word if str(shown).startswith(word) and all(re.fullmatch(r"\d{1,2}/\d{1,2}", cell) for cell in cells) else day     # "3/4" may be a number of parts, and a blank either
            level = _LEVEL.fullmatch(match.group("arguments").rsplit(", ", 1)[-1]) if match.group("function") == "PERCENTILE" else None
            if level is not None:     # a percentile is headed by its percent: "90th percentile Score" over PERCENTILE(Score, 0.9)
                word = f"{ordinal(int(Decimal(level.group(0)) * 100))} {word}"
            if word is not None and str(shown) != word and not str(shown).startswith(word + " "):
                broken.append(f"{view.get('name')}: {shown!r} heads {computed!r}")
    declared = [view for view in views if view.get("is_output")]
    if len(declared) != 1:
        broken.append(f"expected exactly one output sheet, found {len(declared)}")
    output = declared[0] if declared else views[-1]
    if not response.get("decomposition") and owed is not None:
        required = {output.get("name")}
        for step in reversed(views):
            if step.get("name") in required:
                required.update(step.get("inputs") or ())
            else:
                broken.append(f"{step.get('name')}: no path to the Result")
    if output is not views[-1]:
        broken.append(f"the Result {output.get('name')} is not the last sheet")
    result = (response.get("result") or {}).get("rows")
    if "result" in response and result is None:
        broken.append("the Result has no rows field")
    if result is not None and output.get("lines") is not None and len(result) != output["lines"]:
        broken.append(f"the Result holds {len(result)} lines where the output declares {output['lines']}")
    headings = (response.get("result") or {}).get("columns")
    if headings is not None and list(headings) != list(output.get("columns") or []):
        broken.append("the Result headings differ from the displayed output")
    if result is not None and [[_number(cell) if _number(cell) is not None else cell for cell in row] for row in result[:RECORD_LINES]] != \
            [[_number(cell) if _number(cell) is not None else cell for cell in row] for row in (output.get("rows") or [])]:
        broken.append(f"the Result {result[:3]!r} is not its output sheet's rows")
    for way in (1, 2) if broken and not headless and any(_upload(table, 2)[2] < _upload(table)[2] for table in tables) else ():
        made = CHECKED.copy()
        CHECKED.clear()
        CHECKED.update(tallied)
        without = sheet_contract(response, tables, truth, evidence=evidence, headless=way)
        if not without:
            CHECKED["uploads read without their headings"] += 1
            return without
        CHECKED.clear()
        CHECKED.update(made)
    return broken


def _record_bytes(response) -> dict[str, int]:
    """The served answer's size in bytes with each sheet's first 50 or 500 lines, or every line it holds."""
    views = response.get("views") or []
    return {str(cut or "all"): len(json.dumps({**response, "views": [{**view, "rows": (view.get("rows") or [])[:cut]} for view in views]},
                                              default=str).encode("utf-8")) for cut in (50, 500, None)}


def main() -> int:
    if not os.environ.get("KB_PG_PASSWORD"):
        print("set KB_PG_PASSWORD")
        return 1
    from engine import request_timing
    from engine.knowledge import KnowledgeReasoner
    from engine.prepared import request_database
    from regress.live_schema import live_schema, served

    # Every line of each sheet, in this suite's own process: the record carries the first RECORD_LINES lines of a sheet
    # (what the workbook draws, beside "showing the first 50 of N rows"), and with every line the contract recomputes
    # each sheet whole in the form it is headed; at 50, 64 of 99 totals on the demos went unchecked (the Accuracy
    # review, 2026-12-15). The cut itself is held by web/tests/workbook_reference.test.js and the browser suite.
    import engine.deterministic.service as service

    service.RECORD_LINES = 10 ** 9
    Q = KnowledgeReasoner()
    schema = live_schema().name
    fails = []
    records = []
    modes = [
        mode.strip()
        for mode in os.environ.get(
            "EVAL_EXECUTION_MODES", "sql,python,verify,default"
        ).split(",")
        if mode.strip()
    ]
    unknown_modes = set(modes) - {"sql", "python", "verify", "auto", "default"}
    if unknown_modes:
        raise ValueError(f"unknown EVAL_EXECUTION_MODES: {sorted(unknown_modes)}")

    def serve(tables, question, *, schema, decomposition=None, modes=modes, active_sheet=None):
        responses = []
        for mode in modes:
            requested_mode = None if mode == "default" else mode
            token = request_timing.begin(f"dataset-{name}-{mode}")
            try:
                sheets_broken = []
                try:
                    # the request's own database stays open past the answer, so its sheets are checked against the
                    # mappings and knowledgebase rows the request held (RequestTruth)
                    with request_database() as database, observe_execution() as evidence:
                        response = served(schema, Q.serve, tables, question, schema,
                                          decomposition=decomposition, mode=requested_mode, active_sheet=active_sheet)
                        sheets_broken = sheet_contract(response, tables, RequestTruth(database), evidence=evidence)
                except Exception as exc:  # noqa: BLE001 — the matrix records backend failures
                    response = {"error": f"{type(exc).__name__}: {exc}"}
                record = {
                    "dataset": name,
                    "question": question,
                    "mode": mode,
                    "answer": _scalar(response),
                    "clarify": bool(response.get("clarify")),
                    "error": response.get("error"),
                    "reason": response.get("reason"),
                    "detail": response.get("detail"),     # a rejected decomposition's correction for its proposer
                    "execution": response.get("execution"),
                    "timings": request_timing.snapshot(),
                    "manifest": response.get("deterministic", {}).get("manifest"),
                    # the answer's size as served with each sheet's first 50 or 500 lines or all of them (the owner's
                    # choice of what a sheet carries), and each total the contract could not name a column of
                    "record_bytes": _record_bytes(response),
                    "unnamed": list(UNNAMED),
                    "unordered": list(UNORDERED),
                }
                UNNAMED.clear()
                UNORDERED.clear()
                records.append(record)
                if os.environ.get("EVAL_REPORT"):
                    Path(os.environ["EVAL_REPORT"]).write_text(
                        json.dumps({"complete": False, "records": records, "failures": fails},
                                   indent=2, default=str), encoding="utf-8",
                    )
                print(
                    json.dumps(
                        {
                            key: value
                            for key, value in record.items()
                            if key != "manifest"
                        },
                        default=str,
                    ),
                    flush=True,
                )
                fails.extend(f"{name} [{mode}] {question!r} sheets: {broken}" for broken in sheets_broken)
                if response.get("error"):
                    fails.append(f"{name} [{mode}] {question!r}: {response['error']}")
                elif response.get("result") is not None and (response.get("check") or {}).get("state") != "retried":
                    # A retried answer is the retry's one written SQLite query (engine/retry.py), run by neither
                    # deterministic emitter, so it names no backend; its rows are checked against that query's own
                    # (sheet_contract, _check_retry).
                    expected_mode = "python" if mode in {"auto", "default"} else mode
                    actual_mode = (response.get("execution") or {}).get("actual")
                    if actual_mode != expected_mode:
                        fails.append(
                            f"{name} [{mode}] {question!r}: expected backend "
                            f"{expected_mode!r}, got {actual_mode!r}"
                        )
                responses.append(response)
            finally:
                request_timing.end(token)
        if any(
            response.get("result") != responses[0].get("result")
            or bool(response.get("clarify")) != bool(responses[0].get("clarify"))
            for response in responses[1:]
        ):
            fails.append(f"{name}: separate mode requests disagree for {question!r}")
        return responses[0]

    on_disk = {d.name for d in DATASET_DIR.iterdir() if d.is_dir()}
    example_names = _manifest_names(EXAMPLE_MANIFEST)
    eval_names = _manifest_names(EVAL_MANIFEST)
    if not EXAMPLE_MANIFEST.exists():
        fails.append("missing customer-facing dataset.txt manifest")
    if not EVAL_MANIFEST.exists():
        fails.append("missing evaluation-only eval.txt manifest")
    if example_names & eval_names:
        fails.append(
            f"dataset names appear in both manifests: {sorted(example_names & eval_names)}"
        )
    manifest_names = example_names | eval_names
    for missing in sorted(manifest_names - on_disk):
        fails.append(f"manifest names missing dataset directory: {missing!r}")
    for unlisted in sorted(on_disk - manifest_names):
        fails.append(f"dataset directory is absent from both manifests: {unlisted!r}")
    for missing in sorted(on_disk - set(EXPECTED)):
        fails.append(
            f"dataset {missing!r} ships without a verified expectation in tests/test_datasets.py"
        )
    for ds_name in sorted(on_disk):
        if not (DATASET_DIR / ds_name / "eval.txt").exists():
            fails.append(
                f"dataset {ds_name!r} ships without eval.txt (follow-up coverage is required)"
            )
    # What the page offers is what is shipped, or a demo is asked here as nobody sends it (_tables).
    for unoffered in sorted(example_names ^ set(_home_page_files())):
        fails.append(f"dataset {unoffered!r} is in only one of dataset.txt and the home page's DATASETS")
    for ds_name, files in sorted(_home_page_files().items()):
        if ds_name in on_disk and sorted(files) != [file.name for file in _files_of(DATASET_DIR / ds_name)]:
            fails.append(f"dataset {ds_name!r}: the home page sends {sorted(files)}, and the directory holds {[file.name for file in _files_of(DATASET_DIR / ds_name)]}")
    for gone in sorted(set(EXPECTED) - on_disk):
        fails.append(
            f"expectation for {gone!r} names a dataset directory that no longer exists"
        )

    for name in sorted(on_disk & set(EXPECTED)):
        if os.environ.get("EVAL_DATASETS") and name not in os.environ[
            "EVAL_DATASETS"
        ].split(","):
            continue
        ds = DATASET_DIR / name
        prompt = (ds / "prompt.txt").read_text(encoding="utf-8").strip()
        if not prompt:
            fails.append(f"{name}: empty prompt.txt")
            continue
        kind, want = EXPECTED[name]
        decomposition_path = ds / "decomposition.json"
        decomposition = (
            json.loads(decomposition_path.read_text(encoding="utf-8"))
            if decomposition_path.exists()
            else None
        )
        asked = [(prompt, want, kind == "world+fx", decomposition, False)]
        res = serve(
            _tables(ds), prompt, schema=schema, decomposition=decomposition
        )
        got = _scalar(res)
        print(f"{name}: {prompt!r} -> {got} (exp ~{want}, {kind})")
        reason = grade_answer(res, want, fx=kind == 'world+fx')
        if reason:
            fails.append(f'{name}: {reason}')

        for question, expected in REWRITE_EXPECTATIONS.get(name, []):
            rewritten = serve(_tables(ds), question, schema=schema)
            rewritten_value = _scalar(rewritten)
            print(f"{name}: rewrite {question!r} -> {rewritten_value} (exp {expected})")
            reason = grade_answer(rewritten, expected)
            if reason:
                fails.append(f"{name} rewrite {question!r}: {reason}")

        # FOLLOW-UPS (eval.txt) — direct engine cases in file order. Conversational shorthand is
        # explicitly skipped here and belongs to the orchestrator/browser release path below.
        for question, expected, fx, chat_only in _eval_cases(ds) or []:
            if chat_only:
                print(
                    f"{name}: follow-up {question!r} SKIPPED here — orchestrated path only "
                    f"(requires a separate authenticated browser result; not verified here)"
                )
                continue
            asked.append((question, expected, fx, None, True))
            follow = serve(_tables(ds), question, schema=schema)
            answer = _scalar(follow)
            print(
                f"{name}: follow-up {question!r} -> {answer} (exp {'~' if fx else ''}{expected})"
            )
            reason = grade_answer(follow, expected, fx=fx, followup=True)
            if reason:
                fails.append(f"{name} follow-up {question!r}: {reason}")

        # WITH ANOTHER TAB IN VIEW. The same workbook in Google Sheets or Excel is sent with the tab on screen first: which
        # that is changes no answer that the workbook gives.
        for in_view in _with_each_other_tab_in_view(_tables(ds)):
            on_screen = in_view[0]["name"]
            for question, expected, fx, plan, followup in asked:
                turned = serve(in_view, question, schema=schema, decomposition=plan, modes=modes[-1:], active_sheet=on_screen)
                print(f"{name}: with {on_screen} in view {question!r} -> {_scalar(turned)} (exp {'~' if fx else ''}{expected})")
                reason = grade_answer(turned, expected, fx=fx, followup=followup)
                if reason:
                    fails.append(f"{name} with {on_screen} in view {question!r}: {reason}")

        # BESIDE SAVED REFERENCES. An account's references come with every request whose columns they join, and no suite
        # asked these questions beside any: in the browser test of 2026-12-29 "total amount of GBP orders in Europe" was
        # 1,889.31 for 810 in an account that has two. What the references say answers none of them, so each answer stands.
        saved = _saved_references(_tables(ds))
        for question, expected, fx, plan, followup in asked if saved else ():
            beside = serve([*_tables(ds), *saved], question, schema=schema, decomposition=plan, modes=modes[-1:])
            print(f"{name}: beside saved references {question!r} -> {_scalar(beside)} (exp {'~' if fx else ''}{expected})")
            reason = grade_answer(beside, expected, fx=fx, followup=followup)
            if reason:
                fails.append(f"{name} beside saved references {question!r}: {reason}")

    if os.environ.get("EVAL_REPORT"):
        Path(os.environ["EVAL_REPORT"]).write_text(
            json.dumps({"complete": True, "records": records, "failures": fails, "sheet_checks": dict(CHECKED)}, indent=2, default=str),
            encoding="utf-8",
        )
    print("\nsheet checks: " + "; ".join(f"{kind} {count}" for kind, count in sorted(CHECKED.items())))
    print(
        "\n"
        + (
            "PASS — selected dataset prompts and standalone eval cases (chat cases excluded)"
            if not fails
            else "FAIL:\n  " + "\n  ".join(fails)
        )
    )
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
