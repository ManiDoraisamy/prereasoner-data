"""Which cells of a result's rows are its answer: one reading for every grader (regress/eval_sets.py: DataBench, the
fresh sets, HiTab, WikiTableQuestions; regress/messy_cases.py).

A result is rows of cells. A system that writes its query is told to put the answer in the first column
(engine/retry.py ANSWER_FIRST); the engine shows a rank's or a group's row as its name and then its figure, or, where
the question asks the figure, the figure and then the name (engine/program/execute.py answered). So the answer is one
column of the rows, and which one is read from the key, never from the system:

  a number key (NUMBER)   the first column whose cells are all numbers
  a text key (TEXT)       the first column whose cells are all text (no number)
  any other key (FIRST)   the first column: a date, a yes or no, a name that is itself a number ("2023", "7")

A cell is a number only where the whole cell is one, as a person writes it ("1,234.5", "$12", "25%", "(5)"): no number
is cut out of a label, so "Route 66" and "B2" are text. A key of one value is answered by one value: several rows
answer it where each row's answer cell holds that same value, or where the rows tie, differing in the answer cell and
alike in every other cell (the lines of a rank that share its figure, every one kept: "which Pokémon has the lowest
speed" is Shuckle, Munchlax and Pyukumuku at 5, and the key names the first), when the key's value is one of them. A
key of several values is answered by every row's answer cell, or, given in one row, by that row's cells of the key's
kind.

Until 2026-12-25 each grader read the answer by a rule of its own (DataBench the first cell, its numbers by every
digit of the cell; the fresh sets the first cell, or for a number the row's last number; HiTab the first cell; messy the
one row's last number), so one answer was right on one set and wrong on another, and a grade moved with the grader's
rule and not with the answer: "Route 66" was right for the key 66, "B2" and "S1" for the keys 2 and 1, and 1234.5
with a count of 17 beside it wrong for the key 1234.5 (the measurement review of 2026-12-25, F4)."""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path

NUMBER, TEXT, FIRST = "number", "text", "first"
_COMMON = Path(__file__).resolve().parent / "sets" / "fresh_dev" / "scripts" / "common.py"
_common = None


def common():
    """The fresh sets' own normalizers (sets/fresh_dev/scripts/common.py: norm_text, norm_yes_no, parse_list,
    to_number), loaded whole before they are shared: a grading thread never sees them half built."""
    global _common
    if _common is None:
        spec = importlib.util.spec_from_file_location("fresh_dev_common", _COMMON)
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        _common = loaded
    return _common


def number_of(cell) -> float | None:
    """The number a whole cell is, as the fresh sets' own to_number reads one (thousands commas, a "$" before it, a
    "%" after it, brackets for a negative), or None: text, a label holding a digit, an empty cell, a truth value."""
    return common().to_number(cell)


def kind_of(values) -> str:
    """The kind of a key's values: NUMBER where each is a number, TEXT where none is, FIRST otherwise (a mixed list)."""
    read = [number_of(value) is not None for value in values]
    return NUMBER if read and all(read) else TEXT if not any(read) else FIRST


def _empty(cell) -> bool:
    return cell is None or (isinstance(cell, float) and math.isnan(cell)) or (isinstance(cell, str) and cell.strip() == "")


def _is(kind: str, cell) -> bool:
    return (number_of(cell) is not None) == (kind == NUMBER)


def _column(rows: list[list], kind: str) -> int | None:
    """The answer's column: the first one, or for a NUMBER or TEXT key the first whose filled cells are all of that
    kind (and that holds one)."""
    if kind == FIRST:
        return 0
    for at in range(max(len(row) for row in rows)):
        cells = [row[at] for row in rows if at < len(row) and not _empty(row[at])]
        if cells and all(_is(kind, cell) for cell in cells):
            return at
    return None


def _same(a, b) -> bool:
    x, y = number_of(a), number_of(b)
    if x is not None and y is not None:
        return x == y or abs(x - y) <= 1e-9 * max(abs(x), abs(y))
    return " ".join(str(a).split()).casefold() == " ".join(str(b).split()).casefold()


def answer_cells(rows, kind: str, items: int | None = None) -> list:
    """Every row's answer cell, in the rows' order, empty ones left out. items: how many values the key holds; where it
    holds several and the result is one row, that row's first cells of the key's kind (its first filled cells for
    FIRST), as many as the key holds: the answer first, what supports it after."""
    held = [list(row) for row in rows if row is not None and len(row) and not all(_empty(cell) for cell in row)]
    if not held:
        return []
    if items is not None and items > 1 and len(held) == 1:
        return [cell for cell in held[0] if not _empty(cell) and (kind == FIRST or _is(kind, cell))][:items]
    at = _column(held, kind)
    if at is None:
        return []
    return [row[at] for row in held if at < len(row) and not _empty(row[at])]


def answer_choices(rows, kind: str) -> list:
    """The values a result answers a key of one value with: its answer cell where every row that holds one holds the
    same; each tied row's where the rows tie (they differ in the answer cell, every row holds one, and all their other
    cells are alike, at least one beside it: the tied lines of a rank, each as right as the one a key names); none
    where the rows are several answers (a listing, the top three with their own figures). A key is answered where its
    value is one of them."""
    held = [list(row) for row in rows if row is not None and len(row) and not all(_empty(cell) for cell in row)]
    at = _column(held, kind) if held else None
    if at is None:
        return []
    cells = [row[at] for row in held if at < len(row) and not _empty(row[at])]
    if not cells:
        return []
    if all(_same(cells[0], cell) for cell in cells[1:]):
        return [cells[0]]
    beside = [[cell for place, cell in enumerate(row) if place != at] for row in held]
    tied = len(cells) == len(held) and beside[0] and all(
        len(other) == len(beside[0]) and all(_same(x, y) for x, y in zip(other, beside[0])) for other in beside[1:])
    return cells if tied else []


def answer_cell(rows, kind: str):
    """The one value a result answers with, or None: its answer cell, the same in every row that holds one."""
    choices = answer_choices(rows, kind)
    return choices[0] if len(choices) == 1 else None


__all__ = ["FIRST", "NUMBER", "TEXT", "answer_cell", "answer_cells", "answer_choices", "common", "kind_of", "number_of"]
