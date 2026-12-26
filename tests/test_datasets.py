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

import csv
import io
import json
import math
import os
import re
import sys
import subprocess
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from unittest.mock import patch
from datetime import date
from decimal import Decimal
from pathlib import Path

DATASET_DIR = Path(__file__).resolve().parents[1] / "web" / "public" / "dataset"
EXAMPLE_MANIFEST = DATASET_DIR / "dataset.txt"
EVAL_MANIFEST = DATASET_DIR / "eval.txt"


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




def _tables(ds: Path) -> list[dict]:
    tables = []
    for f in sorted(ds.glob("*.csv")):
        rows = list(csv.reader(io.StringIO(f.read_text(encoding="utf-8"))))
        tables.append({"name": f.stem, "columns": rows[0], "rows": rows[1:]})
    workbooks = sorted([*ds.glob("*.xlsx"), *ds.glob("*.xls")])
    if workbooks:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("workbook_fixture.js")), *map(str, workbooks)],
            capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
        )
        for workbook in json.loads(result.stdout):
            for sheet in workbook["sheets"]:
                rows = list(csv.reader(io.StringIO(sheet["csv"])))
                name = Path(workbook["file"]).stem if len(workbook["sheets"]) == 1 else sheet["name"]
                tables.append({"name": name, "columns": rows[0], "rows": rows[1:]})
    return tables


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
_STEP_RANK = {"join": 2, "world_join": 3, "filter": 4, "world_filter": 4, "time_filter": 4, "convert": 5}
# a store's name in a header, a label, an input or a cell (engine/program/store.py): a table `_t0`, a line column, a
# stored form `c3_f`, a trail side `_t0_lookup`, SQLite's row id
_STORE_NAME = re.compile(r"(?<![A-Za-z0-9])(_[tfn]\d+(?:_\w+)?|_role|_line|_label(?:_len)?|_section(?:_text|_path)?|rowid|c\d+_[tfndwo])(?![A-Za-z0-9])")
_STAGE_TABLE_ID = re.compile(r"t\d+", re.IGNORECASE)     # a store table's id, a word of a stage's name or its tab
_STAGE_SIDE_ID = re.compile(r"(?<![0-9A-Za-z])_?t_\d+", re.IGNORECASE)    # a side's id: "t_1" of "t_1_calculated"
_COMPARED = re.compile(r"(=|<>|<|>|\blike|\bin\s*\(|,)\s*'[^']*'", re.IGNORECASE)    # a value a label compares: "Tier = 'Gold'"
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
    return str(cell).strip().casefold()


def _number(cell):
    from decimal import Decimal, InvalidOperation

    if cell is None or cell == "":
        return None
    try:
        return Decimal(str(cell).replace(",", "").strip())
    except InvalidOperation:
        return None


_AGGREGATE = re.compile(r"(?P<function>SUM|AVERAGE|MIN|MAX|COUNT|MEDIAN|STDEV)\((?P<distinct>DISTINCT )?(?P<column>.+)\)")
# a figure of two arguments, headed as a spreadsheet writes it (engine/deterministic/service.py _formulas): a
# percentile's column and how far up its numbers it stands ("PERCENTILE(Score, 0.9)" is the 90th), a correlation's two
# columns ("CORREL(Score, Bonus)")
_PAIRED = re.compile(r"(?P<function>PERCENTILE|CORREL)\((?P<arguments>.+)\)")
_LEVEL = re.compile(r"0\.\d+")
# a key a grouping computes from a date column, headed in words (engine/deterministic/service.py DATE_KEYS): "orders
# per month" by "month of order_date" ('2026-08'), "year of order_date" (2026), "calendar month of order_date" (8),
# "day of the week of order_date" (the day's name, which its sheets show; in order Monday to Sunday)
_DATE_PART = re.compile(r"(?P<part>calendar month|month|year|day of the week|hour of the day) of (?P<column>.+)")
# an ISO day with a time of day after it, a zone in marks and digits at most ("2023-01-09 18:00:35+00:00"): the
# contract's own reading, apart from the engine's (engine/program/semantics.py cell_time)
_TIMED_DAY = re.compile(r"(?P<day>\d{4}-\d{2}-\d{2})[T ](?P<hour>\d{1,2}):\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:[Zz]|[+-]\d{1,2}(?::?\d{2})?)?")
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")     # the contract's own, by date.weekday()
# a figure counted from a text column's cells, headed in words (engine/tables.py StoreNames.column): "the average length
# of a name" totals "number of characters of Name", which no sheet shows as a column of its own; the contract counts it
# from the column the sheet does show (2026-12-23: a total of lengths was a figure it could not name)
_LENGTH = re.compile(r"number of (?P<unit>characters|words) of (?P<column>.+)")
_ATOM = re.compile(r"(?P<column>.+?) (?:(?P<empty>is (?:not )?empty)|(?P<reading>is (?:not )?a (?:number|date))"
                   r"|(?P<op><=|>=|!=|<>|=|<|>) (?P<value>'(?:[^']|'')*'|-?\d+(?:\.\d+)?))")
_GROUPED = re.compile(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d*)?")


def _reads_as(reading, cell):
    """Whether a cell is a number ("a number") or a date ("a date") as a filter's label says, read apart from the
    engine: a blank or a cell with no digit ("n/a", "Paris", "-") is neither; a plain decimal ("1,200", "-3.5") is a
    number and an ISO day a date. None for a cell with digits the contract does not read ("$5", "12%", "3/4/2026"):
    the engine's reading may take it, and the contract does not guess (engine/tables.py StoreNames.reading)."""
    text = "" if cell is None else str(cell).strip()
    if not any(character.isdigit() for character in text):
        return False
    if reading == "a number":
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


def _date_part(part, cell):
    """A date cell's month ('2026-01'), year (2026), calendar month (1) or day of the week ('Monday'), as the engine's
    DatePart reads an ISO day and its sheets show it (``part`` as _DATE_PART reads a header): None for a blank, UNKNOWN
    for a cell the contract reads no ISO day in. Its hour of the day (0 to 23) where the cell shows a time after its
    day, UNKNOWN where it shows none (a sheet prints a date as its day)."""
    text = "" if cell is None else str(cell).strip()
    if not text:
        return None
    if part == "hour of the day":
        timed = _TIMED_DAY.fullmatch(text)
        return Decimal(int(timed.group("hour"))) if timed is not None else UNKNOWN
    try:
        day = date.fromisoformat(text[:10])
    except ValueError:
        return UNKNOWN
    if part == "month":
        return f"{day.year:04d}-{day.month:02d}"
    if part == "day of the week":
        return _DAYS[day.weekday()]
    return Decimal(day.year if part == "year" else day.month)


def _cell(cell):
    """A cell as two sheets showing one value agree on it: blank as None, a figure as its Decimal, text as written, and
    an ISO day with a time of day after it as the day, which is how every sheet prints a date (engine/program/semantics.py
    cell_text; a column of times, 2026-12-23)."""
    if cell is None or str(cell).strip() == "":
        return None
    timed = _TIMED_DAY.fullmatch(str(cell).strip())
    if timed is not None:
        return timed.group("day")
    number = _number(cell)
    return number if number is not None else str(cell).strip()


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


def _upload(table):
    """An upload as a sheet: its columns under its own chip, its lines that hold any cell."""
    rows = [list(row) for row in table["rows"] if any(str(cell).strip() for cell in row if cell is not None)]
    return [(table["name"], column) for column in table["columns"]], rows, len(rows)


def _by_head(headers):
    """{header -> its first position}, a header read without its chip (a shaping sheet's columns carry none)."""
    found: dict[str, int] = {}
    for at, (_chip, head) in enumerate(headers):
        found.setdefault(head, at)
    return found


def _lines_of(rows, positions):
    return [tuple(_cell(row[at]) if at < len(row) else None for at in positions) for row in rows]


def _close(shown, figure) -> bool:
    """Whether a shown figure is ``figure`` as drawn: equal, or within its own last place's rounding."""
    value = _number(shown)
    if value is None or figure is None:
        return value is None and figure is None
    exponent = value.as_tuple().exponent
    places = -exponent if isinstance(exponent, int) and exponent < 0 else 0
    return abs(value - figure) <= Decimal(5) * Decimal(10) ** (-places - 1) + abs(figure) * Decimal("1e-12")


def _conditions(label):
    """A filter label's conditions, each a match of _ATOM, or None where the label is no plain conjunction the contract
    reads (an "or", a parenthesis, a condition it cannot parse)."""
    text = label[len("where "):] if label.startswith("where ") else label
    parts, current, quoted = [], "", False
    at = 0
    while at < len(text):
        if text[at] == "'":
            quoted = not quoted
        if not quoted and text.startswith(" and ", at):
            parts.append(current)
            current, at = "", at + len(" and ")
            continue
        if not quoted and (text.startswith(" or ", at) or text[at] in "()"):
            return None
        current += text[at]
        at += 1
    parts.append(current)
    atoms = [_ATOM.fullmatch(part.strip()) for part in parts if part.strip()]
    return atoms if atoms and all(atoms) else None


def _holds(atom, row, headers):
    """Whether a line meets one condition of a filter's label; None where no shown column has its name."""
    at = _by_head(headers).get(atom.group("column"))
    counted = _LENGTH.fullmatch(atom.group("column")) if at is None else None
    if counted is not None and counted.group("column") in _by_head(headers) and atom.group("op") and _number(atom.group("value")) is not None:
        # a text's length against a number: counted from the column the sheet shows; a blank or a figure has none
        at = _by_head(headers)[counted.group("column")]
        length = _length(counted.group("unit"), row[at] if at < len(row) else None)
        value = _number(atom.group("value"))
        return length is not None and {"=": length == value, "!=": length != value, "<>": length != value, "<": length < value, "<=": length <= value,
                                       ">": length > value, ">=": length >= value}[atom.group("op")]
    if at is None:
        return None
    cell = _cell(row[at] if at < len(row) else None)
    if atom.group("empty"):
        return (cell is None) == (atom.group("empty") == "is empty")
    if atom.group("reading"):
        kind = "a number" if atom.group("reading").endswith("number") else "a date"
        verdict = _reads_as(kind, row[at] if at < len(row) else None)
        return None if verdict is None else verdict != atom.group("reading").startswith("is not ")
    if cell is None:
        return False
    literal = atom.group("value")
    value = literal[1:-1].replace("''", "'") if literal.startswith("'") else literal
    if _number(value) is not None and isinstance(cell, Decimal):
        value = _number(value)
    elif isinstance(cell, Decimal) or _number(value) is not None:
        value, cell = str(value).casefold(), str(row[at]).strip().casefold()
    else:
        value, cell = str(value).casefold(), str(cell).casefold()
    return {"=": cell == value, "!=": cell != value, "<>": cell != value, "<": cell < value, "<=": cell <= value,
            ">": cell > value, ">=": cell >= value}[atom.group("op")]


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


def _figure(function, cells, distinct=False, second=None):
    """An aggregate's figure over a column's cells as the sheet's function computes it; UNKNOWN over text it does not
    order or add. ``second`` is the other argument of a figure of two: a PERCENTILE's level (0.9 for the 90th), a
    CORREL's other column's cells, line beside line."""
    if function == "CORREL":
        return _correlation(cells, second)
    present = [cell for cell in cells if cell is not None]
    if distinct:
        present = list(dict.fromkeys(present))
    if function == "COUNT":
        return Decimal(len(present))
    numbers = [cell for cell in present if isinstance(cell, Decimal)]
    if len(numbers) != len(present):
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
    if view.get("op") not in ("filter", "world_filter", "time_filter"):
        return {}
    return {str(badge["column"]): at for at, badge in enumerate(view.get("column_provenance") or [])
            if isinstance(badge, dict) and badge.get("kind") == "derived" and badge.get("operation") == "cells" and badge.get("column")}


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
    atoms = _conditions(head[len(RUN):])
    if atoms is None or read_lines > len(read_rows) or len(rows) != 1:
        CHECKED["not made: a run whose condition or lines it cannot read"] += 1
        return []
    CHECKED["runs recomputed"] += 1
    longest = current = 0
    for row in read_rows:
        current = current + 1 if all(_holds(atom, row, read_headers) is True for atom in atoms) else 0
        longest = max(longest, current)
    return [] if _close(rows[0][0], Decimal(longest)) else [f"{name}: {rows[0][0]} where {read_name!r} holds {longest} lines in a row meeting it"]


def _recomputed(view, sheet, sources, decided=False) -> list[str]:
    """What one sheet breaks of its step recomputed from the sheets it reads (the Accuracy review of U1, 2026-12-15: a
    trail whose lookup dropped a line, whose filter kept a Japan line under "France", whose rate read 1.2, whose total
    read 999 passed every rule on its views). A lookup, rates or calculated sheet holds exactly its input's lines, the
    columns both show cell for cell; a combined sheet holds its first table's lines, each table's columns a line of that
    table; a filter's lines are its input's lines that meet its label's conditions, those it drops do not, and it drops
    one; a total's figures are its function over the column it names on the sheet it reads, group by group; a selection
    or an ordering shows its input's lines, the top lines lines of its input. A check that needs a line past the
    record's first 50 is not made, and is counted not made."""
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
    if op in ("world_join", "convert", "sort", "select"):
        if op in ("sort", "select"):
            there = _by_head(read_headers)
            pairs = [(at, there[head]) for at, (_chip, head) in enumerate(headers) if head in there]
        else:
            there = {header: at for at, header in reversed(list(enumerate(read_headers)))}
            pairs = [(at, there[header]) for at, header in enumerate(headers) if header in there]
        if lines != read_lines:
            broken.append(f"{name}: {lines} lines from {read_name!r}'s {read_lines}")
        if pairs:
            mine, theirs = _lines_of(rows, [a for a, _ in pairs]), _lines_of(read_rows, [b for _, b in pairs])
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
    elif op == "join":
        if lines != read_lines:
            broken.append(f"{name}: {lines} lines from {read_name!r}'s {read_lines}")
        # a table a key reaches twice is two sides, each headed by its key ("Discount (Plan)": engine/tables.py
        # StoreNames._sides_through), and each side's columns are a line of that table by its own key: read as one,
        # the Plan's tier and the customer's were "no line of 'tiers'" (the Accuracy review's C3 and D3, 2026-12-16)
        provenance = view.get("column_provenance") or []
        through = [(provenance[at] or {}).get("through") if at < len(provenance) else None for at in range(len(headers))]
        drawn = [(chip, head.removesuffix(f" ({key})") if key else head) for (chip, head), key in zip(headers, through)]
        for source_name, (source_headers, source_rows, source_lines) in sources:
            there = {header: at for at, header in reversed(list(enumerate(source_headers)))}
            for key in sorted({key for at, key in enumerate(through) if drawn[at] in there}, key=lambda key: key or ""):
                pairs = [(at, there[header]) for at, header in enumerate(drawn) if header in there and through[at] == key]
                if not pairs or source_lines > len(source_rows):
                    CHECKED["not made: a combined table past 50 lines"] += 1
                    continue
                CHECKED["combined lines"] += 1
                held = set(_lines_of(source_rows, [b for _, b in pairs]))
                stray = [line for line in _lines_of(rows, [a for a, _ in pairs]) if any(cell is not None for cell in line) and line not in held]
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
        mine = _lines_of(rows, [a for a, _ in pairs])
        if read_lines <= len(read_rows):
            CHECKED["kept lines are input lines"] += 1
            extra = Counter(mine) - Counter(_lines_of(read_rows, [b for _, b in pairs]))
            if extra:
                broken.append(f"{name}: {list(next(iter(extra)))} is no line of {read_name!r}")
        if op != "topn" and lines >= read_lines and not view.get("is_output"):
            broken.append(f"{name}: drops no line of {read_name!r}'s {read_lines}")
        atoms = _conditions(view.get("label") or "") if op != "topn" else None
        if op != "topn" and atoms is None:
            CHECKED["not made: a filter label it cannot read"] += 1
        if atoms:
            CHECKED["filter conditions on kept lines"] += 1
            for row in rows:
                failed = [atom.group(0) for atom in atoms if _holds(atom, row, headers) is False]
                if failed:
                    broken.append(f"{name}: keeps {row} which does not meet {failed[0]!r}")
                    break
            verdicts = [[_holds(atom, row, read_headers) for atom in atoms] for row in read_rows]
            if whole and all(verdict is not None for line in verdicts for verdict in line):
                CHECKED["filter conditions on dropped lines"] += 1
                meeting = [row for row, line in zip(read_rows, verdicts) if all(line)]
                expected = _lines_of(meeting, [b for _, b in pairs])
                if Counter(mine) != Counter(expected):
                    broken.append(f"{name}: not the lines of {read_name!r} that meet {view.get('label')!r}: {_first_difference(mine, expected)}")
    elif op == "group_agg":
        there = _by_head(read_headers)
        keys, figures = [], []
        for at, (_chip, head) in enumerate(headers):
            match = _AGGREGATE.fullmatch(head)
            counted = _LENGTH.fullmatch(match.group("column")) if match else None
            paired = _two_arguments(head, there)
            if head == "number of lines":
                figures.append((at, "LINES", None, False, None, None))
            elif paired is not None:     # a percentile with its level, a correlation with its other column
                figures.append((at, paired[0], paired[1], False, None, paired[2]))
            elif match and match.group("column") in there:
                figures.append((at, match.group("function"), there[match.group("column")], bool(match.group("distinct")), None, None))
            elif counted is not None and counted.group("column") in there:     # a total of a text column's lengths
                figures.append((at, match.group("function"), there[counted.group("column")], bool(match.group("distinct")), counted.group("unit"), None))
            elif head in there:
                keys.append((at, there[head], None))
            elif (part := _DATE_PART.fullmatch(head)) and part.group("column") in there:
                keys.append((at, there[part.group("column")], part.group("part")))
            else:
                UNNAMED.append(f"{name}: {head}")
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
        def key_of(row):
            return tuple(_cell(row[b]) if part is None else _date_part(part, row[b]) for _, b, part in keys)

        if any(cell is UNKNOWN for row in read_rows for cell in key_of(row)):
            CHECKED["not made: a date key it reads no day of"] += 1
            return broken
        CHECKED["totals recomputed"] += 1
        groups: dict[tuple, list] = {}
        for row in read_rows:
            groups.setdefault(key_of(row), []).append(row)
        if not keys:
            groups.setdefault((), [])
        expected = {key: [Decimal(len(members)) if function == "LINES"
                          else _figure(function, [_cell(member[b]) if unit is None else _length(unit, member[b]) for member in members], distinct,
                                       [_cell(member[second]) for member in members] if function == "CORREL" else second)
                          for _at, function, b, distinct, unit, second in figures] for key, members in groups.items()}
        actual_keys = Counter(tuple(_cell(row[a]) for a, _, _ in keys) for row in rows)
        if actual_keys != Counter(expected.keys()):
            broken.append(f"{name}: group keys or multiplicities differ from {read_name!r}")
        if lines != len(expected):
            broken.append(f"{name}: {lines} lines where {read_name!r} holds {len(expected)} groups")
        for row in rows:
            key = tuple(_cell(row[a]) for a, _, _ in keys)
            if key not in expected:
                broken.append(f"{name}: {list(key)} is no group of {read_name!r}")
                continue
            for (at, _function, _b, _distinct, _unit, _second), figure in zip(figures, expected[key]):
                if figure is not UNKNOWN and not _close(row[at], figure):
                    broken.append(f"{name}: {headers[at][1]} reads {row[at]} where {read_name!r} gives {figure}")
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
    unshown = [str(term.get("by")) for term in order
               if term.get("by") is None and not term.get("line") or term.get("by") is not None and term["by"] not in there]
    if unshown:
        CHECKED["not made: an ordering by a column no sheet shows"] += 1
        UNORDERED.append(f"{name}: {', '.join(unshown)}")
        return []
    first_line = None
    if any(term.get("line") for term in order) and grouped and grouped_from is None:
        CHECKED["not made: a group's first line on a sheet not shown"] += 1
        return []
    if any(term.get("line") for term in order) and grouped:
        below_headers, below_rows, below_lines = grouped_from
        below = _by_head(below_headers)
        keys = []     # (its column on the grouped sheet, on the sheet below, the date part it groups that column by)
        for at, (_chip, head) in enumerate(read_headers):
            part = _DATE_PART.fullmatch(head)
            if head in below and not _AGGREGATE.fullmatch(head):
                keys.append((at, below[head], None))
            elif part and part.group("column") in below:
                keys.append((at, below[part.group("column")], part.group("part")))
        if below_lines > len(below_rows) or not keys:
            CHECKED["not made: a group's first line past 50 lines"] += 1
            return []
        firsts: dict[tuple, int] = {}
        for at, row in enumerate(below_rows):
            cells = [row[b] if b < len(row) else None for _, b, _ in keys]
            firsts.setdefault(tuple(_cell(cell) if part is None else _date_part(part, cell) for cell, (_, _, part) in zip(cells, keys)), at)
        first_line = [firsts.get(line) for line in _lines_of(read_rows, [a for a, _, _ in keys])]

    def ranked(term, row):
        """The cell a term ranks a line by; a day of the week by its place in the week, as its ordering reads it."""
        cell = _cell(row[there[term["by"]]])
        part = _DATE_PART.fullmatch(term["by"])
        return _DAYS.index(cell) if part and part.group("part") == "day of the week" and cell in _DAYS else cell

    def key(at):
        row = read_rows[at]
        return [(first_line[at] if first_line is not None else at) if term.get("line") else ranked(term, row) for term in order]

    def compare(a, b, terms):
        for term, x, y in zip(terms, a, b):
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
    for at, line in enumerate(_lines_of(read_rows, [b for _, b in pairs])):
        where.setdefault(line, []).append(at)
    matched = [where[line].pop(0) for line in _lines_of(rows, [a for a, _ in pairs]) if where.get(line)]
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
        limit, offset, ties = int(view["limit"]), int(view.get("offset") or 0), int(view.get("ties") or 0)
        ranking = order[:ties] if ties else order

        def better(at, terms):
            return sum(1 for other in everyone if other != at and compare(everyone[other][:len(terms)], everyone[at][:len(terms)], terms) < 0)

        if ties:
            expected = [at for at in everyone if better(at, ranking) < limit]
        else:
            expected = None
            if len(matched) != min(limit, max(0, len(read_rows) - offset)):
                broken.append(f"{name}: keeps {len(matched)} lines where its order keeps {min(limit, max(0, len(read_rows) - offset))}")
            for at in matched:
                level = sum(1 for other in everyone if other != at and compare(everyone[other], everyone[at], order) <= 0)
                if better(at, order) >= offset + limit or level < offset:
                    broken.append(f"{name}: keeps {read_rows[at]}, which its order does not put among lines {offset + 1} to {offset + limit}")
                    break
        if expected is not None:
            mine, theirs = _lines_of(rows, [a for a, _ in pairs]), _lines_of([read_rows[at] for at in expected], [b for _, b in pairs])
            if Counter(mine) != Counter(theirs):
                broken.append(f"{name}: not the lines its order puts first ({limit}, ties kept): {_first_difference(mine, theirs)}")
    except TypeError:
        CHECKED["not made: an ordering over text and figures together"] += 1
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

    def observe(record, columns, rows):
        evidence.append(deepcopy({
            "views": record.get("views", []),
            "kept_whole": record.get("kept_whole", []),
            "owed": record.get("owed"),
            "columns": list(columns),
            "rows": [list(row) for row in rows],
        }))
        return original(record, columns, rows)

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


def sheet_contract(response, tables, truth=None, *, evidence=None) -> list[str]:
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
    reach, rates and calculated sheets for a converted amount, a combined sheet reading each table a key reaches. A
    trail of the total alone, its input re-pointed at the upload, broke no rule the views alone could state.

    Every sheet is its step recomputed from the sheet it reads (_recomputed: the Accuracy review of U1, 2026-12-15,
    broke a right trail thirteen ways the rules above let pass), each lookup and rate is what the request's own
    database holds (_looked_up, with ``truth``: RequestTruth over the request database), every sheet shows its first
    RECORD_LINES lines of the ``lines`` it holds, and an answer's sheets come with the record of the run that made
    them. The checks made and not made are tallied in CHECKED."""
    from engine.deterministic.service import RECORD_LINES
    from engine.program.lowering import NUMBERED_STEPS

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
            reached = {badge.get("through") for badge in badges if badge.get("reached_by")}
            if not through or through - reached:
                broken.append(f"{view.get('name')}: shows no key reaching {table!r}")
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
    shaped = False
    ranks = []
    drawn = {table["name"]: _upload(table) for table in tables}
    views_by: dict[str, dict] = {}
    for view in views:
        op, name = view.get("op"), view.get("name")
        sheet = _sheet(view)
        if "sheet_columns" in view and len(view.get("sheet_columns") or []) != len(view.get("columns") or []):
            broken.append(f"{name}: incomplete calculation headers")
        if len(sheet[1]) != min(sheet[2], RECORD_LINES):
            broken.append(f"{name}: shows {len(sheet[1])} lines where it holds {sheet[2]}")
        broken += _recomputed(view, sheet, [(read, drawn[read]) for read in view.get("inputs") or [] if read in drawn],
                              decided=owed is not None)
        broken += _looked_up(view, sheet, uploads, truth)
        if op in ("sort", "topn") and (view.get("inputs") or [None])[0] in drawn:
            read = view["inputs"][0]
            grouping = views_by.get(read)
            below = (grouping.get("inputs") or [None])[0] if grouping is not None and grouping.get("op") == "group_agg" else None
            broken += _ordered(view, sheet, (read, drawn[read]), grouping is not None and grouping.get("op") == "group_agg", drawn.get(below))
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
                          and head not in uploads.get(chip, ())})
        if planned:
            broken.append(f"{name}: a plan's own name heads a column: {planned}")
        stored = sorted({head for chip, head in headers if _storage_call().search(str(head)) and head not in uploads.get(chip, ())})
        if stored:
            broken.append(f"{name}: a formula names a function only the engine has: {stored}")
        row_level = op in _STEP_RANK and not shaped
        if op not in _STEP_RANK:
            shaped = True
        if row_level:
            ranks.append((op, name, view.get("label") or ""))
            # a side of a table a key reaches twice is headed by its key ("Discount (Plan)"), each side the upload's columns
            badges = [provenance[at] if at < len(provenance) and isinstance(provenance[at], dict) else {} for at in range(len(headers))]
            shown = {(chip, head.removesuffix(f" ({badge['through']})") if badge.get("through") else head)
                     for (chip, head), badge in zip(headers, badges)}
            for upload, upload_columns in uploads.items():
                if any(chip == upload for chip, _head in headers):
                    missing = [column for column in upload_columns if (upload, column) not in shown]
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
                for row in view.get("rows") or []:
                    a, r, c = _number(row[amount]), _number(row[rate]), _number(row[i])
                    if (c is None) != (a is None or r is None) or (c is not None and a * r != c):
                        broken.append(f"{name}: {row[amount]} × {row[rate]} is not {row[i]}")
                        break
        seen.update(head for _chip, head in headers)
    order = [_STEP_RANK[op] for op, _name, _label in ranks]
    for (op, name, label), (before, _before_name, _l), rank, previous in zip(ranks[1:], ranks, order[1:], order):
        if rank < previous and not (before == "convert" and op in ("filter", "world_filter")):
            broken.append(f"{name}: {op} after {before}, out of the grammar's order")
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
        read_headers, read_rows, read_lines = drawn[reads[0]]
        if entry.get("lines") != read_lines:
            broken.append(f"{stage}: said to keep every line of {reads[0]!r}, {entry.get('lines')} of its {read_lines}")
            continue
        if not entry.get("label"):
            broken.append(f"{stage}: kept every line of {reads[0]!r}, its condition not recorded")
            continue
        atoms = _conditions(entry["label"])
        if atoms is None:
            CHECKED["not made: a filter kept whole whose label it cannot read"] += 1
            continue
        if read_lines > len(read_rows):
            CHECKED["not made: a filter kept whole past the record's lines"] += 1
            continue
        verdicts = [[_holds(atom, row, read_headers) for atom in atoms] for row in read_rows]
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
    from engine.program.names import COUNT_DISTINCT
    from engine.program.output import _AGG_WORDS, RANK_WORD, ordinal

    function_of = {sheet: program.lower() for program, sheet in _SHEET_FUNCTIONS.items()}
    for view in views:
        for shown, computed in zip(view.get("columns") or [], view.get("sheet_columns") or []):
            match = _AGGREGATE.fullmatch(str(computed)) or _PAIRED.fullmatch(str(computed))
            if match is None or shown == computed:
                continue
            if match.group("function") == "COUNT" and str(shown) == RANK_WORD:
                continue     # a place is a count: the lines or groups that stand before the named one, and itself
            word = _AGG_WORDS.get(COUNT_DISTINCT if match.groupdict().get("distinct") else function_of.get(match.group("function")))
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

    def serve(tables, question, *, schema, decomposition=None):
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
                                          decomposition=decomposition, mode=requested_mode)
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
            follow = serve(_tables(ds), question, schema=schema)
            answer = _scalar(follow)
            print(
                f"{name}: follow-up {question!r} -> {answer} (exp {'~' if fx else ''}{expected})"
            )
            reason = grade_answer(follow, expected, fx=fx, followup=True)
            if reason:
                fails.append(f"{name} follow-up {question!r}: {reason}")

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
