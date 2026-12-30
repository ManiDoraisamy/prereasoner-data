"""A compiled table's figures laid out other ways, each as the sheet a person would have typed for them.

A sheet lays its figures out one way: its lines are states or kinds of killing, its columns years. A question may be
about the other side ("in how many of the years did rifles kill more than 400 people?" counts columns), about the
headings its lines stand under ("which agency spent the most on applied research?", each agency a heading over its
"basic research" and "applied research" lines), or about two headings at once ("what does fair or poor mental health of
the spouse do to the couple's income?"). The compiler reads those levels whole (Line.section, Column.path); here each
becomes the lines, or the columns, of a sheet of its own, compiled as any sheet is, so every program form reads it:

  by column     each figure column a line, each line a column, and beside its name each level of a header that has several
                ("men" and "women", each over four levels of schooling: "in how many of the eight groups are more than half
                married?", "at which levels are more than half of the men single?")
  by group      each group of columns a line, where every group holds the same ones, each of those under each line's name
  by heading    each heading a line, each line label that repeats under the headings a column for each figure column
  with headings each heading level a column of its own beside the lines
  main lines    the lines no other line stands over, without those under them ("the five biggest agencies" of a sheet that
                breaks some agencies down: a broken-down agency is its parts' subtotal, and its parts were ranked for it);
                by period and by change too ("which county lost the most residents between 2010 and 2022?" of a line a
                town and year, each county's own line adding up its towns)
  by period     each entity of a long table a line, each period its lines are of a column for each figure ("which insurer
                gained the most members between 2015 and 2024?" of a line an insurer and year)
  by change     each figure's change from the step in time before, a line a step, of a question about the steps themselves
                ("did employment go up every single year?", "which year saw the biggest drop from the year before?"): the
                days, months or years its cells or its headings write, or what a call of its own reads to name steps
                (Steps: "Q1 2021", "2011-12", "KW 12", "March", a matchday's number), a sheet for each size of them
  by item       each item a column's cells list a line, with the number its bracket holds ("how many goals did Lee score?" of
                scorers written "Day, Lee (2)"), of a question about the items themselves
  by pair       each two items of one cell a line, of a question who stands beside whom ("who has worked with Ann Lee?")
  by cell       each cell of columns that hold one sort of thing each under headings that say whose or when it is a line,
                its heading beside it, of a question about the headings or about what stands under several of them ("on
                which days does Ann work?", "how many shifts?" of a rota with a column a day)

Every cell is the sheet's own, in its own number format, and only the names are placed anew; by change, each is one of the
sheet's own figures less another, as a person fills such a column (=B3-B2). Each sheet keeps what it is of (Layout), which the
reasoning sheets show it by (docs/SHEETS_AS_REASONING.md SR22): the table, the way in words, and a change's two figures."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace

from engine.sheet.line_facts import LABEL_VALUE
from engine.sheet.lists import cell_items
from engine.sheet.model import Cell, Column, Line, SheetModel, Table
from engine.sheet.names import (HEADER, KEY, LABEL, MEASURE, NOTE, PEER, RECORD, ROW_TOTAL, S_ABOVE_TABLE, S_FIGURES, S_KEY_STATED, S_KEY_TIE, S_LABEL_VALUE, S_MODEL, S_TEXT_LINE, SUBTOTAL,
                                TITLE, TOTAL, V_DATE, V_NUMBER, V_TEXT)
from engine.sheet.payload import TabPayload, WorkbookPayload
from engine.sheet.peers import peer_groups, says_something
from engine.sheet.values import COMMA, by_point, decimal_mark, lettered_number, parse_number, stamp_seconds, suffixed_number, year_number

BY_COLUMN = "by column"
BY_GROUP = "by group"
BY_HEADING = "by heading"
WITH_HEADINGS = "with headings"
MAIN_LINES = "main lines"
BY_PERIOD = "by period"
BY_CHANGE = "by change"
BY_ITEM = "by item"
BY_PAIR = "by pair"
BY_CELL = "by cell"
BY_THING = "by thing"     # a table gathered from several tabs for the question asked (engine/program/rolled.py), no sheet of this file's
ARRANGED_COLUMNS = 80     # the most columns a sheet laid out anew may have
ARRANGED_LINES = 200      # the most lines of a table laid out by column, by heading or with its headings
PERIOD_LINES = 20_000     # and by period, by change or of its main lines, whose lines are no more than the table's own; by item or by pair and by cell, of the lines laid out
MAIN_FEWEST = 3           # a level of fewer lines is no list of main lines
HEADING_TOTALS = 0.8      # headings are lines of their own by their totals where at least this share of them print one
PERIOD_COLUMNS = 160      # and the most columns of figures it may then have, each figure one a period
ARRANGED_TABLES = 12      # the most tables of a workbook laid out anew
LISTS_MOST = 6            # and the most columns of lists laid out by their items, the first ones; of groups of columns by their cells
CHANGES_MOST = 8          # and the most sizes of steps in time a table's figures are laid out by change between, the smallest first
ARRANGED_SHEETS = 1_000   # more than the sheets one workbook is ever laid out in (at most 636 by the limits above)
CHANGED_SHARES = 12       # the most figures whose changes stand as a percent of the period before too
STEPS_FEWEST = 3          # a figure runs through at least so many steps in time
EARLIEST = "early"        # which of a column's or the headings' steps in time stands first on the sheet, as a call of its own
LATEST = "late"           # reads it (Steps)
BY_LINES = "lines"        # whose steps are the larger where the lines and the headings over them both name some: a line's (a
BY_HEADINGS = "heads"     # year a line, its months over the columns), or a heading's
STEADY = 0.9              # words say something of the entity itself where this share of the entities hold one value of them
REPEATED = 0.6            # headings hold the same lines where this share of each one's labels stands under others too

# what each way does to a table, in the words its reasoning sheet's step is labelled by (Layout.said): one wording a way
SAID = {BY_COLUMN: "each column of {} a line", BY_GROUP: "each group of columns of {} a line", BY_HEADING: "each heading of {} a line", WITH_HEADINGS: "the headings of {} beside their lines",
        MAIN_LINES: "only the main lines of {}", BY_PERIOD: "each period of {} a column", BY_CHANGE: "each figure of {} less the one before it",
        BY_ITEM: "each item of {} a line", BY_PAIR: "each pair of items of {} a line", BY_CELL: "each cell of {} a line", BY_THING: "each {} a line"}


@dataclass(frozen=True, slots=True)
class Step:
    """One figure's changes as by_change lays them out: the figure's name, what the one it is taken from is called ("the
    year before"), each line's two cells, its own (``now``) and the one before it (``was``), and whether the percent of it
    stands in the column after."""
    figure: str
    before: str
    now: tuple[Cell | None, ...]
    was: tuple[Cell | None, ...]
    percent: bool


@dataclass(frozen=True, slots=True)
class Steps:
    """What of a table names the steps its figures follow one another by, in time or up a ladder, as a call of its own read it
    (engine/program/closed.py step_records, steps_read). The days, months and years that cells and headings write name some
    unasked; what a person writes as a text or a number, "Q1 2021", "2011-12", "KW 12", "March" or matchday 3, is a step by
    what the column is of, and the sheet's own listing is all that orders it. ``columns``: {a sheet column whose cells were
    asked about: EARLIEST or LATEST, whichever step stands first there, "" where they name none (the year a shop was
    founded)}. ``headings``: {a level of the headings over the figures: its steps in the order of time}. ``apart``: of two
    columns, the smaller steps start anew in each of the larger (the rounds of a season), and none follows the last one of
    the larger before it, as January does December. ``larger``: whose are the larger steps, of a table whose lines and
    headings both name some (BY_LINES, BY_HEADINGS), "" where no line's or column's run on into the next one's."""
    columns: Mapping[int, str] = field(default_factory=dict)
    headings: Mapping[int, tuple[str, ...]] = field(default_factory=dict)
    apart: bool = False
    larger: str = ""


@dataclass(frozen=True, slots=True)
class Layout:
    """What a sheet laid out anew is of: the table, by its tab and its place in it, as its step's label calls it
    (``table``: "Table 20", "table 2 of Table 20" where the tab holds several, "the main lines of Table 20" laid out again,
    "Scorers in Table 20" by the items of its Scorers) and the way it is laid out. ``figure``: by period, the one figure
    whose cells stand under the periods, which no header of the sheet names. ``steps``: by change, each column of changes,
    by its place on the sheet, with the figures it is computed from, a line of them from the sheet's row ``first`` on.
    ``item`` and ``beside``: by item and by pair, the places on the sheet of the two columns that are each item's own: the
    item, and what stands beside it, by pair the other item of its cell and by item the number in the brackets after it
    (0 where the cells write none, and both 0 any other way); every other column is the whole line's, and its cell stands
    again beside each item of the line. ``tallied``: that number is 1 beside an item the cells write none after. ``own``:
    by cell, and by the items of a sheet laid out by its cells, the place on the sheet from which on its columns are each
    cell's own, the headings it stands under and the cell, and not its line's; 0 of any other. ``kept``: a cell of each of
    the sheet's lines that is of a record of the table, no total there and none here, whatever its figures add up to
    (compile_tab's kept). ``summed``: a cell of each line that is a total of the table, with the first and the last row of
    the lines it stands for (compile_tab's summed). ``marks``: what the whole numbers with a mark between them that its
    columns write were read to be in the table, and how surely (compile_workbook's marks; Column.numbers, Column.sure).
    ``totals``: each of its columns that is a line, or of lines, the table sets apart as a total, by its place on the
    sheet, with the places of the columns of the lines it stands for (compile_tab's totals). ``tabs`` and ``by``: of a table
    gathered from several tabs, those tabs and what its lines are, "Material" or "month"."""
    tab: str
    index: int
    table: str
    way: str
    figure: str = ""
    first: int = 0
    steps: Mapping[int, Step] = field(default_factory=dict)
    item: int = 0
    beside: int = 0
    tallied: bool = False
    own: int = 0
    kept: frozenset[tuple[int, int]] = frozenset()
    summed: Mapping[tuple[int, int], tuple[int, int]] = field(default_factory=dict)
    marks: Mapping[int, tuple[str, float]] = field(default_factory=dict)
    totals: Mapping[int, tuple[int, ...]] = field(default_factory=dict)
    tabs: tuple[str, ...] = ()
    by: str = ""

    @property
    def said(self) -> str:
        return SAID[self.way].format(self.table) + (f" of {self.figure}" if self.figure else "")

    def titled(self, names: Mapping[str, str]) -> Layout:
        """This layout with its tab by the name its person gave it (``names``: a tab -> its name), which what the step's
        label calls the table ends with: "the main lines of Sales (US)" for the request's sales_us."""
        if self.tabs:
            tabs = tuple(names.get(tab, tab) for tab in self.tabs)
            return replace(self, tabs=tabs, table=f"{self.by} in {' and '.join(tabs)}")
        return replace(self, table=self.table.removesuffix(self.tab) + names.get(self.tab, self.tab))


def gathered_name(tabs: Collection[str], by: str) -> str:
    """What a table gathered from several tabs is called: "Sales and Expenses by month"."""
    return f"{' and '.join(tabs)} by {by}"


def _clean(text) -> str:
    return " ".join(str(text).split())


def _lines(table: Table) -> list[Line]:
    return sorted((*table.lines, *table.printed), key=lambda line: line.row)


def _written(line: Line, position: int) -> str:
    cell = line.cells.get(position)
    return "" if cell is None or cell.raw is None else _clean(cell.raw)


def _label(table: Table, lines: list[Line], apart: Collection[Column] = ()) -> Column | None:
    """The column that names each line: its one text key or label, none of ``apart``; else its first column where that holds
    years."""
    named = [column for column in table.columns if column.kind == V_TEXT and column.role in (KEY, LABEL) and column.col >= 0 and column not in apart]
    if named:
        return named[0]
    first = table.columns[0] if table.columns else None
    cells = [line.cells[first.position] for line in lines if first.position in line.cells] if first is not None else []
    return first if cells and all(cell.kind == V_NUMBER and year_number(cell.value) for cell in cells) else None


def _figures(table: Table, label: Column | None) -> list[Column]:
    return [column for column in table.columns if column is not label and column.col >= 0 and column.filled
            and (column.role in (MEASURE, PEER, ROW_TOTAL) or column.kind == V_NUMBER)]


def _numbers_its_lines(table: Table, column: Column) -> bool:
    """A column that says which line this is and measures nothing: a rank, a place, a game's or a week's number, counted
    from 1 down the lines, ties allowed. Laid out as a line of its own it stood among the medals ("Did Germany win mostly
    gold, silver or bronze?" was answered "Rank", 13, 2026-12-25)."""
    held = [line.cells[column.position] for line in table.lines if column.position in line.cells]
    values = [cell.value for cell in held if cell.kind == V_NUMBER]
    return (len(values) == len(held) >= 2 and values[0] == 1 and values[-1] > 1
            and all(value == at or value == before for at, (before, value) in enumerate(zip([None, *values], values), 1)))


def _path(column: Column) -> tuple[str, ...]:
    return tuple(_clean(part) for part in (column.path or (column.name,)) if _clean(part)) or (column.name,)


def _years(names) -> bool:
    names = [name.removesuffix(".0") for name in names]
    return bool(names) and all(name.isdigit() and year_number(float(name)) for name in names)


def _in_full(cell: Cell):
    """A cell as the sheet writes it, but a number whose letters stand before it ("Rs. 45,000") or are read only by the
    workbook's loading ("€110.5M", "2.4m", "kr 40": compiler._read_lettered) as the number itself, and one its column reads
    by a comma before the decimals ("1.234,50 €") as the point reads it ("1,234.50 €"): the laid out sheet is compiled by
    its cells alone, where those would be text, or another number."""
    if cell.kind != V_NUMBER or not isinstance(cell.raw, str):
        return cell.raw
    written = by_point(cell.raw) if decimal_mark(cell.raw, cell.value) == COMMA else cell.raw
    read = lettered_number(written)
    return cell.value if read is not None and (read[2] or read[0] != cell.value or suffixed_number(written) is None) else written


class _Sheet:
    """A sheet being laid out: its title lines, then its rows, each cell with the format it was written in."""

    def __init__(self, table: Table, tab: TabPayload):
        self.tab = tab
        self.rows: list[list] = [[_clean(text)] for _address, text in table.context.titles]
        self.roles = {at: (NOTE, (S_LABEL_VALUE,)) if LABEL_VALUE.match(text) else (TITLE, (S_ABOVE_TABLE,)) for at, (text,) in enumerate(self.rows, 1)}     # of its titles and of its lines of records (known_roles)
        self.formats: dict[tuple[int, int], str] = {}
        self.merges: list[tuple[int, int, int, int]] = []
        self.figure = ""                         # what no cell of it says (Layout): by period, its one figure; by change,
        self.first = 0                           # its first row of lines and each column of changes
        self.steps: dict[int, Step] = {}
        self.listed = ""                         # by item and by pair, the column of lists laid out by its items,
        self.item = self.beside = 0              # the places of the item and of what stands beside it, and whether that
        self.tallied = False                     # is a 1 no cell writes beside some of them; by cell, those of the cell and
                                                 # of the first heading it stands under, 0 where all stand under one
        self.kept: set[tuple[int, int]] = set()  # a cell of each line of the sheet that is of records of the table alone
        self.summed: dict[tuple[int, int], tuple[int, int]] = {}     # and of each that is a total of the table: its lines' first and last row
        self.numbers = {column.col: (column.numbers, column.sure) for column in table.columns if column.numbers}
        self.marks: dict[int, tuple[str, float]] = {}     # what the numbers of its columns were read to be there (Layout.marks)
        self.totals: dict[int, tuple[int, ...]] = {}     # its columns that are totals there, and those of the lines each stands for (Layout.totals)

    def row(self, cells, *lines: Line) -> None:
        """The next line of the sheet; ``lines``: the table's lines it is of, where it is of any."""
        out, figures = [], False
        for at, cell in enumerate(cells, 1):
            if isinstance(cell, Cell):
                figures = figures or cell.kind in (V_NUMBER, V_DATE)
                written = self.tab.format_exceptions.get((cell.row, cell.col)) or self.tab.formats.get(cell.col)
                if written:
                    self.formats[(len(self.rows) + 1, at)] = written
                if cell.col in self.numbers:
                    self.marks.setdefault(at, self.numbers[cell.col])
                cell = _in_full(cell)
            out.append("" if cell is None else cell)
        self.rows.append(out)
        if lines and all(line.role == RECORD for line in lines):
            self.kept.update((len(self.rows), at) for at, cell in enumerate(out, 1) if cell != "")
            figures = figures or any(isinstance(cell, (int, float)) or isinstance(cell, str) and parse_number(cell) is not None for cell in out)
            self.roles[len(self.rows)] = (RECORD, (S_FIGURES if figures else S_TEXT_LINE,))

    def known_roles(self) -> dict[int, tuple[str, tuple[str, ...]]] | None:
        """The role of each of its lines, as line_roles.read_roles gives them, where those are its titles, one line of headers
        and lines of records alone, as by item and by pair; None of any other sheet. Its lines are not read again for what
        they are: that was a third of the compile of the 16,767 lines of 45 columns DataBench's 057_Spain has by item
        (2026-12-28)."""
        head = next((at for at in range(1, len(self.rows) + 1) if at not in self.roles), 0)
        return {**self.roles, head: (HEADER, (S_MODEL,))} if head and len(self.roles) == len(self.rows) - 1 and head < len(self.rows) else None

    def payload(self, name: str) -> TabPayload:
        return TabPayload(name, rows=self.rows, format_exceptions=self.formats, merges=self.merges, date1904=self.tab.date1904)


def _turned(table: Table, alike: Collection[tuple[Column, ...]]) -> tuple[list[Line], list[str], list[Column]] | None:
    """What stands across a sheet laid out by its columns and what down it: the table's lines, what each is called there,
    its headings and its label, and its figure columns; None where there are fewer than two of either, or more lines than
    a sheet may have columns. The columns that hold one sort of thing (``alike``: the groups the sheet is laid out by the
    cells of) are lines together or not at all, and none of them names the lines: of a register's eight days the three a
    line of whose marks differ were laid out, and "how many days was he absent" was 1 of them for 2 (2026-12-25)."""
    lines = _lines(table)
    label = _label(table, lines, [column for group in alike for column in group])
    if label is None or not 2 <= len(lines) <= ARRANGED_COLUMNS:
        return None
    figures = [column for column in _figures(table, label) if column.role != KEY and not _numbers_its_lines(table, column)]
    beside = [column for group in alike if any(column in figures for column in group) for column in group]
    figures = [column for column in table.columns if column in figures or column in beside]
    if len(figures) < 2:
        return None
    over_all = lines and all(line.section[:1] == lines[-1].section[:1] for line in lines[1:]) and bool(lines[-1].section)
    names, seen = [], Counter()
    for line in lines:
        headings = [_clean(heading) for heading in line.section][1 if over_all else 0:]
        own = _written(line, label.position)
        name = ": ".join([*headings, own] if own and own not in headings[-1:] else headings or [own]) or f"line {line.row}"
        seen[name] += 1
        names.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return lines, names, figures


def by_column(table: Table, tab: TabPayload, alike: Collection[tuple[Column, ...]] = ()) -> _Sheet | None:
    """Each figure column a line, named by its header, and each line a column, named by its headings and its label
    (_turned). Where several levels of the header tell the columns apart ("men" and "women", each over four levels of
    schooling) each stands in a column of its own beside the name, as the headings of lines do (with_headings): eight
    groups are eight lines to count, and those of the men are told from the women's. Every group a line of its own
    (by_group) held neither ("in how many of the eight groups are more than half married" was 1 for 6; the generated
    sweep, 2026-12-25). Of columns told apart by one level alone, a year, or a name over what every one of them says
    alike ("Poland" over "percent"), that is the name."""
    turned = _turned(table, alike)
    if turned is None:
        return None
    lines, names, figures = turned
    paths = [_path(column) for column in figures]
    levels = [held for held in ([path[at] if at < len(path) else "" for path in paths] for at in range(max(map(len, paths)))) if len(set(held)) > 1]
    called = [" ".join(path) for path in paths]
    if len(levels) == 1 and (_years(levels[0]) or levels[0] == [path[0] for path in paths]):
        called = levels[0]
    levels = levels if len(levels) > 1 else []
    years = next((held for held in levels if _years(filter(None, held))), None)
    heads = ["Year" if held is years else "" for held in levels]
    sheet = _Sheet(table, tab)
    sheet.row(["Year" if _years(called) else "", *(head or f"Heading {at + 1 - sum(map(bool, heads[:at]))}" for at, head in enumerate(heads)), *names])
    sheet.totals = {len(heads) + 2 + at: tuple(len(heads) + 2 + one for one in added) for at, added in _totals_among(lines).items()}
    for at, (column, name) in enumerate(zip(figures, called)):
        sheet.row([name, *(held[at] for held in levels), *(line.cells.get(column.position) for line in lines)])
    return sheet


def by_group(table: Table, tab: TabPayload, alike: Collection[tuple[Column, ...]] = ()) -> _Sheet | None:
    """Each group of figure columns a line, where every group holds the same several columns ("%", "from" and "to" under
    each of three groups), and each of those stands under each line's name."""
    turned = _turned(table, alike)
    if turned is None:
        return None
    lines, names, figures = turned
    paths = {_path(column): column for column in figures}
    groups: dict[str, list[tuple[str, ...]]] = {}
    for path in paths:
        groups.setdefault(path[0], []).append(path[1:])
    under = next(iter(groups.values()))
    if len(paths) < len(figures) or len(groups) < 2 or len(under) < 2 or any(held != under for held in groups.values()) or len(lines) * len(under) >= ARRANGED_COLUMNS:
        return None
    sheet = _Sheet(table, tab)
    sheet.row(["Year" if _years(groups) else "", *(f"{name}: {' '.join(part)}" for name in names for part in under)])
    sheet.totals = {2 + at * len(under) + part: tuple(2 + one * len(under) + part for one in added) for at, added in _totals_among(lines).items() for part in range(len(under))}
    for group in groups:
        sheet.row([group, *(line.cells.get(paths[(group, *part)].position) for line in lines for part in under)])
    return sheet


def by_heading(table: Table, tab: TabPayload) -> _Sheet | None:
    """Each heading whose lines repeat under the other headings a line, with its own figures where the heading is a line
    itself, and each repeated line label a column for each figure column."""
    lines = _lines(table)
    label = _label(table, lines)
    if label is None:
        return None
    figures = _figures(table, label)
    under: dict[tuple[str, ...], dict[str, Line]] = {}
    for line in lines:
        if line.section:
            under.setdefault(tuple(_clean(heading) for heading in line.section), {}).setdefault(_written(line, label.position), line)
    held = Counter(name for named in under.values() for name in named)
    headings = [heading for heading, named in under.items() if len(named) >= 2 and sum(held[name] >= 2 for name in named) >= REPEATED * len(named)]
    if len(headings) < 2 or not figures:
        return None
    repeated = list(dict.fromkeys(name for heading in headings for name in under[heading] if sum(name in under[other] for other in headings) >= 2))
    own = {}
    for line in lines:
        path = (*(_clean(heading) for heading in line.section), _written(line, label.position))
        if path in under and path in headings:
            own[path] = line
    if (len(repeated) + bool(own)) * len(figures) >= ARRANGED_COLUMNS:
        return None
    depth = max(len(heading) for heading in headings)
    levels = [at for at in range(depth) if len({heading[at] if at < len(heading) else "" for heading in headings}) > 1] or [depth - 1]
    called = [" ".join(_path(column)) for column in figures]
    sheet = _Sheet(table, tab)
    sheet.row([*("" if at != levels[-1] else _clean(label.name) for at in levels), *(called if own else ()), *(f"{name}: {figure}" for name in repeated for figure in called)])
    # a repeated label is a total where it is one under each of its headings, and a heading's own figures are where it is a line set apart
    first = {name: len(sheet.rows[-1]) - (len(repeated) - at) * len(figures) + 1 for at, name in enumerate(repeated)}
    stands = {id(lines[at]): {_written(lines[one], label.position) for one in added} for at, added in _totals_among(lines).items()}
    named = {name: [under[heading][name] for heading in headings if name in under[heading]] for name in repeated}
    for start, held in ([(len(levels) + 1, [own[heading] for heading in headings if heading in own])] if own else []) + [(first[name], named[name]) for name in repeated]:
        if all(id(line) in stands for line in held):
            members = [first[name] for name in repeated if first[name] != start and any(name in stands[id(line)] for line in held)]
            sheet.totals.update((start + at, tuple(one + at for one in members)) for at in range(len(figures)))
    for heading in headings:
        cells = [heading[at] if at < len(heading) else "" for at in levels]
        if own:
            cells.extend(own[heading].cells.get(column.position) if heading in own else None for column in figures)
        for name in repeated:
            line = under[heading].get(name)
            cells.extend(line.cells.get(column.position) if line is not None else None for column in figures)
        sheet.row(cells)
    return sheet


def _stands_for(lines: list[Line], at: int) -> tuple[int, int] | None:
    """The first and the last place in ``lines`` of those a printed total stands for: the lines under its headings right over
    it, back to the total before it there, or right under it, whichever are named as its own (Line.summed); where neither
    are, those over it, or under it where none stand over it. None where there are none. "Lee Hart", printed over his two
    people as "Kim Shaw" is over hers, was told of as hers (made-up lists, 2026-12-28)."""
    bands = lines[at].section[:len(lines[at].section) - lines[at].summed]
    runs = []
    for step in (-1, 1):
        run = []
        for place in range(at + step, len(lines) if step > 0 else -1, step):
            held = lines[place]
            own = held.section[:len(held.section) - held.summed]
            if own[:len(bands)] != bands or held.role in (SUBTOTAL, TOTAL) and own == bands:
                break
            run.append(place)
        if any(lines[place].role == RECORD for place in run):
            runs.append(run)
    own = [run for run in runs if any(lines[at].label in lines[place].section[len(lines[place].section) - lines[place].summed:] for place in run)]
    return next(((min(run), max(run)) for run in own or runs), None)


def _totals_among(lines: list[Line]) -> dict[int, tuple[int, ...]]:
    """{the place in ``lines`` of each printed total: the places of the records it stands for (_stands_for)}, none of a total of totals."""
    out = {}
    for at, line in enumerate(lines):
        if line.role in (SUBTOTAL, TOTAL):
            run = _stands_for(lines, at)
            out[at] = tuple(place for place in range(run[0], run[1] + 1) if lines[place].role == RECORD) if run is not None else ()
    return out


def with_headings(table: Table, tab: TabPayload) -> _Sheet | None:
    """The lines as they stand, each heading level a column before them. A total the sheet prints stays one: "Total", 11
    under Ann's 7 and Bob's 4 of the Reds, and 12 under the Blues' two, were two more lines of the list, and its size 46
    for 23 (made-up lists, 2026-12-26)."""
    lines = _lines(table)
    depth = max((len(line.section) for line in lines), default=0)
    if not depth or depth + len(table.columns) > ARRANGED_COLUMNS:
        return None
    columns = [column for column in table.columns if column.col >= 0]
    sheet = _Sheet(table, tab)
    sheet.row([*(f"Heading {at + 1}" for at in range(depth)), *(" ".join(_path(column)) for column in columns)])
    before = len(sheet.rows) + 1
    for place, line in enumerate(lines):
        sheet.row([*(_clean(line.section[at]) if at < len(line.section) else "" for at in range(depth)), *(line.cells.get(column.position) for column in columns)], line)
        run = _stands_for(lines, place) if line.role in (SUBTOTAL, TOTAL) else None
        if run is not None:
            sheet.summed.update({(before + place, at): (before + run[0], before + run[1]) for at, cell in enumerate(sheet.rows[-1], 1) if cell != ""})
    return sheet


def _heading_totals(table: Table) -> list[Line] | None:
    """The total printed for each heading, one a heading, of a table whose headings hold no figures of their own ("1992"
    over twelve months and their "Jan. - Dec."): the heading's main line. None where fewer than MAIN_FEWEST headings, or
    fewer than HEADING_TOTALS of them, have one such line, and where a line stands under another of its heading's."""
    under: dict[tuple[str, ...], list[Line]] = {}
    for line in table.lines:
        under.setdefault(line.section[:len(line.section) - line.summed], []).append(line)
    totals: dict[tuple[str, ...], list[Line]] = {}
    for line in table.printed:
        if line.role in (SUBTOTAL, TOTAL) and not line.summed:
            totals.setdefault(line.section, []).append(line)
    held = [heading for heading, lines in under.items() if heading and len(lines) >= 2 and len(totals.get(heading, ())) == 1]
    if () in under or len(held) < MAIN_FEWEST or len(held) < HEADING_TOTALS * len(under):
        return None
    if any(len({line.section[-int(line.summed):] for line in lines if line.summed}) > 1 for lines in under.values()):
        return None
    return [totals[heading][0] for heading in held]


def main_lines(table: Table, tab: TabPayload) -> _Sheet | None:
    """The table without the lines that stand under another line (Line.summed): its outermost lines, or where one line
    stands over all the others, the lines directly under it; of a table of headings over lines and their total, each
    heading's total (_heading_totals). A band's heading stands in a column before them. A line its
    column's reading says stands for several of the others (S_KEY_STATED: "U.S. Total" beside the states) and that names
    no line is their total, and none of them."""
    totals = _heading_totals(table)
    if totals is not None:
        return _laid(table, tab, totals)
    over = {name for line in (*table.lines, *table.printed) if line.summed for name in line.section[-int(line.summed):]}
    lines = [line for line in _lines(table) if S_KEY_STATED not in line.signals or line.label in over
             or any(cell.kind == V_TEXT and cell.value in over for cell in line.cells.values())]
    deepest = max((line.summed for line in lines), default=0)
    level = next((at for at in range(deepest) if sum(line.summed == at for line in lines) >= MAIN_FEWEST), None)
    if level is None or not any(line.summed > level for line in lines):
        return None
    return _laid(table, tab, [line for line in lines if line.summed == level])


def _laid(table: Table, tab: TabPayload, held: list[Line]) -> _Sheet | None:
    """A sheet of the lines ``held``, the headings they stand under in columns before them where they are of several."""
    columns = [column for column in table.columns if column.col >= 0]
    bands = [tuple(_clean(name) for name in line.section[:len(line.section) - line.summed]) for line in held]
    depth = max(len(names) for names in bands) if len(set(bands)) > 1 else 0
    if depth + len(columns) > ARRANGED_COLUMNS:
        return None
    sheet = _Sheet(table, tab)
    sheet.row([*(f"Heading {at + 1}" for at in range(depth)), *(" ".join(_path(column)) for column in columns)])
    for line, names in zip(held, bands):
        sheet.row([*(names[at] if at < len(names) else "" for at in range(depth)), *(line.cells.get(column.position) for column in columns)], line)
    return sheet


def _period_of(cell: Cell | None) -> str | None:
    """The year, or the period as written, a period column's cell names."""
    if cell is None:
        return None
    if cell.kind == V_NUMBER:
        return str(int(cell.value)) if year_number(cell.value) else None
    if cell.period is not None:
        return _clean(cell.raw).removesuffix(".0")
    return None


def _moment(cell: Cell) -> tuple[str, int]:
    """When a period column's cell is: the first day it names (of a day of no year its month and day alone) and the time of
    day it writes beside it, in seconds."""
    if cell.kind == V_NUMBER:
        return f"{int(cell.value):04d}-01-01", 0
    clock = cell.period.clock if cell.period.clock is not None else stamp_seconds(cell.raw)
    return cell.period.start or f"{cell.period.month or 0:02d}-{cell.period.day or 0:02d}", clock or 0


def _in_time(cells: Sequence[Cell]) -> list[int]:
    """The place in time of each cell of a period column, the earliest first. A download of share prices, a bank's statement
    and many a register list the latest line first, and each figure was taken from the line above it, the one after it in
    time: "on how many days did the price go up" was the days it fell, with no warning (made-up sheets, 2026-12-27: ten
    of eighteen questions). Cells of one moment stand as the sheet lists them, from its last line up where it lists the
    latest first, and so do all of a column whose cells name no year."""
    moments = [_moment(cell) for cell in cells]
    earlier = sum((above > below) - (above < below) for above, below in zip(moments, moments[1:]))
    order = list(range(len(cells)))[::-1 if earlier > 0 else 1]
    if all(len(day) == 10 for day, _clock in moments):
        order.sort(key=moments.__getitem__)
    places = [0] * len(cells)
    for place, at in enumerate(order):
        places[at] = place
    return places


def _entity(table: Table, periods: list[str], named: dict[int, list[str]], text: list[Column], codes: list[Column]) -> list[Column] | None:
    """The fewest columns that with the period name one line each: the text columns, then the codes where those do not,
    each left out again where the others name the lines without it."""
    def apart(columns: list[Column]) -> bool:
        return len(set(zip(periods, *(named[column.position] for column in columns)))) == len(periods)

    keys = list(text)
    for code in codes:
        if apart(keys):
            break
        keys.append(code)
    if not keys or not apart(keys):
        return None
    for column in reversed(keys[:]):
        fewer = [key for key in keys if key is not column]
        if fewer and apart(fewer):
            keys = fewer
    return keys


def _of_the_entity(column: Column, held: dict) -> bool:
    """Whether a column says something of the entity itself, ``held`` its values by entity: one value each; of words,
    where a few entities changed theirs over the periods too (_latest). 8 of 131 insurers moved their "Domicile State" in
    ten years, and laid out by period the sheet had no home state to ask "of the insurers based in Washington state" of
    (the generated sweep, 2026-12-25)."""
    one = sum(len(values) == 1 for values in held.values())
    return one == len(held) or column.kind == V_TEXT and one >= STEADY * len(held)


def _latest(lines: list[Line], position: int) -> Cell | None:
    """What the last of an entity's lines, in the order of their periods, that writes a column holds there."""
    return next((line.cells[position] for line in reversed(lines) if _written(line, position)), None)


def by_period(table: Table, tab: TabPayload) -> _Sheet | None:
    """A long table with a line an entity and period, laid out with a line an entity and, under each figure's name, a
    column a period. The period column is the first whose every cell names one, two or more periods of it on two lines
    or more each. A column that says something of the entity itself ("Domicile State" of an insurer) stands beside its
    name, the latest value of it. The lines of a column's total of its others ("Total Electric Industry" beside each
    kind of provider, set apart: S_KEY_TIE, S_KEY_STATED) are lines of an entity of their own: "which state's price
    climbed the most" asks for the kinds together, and no line of the sheet by period held them (2026-12-25)."""
    records = {line.row for line in table.lines}
    own = [column for column in table.columns if column.col >= 0 and column.filled]
    if len(records) < 4:
        return None
    for column in own:
        lines = [line for line in _lines(table) if line.row in records or (S_KEY_TIE in line.signals or S_KEY_STATED in line.signals) and _period_of(line.cells.get(column.position)) is not None]
        periods = [_period_of(line.cells.get(column.position)) for line in lines]
        held = Counter(periods)
        if None in held or len(held) < 2 or sum(count >= 2 for count in held.values()) < 2:
            continue
        others = [other for other in own if other is not column]
        named = {other.position: [_written(line, other.position) for line in lines] for other in others}
        text = [other for other in others if other.kind == V_TEXT and other.role in (KEY, LABEL)]
        # a code repeats as its entity does: no more different numbers than lines a period holds
        codes = [other for other in others if other.kind == V_NUMBER and len(set(named[other.position])) <= max(held.values())]
        entity = _entity(table, periods, named, text, codes)
        if entity is None:
            return None
        keys = list(zip(*(named[key.position] for key in entity)))
        if len(set(keys)) == len(lines):
            return None                        # no entity stands in two periods
        beside = [other for other in others if other not in entity and _of_the_entity(other, _values_of(named[other.position], keys))]
        figures = [other for other in others if other.kind == V_NUMBER and other not in entity and other not in beside]
        if not figures or len(held) * len(figures) >= PERIOD_COLUMNS:
            return None
        first = [*sorted(entity, key=lambda key: key.position), *beside]
        place = _in_time([line.cells[column.position] for line in lines])
        order = sorted(held, key=lambda name: place[periods.index(name)])
        sheet = _Sheet(table, tab)
        if len(figures) > 1:
            sheet.row([*("" for _label in first), *(" ".join(_path(figure)) if at == 0 else "" for figure in figures for at in range(len(order)))])
            row = len(sheet.rows)
            sheet.merges.extend((row, len(first) + at * len(order) + 1, row, len(first) + (at + 1) * len(order)) for at in range(len(figures)))
        else:
            sheet.figure = " ".join(_path(figures[0]))
            sheet.rows.append([sheet.figure])
        sheet.row([*(_clean(label.name) for label in first), *(name for _figure in figures for name in order)])
        placed: dict[tuple, dict[str, Line]] = {}
        for line, period, key in zip(lines, periods, keys):
            placed.setdefault(key, {})[period] = line
        for of in placed.values():
            held_by = [of[name] for name in order if name in of]
            sheet.row([*(_latest(held_by, label.position) for label in first),
                       *(of[name].cells.get(figure.position) if name in of else None for figure in figures for name in order)], *held_by)
        return sheet
    return None


@dataclass(frozen=True, slots=True)
class MayStep:
    """What of a table may name steps in time its figures follow one another by, for a call of its own to say (Steps).
    ``columns``: those of days, months or years, of words that name or sort the lines, and of whole numbers that only rise
    or only fall from one different one to the next. ``headings``: {a level of the headings over the figures: its different
    texts, left to right}, but one of years, which are steps unasked (``years``: there is such a level). ``depth``: how many
    levels of headings stand over them. All empty of a table with no figure beside what may name one."""
    columns: tuple[Column, ...] = ()
    headings: Mapping[int, tuple[str, ...]] = field(default_factory=dict)
    years: bool = False
    depth: int = 0


def may_step(table: Table) -> MayStep:
    own = [column for column in table.columns if column.col >= 0 and column.filled]
    columns = tuple(column for column in own if _dated(table.lines, column) or column.kind == V_TEXT and column.role in (KEY, LABEL) and len({_written(line, column.position) for line in table.lines}) > 1
                    or column.kind == V_NUMBER and _runs_one_way(table, column))
    figures = [column for column in _figures(table, None) if not _dated(table.lines, column)]
    paths = [_path(column) for column in figures]
    depth = max(map(len, paths), default=0)
    texts = {at: tuple(dict.fromkeys(path[at] for path in paths if len(path) > at)) for at in range(depth)}
    of_years = {at for at, held in texts.items() if _years(held) or sum(_years([text]) for text in held) >= STEPS_FEWEST}
    headings = {at: held for at, held in texts.items() if at not in of_years and len(held) >= (STEPS_FEWEST if depth == 1 else 2)}
    return MayStep(columns, headings, bool(of_years), depth) if headings or any(column is not figure for figure in figures for column in columns) else MayStep()


def _dated(lines: Sequence[Line], column: Column) -> dict[int, str]:
    """{a line's id: the period its cell names} of a column of days, months or years; empty of any other."""
    held = {id(line): period for line in lines if (period := _period_of(line.cells.get(column.position))) is not None}
    return held if len(held) >= STEPS_FEWEST and len(held) * 2 >= len(lines) else {}


def _runs_one_way(table: Table, column: Column) -> bool:
    """Whether a column holds whole numbers that only rise, or only fall, from one different one to the next down the lines:
    a week's, a matchday's or a lap's number, the ones of each season again."""
    held = [line.cells[column.position].value for line in table.lines if column.position in line.cells and line.cells[column.position].kind == V_NUMBER]
    order = list(dict.fromkeys(held))
    return len(order) >= STEPS_FEWEST and all(float(value).is_integer() for value in order) and order in (sorted(order), sorted(order, reverse=True))


@dataclass(frozen=True, slots=True)
class _Level:
    """The steps in time a column's cells name: of each line, by its id, the step as the cell writes it and the line's place
    in time by them. ``dated``: they are days, months or years; ``read``: a call read them as steps (Steps.columns)."""
    column: Column
    names: Mapping[int, str]
    places: Mapping[int, int]
    dated: bool
    read: bool

    @property
    def called(self) -> str:
        return "Year" if _years(self.names.values()) else _clean(self.column.name)

    def shown(self, line: Line) -> str | Cell:
        cell = line.cells[self.column.position]
        return cell if cell.kind == V_NUMBER and not self.dated else self.names[id(line)]


@dataclass(frozen=True, slots=True)
class _Series:
    """A table's figures as they run through steps in time of one size: ``whose``, the columns that say whose they are and
    what is said of the entity itself (_of_the_entity); ``steps``, those that name a line's step, the larger ones it is of
    before it; ``runs``, [(whose, [(the step's names, {figure: cell}) in the order of time])]; ``of``: what a step before this one
    is called where smaller steps run through a sheet of their own ("Week", "column"), "line" of the smallest."""
    whose: list[str]
    steps: list[str]
    runs: list[tuple[tuple, list[tuple[tuple, dict[str, Cell]]]]]
    of: str = "line"


def _levels(table: Table, lines: list[Line], read: Steps) -> list[_Level]:
    """The columns whose cells name steps in time, the larger steps first: years, then the ones that change least often from
    one line to the next, as a sheet lists the months under their year. What a call read as a step and no cell writes as a
    day, a month or a year is ordered by the sheet's own listing; a cell none of the table's records holds ("Total") is no step."""
    out = []
    for column in table.columns:
        said = read.columns.get(column.col)
        if column.col < 0 or not column.filled or said == "":
            continue
        names = _dated(lines, column)
        if names:
            held = [line for line in lines if id(line) in names]
            out.append(_Level(column, names, dict(zip(map(id, held), _in_time([line.cells[column.position] for line in held]))), True, said is not None))
        elif said:
            records = {_written(line, column.position) for line in table.lines} - {""}
            names = {id(line): text for line in lines if (text := _written(line, column.position)) in records}
            if len(names) >= STEPS_FEWEST and len(names) * 2 >= len(lines):
                out.append(_Level(column, names, {line: at if said == EARLIEST else -at for at, line in enumerate(names)}, False, True))

    def size(level: _Level) -> tuple:
        held = [level.names[id(line)] for line in lines if id(line) in level.names]
        return not _years(held), sum(one != other for one, other in zip(held, held[1:])), level.dated, -level.column.position
    return sorted(out, key=size)


def _told_apart(table: Table, lines: list[Line], levels: list[_Level], under: Mapping[int, tuple]) -> tuple[list[_Level], list[Line], list[Column]] | None:
    """(the steps, the larger first; the lines that name one; the columns that say whose they are) that name one line each
    together: the smallest steps alone where they do ("2024-03-05"), the fewest of the larger ones a call read beside them
    ("March" of 2023 and of 2024), or whose the line is too (_entity)."""
    own = [column for column in table.columns if column.col >= 0 and column.filled]
    for at in reversed(range(len(levels))):
        smallest = levels[at]
        held = [line for line in lines if id(line) in smallest.names]
        used = [level for level in levels[:at] if level.read and all(id(line) in level.names for line in held)]
        named = {column.position: [_written(line, column.position) for line in held] for column in own}

        def stands(larger: Sequence[_Level], keys: Sequence[Column] = ()) -> list[str]:
            return ["|".join((*under[id(line)], *(level.names[id(line)] for level in (*larger, smallest)), *(named[key.position][place] for key in keys))) for place, line in enumerate(held)]
        keys: list[Column] | None = []
        if len(set(stands(()))) == len(held):
            used = []
        elif len(set(stands(used))) < len(held):
            steps = {level.column.position for level in levels if level is smallest or level.read}
            others = [column for column in own if column.position not in steps]
            text = [column for column in others if column.kind == V_TEXT and column.role in (KEY, LABEL)]
            keys = _entity(table, stands(used), named, text, [column for column in others if column.kind == V_NUMBER and len(set(named[column.position])) * 2 <= len(held)])
            if keys is None:
                continue
        for level in reversed(used[:]):
            fewer = [other for other in used if other is not level]
            if len(set(stands(fewer, keys))) == len(held):
                used = fewer
        if len({tuple(level.names[id(line)] for level in (*used, smallest)) for line in held}) >= STEPS_FEWEST:
            return [*used, smallest], held, keys
    return None


def _in_order(run: list[Line], larger: Sequence[_Level], level: _Level) -> list[Line]:
    """An entity's lines, as the sheet lists them, in the order of time: by their own steps, and those by the larger steps
    they are of, each of which stands where its first line does. The months of a year that starts in April run on from
    December into the next one's January by the sheet's own listing, not by the first year's."""
    places = [(line, level.places[id(line)]) for line in run]
    out = [line for line, _place in sorted(places, key=lambda one: one[1])]
    for at in reversed(range(len(larger))):
        first: dict[tuple, int] = {}
        within = lambda line, upto=at + 1: tuple(one.names[id(line)] for one in larger[:upto])     # noqa: E731
        for line in run:
            first.setdefault(within(line), larger[at].places[id(line)])
        out.sort(key=lambda line: first[within(line)])
    return out


def _under_steps(column: Column, years: bool, levels: Mapping[int, tuple[str, ...]]) -> tuple[tuple[int, ...], tuple[str, ...], str] | None:
    """(the place in time, the names, what is left of the headings) of the step a figure column stands under: the one year
    among its headings, where ``years`` are read, and its heading at each of the ``levels`` read as steps; None of a column
    under none of one of them ("Total" beside "Jan" to "Dec")."""
    path = _path(column)
    year = [at for at, part in enumerate(path) if at not in levels and _years([part])] if years else []
    if len(year) != years or any(at >= len(path) or path[at] not in names for at, names in levels.items()):
        return None
    called = [path[at].removesuffix(".0") for at in year]
    return ((*map(int, called), *(names.index(path[at]) for at, names in levels.items())), (*called, *(path[at] for at in levels)),
            " ".join(part for at, part in enumerate(path) if at not in year and at not in levels))


def _across(table: Table, figures: list[Column], levels: Mapping[int, tuple[str, ...]]) -> tuple[list[str], list[tuple[tuple[str, ...], dict[str, Column]]]] | None:
    """The steps the headings over the figures name: (what each level of them is called, [(a step's names, {figure: its
    column}) in the order of time]), by the years they write and the ``levels`` read as steps; None where no figure stands
    under STEPS_FEWEST of them."""
    years = any(len([part for at, part in enumerate(_path(column)) if at not in levels and _years([part])]) == 1 for column in figures)
    if not years and not levels:
        return None
    held = [(column, step) for column in figures if (step := _under_steps(column, years, levels)) is not None]
    stands: dict[str, list[tuple[tuple[int, ...], Column]]] = {}
    for column, (place, _names, rest) in held:
        stands.setdefault(rest, []).append((place, column))
    runs = {name: run for name, cells in stands.items() if len(run := dict(cells)) == len(cells) >= STEPS_FEWEST}     # none of a figure that stands twice under one step
    if not runs:
        return None
    titles = table.context.titles
    called = {name: name or (titles[0][1] if len(titles) == 1 else "") or "figure" for name in runs}
    names = {place: names for _column, (place, names, _rest) in held}
    return ([*(["Year"] if years else []), *(f"Column heading {at}" if len(levels) > 1 else "Column heading" for at in range(1, len(levels) + 1))],
            [(names[place], {called[name]: run[place] for name, run in runs.items() if place in run}) for place in sorted({place for run in runs.values() for place in run})])


def _series(table: Table, read: Steps = Steps()) -> list[_Series]:
    """A table's figures as they run through the steps in time its cells and its headings name, the smallest steps first: a
    line a day; the months of several years, each after the one before it, over the new year too, and each month from year to
    year; a line a year with its months over the columns, both ways. A step stands in a column ("Year", "Quarter"), whose
    lines that name none are no step, or over the figure columns ("Operating revenue" over 2005 to 2009, "Jan" to "Dec")."""
    lines = _lines(table)
    own = [column for column in table.columns if column.col >= 0 and column.filled]
    depth = max((len(line.section) for line in lines), default=0)
    heads = [f"Heading {at + 1}" for at in range(depth)] if depth > 1 else [""] * depth
    under = {id(line): tuple(_clean(line.section[at]) if at < len(line.section) else "" for at in range(depth)) for line in lines}
    levels = _levels(table, lines, read)
    stepped = [level for level in levels if level.read]
    told = _told_apart(table, lines, levels, under)
    out: list[_Series] = []
    chained: tuple[list[str], list[str], list[tuple[tuple, list[tuple[tuple, Line]]]]] | None = None     # the lines as they run through their smallest steps: whose, their steps, the runs
    if told is not None:
        steps, held, keys = told
        held_by = {level.column.position for level in (*stepped, steps[-1])}
        text = [column for column in own if column.kind == V_TEXT and column.role in (KEY, LABEL) and column.position not in held_by and column not in keys]
        figures = [column for column in own if column.kind == V_NUMBER and column not in keys and column.position not in held_by]
        for at in reversed(range(len(steps))) if figures else ():
            level, smaller, larger = steps[at], steps[at + 1:], steps[:at]
            if smaller and len(set(level.names.values())) < STEPS_FEWEST:
                continue
            whose, larger = [*smaller, *(larger if read.apart else ())], [] if read.apart else larger
            beside_it = [one for one in stepped if one not in (*whose, level) and levels.index(one) < levels.index(level) and all(id(line) in one.names for line in held)] if not smaller else larger
            entities = [(*under[id(line)], *(_written(line, key.position) for key in keys), *(one.names[id(line)] for one in whose)) for line in held]
            beside = [column for column in text if _of_the_entity(column, _values_of([_written(line, column.position) for line in held], entities))] if len(set(entities)) > 1 else []
            of: dict[tuple, list[Line]] = {}
            for entity, line in zip(entities, held):
                of.setdefault(entity, []).append(line)
            runs = []
            for entity, run in of.items():
                run = _in_order(run, larger, level)
                said = (*entity[:depth + len(keys)], *(one.shown(run[0]) for one in whose), *(_latest(run, column.position) for column in beside))
                runs.append((said, [((*(one.shown(line) for one in beside_it), level.shown(line)), line) for line in run]))
            names = [*heads, *(_clean(key.name) for key in keys), *(one.called for one in whose), *(_clean(column.name) for column in beside)]
            named = [*(one.called for one in beside_it), level.called]
            if not smaller:
                chained = names, named, runs
            out.append(_Series(names, named, [(said, [(step, {" ".join(_path(figure)): line.cells[figure.position] for figure in figures if figure.position in line.cells}) for step, line in run]) for said, run in runs],
                               "line" if not smaller else level.called))
    label = _label(table, lines)
    naming = [column for column in own if column.kind == V_TEXT and column.role in (KEY, LABEL) or column.position in {level.column.position for level in stepped}] or ([label] if label is not None else [])
    figures = [column for column in _figures(table, label) if column not in naming]
    over = [found for found in (_across(table, figures, read.headings) if read.headings else None, _across(table, figures, {})) if found is not None]
    if not naming or not over or out and not (read.columns or read.headings):
        return out

    def run_through(runs, steps, lines_first: bool) -> list:
        """Each run's figures under each of the headings' ``steps`` in turn, of one line after another or of one step after another."""
        cells = lambda line, by: {figure: line.cells[column.position] for figure, column in by.items() if column.position in line.cells}     # noqa: E731
        return [(said, [((*own_step, *names), cells(line, by)) for own_step, line in run for names, by in steps] if lines_first
                 else [((*names, *own_step), cells(line, by)) for names, by in steps for own_step, line in run]) for said, run in runs]
    alone = [((*under[id(line)], *(_written(line, column.position) for column in naming)), [((), line)]) for line in lines]
    whose = [*heads, *(_clean(column.name) for column in naming)]
    by_heading = [_Series(whose, called, run_through(alone, steps, True), "line" if at == 0 and not (chained and read.larger == BY_HEADINGS) else "column") for at, (called, steps) in enumerate(over)]
    if chained is None or not read.larger:
        return [*out, *by_heading]
    names, own_steps, runs = chained
    called, steps = over[0]
    if read.larger == BY_LINES:
        return [_Series(names, [*own_steps, *called], run_through(runs, steps, True)), *(replace(one, of=own_steps[-1]) if one.of == "line" else one for one in out)]
    return [_Series(names, [*called, *own_steps], run_through(runs, steps, False)), *by_heading]


def by_change(table: Table, tab: TabPayload, read: Steps = Steps()) -> list[tuple[str, _Sheet]]:
    """Each figure less the same figure of the step in time before it, a line a step, beside whose it is; the first step of
    each has none and is no line. The percent of it the change is stands beside it where the figures are few. A sheet for
    each size of the steps (_series), the smallest first, each beside what it is called after the way's name."""
    out: dict[str, _Sheet] = {}
    of_cell = {id(cell): line for line in _lines(table) for cell in line.cells.values()}
    for series in _series(table, read):
        sheet = _changes(table, tab, series, of_cell)
        if sheet is not None:
            out.setdefault(f" of {series.steps[-1]}" if out else "", sheet)
    return list(out.items())[:CHANGES_MOST]


def _changes(table: Table, tab: TabPayload, series: _Series, of_cell: Mapping[int, Line]) -> _Sheet | None:
    figures = list(dict.fromkeys(name for _whose, run in series.runs for _step, cells in run for name in cells))
    shares = len(figures) <= CHANGED_SHARES
    names = [*series.whose, *series.steps]
    if len(names) + len(figures) * (2 if shares else 1) > ARRANGED_COLUMNS or sum(len(run) for _whose, run in series.runs) > PERIOD_LINES:
        return None
    at_last = [[step[-1] for step, _cells in run] for _whose, run in series.runs]
    years = _years([_clean(at.raw) if isinstance(at, Cell) else at for run in at_last for at in run])
    each_year = years and all(int(after) - int(before) == 1 for run in at_last for before, after in zip(run, run[1:]))
    before_it = "the year before" if each_year else f"the {series.of} before"
    sheet = _Sheet(table, tab)
    sheet.row([*names, *(text for name in figures for text in ((f"{name}: change from {before_it}", f"{name}: percent change from {before_it}") if shares else (f"{name}: change from {before_it}",)))])
    sheet.first = len(sheet.rows) + 1
    filled = 0
    stands: dict[str, tuple[list, list]] = {name: ([], []) for name in figures}     # each line's own figure, and the one before it
    for whose, run in series.runs:
        for (_earlier, was), (step, now) in zip(run, run[1:]):
            cells: list = []
            for name in figures:
                one, other = was.get(name), now.get(name)
                stands[name][0].append(other)
                stands[name][1].append(one)
                stepped = one is not None and other is not None and one.kind == V_NUMBER and other.kind == V_NUMBER
                change = float(f"{other.value - one.value:.12g}") if stepped else None
                cells.append(replace(other, raw=change, value=change) if stepped else None)
                if shares:
                    cells.append(f"{100 * change / abs(one.value):.6g}%" if stepped and one.value else None)
                filled += stepped
            sheet.row([*whose, *step, *cells], *{id(line): line for cell in now.values() if (line := of_cell.get(id(cell))) is not None}.values())
    sheet.steps = {len(names) + 1 + at * (2 if shares else 1): Step(name, before_it, tuple(stands[name][0]), tuple(stands[name][1]), shares) for at, name in enumerate(figures)}
    return sheet if filled >= 2 else None


def _items(line: Line, listed: Column) -> list[tuple[str, float | None]]:
    """The items a line lists in the column (engine/sheet/lists.py cell_items), none of a blank."""
    cell = line.cells.get(listed.position)
    return cell_items(str(cell.raw), listed.items) if cell is not None and cell.kind == V_TEXT else []


def _names_its_lines(table: Table, listed: Column) -> bool:
    """Whether a column of lists is the table's first and none of its items stands on two lines: what a line is of, one
    kind of thing by its parts ("housework, home maintenance" beside "paperwork"). Its items a line each, "rank the types
    of help for 2013" was led by housework and by home maintenance, 59 hours each (2026-12-25). The medalists of each
    event stand beside the event, and an item on two lines is a thing of its own."""
    if any(0 <= column.col < listed.col for column in table.columns if column.kind == V_TEXT):
        return False
    names = [name.casefold() for line in table.lines for name in dict.fromkeys(name for name, _number in _items(line, listed))]
    return len(set(names)) == len(names)


def by_item(table: Table, tab: TabPayload, listed: Column) -> _Sheet | None:
    """Each item the column's cells list a line, the line's other cells beside it, and where brackets after the items
    count something ("Day, Lee (2)") the number each holds: of an item with none, 1 where the numbers written start at 2,
    as a tally leaves the single one unwritten, else blank."""
    held = [_items(line, listed) for line in table.lines]
    numbers = [number for items in held for _name, number in items if number is not None]
    single = 1 if numbers and min(numbers) == 2 else None
    beside = f"{' '.join(_path(listed))}: number in brackets" if numbers else None
    sheet = _by_listed(table, tab, listed, beside, [[(name, number if number is not None else single) for name, number in items] for items in held])
    if sheet is not None:
        sheet.tallied = single is not None and any(number is None for items in held for _name, number in items)
    return sheet


def by_pair(table: Table, tab: TabPayload, listed: Column) -> _Sheet | None:
    """Each item the column's cells list beside each other item of its cell a line, one alone in its cell beside none."""
    held = [list(dict.fromkeys(name for name, _number in _items(line, listed))) for line in table.lines]
    return _by_listed(table, tab, listed, f"Other {' '.join(_path(listed))}",
                      [[(name, other) for name in names for other in ([other for other in names if other != name] or [None])] for names in held])


def _by_listed(table: Table, tab: TabPayload, listed: Column, beside: str | None, held: list[list[tuple[str, object]]]) -> _Sheet | None:
    """The table with a line for each (item, what stands beside it) of each line's own, in the listed column's place."""
    depth = max((len(line.section) for line in table.lines), default=0)
    columns = [column for column in table.columns if column.col >= 0]
    if sum(map(len, held)) > PERIOD_LINES or depth + len(columns) >= ARRANGED_COLUMNS:
        return None
    at = columns.index(listed) + 1
    sheet = _Sheet(table, tab)
    sheet.listed = " ".join(_path(listed))
    sheet.item, sheet.beside = depth + at, depth + at + 1 if beside else 0
    names = [" ".join(_path(column)) for column in columns]
    sheet.row([*(f"Heading {level + 1}" for level in range(depth)), *names[:at], *([beside] if beside else ()), *names[at:]])
    for line, pairs in zip(table.lines, held):
        headings = [_clean(line.section[level]) if level < len(line.section) else "" for level in range(depth)]
        cells = [line.cells.get(column.position) for column in columns]
        for item, other in pairs:
            sheet.row([*headings, *cells[:at - 1], item, *([other] if beside else ()), *cells[at:]], line)
    return sheet


def by_cell(table: Table, tab: TabPayload, group: tuple[Column, ...]) -> _Sheet | None:
    """Each cell of the group's columns that says something a line: the line's other cells, what the cell's column is
    headed, and the cell. Of "in which cities did Ann Lee win?" a sheet with a column a city holds the winners of one city
    in each and no column of cities; here the cities are one column and the winners another (2026-12-25). A line with no
    such cell stands once, with no heading and no cell: a person no mark stands beside is on the register too. A heading
    over all of the group's names both columns, since it may say what the headings are ("Date" over 1 to 31) or what the
    cells are ("Winner" over two years), and the cells alone where nothing else stands over them."""
    depth = max((len(line.section) for line in table.lines), default=0)
    own = [column for column in table.columns if column.col >= 0 and column.filled and column not in group]
    paths = [_path(column) for column in group]
    shared = 0
    while all(len(path) > shared for path in paths) and len({path[shared] for path in paths}) == 1:
        shared += 1
    over, levels = " ".join(paths[0][:shared]), max(map(len, paths)) - shared
    held = [[(path[shared:], cell) for path, column in zip(paths, group) if says_something(cell := line.cells.get(column.position))] for line in table.lines]
    if sum(max(1, len(cells)) for cells in held) > PERIOD_LINES or depth + len(own) + levels >= ARRANGED_COLUMNS:
        return None
    heading = f"{over}: heading" if over else "Year" if _years(" ".join(path) for path in paths) else "Column heading"
    sheet = _Sheet(table, tab)
    sheet.row([*(f"Heading {at + 1}" for at in range(depth)), *(" ".join(_path(column)) for column in own),
               *(heading if levels == 1 else f"{heading} {at + 1}" for at in range(levels)), f"{over}: cell" if over and levels else over or "Cell"])
    sheet.item, sheet.beside = depth + len(own) + levels + 1, depth + len(own) + 1 if levels else 0
    for line, cells in zip(table.lines, held):
        first = [*(_clean(line.section[at]) if at < len(line.section) else "" for at in range(depth)), *(line.cells.get(column.position) for column in own)]
        for under, cell in cells or [((), None)]:
            sheet.row([*first, *(under[at] if at < len(under) else "" for at in range(levels)), cell], line)
    return sheet


def _values_of(values, keys) -> dict:
    out: dict = {}
    for key, value in zip(keys, values):
        out.setdefault(key, set()).add(value)
    return out


# in the order their answers are taken where two ways decide (engine/program/answer.py answer)
WAYS = {BY_HEADING: by_heading, MAIN_LINES: main_lines, WITH_HEADINGS: with_headings, BY_PERIOD: by_period, BY_COLUMN: by_column, BY_GROUP: by_group, BY_CHANGE: by_change}
LIST_WAYS = {BY_ITEM: by_item, BY_PAIR: by_pair}      # laid out once for each column of lists
ASKED_WAYS = (*LIST_WAYS, BY_CELL)     # read of a question about what they lay out, and of no other (engine/program/answer.py _in_any_layout)
MAIN_WAYS = {f"{MAIN_LINES} {way}": way for way in (BY_PERIOD, BY_CHANGE)}     # the main lines, laid out again
_EVERY = (*WAYS, *LIST_WAYS, *MAIN_WAYS, BY_CELL)
ORDER = tuple(sorted(_EVERY, key=lambda way: way.endswith(BY_CHANGE)))     # every way, the likelier to be asked of first: the order their sheets are numbered and
#                                                                            their answers weighed in; by change last, so that no other way waits for its steps to be read


def lines_known(of: Mapping[str, Layout]) -> dict[str, dict]:
    """What the sheets of a way know of their lines and columns, for their compile: {"kept", "summed", "marks", "totals"} by tab (compile_workbook)."""
    return {held: {tab: getattr(layout, held) for tab, layout in of.items() if getattr(layout, held)} for held in ("kept", "summed", "marks", "totals")}


def tables_shown(model: SheetModel) -> list[Table]:
    """The tables of a workbook that may be laid out anew: those of its shown tabs, but one whose amounts are written in
    several currencies (currencies.py), which a sheet laid out by its columns or its groups would add up again."""
    return [table for tab in model.tabs if not tab.hidden for table in tab.tables if not any(column.currencies for column in table.columns)]


class Arranged(Mapping):
    """{way: the workbook of the tables ``way`` lays out anew, as ``compiled`` reads it (told the lines of each tab that are
    records and those that are totals: lines_known), and {its tab: what the sheet there is of (Layout)}}, of a workbook of at
    most ARRANGED_TABLES ``tables``, in ORDER; a way no table takes is absent. Each is laid out and read when it is first
    asked for, and kept. The main lines are
    laid out by period and by change too, and the items a column's cells list each a line, in a tab of its own for each
    such column. By cell the tables counted are those of ``peers`` ({(tab, a table's place in it): the sheet columns read
    as peers}; engine/sheet/peers.py peer_groups), a tab for each group of them: a register's twelve months stand beside a
    tab that adds them up. Where those cells list several things each, two people on one shift, the items are the ones of
    the sheet laid out by its cells: "how many slots does Abe have" asks of all the days, and the items of Monday's column
    stood in a tab of its own (made-up sheets, 2026-12-25). ``units``: the tables, by tab and place, whose columns are
    written in units of their own: none is laid out by column, where a line of thousands stood above one of millions
    ("which is larger in total, revenue or costs"; the outside review, 2026-12-26). ``formats``: {tab: how its cells are
    written} (formats_of). ``steps``: what of each of the tables given it names steps in time ({(tab, a table's place in it):
    Steps}), asked when they are laid out by change; without it the days, months and years they write do."""

    def __init__(self, tables: Sequence[Table], formats: Mapping[str, TabPayload], compiled: Callable[..., SheetModel],
                 peers: Mapping[tuple[str, int], Collection[int]] | None = None, units: Collection[tuple[str, int]] = (), name: str = "",
                 steps: Callable[[Sequence[Table]], Mapping[tuple[str, int], Steps]] | None = None):
        self.tables, self.formats, self.compiled, self.peers, self.units, self.name, self.steps = tables, formats, compiled, peers or {}, units, name, steps
        self._laid: dict[str, tuple[WorkbookPayload, dict[str, Layout]] | None] = {}
        self._read: dict[str, SheetModel] = {}
        self._roles: dict[str, dict[int, dict]] = {}     # the line roles of each way's sheets, as compiled read them (compile_workbook's roles)

    def __getitem__(self, way: str) -> tuple[WorkbookPayload, SheetModel, dict[str, Layout]]:
        if way not in self:
            raise KeyError(way)
        payload, of = self._laid[way]
        if way not in self._read:
            self._read[way] = self.compiled(payload, roles=self._roles.setdefault(way, {}), **lines_known(of))
        return payload, self._read[way], of

    def grouped(self, way: str, groups: Mapping[str, Mapping[int, Mapping[str, float]]]) -> SheetModel:
        """The sheets of a way compiled with the groups its columns' values were read as (compile_workbook's groups)."""
        payload, read, of = self[way]
        return self.compiled(payload, before=read, groups=groups, roles=self._roles[way], **lines_known(of))

    def __contains__(self, way: object) -> bool:
        if way not in self._laid:
            self._laid[way] = self._lay_out(way) if way in ORDER else None
        return self._laid[way] is not None

    def get(self, way: str, default=None):
        return self[way] if way in self else default

    def __iter__(self) -> Iterator[str]:
        return (way for way in ORDER if way in self)

    def __len__(self) -> int:
        return sum(1 for _way in self)

    def sheets_before(self, way: str) -> int:
        """How many sheets the ways before this one in ORDER lay out: the number of its own first one among them all."""
        return sum(len(self._laid[other][0].tabs) for other in ORDER[:ORDER.index(way)] if other in self)

    def _groups(self, table: Table) -> list[tuple[Column, ...]]:
        read = self.peers.get((table.tab, table.index))
        return peer_groups(table, read)[:LISTS_MOST] if read else []

    def _lists(self, table: Table) -> list[Column]:
        """The columns whose items are laid out: of a sheet's own, those of no group laid out by its cells."""
        apart = {column.position for group in self._groups(table) for column in group}
        return [column for column in table.columns if column.col >= 0 and column.kind == V_TEXT and column.items is not None
                and column.position not in apart and not _names_its_lines(table, column)][:LISTS_MOST]

    def _again(self, way: str, words: str, lists: Callable[[Table], list[Column]]) -> tuple:
        """What ``way`` laid out, to be laid out again (_lay_out): its tables, how its cells are written, what each sheet lays
        out, called ``words`` of it, and the columns of lists."""
        payload, laid, of = self[way]
        return (tables_shown(laid), {tab.name: tab for tab in payload.tabs},
                lambda table, _alone: (of[table.tab].tab, of[table.tab].index, words.format(of[table.tab].table), of[table.tab].own), lists)

    def _lay_out(self, way: str) -> tuple[WorkbookPayload, dict[str, Layout]] | None:
        """The sheets of one way and what each is of, or None where no table takes it. Of the tables it lays out, ``source``
        says of one, told whether its tab holds it alone, the uploaded tab and the place in it, what the step's label calls
        it and Layout.own."""
        uploaded = (self.tables, self.formats, lambda table, alone: (table.tab, table.index, table.tab if alone else f"table {table.index + 1} of {table.tab}", 0), self._lists)
        if way in MAIN_WAYS:
            held = [self._again(MAIN_LINES, "the main lines of {}", self._lists)] if MAIN_LINES in self else []
            way = MAIN_WAYS[way]
        elif way in LIST_WAYS and BY_CELL in self:
            held = [uploaded, self._again(BY_CELL, "the cells of {}", lambda table: [column for column in self._lists(table) if column.col == max(other.col for other in table.columns)])]
        else:
            held = [uploaded]
        laid, of = [], {}
        for shown, formats, source, lists in held:
            called = {id(table): table.tab if sum(other.tab == table.tab for other in shown) == 1 else f"{table.tab} {table.index + 1}" for table in shown}
            tables = [table for table in shown if way != BY_CELL or self.peers.get((table.tab, table.index))]
            tables = tables if len(tables) <= ARRANGED_TABLES else []
            steps = self.steps([table for table in tables if len(table.lines) + len(table.printed) <= PERIOD_LINES]) if way == BY_CHANGE and tables and self.steps is not None else {}
            for table in tables:
                if way in LIST_WAYS:
                    sheets = [(f"{way} of {' '.join(_path(column))}", LIST_WAYS[way](table, formats[table.tab], column)) for column in lists(table)]
                elif way == BY_CELL:
                    groups = self._groups(table)
                    sheets = [(way if len(groups) == 1 else f"{way} of {' '.join(_path(group[0]))}", by_cell(table, formats[table.tab], group)) for group in groups]
                elif len(table.lines) + len(table.printed) > (PERIOD_LINES if way in (BY_PERIOD, BY_CHANGE, MAIN_LINES) else ARRANGED_LINES) or way == BY_COLUMN and (table.tab, table.index) in self.units:
                    continue
                elif way == BY_CHANGE:
                    sheets = [(f"{way}{named}", sheet) for named, sheet in by_change(table, formats[table.tab], steps.get((table.tab, table.index), Steps()))]
                else:
                    sheets = [(way, WAYS[way](table, formats[table.tab], *((self._groups(table),) if way in (BY_COLUMN, BY_GROUP) else ())))]
                for named, sheet in sheets:
                    if sheet is None:
                        continue
                    laid.append(sheet.payload(f"{called[id(table)]} {named}"))
                    if way in LIST_WAYS and (roles := sheet.known_roles()) is not None:
                        self._roles.setdefault(way, {})[len(laid) - 1] = {0: roles}
                    tab, place, said, own = source(table, called[id(table)] == table.tab)
                    layout = Layout(tab, place, f"{sheet.listed} in {said}" if sheet.listed and not own else said, way, sheet.figure, sheet.first, sheet.steps, own=own, kept=frozenset(sheet.kept), summed=dict(sheet.summed), marks=dict(sheet.marks),
                                    totals=dict(sheet.totals))
                    of[laid[-1].name] = (replace(layout, own=sheet.beside or sheet.item) if way == BY_CELL
                                         else replace(layout, item=sheet.item, beside=sheet.beside, tallied=sheet.tallied))
        return (WorkbookPayload(self.name, laid), of) if laid else None


def formats_of(workbook: WorkbookPayload) -> dict[str, TabPayload]:
    """{tab: how its cells are written}, without the cells: what laying its tables out anew reads of a tab beside them."""
    return {tab.name: TabPayload(tab.name, formats=tab.formats, format_exceptions=tab.format_exceptions, date1904=tab.date1904) for tab in workbook.tabs}


def arranged(model: SheetModel, workbook: WorkbookPayload, compiled: Callable[..., SheetModel],
             peers: Mapping[tuple[str, int], Collection[int]] | None = None, units: Collection[tuple[str, int]] = (),
             steps: Callable[[Sequence[Table]], Mapping[tuple[str, int], Steps]] | None = None) -> Arranged:
    """The other ways the tables of a compiled workbook's shown tabs are laid out (Arranged)."""
    return Arranged(tables_shown(model), formats_of(workbook), compiled, peers, units, workbook.name, steps)


__all__ = ["Arranged", "ARRANGED_COLUMNS", "ARRANGED_LINES", "ARRANGED_SHEETS", "ARRANGED_TABLES", "ASKED_WAYS", "BY_CELL", "BY_CHANGE", "BY_COLUMN", "BY_GROUP", "BY_HEADING", "BY_HEADINGS", "BY_ITEM", "BY_LINES", "BY_PAIR", "BY_PERIOD", "BY_THING", "CHANGES_MOST",
           "EARLIEST", "LATEST", "LIST_WAYS", "Layout", "MAIN_LINES", "MayStep", "ORDER", "Step", "Steps", "WITH_HEADINGS", "arranged", "formats_of", "gathered_name", "lines_known", "may_step", "tables_shown"]
