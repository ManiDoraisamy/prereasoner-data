"""The knowledgebase mappings of the request's columns and the request's links, in the request's database (engine/prepared.py).

A column production routes to a place type, or types as a column of named entities, holds each of its cells' entity in
its mapping (engine/prepared.py replace_mapping: "<table>_<column>-<knowledgebase table>_<column>", listed in _mappings):
the cell, the entity's type, its key in the knowledgebase table the mapping names (a city's, a country's or an entity's
qid, a state's or an element's canonical name), its country, its type's qid, its own qid and, for a city told apart by the
row's country, that country."""
from __future__ import annotations

import re
from datetime import date

from engine.prepared import MAPPING_KNOWLEDGEBASE
from engine.tables import qident

def dated_column(catalog, tab: str, columns) -> tuple[int | None, set[str]]:
    """(position, days) of the request table ``tab``'s first column (its ``columns``, in order) the compiled workbook
    ``catalog`` reads as days, and the ISO day it reads each of its cells as (CatalogTable.days: engine/program/semantics.py
    cell_day), which a conversion joins its line's rate on (engine/program/connected.py Conversion); (None, no day) when
    it reads none. A column the request's schema calls a date only when every cell is ISO missed the days a sheet writes
    "02/07/2022", and a column of ISO days with one "TBD": every line then converted at the as-of day's rate (C1/C2,
    2026-12-14). Matched as ISO text, a date-time named no day (messy21, 2026-12-13: "how much did we make in rupees"
    summed 124,219 where its rupee lines alone hold 4.3 million)."""
    from engine.program.catalog import KIND_TABLE
    from engine.program.semantics import fold
    table = next((table for table in catalog.tables if table.kind == KIND_TABLE and table.tab == tab), None)
    if table is None:
        return None, set()
    for position, name in enumerate(columns):
        if position < len(table.columns) and fold(table.columns[position].name) == fold(name) and table.is_date_column(position):
            return position, {day for day in table.days[position] if day}
    return None, set()


class KnowledgeBridgeMixin:
    """Own the knowledgebase mappings of the request's columns and the links the own-data path reads."""

    TYPE_QID = {
        "city": "Q515", "country": "Q6256", "state": "Q35657",
        "continent": "Q5107", "element": "Q11344",
    }
    # The knowledgebase table and column whose value a world type's mapping holds as its key (world_key): a city's qid,
    # a country's, state's and element's canonical name, an entity's qid. A country's mapping holds its qid as entity_qid.
    KB_TARGETS = {"city": ("city", "qid"), "country": ("country", "name"), "state": ("u_s_state", "name"),
                  "continent": ("Continents", "name"), "element": ("Elements", "name")}

    def _mapping(self, main_table, route_column):
        """The name of ``main_table``'s ``route_column``'s mapping in the request's database, or None."""
        return self._database().mapping_of(main_table, route_column, MAPPING_KNOWLEDGEBASE)

    def _bridge_select(self, main_table, route_column, fields=("value", "world_key"), names=None):
        """The SELECT of one routed column's mapping rows: the cell and what it names, each ``fields`` column under
        its name in ``names`` when given (SQLite names a subquery's columns only by their aliases)."""
        selected = ", ".join(qident(field) + (f" AS {qident(name)}" if name else "")
                             for field, name in zip(fields, names or (None,) * len(fields)))
        return f'SELECT {selected} FROM main.{qident(self._mapping(main_table, route_column))}'

    def _bridge_rows(self, table, route_column, world_type, pairs):
        """The mapping rows for ``pairs`` [(cell or (cell, row country), key)]: (value, world_type, world_key, country,
        world_qid, entity_qid, context). A city's key is its qid; another type's key is its canonical name, whose
        country and qid its table's preparation holds (engine/prepared.py)."""
        bridge = self._prepared(table).columns.get(route_column, {})
        type_qid = self.TYPE_QID.get(world_type)
        seen = set()
        rows = []
        for cell, key in pairs:
            if not key or (cell, key) in seen:
                continue
            seen.add((cell, key))
            cell, context = cell if isinstance(cell, tuple) else (cell, "")
            if world_type == "city":
                country, entity = bridge.get("countries", {}).get(key), None
            else:
                # A canonical name's country, else the name itself; a country no row names is itself.
                named = bridge.get("names", {}).get(key)
                country = named["country"] if named else (key if world_type == "country" else None)
                entity = named["qid"] if named else None
            if entity is None and re.fullmatch(r"Q\d+", key):
                entity = key                                 # a city's or a non-geographic entity's key is its qid
            rows.append((cell, world_type, key, country, type_qid, entity, context))
        return rows

    def _persist_connected(self, table, route_column, world_type, pairs):
        """Hold the mapping rows of ``pairs`` for ``route_column`` of ``table`` in the request's database (the column's
        mapping into the knowledgebase table its type names, KB_TARGETS; an entity type's own table by its qid), stream
        the matches, and return the SELECT of the cell and its key."""
        rows = self._bridge_rows(table, route_column, world_type, pairs)
        target, column = self.KB_TARGETS.get(world_type, (str(world_type)[:63], "qid"))
        self._database().replace_mapping(table["name"], route_column, target, column, MAPPING_KNOWLEDGEBASE, rows)
        self._emit_resolutions(rows)
        return self._bridge_select(table["name"], route_column)

    @staticmethod
    def _emit_resolutions(rows):
        """Stream a bounded, best-effort cell-to-world trace."""
        try:
            from engine.trace import ctx_emit

            unsafe = str.maketrans({".": "_", "$": "_", "#": "_", "[": "_", "]": "_", "/": "_"})
            resolved = {}
            seen = set()
            for cell, _world_type, key, country, *_rest in rows:
                text = str(cell)
                if text in seen:
                    continue
                seen.add(text)
                resolved[text.translate(unsafe)[:120] or "_"] = (
                    f"{key} · {country}" if country and country != key else str(key)
                )
                if len(resolved) >= 24:
                    break
            if resolved:
                ctx_emit("resolve", resolved, merge=True)
        except Exception:  # noqa: BLE001 - trace transport must not change an answer
            pass

    @staticmethod
    def _table(norm, main_table):
        return next((table for table in norm if table["name"] == main_table), None)

    def _city_bridge_sql(self, norm, main_table, route_column):
        pairs = self._city_pairs(norm, main_table, route_column)
        if not pairs:
            return None
        return self._persist_connected(self._table(norm, main_table), route_column, "city", pairs)

    def _cell_bridge_sql(self, norm, main_table, route_column, world_type):
        """The bridge of a country, state or element column."""
        pairs = self._name_pairs(norm, main_table, route_column)
        if not pairs:
            return None
        return self._persist_connected(self._table(norm, main_table), route_column, world_type, pairs)

    def _city_bridge_disamb_sql(self, norm, main_table, route_column, country_column):
        pairs = self._city_disamb_pairs(norm, main_table, route_column, country_column)
        if not pairs:
            return None
        self._persist_connected(self._table(norm, main_table), route_column, "city", pairs)
        return self._bridge_select(main_table, route_column, ("value", "context", "entity_qid"))

    def link_request(self, as_of=None, explicit_fks=()):
        """Register this request's links (``request_links``) on its database, built when the own-data path first reads
        the request's workbook (engine/prepared.py RequestDatabase.links). ``as_of``: the day a money column of a table
        with no date column is converted on, today when the request names none."""
        day = str(as_of) if as_of else date.today().isoformat()
        self._database().link_with(lambda tables: self.request_links(tables, day, explicit_fks))

    def request_links(self, tables, as_of, explicit_fks=()):
        """What production connects for the request's ``tables`` (engine/prepared.py RequestLinks), each table named by
        its tab: every routed column (its preparation's routes) with its mapping, built here with production's own
        pairing (``_city_bridge_sql``, ``_cell_bridge_sql``); every column of named entities its preparation types,
        not routed as a place, with the mapping of its cells' matches, exact and nearest (``_nongeo_matches``); the
        single-column keys between the tables with theirs (engine/prepared.py table_links over ``ingest``'s
        relationships and the keys that join only through their mapping); and each table's money columns in its rows' currencies
        (engine/currency_intent.py), with the rates of every day its date column names and of ``as_of`` loaded on the
        request's database. Reads the knowledgebase."""
        from engine.currency_intent import is_currency_measure_column, is_currency_source_column
        from engine.dataset_semantics import is_synthetic_currency_column, synthetic_currency_column
        from engine.entities import WORLD_TABLE_TYPE
        from engine.prepared import EntityLink, MoneyLink, PlaceLink, RequestLinks, prepared_workbook, table_links

        database = self._database()
        norm, fks = self.ingest(tables, explicit_fks=explicit_fks)
        tab = {table["name"]: str(table["grid"]["name"]) for table in norm}
        routes = {}
        for table in norm:
            routes.update(self.route(table))
        places = []
        for (table_name, column), world in sorted(routes.items()):
            table = self._table(norm, table_name)
            world_type = WORLD_TABLE_TYPE.get(world)
            select = (self._city_bridge_sql(norm, table_name, column) if world_type == "city"
                      else self._cell_bridge_sql(norm, table_name, column, world_type) if world_type else None)
            mapping = self._mapping(table_name, column) if select else None
            matched = database.connection.execute(
                f'SELECT COUNT(DISTINCT "value") FROM main.{qident(mapping)}').fetchone()[0] if mapping else 0
            places.append(PlaceLink(tab[table_name], column, table["columns"].index(column), world_type, mapping or "", bool(select),
                                    len(self._cells(table, column)), matched))
        entities = []
        for table in norm:
            preparation = self._prepared(table)
            for column, held in sorted(preparation.nongeo.items()):
                placed = (table["name"], column) in routes
                bridged, matched, entity_table, has_country = False, 0, "", False
                if not placed:     # a routed column's mapping is its place's: one mapping per column
                    pairs = [(cell, qid) for cell, qid in sorted(self._nongeo_matches(table, column).items()) if qid]
                    if pairs:
                        self._persist_connected(table, column, held["label"], pairs)
                        entity_table = held["label"][:63]
                        columns = {row[1] for row in database.connection.execute(
                            f"PRAGMA knowledgebase.table_info({qident(entity_table)})").fetchall()}
                        bridged, matched, has_country = True, len(pairs), {"country", "qid"} <= columns
                entities.append(EntityLink(tab[table["name"]], column, table["columns"].index(column), str(held.get("label") or ""),
                                           entity_table, self._mapping(table["name"], column) or "", placed, bridged, matched, has_country))
        own = table_links(norm, fks, database)
        sch, _colidx, _tablemap = self.schema(norm, fks)
        rate_columns = tuple(sorted(column for column in self.words.get("exchange_rate", {}).get("columns", [])
                                    if column.startswith("rate_to_")))
        money = []
        compiled = None
        for table in norm:
            mine = [column for column in sch if column["table"] == table["name"]]
            currency = next((column["name"] for column in mine
                             if is_currency_source_column(column["name"]) and not is_synthetic_currency_column(column["name"])), None)
            measures = [column["name"] for column in mine
                        if column.get("affinity") in ("INTEGER", "REAL") and is_currency_measure_column(column["name"])]
            sheet = sheet_rates(norm, tab, own.keys, tab[table["name"]], table["columns"].index(currency)) if currency else ()
            rates = tuple(sorted(set(rate_columns) | {"rate_to_" + target.lower() for target, _pairs in sheet}))
            # a measure whose currency the conversation states (engine/dataset_semantics.py): the column it adds holds
            # the code on every line, and the measure is read in that currency
            stated = [(name, code) for name in table["columns"] if not is_synthetic_currency_column(name)
                      for code in [_stated_code(table, synthetic_currency_column(name))] if code]
            linked = bool(currency and measures and rates)
            if not (linked or (stated and rate_columns)):
                continue
            # the line's day as the own-data path reads it: the compiled workbook's, kept from its preparation
            if compiled is None:
                compiled = prepared_workbook(tables)[1].catalog
            date_index, days = dated_column(compiled, tab[table["name"]], table["columns"])
            days = days | {as_of}
            if rate_columns:
                database.load_rates(list(rate_columns), sorted(days))
            if linked:
                money.append(MoneyLink(tab[table["name"]], table["columns"].index(currency), date_index,
                                       tuple(table["columns"].index(name) for name in measures), rates, as_of, sheet))
            elif rate_columns:
                money.extend(MoneyLink(tab[table["name"]], None, date_index, (table["columns"].index(name),), rate_columns, as_of,
                                       code=code) for name, code in stated)
        return RequestLinks(own.columns, tuple(places), tuple(entities), own.keys, tuple(money))

def _stated_code(table, column: str) -> str:
    """The currency code the conversation states for a measure, from the column it adds (engine/dataset_semantics.py
    apply: ``column``, the code on every line), or "" where the table holds no such column."""
    if column not in table["columns"]:
        return ""
    index = table["columns"].index(column)
    return next((str(row[index]).strip().upper() for row in table["rows"] if index < len(row) and str(row[index] or "").strip()), "")


def sheet_rates(norm, tab, keys, money_tab: str, currency: int) -> tuple:
    """The request's own exchange rates for the money table ``money_tab`` whose currency codes stand in column
    ``currency``: each request table its currency column keys into (``keys``, engine/prepared.py KeyLink) that has a
    rate_to_<code> column (engine/currency_intent.py currency_rate_target), per target currency its codes (the key's
    cells, trimmed and upper-cased) and rates (canonical decimal text; a cell that is no number is left out). The
    first such table read for a target wins. A sheet that states its rates is read before the knowledgebase's."""
    from engine.currency_intent import currency_rate_target
    from engine.numeric import canonical_decimal, parse_decimal

    named = {tab[table["name"]]: table for table in norm if table["name"] in tab}
    out: dict[str, tuple[tuple[str, str], ...]] = {}
    for key in keys:
        other = named.get(key.other_tab)
        if key.tab != money_tab or key.position != currency or other is None:
            continue
        for position, name in enumerate(other["columns"]):
            target = currency_rate_target(name)
            if target is None or target in out:
                continue
            pairs = {}
            for row in other["rows"]:
                code = str(row[key.other_position]).strip().upper() if key.other_position < len(row) and row[key.other_position] is not None else ""
                try:
                    rate = canonical_decimal(parse_decimal(row[position])) if position < len(row) and row[position] not in (None, "") else None
                except ValueError:
                    rate = None
                if code and rate is not None:
                    pairs.setdefault(code, rate)
            if pairs:
                out[target] = tuple(sorted(pairs.items()))
    return tuple(sorted(out.items()))
