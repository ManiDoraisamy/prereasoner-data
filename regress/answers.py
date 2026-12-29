"""Which cells of a result's rows are its answer, and the number each is: one reading for every grader
(regress/eval_sets.py: DataBench, the fresh sets, HiTab, WikiTableQuestions; regress/messy_cases.py).

A result is rows of cells. A system that writes its query is told to put the answer in the first column
(engine/retry.py ANSWER_FIRST); the engine shows a rank's or a group's row as its name and then its figure, or, where
the question asks the figure, the figure and then the name (engine/program/execute.py answered). So the answer is one
column of the rows, and which one is read from the key, never from the system:

  a number key (NUMBER)   the first column whose cells are all numbers
  a text key (TEXT)       the first column whose cells are all text (no number); the first column where none is
  any other key (FIRST)   the first column: a date, a yes or no, a name that is itself a number ("2023", "7")

A cell is a number where the sheet's own reader reads the whole cell as one (engine/sheet/grid.py read_cell, the
reading every cell of every workbook gets), and it is that number: "1,234.5", "£7.50", "€1,234.50", "(5)", "41(11)".
A percent is the fraction the sheet holds and the figure it writes (0.3 and 30 for "30%"): a number key is answered
by either. No number is cut out of a label: "Route 66" and "B2" are text. A number key's answer reaches its grader
as the number it is, so no grader reads a written cell again by a rule of its own. A key is read by its own set's
rule (the fresh sets' parser, HiTab's, WikiTableQuestions' evaluator, DataBench's official comparison); DataBench's
development comparison reads its gold, a plain numeral, with the reading here. The number is the sheet's, a float:
an integer of more than fifteen digits keeps a float's digits.

A figure with its unit after it ("2,100 tons", "7.50 USD", "5 acts": engine/sheet/values.py quantity_of) is a number
to a number key alone, and only where the result holds no column of numbers: the cells of its column state one unit,
as the sheet reads a column of them as numbers of that unit (engine/sheet/compiler.py), and a result of one such
cell is taken at its word. To a text key it is text. What the rows cannot tell: a name that begins with a figure,
given alone to a number key ("12 Angry Men", "10 Downing Street"), reads as that figure.

A key of one value is answered by one value: several rows answer it where each row's answer cell holds that same
value. Rows that tie answer a key only where its set's keys name one of a tie's lines, which DataBench's do ("which
Pokémon has the lowest speed" is Shuckle, Munchlax and Pyukumuku at 5, and the key names one). A fresh set's question
has exactly one right answer by the set's own rule (sets/fresh_dev/scripts/gen.py: a question with two is dropped),
and a messy key holds every label it accepts. Rows tie where they differ in the answer cell, are alike in every other
cell, and one of those cells is a number, the figure the lines of a rank share: rows alike in text or in a day alone
are a listing that shows what it was filtered on ("Berks, 2026-10-04", "Bucks, 2026-10-04"). What the rows cannot
tell: a listing beside one constant number from a tie at that number. On dev (2026-12-25) the four served answers
that are right as a tie are DataBench's, each a rank whose lines share its figure (051_Pokemon/9, 056_Emoji/10,
060_Bakery/10, 063_Influencers/8); on fresh dev the 86 answers listed and not served that were right only as a tie
were each a listing beside one constant number (every year beside one total), none the lines of a tie. What is left
among DataBench's listed answers is counted in spider/results/RESULTS.md. A key of several values is answered by
every row's answer cell, or, given in one row, by that row's cells of the key's kind.

A key's kind is its set's reading of it; a result's cells are read as the sheet reads them. Where the two read the
key's own text as different kinds, the cell that writes the key stands in a column of the other kind.
WikiTableQuestions' evaluator reads a key by its canonical form: "4th" is the number 4 to it and text in its table,
"£750" text to it and a number in its table; HiTab's own number reads "1.115 (0.521" as text. A grader of such a set
gives the key's own values (answer_readings' key), and the column of the kind the sheet reads them as answers too, as
the result writes it: the set's own comparison then takes the key as it is written, or leaves it. A date or a mixed
key keeps the first column. A number written with a note's mark, or as the place it names ("129*", "#2", "4th":
engine/sheet/values.py marked_number), is text where it stands alone and a number to the sheet in a column of its
like. So where a result holds no column of numbers, its first column of such figures answers a number key of such a
set too, as the result writes it: "4th" after the runner's name, as 4 would be read after it. From 2026-12-25 to
2026-12-29 a number key was answered from a column of numbers alone, so "4th" was wrong for the key "4th"
(WikiTableQuestions nt-1023, nt-8628, nt-8720): of the training split's 14,152 keys, the key's own text was wrong for
72 given alone and for 332 before a number ("74 years" before a year). What the rows cannot tell: such a figure
beside a column of numbers ("Silva", "4th", 2008), where the column of numbers is read.

Until 2026-12-25 each grader read the answer by a rule of its own (DataBench the first cell, its numbers by every
digit of the cell; the fresh sets the first cell, or for a number the row's last number; HiTab the first cell; messy the
one row's last number), so one answer was right on one set and wrong on another, and a grade moved with the grader's
rule and not with the answer: "Route 66" was right for the key 66, "B2" and "S1" for the keys 2 and 1, and 1234.5
with a count of 17 beside it wrong for the key 1234.5 (the measurement review of 2026-12-25, F4). The first reader
shared by them (bf5aed31) took a cell for a number by the fresh sets' parser, which reads a "$" before a number and
no other mark, and handed each grader the written cell, which it read again by a parser of its own: an answer takes
a cell from the sheet as the sheet writes it, so "what is the highest price" on a list in pounds, answered £7.50,
was graded wrong on every set, and "what number of acts does il giustino have?", answered "5 acts", wrong for the key
5 (WikiTableQuestions nt-13784). It read rows alike in any cell as tied, on every set that asks one value, so every
line of a category was right for "which is the highest" where the key named one of them, and both counties of
"between Berks County and Bucks County, which recorded more", listed beside one day, right for the key Berks (fresh
dev FD-0521, a listed answer; the review of bf5aed31, R1 and R2)."""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path

from engine.sheet.grid import read_cell
from engine.sheet.names import F_PERCENT, V_NUMBER
from engine.sheet.values import marked_number, quantity_of

NUMBER, TEXT, FIRST = "number", "text", "first"
_COMMON = Path(__file__).resolve().parent / "sets" / "fresh_dev" / "scripts" / "common.py"
_common = None


def common():
    """The fresh sets' own normalizers (sets/fresh_dev/scripts/common.py: norm_text, norm_yes_no, parse_list,
    to_number), loaded whole before they are shared: a grading thread never sees them half built. They read the sets'
    keys; a result's cells are read here."""
    global _common
    if _common is None:
        spec = importlib.util.spec_from_file_location("fresh_dev_common", _COMMON)
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        _common = loaded
    return _common


def _read(cell) -> tuple[float, bool] | None:
    """(the number the whole cell is, whether it is written as a percent) as the sheet's reader reads the cell, or None:
    text, a label holding a digit, a day, an empty cell, a truth value. A list of one value is that value."""
    if isinstance(cell, (list, tuple)) and len(cell) == 1:
        cell = cell[0]
    if cell is None or isinstance(cell, (bool, list, tuple, dict, set)):
        return None
    read = read_cell(1, 1, cell if isinstance(cell, (int, float)) else str(cell), None, False)
    if read is None or read.kind != V_NUMBER or not math.isfinite(read.value):     # "1e999" is no number a key is near
        return None
    return float(read.value), read.format_kind == F_PERCENT


def number_of(cell) -> float | None:
    """The number a whole cell is (a percent the fraction the sheet holds), or None."""
    read = _read(cell)
    return None if read is None else read[0]


def numbers_of(cell) -> tuple[float, ...]:
    """Every number a whole cell states: its number, and for a percent the figure it writes after the fraction it holds
    (0.3 and 30 for "30%"); none for a cell that is no number."""
    read = _read(cell)
    if read is None:
        return ()
    if not read[1]:
        return (read[0],)
    text = str(cell[0] if isinstance(cell, (list, tuple)) else cell)
    figure = _read(text.replace("%", "", 1)) if "%" in text else None
    return (read[0],) if figure is None else (read[0], figure[0])


def _figure(cell) -> float | None:
    """The number a cell is to a number key: its number, or the figure a text states before its unit."""
    number = number_of(cell)
    if number is not None or not isinstance(cell, str):
        return number
    quantity = quantity_of(cell)
    return None if quantity is None else quantity[0]


def row_numbers(row) -> list[list[float]]:
    """A row read alone, as a line of a breakdown is: for each of its cells the numbers it states to a number key, none
    for a label. Every number of each cell that is one; where no cell of the row is, the figure of each cell written
    with its unit."""
    stated = [list(numbers_of(cell)) for cell in row]
    if any(stated):
        return stated
    return [[] if (figure := _figure(cell)) is None else [figure] for cell in row]


def kind_of(values, number=None) -> str:
    """The kind of a key's values: NUMBER where each is a number, TEXT where none is, FIRST otherwise (a mixed list).
    number: the set's own reading of one of its keys as a number, where it has one; a cell's reading otherwise."""
    read = [(number or number_of)(value) is not None for value in values]
    return NUMBER if read and all(read) else TEXT if not any(read) else FIRST


def _empty(cell) -> bool:
    return cell is None or (isinstance(cell, float) and math.isnan(cell)) or (isinstance(cell, str) and cell.strip() == "")


def _held(rows) -> list[list]:
    return [list(row) for row in rows if row is not None and len(row) and not all(_empty(cell) for cell in row)]


def _of_one_unit(cells) -> bool:
    """A column's cells each a number or a figure with its unit after it, one unit among them and at least one such
    figure: numbers of that unit."""
    units = set()
    for cell in cells:
        if number_of(cell) is None:
            quantity = quantity_of(cell) if isinstance(cell, str) else None
            if quantity is None:
                return False
            units.add(quantity[1])
    return len(units) == 1


def _columns(rows: list[list]) -> list[list]:
    """Each column's filled cells, in the rows' order."""
    return [[row[at] for row in rows if at < len(row) and not _empty(row[at])] for at in range(max(len(row) for row in rows))]


def _column(rows: list[list], kind: str) -> int | None:
    """The answer's column. FIRST: the first one. TEXT: the first whose filled cells are all text, else the first one
    (a key that is text to its set may be written as the sheet writes a number: a score "41(11)"). NUMBER: the first
    whose filled cells are all numbers; where there is none, the first whose cells are figures of one unit; else none."""
    if kind == FIRST:
        return 0
    columns = _columns(rows)
    if kind == TEXT:
        return next((at for at, cells in enumerate(columns) if cells and all(number_of(cell) is None for cell in cells)), 0)
    plain = next((at for at, cells in enumerate(columns) if cells and all(number_of(cell) is not None for cell in cells)), None)
    return plain if plain is not None else next((at for at, cells in enumerate(columns) if cells and _of_one_unit(cells)), None)


def _same(a, b) -> bool:
    x, y = number_of(a), number_of(b)
    if x is not None and y is not None:
        return x == y or abs(x - y) <= 1e-9 * max(abs(x), abs(y))
    return " ".join(str(a).split()).casefold() == " ".join(str(b).split()).casefold()


def _stated(cell, kind: str) -> list:
    """What an answer cell hands a grader: the cell itself, or for a number key every number it states."""
    if kind != NUMBER:
        return [cell]
    numbers = numbers_of(cell)
    return list(numbers) if numbers else [_figure(cell)]


def _cells(rows, kind: str, items: int | None = None) -> list:
    """Every row's answer cell as the result holds it, in the rows' order, empty ones left out; of one row where the
    key holds several values, that row's first cells of the key's kind (its first filled cells for FIRST), as many as
    the key holds: the answer first, what supports it after."""
    held = _held(rows)
    if not held:
        return []
    if items is not None and items > 1 and len(held) == 1:
        filled = [cell for cell in held[0] if not _empty(cell)]
        if kind == FIRST:
            return filled[:items]
        if kind == TEXT:
            return [cell for cell in filled if number_of(cell) is None][:items]
        return [cell for cell, numbers in zip(filled, row_numbers(filled)) if numbers][:items]
    at = _column(held, kind)
    if at is None:
        return []
    return [row[at] for row in held if at < len(row) and not _empty(row[at])]


def _marked(cell) -> bool:
    """Whether a cell is a figure under a note's mark or written as the place it names ("129*", "#2", "2008†", "4th":
    engine/sheet/values.py marked_number): text where it stands alone, a number to the sheet in a column of its like."""
    return isinstance(cell, str) and number_of(cell) is None and marked_number(cell) is not None


def _marked_cells(rows, items: int | None = None) -> list:
    """Where a result holds no column of numbers, the cells of its first column of such figures, as the result writes
    them; of one row where the key holds several values, that row's such cells, as many as the key holds. None where
    the result holds a column of numbers, which is its figure, or no such column."""
    held = _held(rows)
    if not held:
        return []
    if items is not None and items > 1 and len(held) == 1:
        filled = [cell for cell in held[0] if not _empty(cell)]
        return [] if any(number_of(cell) is not None for cell in filled) else [cell for cell in filled if _marked(cell)][:items]
    columns = _columns(held)
    if any(cells and all(number_of(cell) is not None for cell in cells) for cells in columns):
        return []
    return next((cells for cells in columns if cells and all(_marked(cell) for cell in cells)), [])


def written_kind(key, kind: str) -> str | None:
    """The kind of a key's own text to the sheet, where that is another than its set reads it as (kind) and its set's
    reading names a column: "4th" is the number 4 to WikiTableQuestions' evaluator and text in its table, "£750" text
    to that evaluator and a number in its table. None where the two readings agree, and for a key whose set's reading
    names no column (FIRST: a date, a mixed list), which the first column answers."""
    if kind == FIRST:
        return None
    written = kind_of(key)
    return None if written == kind else written


def answer_readings(rows, kind: str, items: int | None = None, key=None) -> list[list]:
    """Every way a result answers a key of several values (items: how many it holds): its answer cells in the rows'
    order, for a number key as the numbers they are. One reading, or none where the result holds no answer; two where
    a number key's cells hold a percent: the fractions the sheet holds, then the figures it writes. key: the key's own
    values, given by a grader whose set reads a key and compares a written answer by rules of its own. Then two
    readings more, each as the result writes it, for that comparison to take or leave: where the sheet reads the
    key's values as another kind (written_kind), the cells of that kind's column; and for a number key, where the
    result holds no column of numbers, the cells of its first column of figures under a mark or written as a place
    (_marked_cells: "129*" for the key 129 and "4th" for the key "4th", each after its line's name)."""
    stated = [_stated(cell, kind) for cell in _cells(rows, kind, items)]
    readings = []
    if stated:
        readings.append([forms[0] for forms in stated])
        if any(len(forms) > 1 for forms in stated):
            readings.append([forms[-1] for forms in stated])
    if key is not None:
        written = written_kind(key, kind)
        as_written = [_cells(rows, written, items)] if written is not None else []
        if kind == NUMBER:
            as_written.append(_marked_cells(rows, items))
        for cells in as_written:
            if cells and cells not in readings:
                readings.append(cells)
    return readings


def answer_choices(rows, kind: str, tied: bool = False) -> list:
    """The values a result answers a key of one value with, for a number key as numbers (a percent both of its): its
    answer cell where every row that holds one holds the same; none where the rows are several answers (a listing, the
    top three with their own figures). tied: the key names one of a tie's lines, as DataBench's do, so each row's
    answer cell where the rows tie: they differ in the answer cell, every row holds one, their other cells are alike
    and one of those is a number (the lines of a rank that share its figure, each as right as the one the key names).
    A key is answered where its value is one of them."""
    held = _held(rows)
    at = _column(held, kind) if held else None
    if at is None:
        return []
    cells = [row[at] for row in held if at < len(row) and not _empty(row[at])]
    if not cells:
        return []
    if all(_same(cells[0], cell) for cell in cells[1:]):
        cells = cells[:1]
    else:
        beside = [[cell for place, cell in enumerate(row) if place != at] for row in held]
        if not (tied and len(cells) == len(held) and any(_figure(cell) is not None for cell in beside[0])
                and all(len(other) == len(beside[0]) and all(_same(x, y) for x, y in zip(other, beside[0])) for other in beside[1:])):
            return []
    return [value for cell in cells for value in _stated(cell, kind)]


__all__ = ["FIRST", "NUMBER", "TEXT", "answer_choices", "answer_readings", "common", "kind_of", "number_of", "numbers_of", "row_numbers", "written_kind"]
