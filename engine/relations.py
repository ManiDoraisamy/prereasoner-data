"""Multi-table relating: per-table row DEDUP and the keys between tables, read by a learned head and no word list.

A key is a column of one table (the child) whose values name the rows of another table, through a column of that table
whose cells are all filled and all distinct (the parent). Every child column and every parent column of another table
is a candidate, and the key head (engine/data/key_head.json, gradient-boosted trees fitted by training/keys on the
declared keys of Spider's and BIRD's training databases, each in three readings) gives each candidate the probability
that it is a key, from named features of the two columns:

  - values: the share of the child's distinct values the parent holds, exactly as the executed join compares them
    (``join_keys``) and once their format is set aside (``format_key``: a number by its value, a day by its date, a
    text by its letters and digits); the share of the parent's values the child names; for two text columns whose
    formats already agree on MEANING_GATE of a draw of the child's cells, the share whose nearest parent value by
    meaning (bge-m3, the stock reader's vectors: engine/prepared.py input_vectors) stands at a floor and ahead of the next;
  - the columns themselves: their distinct counts, whether the child repeats, its blanks, the shape of its values
    (whole numbers, their range against the parent's, the length of its texts and the digits in them), its place;
  - names: the character trigrams the child's header shares with the parent's table name, the parent column's header
    and its own table's name;
  - rivals: how many other parents hold the child's values, and how far this one is ahead of the next.

Each child column takes its most probable parent when that probability is the head's threshold or more. A key whose
exact share is ``min_incl`` or more joins as the executed SQL compares it; one the format or meaning matches only is
``mapped``: its join reads the child cell's parent value (``key_mapping``), never the cell itself. Where no column of the
other table names its rows alone and no key relates the two, two columns may together (``paired_keys``).

Table form: {"name": str, "columns": [str], "rows": [[val, ...], ...]} (rows aligned to columns).
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import math
import random
import re
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import combinations
from math import isfinite

import numpy as np

from engine.config import DATA_DIR
from engine.numeric import canonical_decimal, parse_decimal, stored_as_numbers
from engine.sheet.families import one_schema

# One served question derives the same tables up to ten times (the decomposition probe, compose, the
# delegate and its fallbacks): a 6-tab, 34,500-row subscriptions workbook spent 52 s of a request on FK
# discovery, and built its planner schema and schema graph four times each (2026-10-04). Each is a pure
# function of the tables' content, so within one request (`request_memo`) a repeat reuses the first result.
#
# A person then asks the same sheet one question after another, and each request derived it again: 5.7 to 8.7 s of
# every question on a 500,000-cell workbook on Cloud Run (2026-10-31). The process keeps the latest derivations too
# (`_KEPT`): the key is the content, so a request only ever reuses what its own cells derive. About 240 bytes a cell
# were measured over a workbook's three derivations, and each derivation counts the workbook's cells: 12,000,000
# keeps about 4,000,000 cells of workbooks, about 1 GB of a 16 GB instance that peaks at 89%.
#
# Two requests of one question derive the same tables at once (the chat's read-ahead and its query): a derivation in
# progress in the process (`_RUNNING`) is waited for, at most RUNNING_WAIT_MOST seconds or what is left of the request's
# budget, rather than computed beside it.
KEPT_CELLS = 12_000_000
KEPT_SECONDS = 1800
RUNNING_WAIT_MOST = 300.0
_MEMO = contextvars.ContextVar("request_memo", default=None)
_MISSING = object()
_KEPT = {}                                                     # slot -> (result, cells, last used), oldest use first
_KEPT_LOCK = threading.Lock()
_RUNNING = {}                                                  # slot -> (Event, thread) of the derivation in progress


@contextlib.contextmanager
def request_memo():
    """Scope `memoized` reuse to one served request; inside one already, its memo stands."""
    if _MEMO.get() is not None:
        yield
        return
    token = _MEMO.set({})
    try:
        yield
    finally:
        _MEMO.reset(token)


def _kept(slot):
    """What the process keeps under ``slot``, marked as just used; none past ``KEPT_SECONDS`` unused."""
    now = time.monotonic()
    with _KEPT_LOCK:
        for old, (_, _, used) in list(_KEPT.items()):
            if now - used <= KEPT_SECONDS:
                break
            del _KEPT[old]
        entry = _KEPT.pop(slot, None)
        if entry is None:
            return _MISSING
        _KEPT[slot] = (entry[0], entry[1], now)
    return entry[0]


def _keep(slot, result, cells):
    """Keep ``result``, dropping the least recently used past ``KEPT_CELLS`` in all."""
    if cells > KEPT_CELLS:
        return
    with _KEPT_LOCK:
        _KEPT.pop(slot, None)
        _KEPT[slot] = (result, cells, time.monotonic())
        total = sum(entry[1] for entry in _KEPT.values())
        for old, (_, size, _) in list(_KEPT.items()):
            if total <= KEPT_CELLS:
                break
            del _KEPT[old]
            total -= size


def memoized(kind, key, compute, cells):
    """``compute()``, or within `request_memo` the result an equal ``key()`` of the same kind already computed,
    in this request or one before it (``cells``: how many cells of tables the result holds, for the process's
    bound), or one another request is deriving at the moment (``_derived``). A key that cannot be hashed (an unhashable
    cell) computes afresh. A result is shared: callers do not change it. A result computed while a Decisions call went
    unanswered (engine/llm.py ``unanswered``: a key left unasked) stands for its own request alone: a later request
    computes it again."""
    memo = _MEMO.get()
    if memo is None:
        return compute()
    try:
        slot = (kind, key())
        found = memo.get(slot, _MISSING)
    except TypeError:
        return compute()
    if found is _MISSING:
        found = _kept(slot)
        if found is _MISSING:
            found = _derived(slot, compute, cells)
        memo[slot] = found
    return found


def _derived(slot, compute, cells):
    """``compute()`` kept under ``slot``; or, while another request of the process derives ``slot``, its result once it
    is kept (computed here when it ends without one: a Decisions call unanswered, a result past the bound, a failure)."""
    from engine.llm import unanswered
    from engine.request_deadline import remaining
    with _KEPT_LOCK:
        running, thread = _RUNNING.get(slot, (None, None))
        owner = running is None
        if owner:
            running = threading.Event()
            _RUNNING[slot] = (running, threading.get_ident())
    if not owner and thread != threading.get_ident():          # never a wait on the thread's own derivation
        left = remaining()                                     # raises once the request's budget is spent
        running.wait(timeout=RUNNING_WAIT_MOST if left is None else min(RUNNING_WAIT_MOST, left))
        found = _kept(slot)
        if found is not _MISSING:
            return found
    try:
        before = unanswered()
        found = compute()
        if unanswered() == before:
            _keep(slot, found, cells)
        return found
    finally:
        if owner:
            with _KEPT_LOCK:
                _RUNNING.pop(slot, None)
            running.set()


def table_cells(tables):
    """How many cells ``tables`` hold."""
    return sum(len(table["rows"]) * len(table["columns"]) for table in tables)


def content_key(tables):
    """The tables' names, columns and rows, hashable (normalized tables: rows are sequences)."""
    return tuple((t["name"], tuple(t["columns"]), tuple(map(tuple, t["rows"]))) for t in tables)


def _num(v):
    try:
        parse_decimal(v); return True
    except (ValueError, AttributeError):
        return False


def coltype(values):
    vals = [v for v in values if v not in (None, "")]
    if not vals:
        return "empty"
    return "num" if sum(_num(v) for v in vals) / len(vals) >= 0.9 else "text"


def cells(t, ci):
    return [row[ci] if ci < len(row) else None for row in t["rows"]]


def join_keys(values):
    """A column's cells as the executed equi-join compares them, None for a blank cell. A column is stored
    the way all its filled cells allow (numeric.stored_as_numbers): a column of numbers joins by exact
    magnitude (1001, '1001' and 1001.0 are one key; 2**53 and 2**53 + 1 are two), and any other column joins
    on each cell's exact text, so in a column that also holds 'ABC', '1.0' and '1' are two keys and 'Abc' is
    not 'abc'. Number keys are Decimals and text keys strings, so a column of numbers never matches a text
    column: PostgreSQL cannot compare BIGINT with TEXT, and the Python emitter does not equate them.
    Foreign-key discovery and reference selection read keys only
    this way: case-folded keys claimed a foreign key whose join matched no row, float magnitudes merged
    distinct integers, and numbers read cell by cell matched '1.0' to '1' in text columns, where the join
    dropped the rows (release reviews, 2026-10-07)."""
    def blank(value):
        return value is None or str(value).strip() == ""
    if stored_as_numbers(values):
        return [None if blank(value) else parse_decimal(value, enforce_input_bounds=False) for value in values]
    return [None if blank(value) else str(value) for value in values]


def is_key(values):
    # A join/FK TARGET must be EXACTLY unique — a 0.98 tolerance let a column with a few duplicate keys become
    # an FK target, so a fact row matched multiple parent rows and the join fanned out (inflating SUM/COUNT/AVG).
    # This strict uniqueness rule is the one both paths use: engine.joins.discover_fks (the compose/SQLite
    # path) delegates here, so the planner and the compose panel share this exact key test.
    return _unique(join_keys(values))


def _unique(keys):
    nn = [key for key in keys if key is not None]
    return len(nn) >= 2 and len(nn) == len(keys) and len(set(nn)) == len(nn)     # unique (exact), no nulls


def layout(columns):
    """A table's layout: its column names, ignoring case, spacing and order. Tables with one layout are
    copies of one export kept per product, month or keyword list."""
    return frozenset(" ".join(str(column).lower().split()) for column in columns)


# ---------------------------------------------------------------------------------------------------------------
# The key head
# ---------------------------------------------------------------------------------------------------------------

KEY_HEAD = DATA_DIR / "key_head.json"
CHILD_CELLS = 64          # a child column's distinct cells its share by meaning is read on, a draw seeded by its cells
PARENT_CELLS = 2048       # a parent column's distinct cells they are compared with, a seeded draw past this
MEANING_GATE = 0.2        # the share of that draw the parent holds by format before the rest are read by meaning
CANDIDATE_SHARE = 0.5     # the share of the child's values a parent must hold, by format or meaning, to be weighed
NUMBER_DIGITS = 64        # a number whose magnitude has more digits than this keys by its text ('1e999999' is no key)
# The cosines at which a child cell's nearest parent cell by meaning is its own (meaning_85, meaning_90, meaning_95), on
# bge-m3's scale, where the key head was fitted: another vector source's similarities are read on it (_similarity).
MEANING_FLOORS = (0.85, 0.9, 0.95)
MEANING_MARGIN = 0.02     # how far a cell's nearest parent value by meaning must stand ahead of the next
_SQUASH = re.compile(r"[\W_]+", re.UNICODE)
_DIGIT = re.compile(r"\d")
ASK_FLOOR = 0.05          # a child with no key at the threshold: its candidates this probable the Decisions API is asked about
VALUE_FLOOR = 0.9         # ... when the parent holds this share of the child's values, by format or meaning
DECIDE_FLOOR = 0.65       # the probability the API's choice must reach (training/keys/measure.py: 0.8 found fewer right keys and no fewer wrong)
SAME_FLOOR = 0.1          # ... and the one two columns that list the same things must have as a key one into the other (_chosen_parent)
ASK_BATCH = 30            # child columns one Decisions call asks about
STATE_ROWS = 8            # rows of each table the call's state shows
MEMO_DECISIONS = 4096     # Decisions answers about keys the process keeps, by body
KEY_QUESTION = ('Do the values of column "{column}" of table "{table}" name the rows of one of these columns of another '
                "table, as a key (the same thing, identified by that column)? Choose none when they name none of them.")
OWN_KEY_QUESTION = ('Does the column "{column}" say, on each row of this table, which other row of the same table the row is tied to '
                    "(the row of its boss, its parent, the one it replaces or belongs to), naming that row by what stands in one of "
                    "these columns? Choose none when it holds a count, a rank, a date, a place or a figure of its own that only happens to equal a value there.")
_DECIDED: dict = {}
_DECIDED_LOCK = threading.Lock()


def format_key(value, day_first: bool = False) -> str | None:
    """A cell as two keys compare once their format is set aside: a number by its value ('1,001', '$1001.00', '007' and
    1001.0 are one number), a day by its ISO date ('2024-01-05', '1/5/2024'; day_first: the cell's column writes its days
    so, '5/1/2024', _days_lead), any other text by its letters and digits of any script, without case ('C-001 ' is
    'c001'). None for a blank cell."""
    if value is None or isinstance(value, bool):
        return None if value is None else "t" + str(value).casefold()
    text = str(value).strip()
    if not text:
        return None
    from engine.sheet.names import P_DAY
    from engine.sheet.values import day_first_period, parse_number, parse_period
    try:
        number = parse_decimal(value if isinstance(value, (int, float, Decimal)) else text, enforce_input_bounds=False)
    except (TypeError, ValueError, ArithmeticError):
        number = None
    if number is not None and abs(number.adjusted()) <= NUMBER_DIGITS:
        return "n" + canonical_decimal(number)
    reading = parse_number(text) if number is None else None
    if reading is not None and abs(reading.value) < 10.0 ** NUMBER_DIGITS:
        return "n" + canonical_decimal(Decimal(repr(reading.value)))
    period = day_first and day_first_period(text) or parse_period(text)
    if period is not None and period.kind == P_DAY and period.start:
        return "d" + period.start
    squashed = _SQUASH.sub("", text.casefold())
    return "t" + (squashed or text.casefold())


def _days_lead(texts) -> bool:
    """Whether a column writes its days in digits day first, as its own cells show (engine/sheet/values.py days_first)."""
    from engine.sheet.values import day_figures, days_first
    return days_first(figures for text in texts for figures in day_figures(text)) is True


def _grams(text) -> frozenset:
    """A name's character trigrams, its letters and digits of any script without case."""
    squashed = _SQUASH.sub("", str(text).casefold())
    return frozenset(squashed[i:i + 3] for i in range(len(squashed) - 2)) or (frozenset({squashed}) if squashed else frozenset())


def _jaccard(a, b) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _within(a, b) -> float:
    """The share of ``b``'s trigrams that ``a`` holds."""
    return len(a & b) / len(b) if b else 0.0


def _draw(texts: list[str], most: int) -> list[str]:
    """At most ``most`` of ``texts`` (sorted, distinct), a draw seeded by the texts themselves, in draw order."""
    if len(texts) <= most:
        return list(texts)
    seed = hashlib.sha256("\n".join(texts[:200]).encode("utf-8")).hexdigest()
    return random.Random(seed).sample(texts, most)


def _vectors(texts: list[str]) -> np.ndarray:
    """The unit vectors of ``texts`` (the deployment's source): the request's input_words (engine/prepared.py
    input_vectors)."""
    from engine.prepared import input_vectors
    return np.asarray(input_vectors(list(texts)), dtype=np.float32)


def _similarity(rows: np.ndarray, columns: np.ndarray) -> np.ndarray:
    """The cosines of two sets of the request's vectors on bge-m3's scale (engine/program/stock.py ``scaled``), where
    MEANING_FLOORS and MEANING_MARGIN were set."""
    from engine.program.stock import stock_reader
    return stock_reader().source.scaled(rows @ columns.T)


@dataclass
class _Column:
    """One column of one table as the key head reads it."""
    table: str
    position: int
    name: str
    rows: int
    keys: list
    exact: frozenset
    unique: bool
    numeric: bool
    formats: dict                         # format_key -> the first of its cells' texts, sorted
    texts: list                           # the distinct texts of its filled cells, sorted
    filled: int
    day_first: bool = False               # its days in digits are written day first (_days_lead)
    integral: bool = False
    low: float = math.nan
    high: float = math.nan
    length: float = 0.0
    digits: float = 0.0
    grams: frozenset = field(default_factory=frozenset)


def _profiles(table) -> list[_Column]:
    """Each column of ``table`` as the key head reads it (``_profile``), once per content within a request
    (``memoized``): choosing a request's saved references reads its tables beside each candidate in turn
    (engine/master.py), and profiled the uploaded tables again beside each one, six times on a 2 MB upload's first
    question (key_head_ms=6081, 2026-12-12)."""
    return memoized("profiles", lambda: content_key([table]),
                    lambda: [_profile(table, position) for position in range(len(table["columns"]))], table_cells([table]))


def _profile(table, position) -> _Column:
    values = cells(table, position)
    keys = join_keys(values)
    filled = [value for value in values if value is not None and str(value).strip() != ""]
    texts = sorted({str(value).strip() for value in filled})
    day_first = _days_lead(texts)
    formats: dict[str, str] = {}
    for text in texts:
        formats.setdefault(format_key(text, day_first), text)
    formats.pop(None, None)
    numeric = bool(filled) and all(isinstance(key, Decimal) for key in keys if key is not None)
    column = _Column(table["name"], position, str(table["columns"][position]), len(values), keys,
                     frozenset(key for key in keys if key is not None), _unique(keys), numeric, formats, texts, len(filled), day_first,
                     grams=_grams(table["columns"][position]))
    if numeric:
        numbers = [float(key) for key in column.exact]
        column.integral = all(key == key.to_integral_value() for key in column.exact)
        column.low, column.high = (min(numbers), max(numbers)) if numbers else (math.nan, math.nan)
    if texts:
        column.length = math.log1p(sum(len(text) for text in texts) / len(texts))
        column.digits = sum(bool(_DIGIT.search(text)) for text in texts) / len(texts)
    return column


def _signed_log(value: float) -> float:
    return math.nan if not isfinite(value) else math.copysign(math.log1p(abs(value)), value)


def _meaning(child: _Column, parent: _Column) -> tuple[list[float], float, list[tuple[str, str]]]:
    """The shares of a draw of the child's distinct cells (CHILD_CELLS) whose parent value is theirs at each of
    MEANING_FLOORS: the parent holds the cell's format, or the cell's nearest of a draw of the parent's cells
    (PARENT_CELLS) by meaning stands at the floor and MEANING_MARGIN ahead of the next; the mean similarity of the
    cells it reads by meaning to their nearest (nan when it reads none); and each such cell with its nearest parent
    cell. A text pair whose draw the parent holds under MEANING_GATE by format reads no cell by meaning: its shares
    are its share by format."""
    sample = _draw(child.texts, CHILD_CELLS)
    if not sample:
        return [0.0] * len(MEANING_FLOORS), math.nan, []
    held = [format_key(text, child.day_first) in parent.formats for text in sample]
    share = sum(held) / len(sample)
    rest = [text for text, found in zip(sample, held) if not found]
    if child.numeric or parent.numeric or not rest or share < MEANING_GATE:
        return [share] * len(MEANING_FLOORS), math.nan, []
    options = _draw(parent.texts, PARENT_CELLS)
    vectors = _vectors(rest + options)
    similarity = _similarity(vectors[:len(rest)], vectors[len(rest):])
    order = np.argsort(-similarity, axis=1, kind="stable")
    best = similarity[np.arange(len(rest)), order[:, 0]]
    second = similarity[np.arange(len(rest)), order[:, 1]] if similarity.shape[1] > 1 else np.full(len(rest), -1.0)
    ahead = (best - second) >= MEANING_MARGIN
    shares = [(sum(held) + int(((best >= floor) & ahead).sum())) / len(sample) for floor in MEANING_FLOORS]
    pairs = [(text, options[int(order[i, 0])]) for i, text in enumerate(rest)]
    return shares, float(best.mean()), pairs


FEATURES = (
    "exact_share", "format_share", "exact_cover", "format_cover", "meaning_85", "meaning_90", "meaning_95", "meaning_best",
    "child_distinct", "parent_distinct", "distinct_ratio", "child_dup", "child_unique", "child_blank",
    "numeric_pair", "text_pair", "child_integral", "parent_integral", "inside_range", "parent_dense", "child_span",
    "child_high", "parent_high", "high_ratio", "low_ratio", "child_length", "parent_length", "child_digits", "parent_digits",
    "child_first", "parent_first", "parent_first_key", "parent_keys",
    "gram_table", "gram_column", "gram_both", "gram_in_table", "gram_in_column", "same_header", "gram_own", "gram_parent_own",
    "name_table", "name_column", "name_both", "name_own", "name_parent_own", "name_rank",
    "rivals", "share_gap", "popularity", "child_reference",
)


def _pair(child: _Column, parent: _Column, own: frozenset, parent_table: frozenset, first_key: bool, keys: int) -> dict:
    exact = len(child.exact & parent.exact)
    formats = sum(key in parent.formats for key in child.formats)
    meaning, best, _pairs = _meaning(child, parent)
    both = child.numeric and parent.numeric
    span = math.nan
    inside = 0.0
    dense = 0.0
    if both and isfinite(child.low) and isfinite(parent.low):
        inside = float(child.low >= parent.low and child.high <= parent.high)
        width = parent.high - parent.low + 1.0
        span = (child.high - child.low + 1.0) / width if width > 0 else math.nan
        dense = float(parent.integral and abs(width - len(parent.exact)) < 0.5)
    return {
        "exact_share": exact / len(child.exact) if child.exact else 0.0,
        "format_share": formats / len(child.formats) if child.formats else 0.0,
        "exact_cover": exact / len(parent.exact) if parent.exact else 0.0,
        "format_cover": formats / len(parent.formats) if parent.formats else 0.0,
        "meaning_85": meaning[0], "meaning_90": meaning[1], "meaning_95": meaning[2], "meaning_best": best,
        "child_distinct": math.log1p(len(child.formats)), "parent_distinct": math.log1p(len(parent.formats)),
        "distinct_ratio": math.log1p(len(child.formats)) - math.log1p(len(parent.formats)),
        "child_dup": len(child.exact) / child.filled if child.filled else 0.0,
        "child_unique": float(child.unique), "child_blank": 1.0 - child.filled / child.rows if child.rows else 1.0,
        "numeric_pair": float(both), "text_pair": float(not child.numeric and not parent.numeric),
        "child_integral": float(child.integral), "parent_integral": float(parent.integral),
        "inside_range": inside, "parent_dense": dense, "child_span": span,
        "child_high": _signed_log(child.high), "parent_high": _signed_log(parent.high),
        "high_ratio": _signed_log(child.high) - _signed_log(parent.high), "low_ratio": _signed_log(child.low) - _signed_log(parent.low),
        "child_length": child.length, "parent_length": parent.length,
        "child_digits": child.digits, "parent_digits": parent.digits,
        "child_first": float(child.position == 0), "parent_first": float(parent.position == 0),
        "parent_first_key": float(first_key), "parent_keys": float(keys),
        "gram_table": _jaccard(child.grams, parent_table), "gram_column": _jaccard(child.grams, parent.grams),
        "gram_both": _jaccard(child.grams, parent_table | parent.grams),
        "gram_in_table": _within(child.grams, parent_table), "gram_in_column": _within(child.grams, parent.grams),
        "same_header": float(bool(child.grams) and child.grams == parent.grams), "gram_own": _jaccard(child.grams, own),
        "gram_parent_own": _jaccard(parent.grams, parent_table),
    }


def key_pairs(tables, reference=None) -> tuple[list[tuple[_Column, _Column]], np.ndarray]:
    """Every candidate key of ``tables`` — a child column with two or more distinct values, a parent column of another
    table whose cells are all filled and all distinct and that holds CANDIDATE_SHARE or more of the child's values by
    format or meaning, the two tables of different layouts (tabs with one set of columns are copies of one export,
    never parent and child) — and its features (FEATURES), one row each. The names' similarities are the cosines of
    their bge-m3 vectors (engine/prepared.py input_vectors): the child's header to the parent's table name, to the parent column's header,
    to both ("<table> <header>") and to its own table's name; the parent's header to its table's name; and how far the
    parent's table names the child's header ahead of the best other table, the child's own included. ``child_reference``
    is what the child's header says of itself: the probability the key head's linear reading of its bge-m3 vector gives
    that a column so headed refers to another table's rows (``KeyHead.reference``; ``reference``: another reading of
    the vector, which training/keys/features.py passes to keep the vectors the head is fitted on). A measure's few
    small values fall inside an unrelated table's ids as a real reference's do, and only its header tells them apart:
    without this reading the head held sales.quantity -> customers.customerid at 0.86 and data.horsepower -> price.id at
    0.95 (2026-12-03). Tables of one
    layout (a request of one table) hold no candidate, and no column is profiled: profiling a 12,165-row table's
    columns took 4.3 s of its first question on production (2026-12-01)."""
    layouts = [layout(table["columns"]) for table in tables]
    if len(set(layouts)) < 2:
        return [], np.zeros((0, len(FEATURES)), dtype=np.float64)
    profiles = [_profiles(table) for table in tables]
    names = [_grams(table["name"]) for table in tables]
    parents = []
    for t, columns in enumerate(profiles):
        keys = [column for column in columns if column.unique]
        for rank, column in enumerate(keys):
            parents.append((t, column, rank == 0, len(keys)))
    pairs, rows, ends = [], [], []
    for a, columns in enumerate(profiles):
        for child in columns:
            if len(child.formats) < 2:
                continue
            for b, parent, first_key, keys in parents:
                if b == a or layouts[a] == layouts[b]:
                    continue
                row = _pair(child, parent, names[a], names[b], first_key, keys)
                if max(row["format_share"], row["meaning_85"]) < CANDIDATE_SHARE:
                    continue
                pairs.append((child, parent))
                rows.append(row)
                ends.append((a, b))
    head = key_head() if reference is None else None
    reference = reference or (head.reference if head is not None else None)
    if pairs and reference is not None:
        titles = [str(table["name"]) for table in tables]
        texts = list(dict.fromkeys([*titles, *(child.name for child, _ in pairs), *(parent.name for _, parent in pairs),
                                    *(f"{titles[b]} {parent.name}" for (_, b), (_, parent) in zip(ends, pairs))]))
        at = {text: i for i, text in enumerate(texts)}
        vectors = _vectors(texts)
        similarity = vectors @ vectors.T
        for row, (child, parent), (a, b) in zip(rows, pairs, ends):
            header = at[child.name]
            row["child_reference"] = float(reference(vectors[header]))
            others = [similarity[header, at[title]] for t, title in enumerate(titles) if t != b]
            row["name_table"] = float(similarity[header, at[titles[b]]])
            row["name_column"] = float(similarity[header, at[parent.name]])
            row["name_both"] = float(similarity[header, at[f"{titles[b]} {parent.name}"]])
            row["name_own"] = float(similarity[header, at[titles[a]]])
            row["name_parent_own"] = float(similarity[at[parent.name], at[titles[b]]])
            row["name_rank"] = row["name_table"] - float(max(others)) if others else math.nan
    by_child: dict[tuple[str, int], list[int]] = {}
    by_parent: dict[tuple[str, int], int] = {}
    for at, (child, parent) in enumerate(pairs):
        by_child.setdefault((child.table, child.position), []).append(at)
        if rows[at]["format_share"] >= 0.9:
            by_parent[(parent.table, parent.position)] = by_parent.get((parent.table, parent.position), 0) + 1
    for ats in by_child.values():
        shares = [rows[at]["format_share"] for at in ats]
        for at, share in zip(ats, shares):
            others = [other for other_at, other in zip(ats, shares) if other_at != at]
            rows[at]["rivals"] = float(sum(other >= 0.9 for other in others))
            rows[at]["share_gap"] = share - max(others) if others else share
            parent = pairs[at][1]
            rows[at]["popularity"] = float(by_parent.get((parent.table, parent.position), 0))
    matrix = np.array([[row.get(name, math.nan) for name in FEATURES] for row in rows],
                      dtype=np.float64).reshape(len(rows), len(FEATURES))
    return pairs, matrix


class KeyHead:
    """The fitted trees (engine/data/key_head.json, written by training/keys/promote.py): each tree's nodes as arrays,
    a node going left when its feature is at most its threshold (a missing feature goes the side the fit sent it); and
    the linear reading of a header's vector that fills the feature ``child_reference`` (``reference``)."""

    def __init__(self, path=KEY_HEAD):
        held = json.loads(path.read_text(encoding="utf-8"))
        if tuple(held["features"]) != FEATURES:
            raise ValueError(f"{path.name} was fitted on other features than engine/relations.py FEATURES")
        self.threshold = float(held["threshold"])
        self.baseline = float(held["baseline"])
        self.weights = np.asarray(held["reference"]["weights"], dtype=np.float64)
        self.bias = float(held["reference"]["bias"])
        self.trees = [{name: np.asarray(tree[name], dtype=np.float64 if name in ("threshold", "value") else np.int64)
                       for name in ("feature", "threshold", "left", "right", "value", "missing_left")} for tree in held["trees"]]
        self.meta = {key: value for key, value in held.items() if key not in ("trees", "reference")}

    def reference(self, vector: np.ndarray) -> float:
        """The probability that a column whose header has this bge-m3 vector refers to another table's rows: the head's
        linear reading of the vector, fitted on the child columns of the training databases' keys beside their other
        candidate child columns (training/keys/fit.py)."""
        return float(1.0 / (1.0 + np.exp(-(float(np.asarray(vector, dtype=np.float64) @ self.weights) + self.bias))))

    def probability(self, matrix: np.ndarray) -> np.ndarray:
        raw = np.full(len(matrix), self.baseline)
        rows = np.arange(len(matrix))
        for tree in self.trees:
            node = np.zeros(len(matrix), dtype=np.int64)
            while True:
                inner = tree["left"][node] >= 0
                if not inner.any():
                    break
                x = matrix[rows, np.maximum(tree["feature"][node], 0)]
                left = np.where(np.isnan(x), tree["missing_left"][node] == 1, x <= tree["threshold"][node])
                node = np.where(inner, np.where(left, tree["left"][node], tree["right"][node]), node)
            raw += tree["value"][node]
        return 1.0 / (1.0 + np.exp(-raw))


_HEAD = None
_HEAD_LOCK = threading.Lock()


def key_head() -> KeyHead | None:
    """The process's one key head, loaded on first use; None where the bundle holds none (the Gemini Embedding 2
    bundle, whose keys the Decisions API decides: ``discover_fks``)."""
    global _HEAD
    with _HEAD_LOCK:
        if _HEAD is None and KEY_HEAD.is_file():
            _HEAD = KeyHead()
        return _HEAD


def key_probabilities(tables) -> dict:
    """{(child table, child column, parent table, parent column): (the key head's probability, None where the bundle
    holds no head; the share of the child's distinct values the parent holds as the join compares them; the share it
    holds by format or meaning)} of every candidate key of ``tables`` (``key_pairs``), once per content within a request
    (``memoized``)."""
    exact, formats, meaning = (FEATURES.index(name) for name in ("exact_share", "format_share", "meaning_90"))

    def compute():
        from engine import request_timing
        with request_timing.span("key_head"):
            head = key_head()
            pairs, matrix = key_pairs(tables)
            probabilities = head.probability(matrix) if len(pairs) and head is not None else [None] * len(pairs)
        return {(child.table, child.name, parent.table, parent.name):
                (None if p is None else float(p), float(row[exact]), float(max(row[formats], row[meaning])))
                for (child, parent), p, row in zip(pairs, probabilities, matrix)}
    return memoized("key_probabilities", lambda: content_key(tables), compute, table_cells(tables))


def discover_fks(tables, min_incl=0.9):
    """The tables' many-to-one keys: each child column's most probable parent at the key head's threshold or more; for a
    child with none, the parent the Decisions API chooses among its candidates at ASK_FLOOR or more that hold VALUE_FLOOR
    of its values or all but one (``decide_keys``). Where the bundle holds no key head, every child's parent is the API's,
    among its candidates that hold as many. A key is ``mapped`` when fewer than ``min_incl`` of the child's distinct values equal a
    parent value as the executed join compares them (its join reads ``key_mapping``). No key is taken, and none asked
    about, between two tables of one schema (engine/sheet/families.py one_schema: the header names alike as the sheet
    compiler's family test reads them): they are one export kept again, a tab a year or the same measures by school
    and by district, and a key between them offers each tab every figure a second time as another tab's."""
    found = memoized("fks", lambda: (min_incl, content_key(tables)), lambda: _discover_fks(tables, min_incl),
                     table_cells(tables))
    return [dict(fk) for fk in found]


def _discover_fks(tables, min_incl):
    head = key_head()
    threshold = head.threshold if head is not None else math.inf

    def asked(p, value, slot):
        if value < VALUE_FLOOR:
            table, column = named[slot[0]], slot[1]
            held = [key for key in map(format_key, cells(table, list(map(str, table["columns"])).index(column))) if key is not None]
            distinct = len(set(held))
            if len(held) == distinct or not _all_but_one(round(value * distinct), distinct):
                return False     # a column of different cells is no list of who each line is of: the customers themselves
        return p is None or p >= ASK_FLOOR

    best, asks = {}, {}
    named = {str(table["name"]): table for table in tables}
    layouts = {table["name"]: layout(table["columns"]) for table in tables}
    # The head weighs every candidate as it was fitted (a tab of the same schema is a rival parent of a third table's
    # key); none between two tables of one schema is taken or asked about.
    # Nor is one between two tables that describe the same things side by side (``_side_by_side``).
    held = {pair: (p, exact, value) for pair, (p, exact, value) in key_probabilities(tables).items()
            if not one_schema(layouts[pair[0]], layouts[pair[2]])
            and not (((p is not None and p >= threshold) or asked(p, value, pair)) and _side_by_side(tables, *pair))}
    for (child_table, child, parent_table, parent), (p, exact, _value) in held.items():
        slot = (child_table, child)
        if p is not None and p >= threshold and (slot not in best or (p, parent_table, parent) > (best[slot][0], best[slot][1], best[slot][2])):
            best[slot] = (p, parent_table, parent, exact)
    for (child_table, child, parent_table, parent), (p, _exact, value) in sorted(held.items()):
        if (child_table, child) not in best and asked(p, value, (child_table, child)):
            asks.setdefault((child_table, child), []).append((parent_table, parent))
    for slot, (parent_table, parent, chosen) in decide_keys(tables, asks).items():
        best[slot] = (chosen, parent_table, parent, held[(*slot, parent_table, parent)][1])
    order = {(table["name"], column): (t, c) for t, table in enumerate(tables) for c, column in enumerate(table["columns"])}
    best = _one_relation_per_pairing(tables, best, order)
    fks = []
    for (child_table, child), (p, parent_table, parent, exact) in sorted(best.items(), key=lambda item: order[item[0]]):
        fks.append({"from_table": child_table, "from_col": child, "to_table": parent_table, "to_col": parent,
                    "conf": round(p, 2), "inclusion": round(exact, 2), "mapped": exact < min_incl})
    return fks


def _all_but_one(held: int, distinct: int) -> bool:
    """Whether another column holds all of a column's different values but one, of five or more: an order of one customer
    nobody listed, a boss who is "None". Of nine customers one unlisted left 8/9 of them held, under VALUE_FLOOR, and the
    sales' tab was read with no names at all (2026-12-25)."""
    return distinct >= 5 and held >= distinct - 1


def _row_pairing(tables, child_table, child, parent_table, parent) -> set:
    """The rows a key pairs: (child row, parent row) for each child cell whose format a parent cell holds (format_key),
    the parent's cells being distinct."""
    named = {table["name"]: table for table in tables}

    def keys(name, column):
        held = cells(named[name], named[name]["columns"].index(column))
        day_first = _days_lead({value for value in held if isinstance(value, str)})
        return [format_key(cell, day_first) for cell in held]

    rows_of = {}
    for y, key in enumerate(keys(parent_table, parent)):
        rows_of.setdefault(key, y)
    rows_of.pop(None, None)
    return {(x, rows_of[key]) for x, key in enumerate(keys(child_table, child)) if key in rows_of}


SIDE_BY_SIDE_FIRST = 16   # the paired rows every column is read on before the columns that agree there are read on all


def _side_by_side(tables, child_table, child, parent_table, parent) -> bool:
    """Whether a candidate key restates a pairing its table's rows already have by name: it pairs every row of its table
    with a row of the other, one to one, every row of the other paired (``_row_pairing``, the filled cells of both
    columns), and a column standing before it in its table holds on every paired row the cell another column of the other
    table holds, a different cell on each row (format_key). The two tables describe the same things side by side, named
    first: a workbook's tabs of per-state statistics each hold the state's name and then its total consumers, unique in its
    tab, and the Decisions API took the totals for keys between the tabs where no key on the names stood between the same
    two tabs for ``_one_relation_per_pairing`` to drop them beside (fresh dev's CMS marketplace workbook); the name, standing
    first, is kept for the relation. A database's table that extends another (advisor.s_id -> student.id, checking.custid
    -> accounts.custid) holds no column of the other, and a key into a part of the other table's rows (department.mgr_ssn
    -> employee.ssn, its department beside it) pairs no side by side. training/keys/measure.py, 2026-12-05: fresh dev's
    workbooks' wrong keys 13 -> 8, their 3 right keys kept; no key of Spider's or BIRD's held-out databases changed in any
    reading. Asking the API only about a child that repeats a value lost 11 of Spider's 308 right keys in the clean reading
    (a table that extends another). Each column is read on the first SIDE_BY_SIDE_FIRST paired rows, and the columns that
    agree there on all of them."""
    named = {table["name"]: table for table in tables}
    pairing = sorted(_row_pairing(tables, child_table, child, parent_table, parent))
    filled = [sum(key is not None for key in map(format_key, cells(named[name], named[name]["columns"].index(column))))
              for name, column in ((child_table, child), (parent_table, parent))]
    if len(pairing) < 2 or len(pairing) != filled[0] or len({y for _x, y in pairing}) != filled[1]:
        return False
    before = set(named[child_table]["columns"][:named[child_table]["columns"].index(child)])
    if not before:
        return False

    def agreeing(name, columns, rows):
        table = named[name]
        out = {}
        for at, column in enumerate(table["columns"]):
            if column in columns:
                column_cells = cells(table, at)
                keys = tuple(format_key(column_cells[row]) for row in rows)
                if None not in keys and len(set(keys)) == len(keys):
                    out[column] = keys
        return out

    first = pairing[:SIDE_BY_SIDE_FIRST]
    own = agreeing(child_table, before, [x for x, _y in first])
    other = agreeing(parent_table, set(named[parent_table]["columns"]) - {parent}, [y for _x, y in first])
    shared = set(own.values()) & set(other.values())
    if not shared or len(pairing) == len(first):
        return bool(shared)
    own = agreeing(child_table, {column for column, keys in own.items() if keys in shared}, [x for x, _y in pairing])
    other = agreeing(parent_table, {column for column, keys in other.items() if keys in shared}, [y for _x, y in pairing])
    return bool(set(own.values()) & set(other.values()))


def _one_relation_per_pairing(tables, best: dict, order: dict) -> dict:
    """``best`` ({(child table, child column): (probability, parent table, parent column, exact share)}) with one key a
    relation: two tables are related by which rows of the one go with which rows of the other, and a key that pairs no
    row the more probable keys between the same two tables (either way) do not already pair restates their relation and
    is dropped. Tabs that describe the same things repeat their figures: a workbook's tabs of per-state statistics each
    hold the state's total consumers, unique in its tab, and the totals were read as keys between the tabs beside the
    state (fresh dev's CMS marketplace workbook, 2026-12-01; the Decisions API took them at 0.91 to 0.97): each pairs the
    tabs' rows as the state does. Two keys pairing different rows (an origin and a destination) are two relations, and so
    is a key that picks one of the several rows the other pairs with its own: each city names its country, and a country's
    capital, one of its cities, is told by nothing else ("what is the capital of Tanzania" was answered "3306", the city's
    number, 2026-12-25); a department's manager is one of its employees, a team's captain one of its players. A key
    and its own reverse (one column of each table, either way) are left to ``relate``, which keeps the first; a key that
    pairs rows only by meaning (none by format) is kept."""
    pairs: dict = {}
    for slot, (_p, parent_table, _parent, _exact) in best.items():
        pairs.setdefault(frozenset((slot[0], parent_table)), []).append(slot)
    kept = dict(best)
    for between, slots in pairs.items():
        if len(slots) < 2 or len(between) < 2:
            continue
        first = min(between)
        held: list[tuple[set, tuple]] = []
        for slot in sorted(slots, key=lambda s: (-best[s][0], order[s])):
            _p, parent_table, parent, _exact = best[slot]
            pairing = _row_pairing(tables, slot[0], slot[1], parent_table, parent)
            pairing = pairing if slot[0] == first else {(y, x) for x, y in pairing}
            columns = frozenset((slot, (parent_table, parent)))
            side = 0 if slot[0] == first else 1     # where a pair holds the key's own row
            own = {pair[side] for pair in pairing}
            if pairing and any(pairing <= other and sum(pair[side] in own for pair in other) == len(own) for other, kept_columns in held if kept_columns != columns):
                del kept[slot]
            else:
                held.append((pairing, columns))
    return kept


def paired_keys(tables, keys) -> list[dict]:
    """The many-to-one keys of two columns between the tables no key of ``keys`` relates, either way. A workbook of orders
    by region keys its customers by id and region, a customer standing once a region they buy in, and its products
    likewise: no column of those tabs names a line alone, so no key was found between any two of them, and "the names of
    the 3 customers who spent the most in the West region" were their ids (the generated sweep over linked tabs,
    2026-12-25). Read from the cells and the headers alone: two columns both tables hold under one header (its letters
    and digits, on one column of each), which the parent fills on every row, no two of its rows alike in both and neither
    column, no measure with decimals, telling them apart alone; the parent holds VALUE_FLOOR of the child's different
    pairs, and the child names some of them on several rows. Tables that hold one row a pair each describe the same things
    side by side (a tab a measure, a row a state and platform), and are left alone, as two tables of one schema are
    (``discover_fks``). What a key reaches is called by its first column ("Customer ID -> Segment"): the one that tells
    more of the parent's rows apart, or the other where the first is another key's, a column being one key's. Of several
    keys that want a column or relate two tables, the one whose parent holds most of the child's pairs."""
    ends = tuple((edge["from_table"], (edge.get("from_cols") or (edge["from_col"],))[0], edge["to_table"]) for edge in keys)
    found = memoized("paired_keys", lambda: (ends, content_key(tables)), lambda: _paired_keys(tables, ends), table_cells(tables))
    return [dict(edge) for edge in found]


def _paired_keys(tables, keys):
    """``keys``: each key as (its table, its first column, the table it names)."""
    related = {frozenset((child, parent)) for child, _column, parent in keys}
    taken = {(child, column) for child, column, _parent in keys}
    layouts = [layout(table["columns"]) for table in tables]

    def headed(table) -> dict:
        names: dict = {}
        for column in _profiles(table):
            names.setdefault(_SQUASH.sub("", column.name.casefold()), []).append(column)
        return {name: columns[0] for name, columns in names.items() if name and len(columns) == 1}

    def apart(first: _Column, second: _Column) -> set | None:
        """The parent's pairs, None as soon as two of its rows hold one."""
        pairs: set = set()
        if len(first.exact) * len(second.exact) < first.rows:
            return None
        for pair in zip(first.keys, second.keys):
            if pair in pairs:
                return None
            pairs.add(pair)
        return pairs

    found = []
    held = [headed(table) for table in tables]
    for t, parent in enumerate(tables):
        for c, child in enumerate(tables):
            if c == t or one_schema(layouts[c], layouts[t]) or frozenset((child["name"], parent["name"])) in related:
                continue
            shared = [(held[c][name], column) for name, column in held[t].items()
                      if name in held[c] and column.filled == column.rows and not column.unique and (column.integral or not column.numeric)]
            for pair in combinations(shared, 2):
                pair = tuple(sorted(pair, key=lambda ends: -len(ends[1].exact)))
                (one, first), (two, second) = pair
                rows = apart(first, second)
                if rows is None:
                    continue
                named = [names for names in zip(one.keys, two.keys) if None not in names]
                share = len(rows.intersection(named)) / len(set(named)) if named else 0.0
                if share >= VALUE_FLOOR and len(set(named)) < len(named):
                    found.append((-share, c, t, one.position, two.position, pair))
    out = []
    for share, c, t, _one, _two, pair in sorted(found, key=lambda key: key[:-1]):
        child, parent = tables[c]["name"], tables[t]["name"]
        ends = next((ends for ends in (pair, pair[::-1]) if (child, ends[0][0].name) not in taken), None)
        if ends is None or frozenset((child, parent)) in related:
            continue
        related.add(frozenset((child, parent)))
        taken.add((child, ends[0][0].name))
        out.append({"from_table": child, "from_cols": tuple(own.name for own, _theirs in ends), "to_table": parent,
                    "to_cols": tuple(theirs.name for _own, theirs in ends), "conf": round(-share, 2), "inclusion": round(-share, 2)})
    return out


def decide_keys(tables, asks: dict) -> dict:
    """The Decisions API's parent for each child column of ``asks`` ({(child table, child column): [(parent table, parent
    column)]}): one closed question a child, among its candidates and none. A child table's questions go in one call
    (ASK_BATCH a call), whose state is that table and its children's candidate tables, STATE_ROWS rows each (the child
    table's first; a candidate parent's rows that hold the values of those rows first, ``shown``), so
    a call reads the same whatever other tables the request holds (saved references are weighed one by one, master.py);
    each answer is kept in the process by its body and the transport that answered it, the transport itself (MEMO_DECISIONS:
    its id alone named another transport once the first was gone and the second took its address, and the second was
    given the first one's answers), the calls at once. {(child table, child column):
    (parent table, parent column, probability)} for each child whose chosen parent reaches DECIDE_FLOOR, alone or with
    those that list the same things (``_chosen_parent``). A call that cannot be answered leaves its children out."""
    if not asks:
        return {}
    from concurrent.futures import ThreadPoolExecutor
    named = {str(table["name"]): table for table in tables}

    def cell(value):
        return "" if value is None else str(value)[:60]

    def shown(name, held=None):
        """A table as the call's state shows it: its first STATE_ROWS rows; a candidate parent (``held``: its candidate
        columns, each with the values of its child's shown rows) shows first its rows holding those values as the key
        compares them once their format is set aside (``format_key``), so the rows that name the child's are in view
        whatever order either table is in."""
        table = named[name]
        rows = table["rows"]
        picked = []
        if held:
            at = {str(column): i for i, column in enumerate(table["columns"])}
            wanted = [(at[column], values) for column, values in held.items() if column in at]
            for index, row in enumerate(rows):
                if len(picked) == STATE_ROWS:
                    break
                if any(i < len(row) and format_key(row[i]) in values for i, values in wanted):
                    picked.append(index)
        chosen = set(picked)
        picked += [index for index in range(min(len(rows), STATE_ROWS)) if index not in chosen][:STATE_ROWS - len(picked)]
        return {"name": name, "columns": [str(column) for column in table["columns"]],
                "rows": [[cell(value) for value in rows[index]] for index in sorted(picked)]}

    def child_values(table, column):
        child = named[table]
        at = [str(name) for name in child["columns"]].index(column)
        return {key for row in child["rows"][:STATE_ROWS] if at < len(row)
                for key in (format_key(row[at]),) if key is not None}

    calls = []
    for table in dict.fromkeys(child for child, _column in sorted(asks)):
        children = [slot for slot in sorted(asks) if slot[0] == table]
        for at in range(0, len(children), ASK_BATCH):
            batch = children[at:at + ASK_BATCH]
            others = sorted({other for slot in batch for other, _parent in asks[slot]}, key=list(named).index)
            held = {}
            for slot in batch:
                for other, parent in asks[slot]:
                    held.setdefault(other, {}).setdefault(parent, set()).update(child_values(*slot))
            state = {"tables": [shown(table), *(shown(other, held[other]) for other in others)]}
            questions = {}
            for n, (_table, column) in enumerate(batch):
                criteria = {f"p{i + 1}": f'column "{parent}" of table "{other}"' for i, (other, parent) in enumerate(asks[(table, column)])}
                criteria["none"] = "none of these columns"
                questions[f"k{n}"] = {"instructions": KEY_QUESTION.format(column=column, table=table), "criteria": criteria}
            calls.append((batch, state, questions))

    def ask(call):
        batch, state, questions = call
        fields = _decided(state, questions)
        if fields is None:
            return {}
        return {slot: ({parent: fields[f"k{n}"].get(f"p{i + 1}", 0.0) for i, parent in enumerate(asks[slot])}, fields[f"k{n}"].get("none", 0.0))
                for n, slot in enumerate(batch)}

    from engine import request_timing
    said = {}
    with request_timing.span("key_decisions"), ThreadPoolExecutor(max_workers=min(8, len(calls))) as pool:
        for part in pool.map(ask, calls):
            said.update(part)
    chosen = {slot: _chosen_parent(slot, said) for slot in sorted(said)}
    return {slot: parent for slot, parent in chosen.items() if parent is not None}


def _chosen_parent(slot, said: dict) -> tuple | None:
    """(parent table, parent column, probability) of a child column, from what the Decisions API held of each child asked
    about (``said``: {child: ({candidate parent: probability}, probability of none)}): its likeliest candidate, where that
    and the candidates that list the same things reach DECIDE_FLOOR together; None where they do not. A workbook lists
    its products on one tab, their prices on a second and what is in stock on a third, and each names the products a
    line of the sales is of: the answer was 0.50, 0.25 and 0.23 with none at 0.01, no key was found between any two of
    the four tabs, and "what did we take in sales altogether?" was the units added up (2026-12-29); and beside a saved
    reference that lists the payment instruments again, the commission on card payments was worked out from the
    reference's amount and from no payment. Two columns list the same things where the API reads one as a key into the
    other: that column against none alone (its other candidates left aside) reaches the floor, asked of either, and holds
    SAME_FLOOR of the answer itself, so that a share of a few hundredths beside a smaller none ties nothing (over 392
    workbooks the least such share was 0.35; a workbook of eight tabs that all list the same things leaves each an eighth). Two
    tables' ids that both count 1, 2, 3 name nothing of each other, and a child's answer split between them stays
    undecided."""
    held, _none = said[slot]

    def same(one, other) -> bool:
        for child, parent in ((one, other), (other, one)):
            theirs, none = said.get(child, ({}, 0.0))
            if theirs.get(parent, 0.0) >= max(SAME_FLOOR, DECIDE_FLOOR * (theirs.get(parent, 0.0) + none)):
                return True
        return False

    best = max(sorted(held), key=lambda parent: held[parent])
    whole = sum(p for parent, p in held.items() if parent == best or same(best, parent))
    return (*best, whole) if whole >= DECIDE_FLOOR else None


def _decided(state, questions) -> dict | None:
    """A Decisions call about keys, its answers kept in the process by its body and the transport that answered it
    (MEMO_DECISIONS); None where it cannot be answered."""
    import engine.llm as llm
    from engine.llm import LLMUnavailable, decide, decision_hash, decisions_payload, in_parts
    digest = (llm.DECISIONS_TRANSPORT, decision_hash(decisions_payload(state, in_parts(questions))))
    with _DECIDED_LOCK:
        fields = _DECIDED.get(digest)
    if fields is None:
        try:
            fields = decide(state, questions).fields
        except LLMUnavailable:
            return None
        with _DECIDED_LOCK:
            _DECIDED[digest] = fields
            while len(_DECIDED) > MEMO_DECISIONS:
                _DECIDED.pop(next(iter(_DECIDED)))
    return fields


def own_keys(tables, keys) -> list[dict]:
    """The keys of a table's lines into the table itself: "Reports to" holds the Staff ID of the person's boss, "Replaces"
    the number of another part. "Who is Rosa Diaz's boss?" was answered "E11", the staff list's own line for him never
    read (2026-12-25). A child column holds at least two different values, VALUE_FLOOR of them cells of another column whose
    cells are all filled and different, or all but one, and seldom the one on its own line; the Decisions API says of each such column
    which it names the table's rows by, if any, since a rank's small numbers hold every other small number too. None for a
    column ``keys`` already relates to another table. Read on the cells' texts: a sheet writes its own numbers one way."""
    related = frozenset((key["from_table"], str(column)) for key in keys for column in (key.get("from_cols") or (key.get("from_col"),)))
    found = memoized("own_keys", lambda: (sorted(related), content_key(tables)), lambda: _own_keys(tables, related), table_cells(tables))
    return [dict(key) for key in found]


def _own_keys(tables, related: frozenset) -> list[dict]:
    asks = []
    for table in tables:
        columns = [[None if value is None or str(value).strip() == "" else str(value).strip() for value in cells(table, at)] for at in range(len(table["columns"]))]
        unique = {at: set(column) for at, column in enumerate(columns) if len(column) > 2 and None not in column and len(set(column)) == len(column)}
        candidates = {}
        for at, column in enumerate(columns) if unique else ():
            held = set(column) - {None}
            if len(held) < 2 or (table["name"], str(table["columns"][at])) in related:
                continue
            into = [other for other, values in unique.items() if other != at and (len(held & values) >= VALUE_FLOOR * len(held) or _all_but_one(len(held & values), len(held)))
                    and 2 * sum(mine == theirs for mine, theirs in zip(column, columns[other])) < len(column)]
            if into:
                candidates[at] = into
        if candidates:
            asks.append((table, columns, candidates))

    def ask(call):
        table, columns, candidates = call
        named = [str(column) for column in table["columns"]]
        first = list(range(min(len(table["rows"]), STATE_ROWS)))
        wanted = {columns[at][row] for at in candidates for row in first} - {None}
        further = [row for row in range(len(first), len(table["rows"])) if any(columns[other][row] in wanted for into in candidates.values() for other in into)][:STATE_ROWS]
        state = {"table": {"name": str(table["name"]), "columns": named, "rows": [[(column[row] or "")[:60] for column in columns] for row in (*first, *further)]}}
        questions = {f"k{at}": {"instructions": OWN_KEY_QUESTION.format(column=named[at]),
                                "criteria": {**{f"p{other}": f'column "{named[other]}"' for other in into}, "none": "none of them"}} for at, into in candidates.items()}
        fields = _decided(state, questions) or {}
        out = []
        for at, into in candidates.items():
            read = fields.get(f"k{at}", {})
            other = max(into, key=lambda other: read.get(f"p{other}", 0.0))
            if read.get(f"p{other}", 0.0) >= DECIDE_FLOOR:
                out.append({"from_table": table["name"], "from_col": table["columns"][at], "to_table": table["name"], "to_col": table["columns"][other], "conf": round(read[f"p{other}"], 2)})
        return out
    if not asks:
        return []
    from concurrent.futures import ThreadPoolExecutor
    from engine import request_timing
    with request_timing.span("own_keys"), ThreadPoolExecutor(max_workers=min(8, len(asks))) as pool:
        return [key for part in pool.map(ask, asks) for key in part]


def key_mapping(tables, edge) -> list[tuple[str, str]]:
    """(child cell, parent cell) for every distinct filled cell of ``edge``'s child column with a parent value: the parent
    cell equal to it as the executed join compares them, else the one of its format (``format_key``, the first such
    parent cell when several share it), else, for text, its nearest parent cell by meaning at MEANING_FLOORS' middle floor
    and MEANING_MARGIN ahead of the next, over all its cells (CHILD_CELLS at a time). Sorted by the child cell."""
    named = {table["name"]: table for table in tables}
    child = _profile(named[edge["from_table"]], named[edge["from_table"]]["columns"].index(edge["from_col"]))
    parent = _profile(named[edge["to_table"]], named[edge["to_table"]]["columns"].index(edge["to_col"]))
    exact = {str(key): text for key, text in zip(parent.keys, cells(named[edge["to_table"]], parent.position))
             if key is not None for text in (str(text).strip(),)}
    out, rest = {}, []
    for text in child.texts:
        match = exact.get(text) if not child.numeric else None
        if match is None:
            match = parent.formats.get(format_key(text, child.day_first))
        if match is not None:
            out[text] = match
        else:
            rest.append(text)
    if rest and not child.numeric and not parent.numeric:
        options = _draw(parent.texts, PARENT_CELLS)
        floor = MEANING_FLOORS[len(MEANING_FLOORS) // 2]
        held = _vectors(options)
        for start in range(0, len(rest), CHILD_CELLS):
            part = rest[start:start + CHILD_CELLS]
            similarity = _similarity(_vectors(part), held)
            order = np.argsort(-similarity, axis=1, kind="stable")
            for i, text in enumerate(part):
                best = similarity[i, order[i, 0]]
                second = similarity[i, order[i, 1]] if similarity.shape[1] > 1 else -1.0
                if best >= floor and best - second >= MEANING_MARGIN:
                    out[text] = options[int(order[i, 0])]
    return sorted(out.items())


def _explicit_fk(raw, tables):
    if hasattr(raw, "as_foreign_key"):
        raw = raw.as_foreign_key(1.0)
    if not isinstance(raw, dict):
        raise ValueError("explicit foreign keys must be mappings or ExplicitKeyEdge values")
    from_table, to_table = str(raw.get("from_table", "")), str(raw.get("to_table", ""))
    from_cols = raw.get("from_cols", (raw.get("from_col"),))
    to_cols = raw.get("to_cols", (raw.get("to_col"),))
    if isinstance(from_cols, str) or isinstance(to_cols, str):
        raise ValueError("explicit foreign-key columns must be collections")
    from_cols, to_cols = tuple(from_cols), tuple(to_cols)
    if not from_cols or len(from_cols) != len(to_cols) or None in from_cols + to_cols:
        raise ValueError("explicit foreign keys require equally sized, non-empty column tuples")
    columns = {str(table["name"]): set(map(str, table["columns"])) for table in tables}
    if from_table not in columns or to_table not in columns:
        raise ValueError("explicit foreign key references an unknown table")
    if not set(map(str, from_cols)) <= columns[from_table] or not set(map(str, to_cols)) <= columns[to_table]:
        raise ValueError("explicit foreign key references an unknown column")
    confidence = raw.get("conf", raw.get("confidence", 1.0))
    if (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
            or not isfinite(float(confidence)) or not 0.0 <= confidence <= 1.0):
        raise ValueError("explicit foreign-key confidence must be in [0,1]")
    inclusion = raw.get("inclusion", confidence)
    if (isinstance(inclusion, bool) or not isinstance(inclusion, (int, float))
            or not isfinite(float(inclusion)) or not 0.0 <= inclusion <= 1.0):
        raise ValueError("explicit foreign-key inclusion must be in [0,1]")
    edge = {
        "from_table": from_table, "from_cols": tuple(map(str, from_cols)),
        "to_table": to_table, "to_cols": tuple(map(str, to_cols)),
        "conf": float(confidence), "inclusion": float(inclusion),
        "explicit": True,
    }
    if len(from_cols) == 1:
        edge.update(from_col=str(from_cols[0]), to_col=str(to_cols[0]))
    if "cardinality" in raw:
        edge["cardinality"] = str(getattr(raw["cardinality"], "value", raw["cardinality"]))
    return edge


def _fk_signature(edge):
    from_cols = tuple(edge["from_cols"]) if "from_cols" in edge else (edge["from_col"],)
    to_cols = tuple(edge["to_cols"]) if "to_cols" in edge else (edge["to_col"],)
    return edge["from_table"], from_cols, edge["to_table"], to_cols


def relate(tables, explicit_fks=()):
    """Preserve source rows and merge validated trusted edges with the discovered keys an equi-join reads (a ``mapped``
    key joins through its mapping, engine/prepared.py, and is not one of them)."""
    explicit = [_explicit_fk(edge, tables) for edge in explicit_fks]
    merged = list(explicit)
    signatures = {_fk_signature(edge) for edge in explicit}
    probabilities = key_probabilities(tables) if explicit else {}
    # How probable the key head holds each declared local key's reference to the parent it is declared to reference
    # (0 for one it never weighs: a reference within one table, or to a parent whose cells are not all distinct).
    declared_sources = {}
    for edge in explicit:
        for column, target in zip(edge["from_cols"], edge["to_cols"]):
            key = (edge["from_table"], column)
            weighed = probabilities.get((edge["from_table"], column, edge["to_table"], target))
            held = 0.0 if weighed is None else 1.0 if weighed[0] is None else weighed[0]     # no head: a candidate is weighed
            declared_sources[key] = max(declared_sources.get(key, 0.0), held)
    for edge in discover_fks(tables):
        # A discovered key may name another parent for a declared local key (a component of a composite key included).
        # It never stands beside a trusted declaration the key head weighs, however it weighs the two; it stands beside
        # one the head cannot weigh: Spider musical declares actor.Musical_ID -> actor.Actor_ID (held-out 324,
        # 2026-10-17), a reference within one table, and Musical_ID's values are musical.Musical_ID's.
        if edge["mapped"]:
            continue
        signature = _fk_signature(edge)
        reverse = signature[2], signature[3], signature[0], signature[1]
        source = (edge["from_table"], edge["from_col"])
        overridden = source in declared_sources and declared_sources[source] > 0.0
        if not overridden and signature not in signatures and reverse not in signatures:
            merged.append({key: value for key, value in edge.items() if key != "mapped"})
            signatures.add(signature)
    return {"tables": tables, "fks": merged}
