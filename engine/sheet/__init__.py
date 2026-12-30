"""The sheet compiler: a host's payload (payload.py) to a SheetModel (model.py) of named coordinates (names.py). Nothing in production imports this package until the cut-over."""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from engine.sheet.compiler import add_lengths, compile_tab
from engine.sheet.currencies import add_currencies
from engine.sheet.families import find_families
from engine.sheet.full_names import add_full_names
from engine.sheet.grid import Grid, as_read, read_alike, reads_typed
from engine.sheet.model import SheetModel, TabModel, TimesRead
from engine.sheet.payload import WorkbookPayload, workbook_from_json
from engine.sheet.split_amounts import add_split_amounts


def _read_by_times(tab: TabModel, timed: Mapping[int, TimesRead]) -> bool:
    """Whether a tab is to be compiled again for what the loading reads of its times: what a column's times are, which its
    lines' sums are read by, or anything of a list that wraps, whose cells stand on other rows than its lines
    (wrapped.at_home)."""
    return any(read.say for read in timed.values()) or any(table.wrapped for table in tab.tables)


def compile_workbook(workbook: WorkbookPayload, typed: Mapping[str, str] | None = None, before: SheetModel | None = None,
                     groups: Mapping[str, Mapping[int, Mapping[str, float]]] | None = None,
                     roles: dict[int, dict] | None = None, release: bool = False, lists: Mapping[str, Mapping[int, str]] | None = None,
                     suffixes: Mapping[str, Mapping[int, Mapping[str, int]]] | None = None, times: Mapping[str, Mapping[int, TimesRead]] | None = None,
                     people: Mapping[str, Sequence[tuple[int, int]]] | None = None, kept: Mapping[str, Collection[tuple[int, int]]] | None = None,
                     headings: Mapping[str, Collection[tuple[int, int]]] | None = None, marks: Mapping[str, Mapping[int, tuple[str, float]]] | None = None,
                     summed: Mapping[str, Mapping[tuple[int, int], tuple[int, int]]] | None = None,
                     totals: Mapping[str, Mapping[int, Sequence[int]]] | None = None, money: Mapping[str, str] | None = None,
                     split: Collection[tuple[str, ...]] | None = None) -> SheetModel:
    """Every tab's model, in workbook order, and the families across them. typed: text cells the workbook's loading read
    as days or months, cell text -> ISO day or month (engine/program/dates.py); a cell of that text in any tab is read as
    that period and keeps its own text. tab_hash does not hold it: a model compiled with it is not cached by tab.
    before: this workbook's model of an earlier compile; a tab of which this one is told nothing else than that one was
    (TabModel.told: typed where a text of it is read so, and what the arguments below hold of it; of its marks, below)
    compiles the same, so its model is taken from before as it stands and only the other tabs are compiled again.
    Without it every tab's cells are read before any tab is compiled: how one column writes its numbers may show how
    another writes its own (grid.read_alike).
    groups: {tab: {sheet column: {value: probability}}} of the key columns whose reading at the workbook's loading says
    which of their values stand for several of the others (engine/program/closed.py group_values); a tab it names is compiled with
    them (compile_tab), every other as without.
    roles: {tab's place: the line roles of its lists}, kept by the caller from the compile of ``before`` to this one: a tab
    whose lines are read from what they were then (its cells and their marks, kept and summed) is compiled again for its
    groups with its lines as read (compile_tab's roles). A survey of 9,000 lines laid out by the items of one column,
    755,000 cells, was compiled whole a second time for its groups (DataBench 057_Spain, 2026-12-27).
    marks: {tab: {sheet column: (the mark before its numbers' decimals, or that its cells hold several whole numbers or one
    thing told by several (lists.NUMBERS); the probability of that reading)}} of columns the
    workbook's cells leave open (TabModel.open, lists.numbers_apart), as asked at the workbook's loading (engine/program/answer.py): a tab whose
    cells one of them reads otherwise than ``before`` did is compiled again, its lines' roles too, and every column it
    names holds its probability (Column.sure), in this compile and in those after it.
    release: the caller gives ``before`` up to this compile (engine/program/answer.py prepare, having let go of its
    catalog): a tab compiled again has its first model taken out of before.tabs (None in its place) before its compile
    again, and before's families, which hold the first compile's tables, go first, so a workbook's two compiles of a tab
    are never held at once. A tab of 2,236,755 cells held its first model (0.52 GiB) and the first catalog (0.25 GiB)
    through its compile again (2026-12-20: DataBench test's 079_Coffee, traced).
    lists: {tab: {sheet column: mark}} of the columns whose reading at the workbook's loading says each cell lists several
    things (engine/program/closed.py listing_marks); a tab it names is compiled with them, as groups' are.
    suffixes: {tab: {sheet column: {letters: power of ten}}} of the columns whose numbers have letters after them that this
    reading says are a magnitude, or a unit at 0 (engine/program/closed.py suffix_powers), likewise.
    times: {tab: {sheet column: what this reading says of its times}} (engine/program/closed.py times_said), likewise; a tab
    of which it says only when what a column ends began is not compiled again, but gets the lengths between the two
    (compiler.add_lengths). "How long" over 507,504 cells of shifts read three tabs twice, 6 of the loading's 20 seconds
    (the messy questions, 2026-12-27).
    people: {tab: ((the sheet column of a person's first name, that of the last name), ...)}, which each of its tables
    holding both reads as one name too (full_names.py); a tab it names is not compiled again for them.
    kept: {tab: (row, column) of cells whose lines are of the list, whatever their figures add up to} (tied.py), whose
    tabs have their lines read again where before's were read without them.
    headings: {tab: the places of the lone labels that head the lines under them} (compiler.lone_labels), as this reading
    says (engine/program/closed.py heading_record).
    summed: {tab: {(row, column) of a cell whose line stands for the lines beside it together: their first and last row}}
    (tied.py), whose tabs have their lines read again as kept's are.
    totals: {tab: {a sheet column that is a total: the sheet columns it adds up}} of sheets the engine laid out with a
    table's lines across (compile_tab).
    money: {a mark by which cells write a currency: the ISO 4217 code this reading says it stands for}
    (engine/program/closed.py money_codes), by which each table, and each family of tables, whose amounts are written in
    several currencies names each line's (currencies.py); no tab is compiled again for them.
    split: the headers of columns that hold one amount of each line between them (split_amounts.headers_of), as this reading
    says (engine/program/closed.py split_told): each table, and each family of tables, whose lines fill one of them each has
    that amount as a column too; nor is a tab compiled again for these."""
    groups, lists, suffixes, times, kept, headings, marks, summed, totals = groups or {}, lists or {}, suffixes or {}, times or {}, kept or {}, headings or {}, marks or {}, summed or {}, totals or {}
    if release and before is not None:
        before.families = []
    said = [{c: mark for c, (mark, _sure) in marks.get(tab.name, {}).items()} for tab in workbook.tabs]
    grids = read_alike([Grid(tab, typed, kept.get(tab.name, ()), said[at], summed.get(tab.name)) for at, tab in enumerate(workbook.tabs)]) if before is None else [None] * len(workbook.tabs)

    def compiled(at: int, tab) -> TabModel:
        timed = times.get(tab.name, {})
        of_lines = (typed if typed and reads_typed(tab, typed) else {}, frozenset(kept.get(tab.name, ())), summed.get(tab.name) or {})     # its lines are read from these, its marks and its cells
        told = (*of_lines, groups.get(tab.name) or {}, lists.get(tab.name) or {}, suffixes.get(tab.name) or {}, frozenset(headings.get(tab.name, ())), totals.get(tab.name) or {})
        grid, grids[at] = grids[at], None                    # its cells are its model's from here
        sure = {c: probability for c, (_mark, probability) in marks.get(tab.name, {}).items()}
        if before is not None:
            first = before.tabs[at]
            sure, read = {**first.sure, **sure}, {**first.marks, **said[at]}
            otherwise = any(mark != first.marks.get(c) and not as_read(first.open.get(c, (None,))[0], mark) for c, mark in said[at].items())
            if not otherwise and first.told == told and not (timed and _read_by_times(first, timed)):
                for table in first.tables if timed else ():
                    add_lengths(table, timed)
                return _rests_on(first, sure)
            if roles is not None and (otherwise or first.told[:len(of_lines)] != of_lines):
                roles[at] = {}
            first = None     # the tab's first model is before's alone while it is compiled again
            if release:
                before.tabs[at] = None
            grid = Grid(tab, typed, kept.get(tab.name, ()), read, summed.get(tab.name))
        model = compile_tab(tab, typed, groups.get(tab.name), roles.setdefault(at, {}) if roles is not None else None, lists.get(tab.name),
                            suffixes.get(tab.name), timed, kept.get(tab.name, ()), headings.get(tab.name, ()), summed.get(tab.name), grid, totals.get(tab.name))
        model.told = told
        return _rests_on(model, sure)

    tabs = [compiled(at, tab) for at, tab in enumerate(workbook.tabs)]
    for tab in tabs if people else ():
        for table in tab.tables if tab.name in people else ():
            add_full_names(table, people[tab.name])
    model = SheetModel(workbook.name, tabs, find_families(tabs))
    if money:
        add_currencies([table for tab in tabs for table in tab.tables], model.families, money)
    if split:
        add_split_amounts([table for tab in tabs for table in tab.tables], model.families, split)
    return model


def _rests_on(tab: TabModel, sure: dict[int, float]) -> TabModel:
    """The tab's model with the columns whose numbers the loading asked about told how sure their reading is."""
    tab.sure = sure
    for table in tab.tables if sure else ():
        for column in table.columns:
            column.sure = sure.get(column.col, 1.0)
    return tab


__all__ = ["TimesRead", "compile_tab", "compile_workbook", "workbook_from_json"]
