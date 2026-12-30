"""The connected catalog of one request: the columns a request table's own columns reach, as columns of that table.

The request's database holds what production connects for its tables (engine/prepared.py RequestLinks, which the world
layer builds, engine/knowledge_bridges.py request_links): the mapping of each routed place column and of each column of
named entities (its cells' matches in the knowledgebase, with the knowledgebase rows they reach), the keys between the
request's tables with the mapping of each (its cells' parent cells), and its money columns with the exchange rates of
their days. ``links_on`` places them on the compiled workbook, keeping a link only where its column is the request table's
column at that place; ``reach`` reads each link's columns on the request's database, as joins of the table's own columns
to the mapping and the knowledgebase tables, and each key's mapping; and
``connect`` adds them to the table they start from, named by their path ("city → country", "city → country → continent",
"bank → country", "amount → USD", "customer → tier"). The decoder lists them as it lists any column, so the closed
questions offer them, and the request's tables (engine/program/store.py RequestTables) hold them as they hold any column.

Nothing here decides what connects to what: the routes, matches, keys, money columns and rates are production's.
"""
from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from engine.calculations.core import AmountsEvidence
from engine.currency_intent import CURRENCY_OWN, CURRENCY_UNSAID
from engine.enrichment.value_types import ISO4217_CODES, holds_currency_codes
from engine.kb_columns import CELL_SHARE
from engine.named.names import NONE
from engine.prepared import RequestLinks
from engine.program.catalog import KIND_TABLE, Catalog, CatalogTable
from engine.program.closed import CURRENCY_ANSWERS
from engine.program.language import Col
from engine.program.semantics import cell_fold, cell_number, cell_text, fold
from engine.program.store import LINE, day_column, number_column, sql_table, text_column, write_table
from engine.sheet.currencies import UNSAID
from engine.sheet.model import Cell, Column, Line, Table
from engine.sheet.names import RECORD, V_NUMBER, V_TEXT
from engine.sql_schema import name_words
from engine.tables import qident, qlit

ARROW = " → "
# A place or entity link needs this many distinct matched cells: production types an entity column from three cells up
# (engine/knowledge_query.py prepare_table), and one of two cells can be a place's name by chance (a yes/no column was
# routed as cities with one of its two cells matched: the demo's bank-marketing, regress/sets/demo_maps). A place
# column every one of whose distinct cells is matched is linked with fewer: an entry list of one state ("VIC" on every
# line) or two is a State column all the same, and with no link "customers from US" found no country to read
# (2026-12-22).
LINK_MIN_CELLS = 3
RATE_PREFIX = "rate_to_"     # a knowledgebase exchange-rate column, the currency it converts to after it
UNMATCHED_NAMES = 5          # the cells an answer's unmatched lines are named by (``unmatched``)
# The type a conversion's column is reached by (Catalog.starts): an amount in a currency with no rate in the target on
# its line's day reads nothing, and an answer over the column says which amounts it left out (``unmatched``).
CONVERTED = "exchange rate"


@dataclass(frozen=True)
class Reach:
    """One column a link reaches: its path of names, its kind, and its value over the link's join aliases ({r} is the
    link's number, u the table's own columns); ``direct``, a column of another request table, read from its cells."""
    path: tuple[str, ...]
    kind: str
    sql: str
    direct: int | None = None


# What each kind of routed column reaches, and the joins that reach it. The edges are engine/data/word_*.json's
# (city.country -> country.qid, state.country -> country.qid; filter attributes country and continent) and the columns
# are a place's facts: a city's country and population, a
# country's continent, currency and population, a state's country, continent and population (knowledgebase."States",
# by name), an element's symbol, atomic number and mass (knowledgebase."Elements", by name). With them in the workbook
# the reader can say a question needs the world by taking one, and its decided reading is the answer, so no word of
# the question decides it. A city or a country can hold two rows for one key, so each join reads one row per key.
BRIDGE = ('LEFT JOIN (SELECT "value" AS cell, MIN({key}) AS k FROM main.{mapping} GROUP BY "value") AS b{r} '
          'ON b{r}.cell = u.{cell}')
COUNTRY_OF = ('LEFT JOIN (SELECT "qid", MIN("name") AS name, MIN("continent") AS continent, MIN("currency") AS currency, MAX("population") AS population '
              'FROM knowledgebase."country" GROUP BY "qid") AS n{r} ON n{r}."qid" = {on}')
LABEL_OF = 'LEFT JOIN knowledgebase."_labels" AS {alias}{r} ON {alias}{r}."qid" = {on}'
WORLDS = {
    "city": {
        "key": '"world_key"',
        "joins": (BRIDGE,
                  'LEFT JOIN (SELECT "qid", MIN("country") AS country, MAX("population") AS population FROM knowledgebase."city" GROUP BY "qid") AS e{r} '
                  'ON e{r}."qid" = b{r}.k',
                  COUNTRY_OF.replace("{on}", "e{r}.country"),
                  LABEL_OF.replace("{alias}", "l").replace("{on}", "n{r}.continent")),
        "reaches": (Reach(("country",), V_TEXT, "n{r}.name"), Reach(("population",), V_NUMBER, "e{r}.population"),
                    Reach(("country", "continent"), V_TEXT, "l{r}.label"), Reach(("country", "currency"), V_TEXT, "n{r}.currency")),
    },
    "country": {
        "key": '"entity_qid"',
        "joins": (BRIDGE, COUNTRY_OF.replace("{on}", "b{r}.k"), LABEL_OF.replace("{alias}", "l").replace("{on}", "n{r}.continent")),
        "reaches": (Reach(("continent",), V_TEXT, "l{r}.label"), Reach(("currency",), V_TEXT, "n{r}.currency"), Reach(("population",), V_NUMBER, "n{r}.population")),
    },
    "state": {
        "key": '"world_key"',
        "joins": (BRIDGE,
                  'LEFT JOIN (SELECT "name", MIN("country") AS country, MIN("continent") AS continent FROM knowledgebase."u_s_state" GROUP BY "name") AS s{r} '
                  'ON s{r}."name" = b{r}.k',
                  LABEL_OF.replace("{alias}", "lc").replace("{on}", "s{r}.country"),
                  LABEL_OF.replace("{alias}", "l").replace("{on}", "s{r}.continent"),
                  'LEFT JOIN (SELECT "name", MAX("population") AS population FROM knowledgebase."States" GROUP BY "name") AS p{r} '
                  'ON p{r}."name" = b{r}.k'),
        "reaches": (Reach(("country",), V_TEXT, "lc{r}.label"), Reach(("continent",), V_TEXT, "l{r}.label"),
                    Reach(("population",), V_NUMBER, "p{r}.population")),
    },
    "element": {
        "key": '"world_key"',
        "joins": (BRIDGE,
                  'LEFT JOIN (SELECT "name", MIN("symbol") AS symbol, MIN("atomic_number") AS atomic_number, MIN("mass") AS mass '
                  'FROM knowledgebase."Elements" GROUP BY "name") AS m{r} ON m{r}."name" = b{r}.k'),
        "reaches": (Reach(("symbol",), V_TEXT, "m{r}.symbol"), Reach(("atomic number",), V_NUMBER, "m{r}.atomic_number"),
                    Reach(("mass",), V_NUMBER, "m{r}.mass")),
    },
}


def entity_world(table: str) -> dict:
    """A column of named things (banks, hospitals): its mapping holds each cell's entity, the entity's table its
    country (engine/knowledge_query.py _serve_world_type: entity.country -> country.qid, then the continent)."""
    return {"key": '"world_key"',
            "joins": (BRIDGE,
                      'LEFT JOIN (SELECT "qid", MIN("country") AS country FROM knowledgebase.' + qident(table) + ' GROUP BY "qid") AS e{r} ON e{r}."qid" = b{r}.k',
                      COUNTRY_OF.replace("{on}", "e{r}.country"),
                      LABEL_OF.replace("{alias}", "l").replace("{on}", "n{r}.continent")),
            "reaches": (Reach(("country",), V_TEXT, "n{r}.name"), Reach(("country", "continent"), V_TEXT, "l{r}.label"))}


@dataclass(frozen=True)
class Link:
    """One routed or entity column of a compiled table and the mapping that holds its cells' matches."""
    table_id: str
    position: int
    column: str          # the column's name in its request table
    world_type: str      # city, country or state; an entity column's type label (bank, hospital)
    mapping: str         # the mapping table's name in main
    entity_table: str = ""   # an entity column's knowledgebase table (its type's label), else ""

    def world(self) -> dict:
        return WORLDS[self.world_type] if not self.entity_table else entity_world(self.entity_table)

    def joins(self, r: int) -> str:
        world = self.world()
        return " ".join(join.format(r=r, key=world["key"], mapping=qident(self.mapping), cell=qident(text_column(self.position)))
                        for join in world["joins"])

    @property
    def reaches(self) -> tuple[Reach, ...]:
        return self.world()["reaches"]

    @property
    def reads(self) -> tuple[int, ...]:
        """The positions of the table its joins read: its column."""
        return (self.position,)

    def header(self, name: str) -> str:
        """The type production read an entity column as, when the column's own name does not say it."""
        return f"{name} ({self.entity_table})" if self.entity_table and fold(self.entity_table) != fold(name) else name

    def unit(self) -> str:
        return ""


@dataclass(frozen=True)
class Conversion:
    """A money column in the row's own currency, read in a target currency: the knowledgebase exchange rate of the
    row's currency code on the row's day (the as-of day for a table with no date column, and for a day after it) times the
    amount, as production binds it (engine/knowledge_tables.py _world_rate_binding: on the fact table's currency and date).
    Where the request states its own rates to the target (``sheet``: each code with its rate, engine/prepared.py MoneyLink
    sheet_rates), the amount is read at the sheet's rate of its row's code instead, whatever its day. A column whose
    currency the sheet or the conversation states (``code``: "Price (EUR)", engine/dataset_semantics.py) is in that
    currency on every row. The column states the target as its unit, so a total over it is one figure."""
    table_id: str
    position: int                 # the money column
    currency: int | None          # the currency-code column's position; None where the sheet or the conversation states the code
    date: int | None              # the date column's position, or None
    rate_column: str              # rate_to_usd
    target: str                   # USD
    as_of: str                    # ISO day, read when the table has no date column
    sheet: tuple[tuple[str, str], ...] = ()     # the request's own rates to the target: (code, rate as decimal text)
    code: str = ""                # the currency the sheet or the conversation states the money column is in

    def _row_code(self) -> str:
        """The row's currency code: its code column's, or the one stated for every row."""
        return qlit(self.code.upper()) if self.currency is None else f"UPPER(TRIM(u.{qident(text_column(self.currency))}))"

    def joins(self, r: int) -> str:
        if self.sheet:
            rates = " UNION ALL ".join(f"SELECT {qlit(code)} AS code, {qlit(rate)} AS rate" for code, rate in self.sheet)
            return f"LEFT JOIN ({rates}) AS x{r} ON x{r}.code = {self._row_code()}"
        # a day still to come has no rate yet, and its amount is exchanged at today's (an invoice issued on the first of next month)
        day = f"MIN(u.{qident(day_column(self.date))}, {qlit(self.as_of)})" if self.date is not None else qlit(self.as_of)
        # a row per currency and calendar day, the day's rate the last one published (db/sync/build_exchange_rate.py
        # carries it over weekends, holidays and the hours before the day's publication), its publication day updated_at
        return (f'LEFT JOIN (SELECT "currency_code" AS code, CAST("date" AS TEXT) AS day, MIN({qident(self.rate_column)}) AS rate, '
                f'MIN(CAST("updated_at" AS TEXT)) AS published FROM knowledgebase."exchange_rate" '
                f'GROUP BY "currency_code", "date") AS x{r} ON x{r}.code = {self._row_code()} AND x{r}.day = {day}')

    @property
    def reaches(self) -> tuple[Reach, ...]:
        """The amount in the target: the rate times the amount in exact decimals (decimal_mul, so 95 at 1.08 is 102.6,
        not a float's 102.60000000000001), the sheet's decimal rate or the knowledgebase's read by its decimal text, so a
        total is the sum of the lines' exact amounts (1,049.54 USD, not 1049.54000000000007, as the world route gave it
        before Option 1)."""
        return (Reach((self.target,), V_NUMBER, f"decimal_mul(u.{qident(number_column(self.position))}, x{{r}}.rate)"),)

    @property
    def reads(self) -> tuple[int, ...]:
        """The positions of the table its joins read: the amount, the currency code (where a column holds it) and the day."""
        return (self.position,) + tuple(position for position in (self.currency, self.date) if position is not None)

    def factors(self, r: int) -> tuple[str, str, str]:
        """The rate each line's amount is read at, the day the European Central Bank published it, and whether it is the
        rate of the day the question is asked on, from the join ``joins`` reads: the trail's exchange-rate sheet shows the
        first two beside each line (``Rates``). The line's own day names which rate it reads; a rate carried to that day
        from an earlier publication shows the earlier day, as the sheets' contract asks (the rate and its publication
        date). A line with no day of its own, or one still to come, is read at the rate of the day asked, another one
        tomorrow. A rate the sheet states has no day, and is the same on every one."""
        of_the_day = "0" if self.sheet else "1" if self.date is None else f"u.{qident(day_column(self.date))} > {qlit(self.as_of)}"
        return f"x{r}.rate", "NULL" if self.sheet else f"x{r}.published", of_the_day

    def header(self, name: str) -> str:
        return name

    def unit(self) -> str:
        return self.target


@dataclass(frozen=True)
class Rates:
    """What a converted column was read at, line by line (Catalog.conversions): the money column's position, the target
    currency, whether the sheet states the rates (else they are the European Central Bank's, from the knowledgebase),
    and each line's rate, as the decimal text the conversion multiplied by (the knowledgebase holds a rate as canonical
    decimal text), and the day the rate was published (ISO), None where no rate reached the line or the line is no record. The converted
    column is the amount times this rate; the trail shows both (docs/SHEETS_AS_REASONING.md step 5: each input value
    beside the exact factor used, the rate and its publication date). ``of_the_day``: the lines read at the rate of the
    day the question is asked on (Conversion.factors), whose figure is another one tomorrow; none of a line in the target
    currency already, whose rate is 1 on every day."""
    amount: int
    target: str
    sheet: bool
    rates: tuple[str | None, ...]
    days: tuple[str | None, ...]
    of_the_day: tuple[bool, ...] = ()


@dataclass(frozen=True)
class Upload:
    """A column that is a key into another request table, as production finds it (engine/tables.py ingest, engine/
    relations.py discover_fks and paired_keys), and its mapping (each of its cells' parent cell). Every other column of
    that table is reached through the key, the columns that table itself reaches included ("customer → city → country")."""
    table_id: str
    position: int
    other: str                    # the other table's id
    key: int                      # the key column's position in it
    mapping: str = ""             # the mapping table's name in main
    beside: tuple[tuple[int, int], ...] = ()     # the key's further columns, each as its position and the other table's (KeyLink.beside)


def compiled_columns(catalog: Catalog, tab: str, names: Sequence[str]) -> list[tuple[CatalogTable, int] | tuple[None, None]]:
    """The compiled column each column of the request table ``tab`` is (its ``names``, in order): the compiled table
    that holds it and its position there. It is found by its place on the sheet, and only where the compiled column goes
    by the request table's name for it (Column.called): of a tab's tables, on the longest that holds it, the last of
    those as long. (A box of totals set beside the orders was read as the tab's table, and the orders kept none of their
    links; "Column B", as an importer sent the column the sheet heads "City", is its City column: 2026-12-25.)"""
    holding = {(column.col, fold(name)): (table, column.position)
               for table in sorted((table for table in catalog.tables if table.kind == KIND_TABLE and table.tab == tab), key=lambda table: len(table.lines))
               for column in table.columns for name in column.called}
    return [holding.get((col, fold(name)), (None, None)) for col, name in enumerate(names, 1)]


def links_on(catalog: Catalog, links: RequestLinks, target: str | None = None, said: Mapping[Col, str] | None = None,
             days: Mapping[str, int | None] | None = None) -> list:
    """The request's links placed on the compiled workbook (compiled_columns): its routed place columns, its entity
    columns (on a table with no place column), its amounts of money read in ``target`` when the question asks for one, and
    its keys. A place or entity column is linked when its mapping holds at least LINK_MIN_CELLS of its distinct cells, a
    place column only when production routes on its cells (CELL_SHARE), and a place column of fewer distinct cells when
    its mapping holds every one of them.

    A column of numbers is read in ``target`` by what the sheet says of it (``said``: engine/program/answer.py
    currencies_of): from the one currency its figures are in, unless that is ``target``, or from each line's own where the
    table has a column of them; not where it holds no money or nothing says in what currency. A currency the conversation
    states goes before what is read of the sheet, and amounts whose cells write several currencies are read each from its
    own (TableIndex.money_apart), those of tabs alike that are read as one table too: the rates and the day are those of
    the first of them. Where nothing is said of a column (an evaluator's recorded links hold
    money columns alone) its lines give it. ``days``: the column of days each table's amounts are of, None where they are of
    none and today's rate is theirs; the link's own for a table it does not hold."""
    compiled = {tab: compiled_columns(catalog, tab, names) for tab, names in links.columns.items()}

    def at(tab: str, position: int | None) -> tuple[CatalogTable, int] | tuple[None, None]:
        held = compiled.get(tab, ())
        return held[position] if position is not None and position < len(held) else (None, None)

    out: list = []
    for place in links.places:
        table, position = at(place.tab, place.position)
        share = place.matched / place.cells if place.cells else 0.0
        if (table is not None and place.world_type in WORLDS and place.bridged and share >= CELL_SHARE
                and (place.matched >= LINK_MIN_CELLS or place.matched == place.cells)):
            out.append(Link(table.id, position, place.column, place.world_type, place.mapping))
    placed = {link.table_id for link in out}
    for entity in links.entities:
        table, position = at(entity.tab, entity.position)
        if (table is not None and not entity.placed and entity.bridged and entity.has_country and entity.matched >= LINK_MIN_CELLS
                and table.id not in placed):
            out.append(Link(table.id, position, entity.column, entity.label, entity.mapping, entity.entity_table))
    if target is not None:
        from engine.program.index import index_of

        rate, rated = RATE_PREFIX + target.lower(), {}
        for money in links.money:
            coded, currency = at(money.tab, money.currency)
            dated, day = at(money.tab, money.date)
            sheet = dict(money.sheet_rates).get(target.upper(), ())
            for measure in money.measures if rate in money.rate_columns else ():
                table, position = at(money.tab, measure)
                if table is None:
                    continue
                rated.setdefault(table.id, money)
                apart = index_of(table).money_apart.get(position)
                told = money.code or (CURRENCY_OWN if apart is not None else (said or {}).get(Col(table.id, position), CURRENCY_OWN))
                by_line = told == CURRENCY_OWN and (apart is not None or table is coded)
                if not by_line and (told in CURRENCY_ANSWERS or told == target):
                    continue
                own = days[table.id] if days is not None and table.id in days else day if table is dated else None
                date = own if own is not None and table.is_date_column(own) else None
                out.append(Conversion(table.id, position, (currency if apart is None else apart) if by_line else None, date, rate, target, money.as_of,
                                      sheet if by_line else (), "" if by_line else told))
        for merged in catalog.tables:
            money = next((rated[member] for member in merged.members if member in rated), None)
            for position, apart in index_of(merged).money_apart.items() if money is not None else ():
                own = (days or {}).get(merged.id, next(iter(sorted(index_of(merged).date_columns)), None))
                out.append(Conversion(merged.id, position, apart, own if own is not None and merged.is_date_column(own) else None, rate, target, money.as_of))
    for key in links.keys:
        (table, position), (other, parent) = at(key.tab, key.position), at(key.other_tab, key.other_position)
        beside = [(at(key.tab, own), at(key.other_tab, theirs)) for own, theirs in key.beside]
        if table is not None and other is not None and all(own[0] is table and theirs[0] is other for own, theirs in beside):
            out.append(Upload(table.id, position, other.id, parent, key.mapping, tuple((own[1], theirs[1]) for own, theirs in beside)))
    return out


def conversion_targets(links: RequestLinks) -> list[str]:
    """The currencies the request's amounts can be read in: one per rate column of the knowledgebase and of its own tables."""
    return sorted({column[len(RATE_PREFIX):].upper() for money in links.money for column in money.rate_columns})


def linked_columns(links: list) -> frozenset[tuple[str, str]]:
    """Pairs of "<table>.<position>" column ids a key links, both ways: a key's columns and those they key into hold the
    same values (engine/program/closed.py value_set_scores)."""
    return frozenset(pair for link in links if isinstance(link, Upload)
                     for own, theirs in ((link.position, link.key), *link.beside)
                     for pair in ((f"{link.table_id}.{own}", f"{link.other}.{theirs}"), (f"{link.other}.{theirs}", f"{link.table_id}.{own}")))


def _reach_table(table_id: str) -> str:
    return f"{sql_table(table_id)}_reach"


def reach(catalog: Catalog, links: list, connection) -> tuple:
    """What each place, entity and money link reaches on the request's database, line for line, and for a key (whose
    columns are read from the other table's cells) its mapping's (cell, parent cell) rows: each linked table's columns
    its links join on (``reads``) are held in a TEMP table for the joins, which read the mappings in main and the
    knowledgebase rows the request reached."""
    held = []
    reads: dict[str, set[int]] = {}
    for link in links:
        if not isinstance(link, Upload):
            reads.setdefault(link.table_id, set()).update(link.reads)
    try:
        out = []
        for r, link in enumerate(links):
            if isinstance(link, Upload):
                out.append(tuple(connection.execute(f'SELECT "value", "target" FROM main.{qident(link.mapping)}').fetchall())
                           if link.mapping else ())
                continue
            name = _reach_table(link.table_id)
            if name not in held:
                write_table(connection, name, catalog.table(link.table_id), reads[link.table_id], temporary=True)
                held.append(name)
            selected = ", ".join([column.sql.format(r=r) for column in link.reaches]
                                 + (list(link.factors(r)) if isinstance(link, Conversion) else []))
            rows = connection.execute(f'SELECT {selected} FROM temp.{qident(name)} AS u {link.joins(r)} ORDER BY u.{qident(LINE)}').fetchall()
            if len(rows) != len(catalog.table(link.table_id).lines):
                raise RuntimeError(f"{link.table_id}: a link's join changes the number of lines")
            out.append(tuple(tuple(row) for row in rows))
        return tuple(out)
    finally:
        for name in held:
            connection.execute(f"DROP TABLE IF EXISTS temp.{qident(name)}")


def _cell(kind: str, value):
    if value is None or value == "":
        return None
    if kind == V_NUMBER:
        try:
            return Cell(-1, -1, float(value), V_NUMBER, float(value))
        except (TypeError, ValueError):
            return None
    return Cell(-1, -1, str(value), V_TEXT, str(value))


def connect(catalog: Catalog, links: list, reached: tuple) -> Catalog:
    """The catalog with every link's reached columns added to the table it starts from. A linked table is copied, so
    the workbook's own catalog is never changed; a key's columns follow the other table's own links, so what that
    table reaches is reached through the key too: a line's cell reads the other table's line its mapping names (the cell
    itself where the mapping names none). A key whose values repeat in the other table adds nothing (the join would
    repeat lines), nor does a reached column no line fills, nor one that restates a column the table already has
    (``_restates``: "city → country" beside the sheet's own Country), nor a knowledgebase number, reached by a link or
    through a key, that the table measures in a column of its own (``_measures``). A converted amount states its unit,
    so it stays. Each column a place or entity link reaches is recorded with the column it starts from
    (Catalog.starts), so an answer can say which lines it left out (``unmatched``). A converted amount a key reaches is
    a conversion of this table too, each line at its other line's rate (Catalog.conversions), and a column of the other
    table's own that restates one of this table's is recorded for the combined sheet (Catalog.restated): the trail
    shows the other table whole, its amount, currency, rate, rate's day and product (docs/SHEETS_AS_REASONING.md)."""
    copies = {}
    for link in links:
        if link.table_id not in copies:
            own = catalog.table(link.table_id)
            copies[link.table_id] = CatalogTable(own.id, own_copy(own.table), own.kind, own.adds_twice, own.knowledgebase, read=own)
    known = {table.id: set(table.knowledgebase) for table in catalog.tables}     # CatalogTable.knowledgebase, as columns are added
    plain = Catalog([copies.get(table.id, table) for table in catalog.tables], catalog.name, said=catalog.said)
    order = [r for r, link in enumerate(links) if not isinstance(link, Upload)]
    pending = [r for r, link in enumerate(links) if isinstance(link, Upload)]
    holds: dict[tuple[str, int], tuple[str, int]] = {}     # a column -> the column whose values it holds
    starts: dict[tuple[str, int], tuple[int, str, int]] = {}    # a column a place or entity link or a conversion reaches -> (its column, type, named)
    conversions: dict[tuple[str, int], Rates] = {}             # a converted column -> what it was read at (Rates)
    parents: dict[tuple[str, int], tuple[str, int, tuple]] = {}    # a key -> (the other table, its key, each line's line of it)
    restating: dict[tuple[str, int, str], tuple[int, int]] = {}    # (a column another table's column restates, that table) -> (the key, that column)
    through: dict[tuple[str, int], tuple[int, str, int]] = {}      # a column a key holds -> (the key, the other table, its column)
    while pending:      # a table another table's key reads comes first
        ready = [r for r in pending if not any(links[q].table_id == links[r].other for q in pending if q != r)] or pending[:1]
        order.extend(ready)
        pending = [r for r in pending if r not in ready]
    for r in order:
        link = links[r]
        held = plain.table(link.table_id)
        table = held.table
        if isinstance(link, Upload):
            other = plain.table(link.other)
            mapped = {fold(cell): fold(parent) for cell, parent in reached[r] if cell is not None and parent is not None}

            def key_of(line, first: int, further: list[int], parent_of: dict) -> tuple | None:
                """A line's cells in the key's columns, its first as ``parent_of`` maps it; None where one is blank."""
                key = tuple(cell_fold(line.cells.get(at)) for at in (first, *further)) if line.role == RECORD else (None,)
                return None if None in key else (parent_of.get(key[0], key[0]), *key[1:])

            further = {theirs: own for own, theirs in link.beside}
            keys: dict[tuple, int] = {}
            unique = True
            for j, line in enumerate(other.lines):
                key = key_of(line, link.key, list(further), {})
                if key is not None:
                    unique = unique and key not in keys
                    keys[key] = j
            if not unique or not keys:
                continue
            holds[(link.table_id, link.position)] = (link.other, link.key)
            lines = [keys.get(key_of(line, link.position, list(further.values()), mapped)) for line in held.lines]
            parents[(link.table_id, link.position)] = (link.other, link.key, tuple(lines))
            name = table.columns[link.position].name
            placed: dict[int, int] = {}       # a column of the other table -> the column it is here
            same: dict[int, int] = {}         # an own column of the other table -> the column of this table it restates
            for q, column in enumerate(list(other.table.columns)):
                if q == link.key or column.currencies and not any(amount in placed for amount in column.of):
                    continue
                position = len(table.columns)
                cells = {}
                for j, parent in enumerate(lines):
                    cell = other.lines[parent].cells.get(q) if parent is not None else None
                    if cell is not None:
                        cells[j] = cell
                restated = further[q] if q in further else _restates(held, cells, (column.path or (column.name,))[-1]) if cells and not column.currencies else None
                if restated is not None and column.col != -1 and restated != link.position:
                    same[q] = restated
                    restating.setdefault((link.table_id, restated, link.other), (link.position, q))
                if not cells or restated is not None or (q in known[link.other] and column.kind == V_NUMBER and
                                                         _measures(held, (column.path or (column.name,))[-1], cells)):
                    continue
                filled, seen = place(held, position, cells)
                holds[(link.table_id, position)] = (link.other, q)
                through[(link.table_id, position)] = (link.position, link.other, q)
                if q in known[link.other]:
                    known[link.table_id].add(position)
                placed[q] = position
                path = (name, *(column.path if column.path and column.col == -1 else (column.name,)))
                beside = {**same, **placed} if column.either else placed if column.currencies else {}     # where the columns it is read from stand here
                read = tuple(beside[part] for part in column.of if part in beside)
                table.columns.append(Column(position, -1, "", ARROW.join(path), path=path, role=column.role, kind=column.kind, format_kind=column.format_kind,
                                            unit=column.unit, filled=filled, distinct=len(seen), items=column.items, marks=column.marks, times=column.times, no_year=column.no_year, sure=column.sure,
                                            of=read, currencies=column.currencies, either=column.either and bool(read)))
            # a converted amount of the other table is read through the key at its line's rate: each line shows the
            # amount, its currency, the rate, the rate's day and the product, as for an amount of its own (the Accuracy
            # review of U1a.1, F4: "customer → credit amount → USD" was a lookup, with no rate and no product)
            for q, position in placed.items():
                read = conversions.get((link.other, q))
                if read is None or read.amount not in placed:
                    continue
                _amount, _kind, named = starts.get((link.other, q), (read.amount, CONVERTED, read.amount))
                conversions[(link.table_id, position)] = Rates(placed[read.amount], read.target, read.sheet,
                                                               tuple(None if parent is None else read.rates[parent] for parent in lines),
                                                               tuple(None if parent is None else read.days[parent] for parent in lines),
                                                               tuple(parent is not None and read.of_the_day[parent] for parent in lines))
                starts[(link.table_id, position)] = (placed[read.amount], CONVERTED, placed.get(named, same.get(named, placed[read.amount])))
            continue
        name = link.header(table.columns[link.position].name)
        for at, column in enumerate(link.reaches):
            position = len(table.columns)
            cells = {}
            for j, (line, row) in enumerate(zip(held.lines, reached[r])):
                cell = _cell(column.kind, row[at]) if line.role == RECORD else None
                if cell is not None:
                    cells[j] = cell
            if not cells or (isinstance(link, Link) and (_restates(held, cells, column.path[-1]) is not None or
                                                         (column.kind == V_NUMBER and _measures(held, column.path[-1], cells)))):
                continue
            filled, seen = place(held, position, cells)
            if isinstance(link, Link):
                known[link.table_id].add(position)
                starts[(link.table_id, position)] = (link.position, link.entity_table or link.world_type, link.position)
            elif isinstance(link, Conversion):     # an amount no rate reaches is left out of the sum, named by its code
                starts[(link.table_id, position)] = (link.position, CONVERTED, link.position if link.currency is None else link.currency)
                factors = [row[-3:] if line.role == RECORD and row[-3] is not None else (None, None, 0) for line, row in zip(held.lines, reached[r])]
                conversions[(link.table_id, position)] = Rates(link.position, link.target, bool(link.sheet),
                                                               tuple(None if rate is None else str(rate) for rate, _day, _asked in factors),
                                                               tuple(None if day is None else str(day) for _rate, day, _asked in factors),
                                                               tuple(bool(asked) and float(rate) != 1 for rate, _day, asked in factors))
            table.columns.append(Column(position, -1, "", ARROW.join((name, *column.path)), path=(name, *column.path),
                                        role="measure" if column.kind == V_NUMBER else "label", kind=column.kind, filled=filled, distinct=len(seen),
                                        unit=link.unit(), sure=table.columns[link.position].sure if isinstance(link, Conversion) else 1.0))
    _name_reached_keys(plain, parents, through, restating, holds, known)
    identities = {column: root for column in holds if (root := _root(holds, column)) != column}     # the one a ring's others hold holds none
    # a column the other table's side holds already (a key, or a column a key reaches, read from the side of the table
    # at its chain's end: lowering.py trail) is that table's there: another of its columns restating it stands for
    # nothing on that side. Customers' Level equal to the Tier their key reaches took Tier's place and its folded
    # column there, and "where Tier = Gold" failed (the Accuracy review of 40f606bb, finding 1)
    restating = {(table_id, position, part): restated for (table_id, position, part), restated in restating.items()
                 if identities.get((table_id, position), (None,))[0] != part}
    connected = Catalog([CatalogTable(table.id, table.table, table.kind, table.adds_twice, frozenset(known[table.id]), read=table)
                         if table.id in copies else table for table in plain.tables],
                        catalog.name, identities, starts, conversions, parents, restating, through, catalog.said)
    for (table_id, position), read in conversions.items():
        if any(read.of_the_day):
            connected.table(table_id).told[position] = _told(connected.table(table_id), position, read, starts[(table_id, position)][2])
    return connected


def _told(table: CatalogTable, position: int, read: Rates, code: int) -> list[str | None]:
    """The cells of an amount converted at the rate of the day the question is asked on, as a question is told them
    (CatalogTable.told): the amount, its currency (the cell at ``code``, where a column of its own names it) and the one it
    is read in, "180 USD in GBP". A line in that currency already, or read at the rate of its own past day, holds its figure."""
    return [" ".join(part for part in (table.texts[read.amount][i], table.texts[code][i] if code != read.amount else None, "in", read.target) if part) if asked and text is not None else text
            for i, (text, asked) in enumerate(zip(table.texts[position], read.of_the_day))]


def _name_reached_keys(plain: Catalog, parents: dict, through: dict, restating: dict, holds: dict, known: dict) -> None:
    """The name of what a key a key reaches stands for, on each table that holds the key and not the name: the staff name
    their department, a department its manager by a staff number, and where the two tabs' keys run in such a ring the one
    read first takes the other's columns before that has the names its own keys reach. "Who manages Design?" was answered
    "E12" on the staff's own lines (2026-12-25). One column a key, by the same path; none that restates a column the
    table has (``connect``)."""
    for _round in range(len(through)):     # each round names one key further along a chain
        names = Catalog(plain.tables, parents=parents, held=through, restated=restating).names
        added = False
        for (table_id, position), (key, other, at) in list(through.items()):
            named = names.get((other, at))
            if named is None or (table_id, position) in names or (key, other, named) in ((k, o, a) for (t, _p), (k, o, a) in through.items() if t == table_id):
                continue
            held, source = plain.table(table_id), plain.table(other)
            column = source.table.columns[named]
            cells = {j: cell for j, parent in enumerate(parents[(table_id, key)][2]) if parent is not None for cell in (source.lines[parent].cells.get(named),) if cell is not None}
            if not cells:
                continue
            restated = _restates(held, cells, (column.path or (column.name,))[-1])
            if restated is not None:
                added = restating.setdefault((table_id, restated, other), (key, named)) == (key, named) or added
                continue
            added_at = len(held.table.columns)
            filled, seen = place(held, added_at, cells)
            holds[(table_id, added_at)] = (other, named)
            through[(table_id, added_at)] = (key, other, named)
            if named in known[other]:
                known[table_id].add(added_at)
            path = (held.table.columns[key].name, *(column.path if column.path and column.col == -1 else (column.name,)))
            held.table.columns.append(Column(added_at, -1, "", ARROW.join(path), path=path, role=column.role, kind=column.kind, format_kind=column.format_kind,
                                             unit=column.unit, filled=filled, distinct=len(seen), items=column.items, marks=column.marks))
            added = True
        if not added:
            return


def unmatched(catalog: Catalog, program) -> dict | None:
    """The lines an answer leaves out because the cell its link reads matched nothing in the knowledgebase: of each
    column a place or entity link reaches that ``program`` reads a value of (Catalog.starts), the table's data lines
    whose own cell is filled and on which nothing the link reaches is. A filter, a listing, a group and a measure of
    that column all pass such a line by, so a total "in Belgium" over a sheet where one city is written "Brussels (a
    city in Germany)" leaves its amount out; the answer says so, naming the cells (DECISIONS.md, 2026-10-02 and
    2026-12-13). A conversion's column likewise, from its money column: an amount in a currency with no rate on its
    line's day (the knowledgebase holds no AED, a cell writes "US$", a day after the last rate) reads nothing, and a
    total "in USD" left it out in silence. A conversion counts only the lines the answer reads (``_read_mask``): an
    amount with no rate on a line its conditions pass by is no amount it left out (the 2026-12-15 review, V6), where a
    place's unmatched line is one its filter might have kept.

    Every such column is counted, whatever its kind and wherever it stands: the first one alone was returned, so a
    breakdown by a country one city reached nothing on hid the amounts no rate reached and its conversion was
    certified whole (the 2026-12-15 review, W3). None when every such line matched; else the lines left out by any
    column (``rows``), of the lines with a filled cell in any of those columns (``of``), the first UNMATCHED_NAMES
    distinct cells in line order (a line by its first column's cell), and ``columns``: each column that left a line
    out, in table and column order, with its kind (``entity``) and its own count, which each reader takes its kind
    from (engine/tables.py converted). ``table``, ``column`` and ``entity`` name the first of them."""
    from engine.program.language import columns_of
    columns = []
    left_out: dict[tuple[str, int], str] = {}
    held: set[tuple[str, int]] = set()
    for col in sorted(columns_of(program, by_value=True), key=lambda col: (col.table, col.position)):
        start = catalog.starts.get((col.table, col.position))
        if start is None:
            continue
        position, kind, named = start
        reached = [at for (table_id, at), (source, _kind, _named) in catalog.starts.items() if table_id == col.table and source == position]
        table = catalog.table(col.table)
        read = _read_mask(program, col.table, table, set(reached)) if kind == CONVERTED else None
        filled: list[int] = []
        missed: list[int] = []
        for line_at, line in enumerate(table.lines):
            if line.role != RECORD or read is not None and not read >> line_at & 1:
                continue
            own = cell_text(line.cells.get(position))
            if own is None:
                continue
            filled.append(line_at)
            if all(line.cells.get(at) is None for at in reached):
                missed.append(line_at)
                left_out.setdefault((col.table, line_at), cell_text(line.cells.get(named)) or own)
        if not missed:
            continue
        held.update((col.table, line_at) for line_at in filled)
        columns.append({"table": table.table.name, "column": table.table.columns[position].name, "entity": kind,
                        "rows": len(missed), "of": len(filled)})
    if not columns:
        return None
    names = list(dict.fromkeys(left_out[line] for line in sorted(left_out)))
    first = columns[0]
    return {"table": first["table"], "column": first["column"], "entity": first["entity"], "rows": len(left_out),
            "of": len(held), "names": names[:UNMATCHED_NAMES], "more": len(names) - len(names[:UNMATCHED_NAMES]),
            "columns": columns}


def _read_mask(program, table_id: str, table: CatalogTable, reached: set[int]) -> int:
    """The data lines of ``table`` that ``program`` reads, as a mask: of every program in it over the table, the lines
    its conditions keep (engine/program/output.py kept_lines), its conditions on a column the conversion reaches set
    aside, since a line no rate reached holds nothing there and fails them though the question asks for its amount
    ("orders above 100 USD")."""
    from engine.program.index import index_of
    from engine.program.language import columns_of
    mask = 0

    def walk(node) -> None:
        nonlocal mask
        if dataclasses.is_dataclass(node) and not isinstance(node, type):
            if getattr(node, "table", None) == table_id and isinstance(getattr(node, "where", None), tuple):
                kept = table.data_mask
                for condition in node.where:
                    if not any(col.table == table_id and col.position in reached for col in columns_of(condition)):
                        kept &= index_of(table).mask(condition)
                mask |= kept
            for field in dataclasses.fields(node):
                walk(getattr(node, field.name))
        elif isinstance(node, (tuple, list, frozenset)):
            for item in node:
                walk(item)

    walk(program)
    return mask


def amounts_read(catalog: Catalog, program, wanted=None, missed: Mapping | None = None) -> AmountsEvidence:
    """What the amounts of money ``program`` reads are in, for the record of its currency (engine/calculations): ``wanted``,
    the currency the question wants its answer in and what the sheet says of its amounts (engine/program/answer.py
    Currencies), None where it wants none; ``missed``, the lines the answer leaves out (``unmatched``).

    An amount is in the currency its conversion reads it in; in the one the sheet says of its column; or, where each line
    gives its own, in a column beside it or in the amount's own cell, in those of the lines the program reads. A column a
    key reaches is what the sheet says of the column it holds, one of a table laid out anew what it says of the columns of
    numbers it was laid out from, one the engine reads from one of several columns (Column.either) is in the currencies
    of those, and what another tab's rows come to (Column.rolled) in those of the amounts it adds up. The answer is in the currency of the amounts its figure, its order or its names come of: those a condition
    alone reads are limits, and stand for it only where it reads no other."""
    from engine.program.index import index_of
    from engine.program.language import Condition, Equals, NotEquals, OneOf, Rank, answer_type_of, columns_of, conditions_of
    from engine.program.names import A_COUNT, A_LIST, A_NUMBER, A_PERCENT, A_YES_NO
    from engine.program.units import is_an_amount

    named: dict[bool, set[str]] = {True: set(), False: set()}
    for condition in conditions_of(program):
        if isinstance(condition, (Equals, OneOf, NotEquals)) and condition.column.position >= 0:
            codes = {str(value).strip().upper() for value in ((condition.value,) if isinstance(condition, Equals) else condition.values)}
            if codes <= ISO4217_CODES and holds_currency_codes(catalog.table(condition.column.table).texts[condition.column.position]):
                named[not isinstance(condition, NotEquals)] |= codes
    kept, excluded = frozenset(named[True]), frozenset(named[False])
    if wanted is None:
        return AmountsEvidence(kept=kept, excluded=excluded)

    def held_at(column: Col) -> Col:
        """The request's own column a key reaches it from; itself where none does."""
        return Col(*catalog.identities.get((column.table, column.position), (column.table, column.position)))

    def said_of(column: Col) -> set[str]:
        """What the sheet says a column of numbers is in, nothing where it holds no money: of a table laid out anew, of those it lays out."""
        layout, held = catalog.table(column.table).layout, held_at(column)
        if layout is None:
            return {CURRENCY_OWN if held.position in index_of(catalog.table(held.table)).money_apart else wanted.said.get(held, NONE)} - {NONE}
        if layout.tabs:     # gathered from several tabs: what names its lines, and beside it what their rows come to
            return set()
        laid = next((table.id for table in catalog.tables if table.layout is None and (table.tab, table.table.index) == (layout.tab, layout.index)), None)
        return {code for held, code in wanted.said.items() if held.table == laid} - {NONE}

    def codes_read(column: Col) -> set[str]:
        """The currencies of the lines the program reads an amount of ``column`` on, each line giving its own."""
        table, held = catalog.table(column.table), held_at(column)
        index = index_of(catalog.table(held.table))
        own = index.money_apart.get(held.position, index.codes_column)
        at = next((position for position in range(len(table.columns)) if held_at(Col(table.id, position)) == Col(held.table, own)), None) if own is not None else None
        if at is None:
            return {CURRENCY_OWN}
        read = _read_mask(program, table.id, table, set()) or table.data_mask
        return {CURRENCY_UNSAID if text == UNSAID else text.strip().upper() for i, text in enumerate(table.texts[at]) if read >> i & 1 and text and table.numbers[column.position][i] is not None}

    def worked_of(column: Col) -> list[Col]:
        """The columns a figure the engine worked out for each line comes of, those of the tab whose rows it adds up or of the
        line it is read from (Column.rolled, either); the column itself where it is none."""
        made = catalog.table(column.table).columns[column.position]
        of = [Col(*held) for held in made.adds_up] if made.rolled else [Col(column.table, position) for position in made.of] if made.either else None
        return [column] if of is None else [held for one in of for held in worked_of(one)]

    def codes_of(column: Col) -> set[str]:
        """The currencies the amounts of one of the sheet's own columns, or of one read in another currency, are in; nothing where it holds no money."""
        rates = catalog.conversions.get((column.table, column.position))
        if rates is not None:
            return {rates.target}
        if catalog.column_kind(column) != V_NUMBER or column.position in catalog.table(column.table).knowledgebase:
            return set()
        return {code for told in said_of(column) for code in (codes_read(column) if told == CURRENCY_OWN and catalog.table(column.table).layout is None else (told,))}

    peers = {Col(rank.table, position) for rank in _parts(program, Rank) for position in rank.peers}
    comes_of = {column: [held for held in worked_of(column) if codes_of(held)] for column in columns_of(program, by_value=True) | peers if column.position >= 0}
    units = {column: set().union(*map(codes_of, of)) for column, of in comes_of.items() if of}     # each amount it reads: the currencies it is in
    converted = {column for column in units if any((held.table, held.position) in catalog.conversions for held in comes_of[column])}
    limits = {column for condition in _parts(program, Condition) for column in _parts(condition, Col)} & units.keys()
    answering = (peers | set(_parts(program, Col, Condition))) & units.keys() or units.keys()
    others = {column for column in answering if units[column] != {wanted.asked}}
    offered = {(table_id, rates.amount) for (table_id, _position), rates in catalog.conversions.items() if rates.target == wanted.asked}
    lost = [column for column in (missed or {}).get("columns", ()) if column["entity"] == CONVERTED]
    return AmountsEvidence(
        wanted.asked, wanted.sure, any(units[column] == {wanted.asked} for column in converted), "; ".join(f"{column['rows']} of {column['of']}" for column in lost),
        frozenset(code for column in answering if column not in converted for code in units[column]),
        bool(others) and all((column.table, column.position) in offered for column in others),
        answer_type_of(program, catalog.column_kind) not in (A_NUMBER, A_COUNT, A_PERCENT, A_YES_NO, A_LIST) and not limits,
        not others and is_an_amount(program, catalog, units.keys()), kept, excluded)


def _parts(node, kind, apart: type | None = None) -> list:
    """Every part of a program that is of ``kind``, the outermost where one stands in another, none of them within a part of ``apart``."""
    if apart is not None and isinstance(node, apart):
        return []
    if isinstance(node, kind):
        return [node]
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        return [part for field in dataclasses.fields(node) for part in _parts(getattr(node, field.name), kind, apart)]
    return [part for held in node for part in _parts(held, kind, apart)] if isinstance(node, (tuple, list, frozenset)) else []


def own_copy(table: Table) -> Table:
    """``table`` as connect and rolled.rolled may add columns to it without changing it: its own list of columns and its own lines, each
    line's cells its own dict. The columns, the cells and every other part are the table's own, which neither
    changes; a line the table holds twice is copied once. A deep copy of the 2 MB childcare sheet took 6 of connect's
    13 s (fresh dev FD-0335, 2026-12-12)."""
    copied: dict[int, Line] = {}

    def own(line: Line) -> Line:
        held = copied.get(id(line))
        if held is None:
            held = copied[id(line)] = dataclasses.replace(line, cells=dict(line.cells))
        return held

    return dataclasses.replace(table, columns=list(table.columns), lines=[own(line) for line in table.lines],
                               printed=[own(line) for line in table.printed])


def _restates(held: CatalogTable, cells: dict[int, Cell], name: str) -> int | None:
    """The column of the table a reached column (its cell on each line it fills, by line) restates, None where it
    restates none: on every line it fills, that column holds the same folded cell, the comparison the keys join on
    (cell_fold). Such a column adds no fact to the line and offers the question its own column under another name. Of
    several, the table's own column first, then the first by position. Fewer than LINK_MIN_CELLS different numbers meet
    another figure's by chance: such a column restates only one its header (``name``) names too. Of a year's figures by
    id, "Nov" held one, 80, the figure its line also held under "Jul": November was no column of the ids' own tab, and
    a year's total read there was short of it, unsaid (2026-12-25)."""
    lines = held.lines
    same = None
    for j, cell in cells.items():
        value = cell_fold(cell)
        if value is None:
            continue
        own = lines[j].cells
        same = ({position for position, other in own.items() if cell_fold(other) == value} if same is None else
                {position for position in same if cell_fold(own.get(position)) == value})
        if not same:
            return None
    numbers = {cell.value for cell in cells.values() if cell.kind == V_NUMBER}
    if same and numbers and len(numbers) < LINK_MIN_CELLS and all(cell.kind == V_NUMBER for cell in cells.values()):
        named = set(name_words(name))
        same = {position for position in same if set(name_words(held.table.columns[position].name)) == named}
    return min(same, key=lambda position: (held.table.columns[position].col == -1, position)) if same else None


def _measures(held: CatalogTable, name: str, cells: dict[int, Cell]) -> bool:
    """Whether the table measures, in a number column of its own, what a reached number names: a column whose name holds
    every word of the reached name (sql_schema.name_words: "totalPopulation" holds "population"), whose numbers stand,
    on the lines both fill (LINK_MIN_CELLS at least), within ten times the reached ones at the median. Such a reached
    column offers the question the knowledgebase's figure beside the sheet's own: "area → population" beside a permit
    sheet's totalPopulation took "jurisdictions over 50,000 residents" from the knowledgebase (fresh dev FD-0493 and
    FD-0496, 2026-12-08). A key brings it too: a number another of the workbook's tables reached in the knowledgebase
    ("Line → Jurisdiction → population" beside a population sheet's own 2026 estimate, FD-0268). A column of another
    order ("population growth %") is no measure of it, and stays apart."""
    words = set(name_words(name))
    if not words:
        return False
    for position, column in enumerate(held.table.columns):
        if column.col == -1 or column.kind != V_NUMBER or not words <= set(name_words(column.name)):
            continue
        ratios = sorted(abs(math.log10(own / cell.value)) for j, cell in cells.items()
                        if isinstance(cell.value, float) and cell.value > 0
                        for own in (cell_number(held.lines[j].cells.get(position)),) if own is not None and own > 0)
        if len(ratios) >= LINK_MIN_CELLS and ratios[len(ratios) // 2] <= 1.0:
            return True
    return False


def place(held: CatalogTable, position: int, cells: dict[int, Cell]) -> tuple[int, set]:
    """Writes a reached column's cells at ``position``; its filled count and its distinct values."""
    for j, cell in cells.items():
        held.lines[j].cells[position] = cell
    return len(cells), {cell.value for cell in cells.values()}


def _root(holds: dict[tuple[str, int], tuple[str, int]], column: tuple[str, int]) -> tuple[str, int]:
    """The column at the end of ``column``'s chain of held values ("order_id → customer_id → customer_name" on
    order_items holds orders' "customer_id → customer_name", which holds customers' customer_name). Keys can run in a
    ring, the products of a price list a key into those of the stock, these into those of the forecast, and these into the
    price list's: such a chain has no end, and one column of the ring stands for them all, itself among them. Each was held
    to be another's, no two of them were one, and following one to its end never stopped (2026-12-29)."""
    seen = [column]
    while column in holds:
        column = holds[column]
        if column in seen:
            return min(seen[seen.index(column):])
        seen.append(column)
    return column


__all__ = ["ARROW", "Conversion", "LINK_MIN_CELLS", "Link", "Upload", "connect", "conversion_targets", "linked_columns", "links_on", "own_copy", "place", "reach"]
