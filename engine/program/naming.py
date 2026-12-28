"""An answer that gives a thing by its key gives the name beside it that the key's own tab holds for it.

"Which customer spent the most" over orders that hold a Customer ID was answered "C201", and "what is the capital of
Tanzania" over a sheet that writes its capitals by their city's number "3306" (made-up sheets and the generated sweep,
2026-12-25): right, and of no use to who asked. Which column names a table's lines is read once at the workbook's loading
(closed.names_record; CatalogTable.named_by), and which column of a table holds the name a key of it stands for follows
from the keys between the tabs (Catalog.names). The rule reads the program alone, after its list is made and before it
runs: no reading, score or place of the list changes by it."""
from __future__ import annotations

from dataclasses import replace

from engine.program.catalog import Catalog
from engine.program.language import COUNT_DISTINCT, ENTITY_GROUP, ENTITY_LINE, Agg, Breakdown, Col, DateOf, Groups, Program, Rank, Show


def with_names(program: Program, catalog: Catalog) -> Program:
    """The program with the name of each thing it answers with beside the thing's key, where another tab holds one: a
    column shown, the key groups are ranked, broken down or listed by. Groups made by a name that two of the things share
    are made by the key and shown with the name: two customers called Ann Lee are two. The program itself where it shows
    no such key, or where the form has no room for a second column and the name does not tell the things apart."""
    if not catalog.names:
        return program

    def beside(column: Col) -> Col | None:
        """The column that names what ``column`` stands for."""
        at = catalog.names.get((column.table, column.position))
        return None if at is None else Col(column.table, at)

    def key_of(column: Col) -> Col:
        """The key a name shared by two things stands for; the column itself for every other."""
        at = catalog.shared_names.get((column.table, column.position))
        return column if at is None else Col(column.table, at)

    def with_each(columns: tuple[Col, ...]) -> tuple[Col, ...]:
        out: list[Col] = []
        for column in columns:
            for held in (column, beside(column)):
                if held is not None and held not in out and (held == column or held not in columns):
                    out.append(held)
        return tuple(out)
    try:
        if isinstance(program, Show) and not (program.every or program.across or program.magnitude or program.order is not None):
            shown = with_each(program.shown)
            return program if shown == program.shown else replace(program, shown=shown)
        if isinstance(program, Rank) and program.entity == ENTITY_LINE and program.shown and not program.values:
            shown = with_each(program.shown)
            return program if shown == program.shown else replace(program, shown=shown)
        if isinstance(program, Agg) and program.function == COUNT_DISTINCT and program.also is None and isinstance(program.measure, Col):
            key = key_of(program.measure)
            return program if key == program.measure else replace(program, measure=key)
        if isinstance(program, Groups):
            key = key_of(program.key)
            named = beside(key) if program.listing and program.named is None else None
            return program if key == program.key and named is None else replace(program, key=key, named=named)
        if isinstance(program, Breakdown) and len(program.keys) == 1 and program.grain is None and not program.bands:
            key = key_of(program.keys[0])
            named = beside(key)
            return program if named is None else replace(program, keys=(key, named))
        if isinstance(program, Rank) and program.entity == ENTITY_GROUP and program.also is None and program.place is None and program.grain is None and not (program.figure or program.bands):
            key = key_of(program.key)
            named = beside(key)
            if named is None:
                return program
            try:
                return replace(program, key=key, also=named)
            except ValueError:     # no pairs under a tie's order, a figure of the groups' own or by size: the name alone, where it tells them apart
                return replace(program, key=named) if (named.table, named.position) not in catalog.shared_names and program.kept is None else program
    except ValueError:             # a form that takes no second column
        return program
    return program


def with_times(program: Program, catalog: Catalog) -> Program:
    """A list of days of a column that writes times, with the times told apart; the earliest or the latest of such a column,
    of all lines or of each group, and the group it ranks first, by the moment; any other program itself. "When did Ann log
    in" gave one day for two logins of it, and "when was the last login" the day alone (made-up sheets, 2026-12-26)."""
    def stamped(measure):
        return replace(measure, timed=True) if isinstance(measure, DateOf) and measure.column.position in catalog.table(measure.column.table).stamp_columns else measure
    if isinstance(program, Show):
        held = program.listing and not program.every and any(column.position in catalog.table(column.table).stamp_columns for column in program.shown)
        return replace(program, timed=True) if held else program
    if isinstance(program, Agg) or isinstance(program, Rank) and program.entity == ENTITY_GROUP:
        return program if (measure := stamped(program.measure)) == program.measure else replace(program, measure=measure)
    if isinstance(program, Breakdown):
        measure, also = stamped(program.measure), tuple((function, stamped(of)) for function, of in program.also)
        return program if (measure, also) == (program.measure, program.also) else replace(program, measure=measure, also=also)
    return program


__all__ = ["with_names", "with_times"]
