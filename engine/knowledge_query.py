"""KnowledgeQuery: the own-data reader (engine/tables.py TableQuery) over the workbook the request's links connect.

Every question is read by the own-data path (``TableQuery.select_query``: the Decisions path over the request's
workbook). What this layer adds is what the request's tables reach in the knowledgebase, read once per version of a
table (``prepare_table``, engine/prepared.py):

  * which knowledgebase table each column joins (``_route_table``: the typed column head, engine/kb_columns.py, or the
    Decisions API where the bundle holds no head), with its typing evidence (engine/knowledge_typing.py);
  * the entity each cell of a routed or entity column names (engine/entities.py ``_city_matches``,
    ``_name_matches``; ``_resolve_world_qids`` for any other knowledgebase table), tied to the entity its row's other
    columns name where the knowledgebase's keys hold between them (``_row_context``);
  * the knowledgebase rows those entities are, held by the request's database.

The request's links (engine/knowledge_bridges.py ``request_links``) persist each column's mapping and register the
place, entity, key and money links the own-data path's connected workbook reads (engine/program/connected.py): a
city's country and population, an entity's facts, an amount in another currency at the European Central Bank's
rate of its row's day. No question is answered here by any other route.
"""
from __future__ import annotations
import re
from datetime import date

from engine.entities import EntityQuery, TYPE_TO_FRIENDLY, WORLD_TABLE_TYPE
from engine.dataset_semantics import is_synthetic_currency_column
from engine.prepared import current_database, decimal_cursor, preparations, read_labels, stored_value
from engine.tables import TableQuery, qident
from engine.knowledge_bridges import KnowledgeBridgeMixin
from engine.knowledge_typing import KnowledgeTypingMixin
from engine.knowledge_tables import KnowledgeTableQuery, load_word_tables
from engine.calculations import calculation_clarify, unserved
from engine.sql_schema import SchemaGraph
from engine.query_contract import UNREADABLE_MEASURE_MODEL, figured_cells, unreadable_measure_violation, unreadable_operand
from engine import request_timing

_QID = re.compile(r"Q[0-9]+")          # a knowledgebase entity's key, as its item-valued columns store it


def _row_type(split):
    """A composite column's typing evidence: the share of its distinct cells a row type reads (``composite``) and each
    form with its fields' types (``row_type``), or nothing for a column of one value a cell."""
    if not split:
        return {}
    return {"composite": split["share"],
            "row_type": [{"form": form["form"], "cells": form["cells"], "fields": form["fields"]} for form in split["forms"]]}


# The order a non-geo entity lookup breaks a tie in: the name's primary entity, then the lowest numeric QID.
_ENTITY_TIE_BREAK = "is_primary IS TRUE DESC, length(qid), qid"
_AGGREGATE_WORDS = {"SUM": "total", "AVG": "average", "MIN": "minimum", "MAX": "maximum", "COUNT": "count"}
DECOMPOSITION_MODEL = "engine - typed AST decomposition requested"
# The keys of the own-data answer (engine/tables.py TableQuery.serve) a served answer carries.
_ANSWER_KEYS = ("calculations", "currency", "views", "deterministic", "read_as", "unit", "coverage", "selection", "check",
                "clarify", "reason", "dropped", "retry", "unmatched")


def empty_answer(res, question):
    """``res``, or, where it is an aggregate over no row, the engine's word that no row matches its reading: every output
    an aggregate (the typed evidence the planner publishes, never the SQL text) and every cell of its one row empty.
    SQL returns one all-NULL row for SUM/AVG/MIN/MAX over an empty relation, which rendered as a blank answer: "total
    budget in Africa" over a sheet with no African row (2026-09-08). The engine says so at once, naming the aggregate in
    the person's words ("no rows matched, so there is nothing to SUM" was the whole answer, 2026-10-04), its own answer
    rather than a retry's. An unmet calculation that empties the total is said before this (``KnowledgeQuery.serve``).
    COUNT yields 0, never NULL, and stays a real answer; a plain SELECT is untouched."""
    if not isinstance(res, dict) or res.get("clarify") or res.get("error"):
        return res
    rows = (res.get("result") or {}).get("rows")
    if not rows or len(rows) != 1 or any(cell not in (None, "") for cell in rows[0]):
        return res
    outputs = [out for branch in ((res.get("computation") or {}).get("branches") or ())
               for out in (branch.get("outputs") or ())]
    if not outputs or not all(out.get("aggregate_functions") for out in outputs):
        return res
    named = " or ".join(dict.fromkeys(
        _AGGREGATE_WORDS.get(str(fn).upper(), "result")
        for fn in sorted({str(fn) for out in outputs for fn in out["aggregate_functions"]})))
    return {"question": question, "as_of": res.get("as_of"), "clarify": True,
            "result": None, "error": None, "original_sql": res.get("sql"),
            "reason": (f"No rows in your data match this question, so there is no {named} to report. "
                       "Did you mean a different name, place or date?"),
            "model": "engine - clarify (the query matched no rows)"}


class KnowledgeQuery(TableQuery, KnowledgeBridgeMixin, KnowledgeTypingMixin, EntityQuery, KnowledgeTableQuery):
    """The own-data reader with what the request's tables reach in the knowledgebase: their preparations, their
    mappings and the links the reader's connected workbook reads."""

    def __init__(self):
        self.words = load_word_tables()           # the world word tables' metadata (key, columns, links)

    def route(self, table):
        """The table's routes, from its preparation (engine/prepared.py), and its typing evidence."""
        preparation = self._prepared(table)
        self._emit_typing(preparation.typing)
        return dict(preparation.routes)

    def _prepared(self, table):
        """The preparation of ``table`` (engine/prepared.py), its knowledgebase rows held by the request's database.
        A preparation computed in a conversation is kept for it."""
        database = current_database()
        if database is not None:
            held = database.prepared_for(table)
            if held is not None:
                return held
        from engine.deterministic.context import current_analysis_context
        context = current_analysis_context()
        preparation = preparations().get(self, table, context.conversation_id if context else None)
        if database is not None:
            database.add_preparation(preparation, table)
        return preparation

    def prepare_table(self, table):
        """What ``table`` needs from the knowledgebase, read once per version of the table (engine/prepared.py):

        * which knowledgebase table each column joins and the evidence (``_route_table``, engine/kb_columns.py);
        * every candidate entity of each distinct cell of a routed place column (``_city_matches``,
          ``_name_matches``), with each city's country and each canonical name's country and qid (``_bridge_rows``);
        * for a column joining a non-place table, the entity each of its cells names (``_resolve_world_qids``);
        * the knowledgebase rows those entities are, and their labels.

        A composite column (engine/kb_columns.py ``read_split``) is an SQL row type. A cell is the entity its head field
        names, among those whose knowledgebase row names the entities its other fields name (``_references``, ``_keyed``:
        the knowledgebase's item-valued columns are its keys; 'Plymouth, Massachusetts' is the Plymouth whose row names
        Massachusetts). A cell whose head names no entity of the column's table joins it through a field of that table
        ('Adair County, Kentucky' joins the state table as Kentucky) and is itself no entity of it: each composite
        column keeps its cells' own entities apart (``identity``). A city column's cells are tied the same way to the
        entity another column of their row names, where the knowledgebase's keys hold between the two columns
        (``_row_context``), and so are a column's entities of any other type (a party beside its country). Matches are kept under the whole cell, as every reader of a preparation looks a cell up.
        Reads PostgreSQL and the knowledgebase's word vectors."""
        from engine.entities import city_of
        routes, typing, entity_tables, splits = self._route_table(table)
        qualified = self._qualifiers(splits)
        columns, reached_cities, labels = {}, set(), set()
        order = sorted(routes.items(), key=lambda item: (WORLD_TABLE_TYPE.get(item[1]) == "city", item[0]))
        for (_name, column), world in order:
            world_type = WORLD_TABLE_TYPE.get(world)
            cells = self._cells(table, column)
            if not world_type or not cells:
                continue
            split = splits.get(column) or {}
            heads = split.get("heads", {})
            head = (lambda cell, heads=heads: heads.get(cell.strip(), cell.strip()))
            required = qualified.get(column, {})
            if world_type == "city":
                found, _named = self._city_matches(sorted({head(cell) for cell in cells}))
                references = self._references("city", {c[0] for candidates in found.values() for c in candidates})
                matches = {}
                for cell in cells:
                    candidates = found.get(head(cell), [])
                    need = required.get(cell.strip())
                    if need:
                        kept = set(self._keyed([c[0] for c in candidates], need, references))
                        candidates = [c for c in candidates if c[0] in kept]
                    if candidates:
                        matches[cell] = candidates
                held = {"type": "city", "cells": matches}
                context = self._row_context(table, column, matches, references, columns)
                if context:
                    held["context"] = {key: context[key] for key in ("column", "share", "pairs")}
                    for cell, qid in context["picks"].items():
                        matches[cell] = [c for c in matches[cell] if c[0] == qid]
                    for cell in context["refuted"]:
                        matches.pop(cell, None)
                if split:
                    held["identity"] = {cell: (city_of(matches[cell]) if matches.get(cell) else None) for cell in cells}
                qids = sorted({candidate[0] for found_ in matches.values() for candidate in found_})
                held["countries"] = self._city_countries(qids)
                columns[column] = held
                reached_cities.update(qids)
            else:
                fields = {cell: [value for kind, value in quals if kind == world_type]
                          for cell, quals in split.get("qualifiers", {}).items()}
                own = self._name_matches(sorted({head(cell) for cell in cells}), world_type)
                through = self._name_matches(sorted({value for values in fields.values() for value in values}), world_type)
                matches, identity = {}, {}
                for cell in cells:
                    name = own.get(head(cell))
                    joined = name or next((through[value] for value in fields.get(cell.strip(), ()) if value in through), None)
                    if joined:
                        matches[cell] = joined
                    identity[cell] = name
                keys = sorted({matches.get(cell) or cell for cell in cells})
                columns[column] = {"type": world_type, "cells": matches, "names": self._canonical_names(world_type, keys),
                                   **({"identity": identity} if split else {})}
        nongeo, reached = {}, {}
        for col, label in sorted(entity_tables.items()):
            type_qid = self._type_qid(label)
            if not type_qid:
                continue
            split = splits.get(col) or {}
            heads = split.get("heads", {})
            cells = self._cells(table, col)
            found = self._world_candidates(sorted({heads.get(cell.strip(), cell.strip()) for cell in cells}), label)
            references = self._references(label[:63], {qid for qids in found.values() for qid in qids})
            candidates = {}
            for cell in cells:
                options = found.get(heads.get(cell.strip(), cell.strip()), [])
                need = qualified.get(col, {}).get(cell.strip())
                if need:
                    options = self._keyed(options, need, references)
                if options:
                    candidates[cell] = [[qid] for qid in options]
            context = self._row_context(table, col, candidates, references, columns, pick=lambda options: options[0][0])
            picks, refuted = (context["picks"], set(context["refuted"])) if context else ({}, set())
            matches = {cell: picks.get(cell) or (candidates[cell][0][0] if cell in candidates and cell not in refuted else None)
                       for cell in cells}
            nongeo[col] = {"label": label, "qid": type_qid, "matches": matches,
                           **({"context": {key: context[key] for key in ("column", "share", "pairs")}} if context else {})}
            entities = sorted({qid for qid in matches.values() if qid})
            labels.update(entities)
            block = self._reached_rows(label[:63], entities)
            if block:
                reached[label[:63]] = block
        for table_name in ("city", "Cities"):
            block = self._reached_rows(table_name, sorted(reached_cities))
            if block:
                reached[table_name] = block
        labels.update(reached_cities)
        return {"routes": [[name, column, world] for (name, column), world in sorted(routes.items())],
                "typing": typing, "columns": columns, "nongeo": nongeo,
                "reached": reached, "labels": read_labels(sorted(labels))}

    def _references(self, table, qids):
        """{qid: the entities its row of knowledgebase.<table> names}: every value of the row that is an entity's qid,
        the row's own aside. The knowledgebase stores each item-valued property of an entity as the related entity's qid
        (db/sync/sync_entity.py, db/sync/build_qid_world.py): its keys are known from its rows, no column is named here.
        Read at preparation."""
        if not qids:
            return {}
        cursor = self._rconn().cursor()
        cursor.execute("SELECT to_regclass(%s)", (f'knowledgebase.{qident(table)}',))
        if cursor.fetchone()[0] is None:
            return {}
        cursor.execute(f"SELECT * FROM knowledgebase.{qident(table)} WHERE qid = ANY(%s)", (sorted(qids),))  # nosec B608: a quoted table name
        names = [description[0] for description in cursor.description]
        out = {}
        for row in cursor.fetchall():
            record = dict(zip(names, row))
            out[str(record["qid"])] = {str(value) for name, value in record.items()
                                       if name != "qid" and value is not None and _QID.fullmatch(str(value))}
        return out

    def _qualifiers(self, splits):
        """{column: {cell: {(kind, qid), ...}}}: the entities each composite cell's other fields name, each field read in the
        knowledgebase type its column's split named for it (engine/kb_columns.py ``read_split``): a country or state by
        its canonical name's qid, a city by ``city_of``, any other type by its word's entity."""
        from engine.entities import city_of
        wanted = {}
        for split in splits.values():
            for quals in split.get("qualifiers", {}).values():
                for kind, value in quals:
                    wanted.setdefault(kind, set()).add(value)
        resolved = {}
        for kind, values in sorted(wanted.items()):
            values = sorted(values)
            if kind in ("country", "state"):
                names = self._name_matches(values, kind)
                rows = self._canonical_names(kind, sorted(set(names.values())))
                resolved.update({(kind, value): rows.get(name, {}).get("qid") for value, name in names.items()})
            elif kind == "city":
                found, _named = self._city_matches(values)
                resolved.update({(kind, value): city_of(candidates) for value, candidates in found.items() if candidates})
            else:
                resolved.update({(kind, value): qid for value, qid in self._resolve_world_qids(values, kind).items()})
        return {column: {cell: {(kind, resolved[(kind, value)]) for kind, value in quals if resolved.get((kind, value))}
                         for cell, quals in split.get("qualifiers", {}).items()}
                for column, split in splits.items()}

    def _keyed(self, candidates, need, references):
        """Of ``candidates`` (qids, in order), those whose knowledgebase row names every entity ``need`` asks for
        ({(kind, qid)}: a composite cell's other fields); else those whose row names no entity of a kind ``need`` asks
        for, which the knowledgebase's keys neither confirm nor refute (a city whose region is not yet held); never one
        whose row names another entity of that kind. Read at preparation."""
        confirmed = [qid for qid in candidates if all(other in references.get(qid, set()) for _kind, other in need)]
        if confirmed:
            return confirmed
        kinds = {kind for kind, _other in need}
        return [qid for qid in candidates if not any(references.get(qid, set()) & self._kind_qids(kind) for kind in kinds)]

    def _kind_qids(self, kind):
        """The qids of every entity of knowledgebase type ``kind`` (its words), kept for the instance."""
        held = self.__dict__.setdefault("_kinds", {})
        if kind not in held:
            held[kind] = {row[0] for row in self._kb_rows(
                'SELECT DISTINCT qid FROM knowledgebase."words" WHERE type = %s AND qid IS NOT NULL', (kind,))}
        return held[kind]

    def _row_context(self, table, column, matches, references, places, pick=None):
        """The columns of ``table`` whose cells name, row by row, an entity the knowledgebase's row of the entity each
        ``column`` cell names also names (a city's country or region, a party's country): keys between the columns.
        ``matches``: {cell: its candidates, each [qid, ...]}; ``pick``: the choice among candidates (a city's
        ``city_of``, else the first). A routed country or state column is a key when, over the rows whose own cell
        names an entity, CELL_SHARE or more have a candidate whose row names it (SPLIT_LEAST such rows at least), and
        so do CELL_SHARE of those whose cell has a single candidate, where SPLIT_LEAST rows have one.

        Every key narrows a cell's candidates in its row: each keeps those ``_keyed`` keeps for the row's entity
        (confirmed, else neither confirmed nor refuted), the finest first, and ``pick`` chooses among those left. The
        join pins each (cell, its row's cell in the finest key) to the pick in most of that pair's rows; the finest key
        is the one naming the most entities, as a column of states names at least as many as the column of the
        countries they lie in ('Springfield' beside 'Massachusetts' and 'United States', SemTab table G04AXW0O, is
        narrowed by both and pinned on the state: the country alone, which agrees on every row, kept Springfield,
        Missouri). Each cell takes its pick in the most of its rows, and a cell with candidates that no row leaves one
        is ``refuted``. {"column": the finest key, "share": its agreement, "pairs": [[cell, its cell, qid], ...],
        "picks": {cell: qid}, "refuted": [cell, ...]}, or None. Read at preparation."""
        from collections import Counter

        from engine.entities import city_of
        from engine.kb_columns import CELL_SHARE, SPLIT_LEAST
        pick = pick or city_of
        at = table["columns"].index(column)
        keys = []
        for other, held in sorted(places.items()):
            if held.get("type") not in ("country", "state") or other == column:
                continue
            index = table["columns"].index(other)

            def entity(cell, held=held):
                name = held["cells"].get(cell)
                return (held["names"].get(name) or {}).get("qid") if name else None
            rows = [(str(row[at]), str(row[index])) for row in table["rows"]
                    if at < len(row) and index < len(row) and row[at] not in (None, "") and row[index] not in (None, "")]
            checked = agreed = single = single_agreed = 0
            for cell, ctx in rows:
                qid, candidates = entity(ctx), matches.get(cell) or []
                if not qid or not candidates:
                    continue
                checked += 1
                agreed += any(qid in references.get(c[0], set()) for c in candidates)
                if len(candidates) == 1:
                    single += 1
                    single_agreed += qid in references.get(candidates[0][0], set())
            if checked < SPLIT_LEAST or agreed / checked < CELL_SHARE:
                continue
            if single >= SPLIT_LEAST and single_agreed / single < CELL_SHARE:
                continue
            named = len({entity(ctx) for _cell, ctx in rows} - {None})
            keys.append(((named, agreed / checked, -index), other, index, entity, held["type"]))
        if not keys:
            return None
        keys.sort(key=lambda key: key[0], reverse=True)
        (_named, share, _index), other, pinned = keys[0][0], keys[0][1], keys[0][2]

        def cell_of(row, index):
            return str(row[index]) if index < len(row) and row[index] not in (None, "") else None
        narrowed, votes, pair_votes, held = {}, {}, {}, set()
        for row in table["rows"]:
            cell, ctx = cell_of(row, at), cell_of(row, pinned)
            candidates = (matches.get(cell) or []) if cell is not None else []
            if ctx is None or not candidates:
                continue
            held.add(cell)
            context = tuple(cell_of(row, index) for _score, _other, index, _entity, _kind in keys)
            if (cell, context) not in narrowed:
                options = candidates
                for (_score, _other, _index, entity, kind), value in zip(keys, context):
                    qid = entity(value) if value is not None else None
                    if qid:
                        kept = set(self._keyed([c[0] for c in options], {(kind, qid)}, references))
                        options = [c for c in options if c[0] in kept]
                narrowed[(cell, context)] = pick(options) if options else None
            chosen = narrowed[(cell, context)]
            if chosen:
                votes.setdefault(cell, Counter())[chosen] += 1
                pair_votes.setdefault((cell, ctx), Counter())[chosen] += 1
        picks = {cell: min(counted, key=lambda qid: (-counted[qid], qid)) for cell, counted in votes.items()}
        pairs = {pair: min(counted, key=lambda qid: (-counted[qid], qid)) for pair, counted in pair_votes.items()}
        refuted = sorted(held - set(picks))
        return {"column": other, "share": round(share, 4), "refuted": refuted,
                "pairs": [[cell, ctx, qid] for (cell, ctx), qid in sorted(pairs.items())], "picks": picks}

    def _route_table(self, table):
        """Which knowledgebase table each column of ``table`` joins (engine/kb_columns.py): (the place routes,
        {(table, column): world table}; the typing evidence, a record a column; the non-place joins, {column: the
        knowledgebase type}; each composite column's row type, {column: ``read_split``}). Read at preparation.

        A column of three or more cells that is no surrogate key (engine/kb_columns.py ``key_role``) and whose distinct
        cells are CELL_SHARE or more TEXT (``names_entities``) is typed by the Decisions API where the bundle holds no
        typed column head (``KbColumns.named``: every such column of the table in one closed question among every type
        with a table and none, its typing record named by "decisions", its score the API's probability of the table's
        type), and is listed the table of the type the API names, then those of the types under it
        (``KbColumns.listed``); else it is read by the typed column head, which lists the tables
        it may join, the likeliest first (``KbColumns.candidates``): the table of the most specific fired type that has
        one; then the tables of the types under a fired type, by their own sigmoid but whatever it is; then those of
        the other fired types. A column it lists no table for but leans to (``KbColumns.leans``) is asked of the
        Decisions API, the head's fallback (``decide_types``, every column so asked in one call), and is listed the
        table of the type the API names, and those of the types under it, when the head leans to that type; its
        typing record is named by "decisions".
        A column the head neither lists nor leans on joins nothing, and no model is asked. A composite
        column it lists a table for is read as an SQL row type by the first (``read_split``); one it lists none for is
        not split, its fields qualifying no entity (a hospital report's 66 columns were split for the 7 a table names,
        2026-12-02). The column joins the first listed table of which CELL_SHARE of its distinct cells have a word
        (engine/kb_columns.py ``shares``): a composite cell by its field of that table where it has one, else by its
        head field. A table under a fired type is so joined on its cells alone, the head's check being the fired type
        over it: a misspelled or headerless column of cities fires administrative territorial entity and scores city
        near zero, and trying such a table only at its own sigmoid's half lost SemTab's served cells 351,554 -> 347,932
        right (spider/results/RESULTS.md, 2026-12-05), while a column of counties is joined to cities the same way. A
        synthesized measure-currency column holds an ISO code the engine wrote, never an entity."""
        from engine.kb_columns import (CELL_SHARE, decide_types, join_columns, kb_columns, key_role, named_type, names_entities,
                                       read_split, sql_type_shares)
        columns, typing, keys = [], [], []
        for ci, col in enumerate(table["columns"]):
            if is_synthetic_currency_column(col):
                continue
            cells = [str(rw[ci]).strip() for rw in table["rows"] if ci < len(rw) and rw[ci] not in (None, "")]
            cells = [cell for cell in cells if cell]
            if len(cells) < 3 or sql_type_shares(cells)["TEXT"] == 0:
                continue
            if key_role(cells):
                keys.append(col)
            elif names_entities(cells):
                columns.append((col, cells))
        reader = kb_columns()
        by_api = set()
        if not reader.head:
            with request_timing.span("kb_type_decisions"):
                named = reader.named(table["name"], columns) if columns else []
            by_api = {i for i, found in enumerate(named) if found}
        else:
            with request_timing.span("typing"):
                named = reader.candidates(columns)
                unlisted = [i for i, found in enumerate(named) if not found]
                leaning = {i: lean for i, lean in zip(unlisted, reader.leans([columns[i] for i in unlisted]) if unlisted else ())
                           if lean}
            if leaning:
                with request_timing.span("kb_type_decisions"):
                    answered = decide_types(table["name"], [columns[i] for i in sorted(leaning)], sorted(reader.table_of))
                agreed = [(i, kind) for i, kind in zip(sorted(leaning), map(named_type, answered)) if kind in leaning[i]]
                with request_timing.span("typing"):
                    sigmoids = reader.scores([columns[i] for i, _kind in agreed])
                for (i, kind), row in zip(agreed, sigmoids):
                    named[i] = reader.listed(kind, row)
                    by_api.add(i)
        decided = {i: found for i, found in enumerate(named) if found}
        splits = {}
        with request_timing.span("typing"):
            for i in sorted(decided):
                col, cells = columns[i]
                split = read_split(reader, col, cells, decided[i][0][0])
                if split:
                    splits[col] = split
        routes, entity_tables = {}, {}
        with request_timing.span("membership"):
            fields = {i: splits[columns[i][0]] for i in decided if columns[i][0] in splits}
            for i, (found, score, share) in sorted(join_columns(reader, columns, decided, fields).items()):
                col, _cells = columns[i]
                split = splits.get(col) or {}
                joined = share >= CELL_SHARE
                friendly = TYPE_TO_FRIENDLY.get(found)
                if joined and friendly is not None:
                    if friendly in self.words:
                        routes[(table["name"], col)] = friendly
                elif joined:
                    entity_tables[col] = found
                typing.append({"table": table["name"], "column": col, "kind": "knowledgebase_table",
                               "named_by": "decisions" if i in by_api else "head",
                               "table_named": found, "score": None if score is None else round(score, 4),
                               "cell_share": round(share, 4), "joined": joined,
                               "grounded_to": friendly if joined and friendly else found if joined else None,
                               **_row_type(split)})
            for col in keys:
                typing.append({"table": table["name"], "column": col, "kind": "knowledgebase_table", "named_by": None,
                               "table_named": None, "score": None, "cell_share": 0.0, "joined": False,
                               "grounded_to": None, "key": "PRIMARY KEY"})
        return routes, typing, entity_tables, splits

    def _type_qid(self, label):
        """The Wikidata qid of a knowledgebase type, by its label (knowledgebase."types")."""
        rows = self._kb_rows('SELECT qid FROM knowledgebase."types" WHERE label=%s LIMIT 1', (label,))
        return rows[0][0] if rows else None

    def _city_countries(self, qids):
        """Each city's country name: its first name row's that has one. Read at preparation."""
        countries = {}
        if qids:
            cursor = self._rconn().cursor()
            cursor.execute('SELECT qid, canon_country FROM knowledgebase."words" '
                           "WHERE type='city' AND qid = ANY(%s) ORDER BY qid, id", (qids,))
            for qid, country in cursor.fetchall():
                if country and not countries.get(qid):
                    countries[qid] = country
        return countries

    def _canonical_names(self, world_type, keys):
        """Each key's country and qid, as a bridge row holds them (``_bridge_rows``): the country of the key's
        canonical name, else the name itself, and for a country no row names the key itself; the qid the name
        names, the lowest of its qids (so an aggregate cannot fan out by the name's altLabels). Read at
        preparation."""
        cursor = self._rconn().cursor()
        countries, qids = {}, {}
        if keys:
            cursor.execute('SELECT canonical, canon_country FROM knowledgebase."words" '
                           "WHERE type=%s AND canonical = ANY(%s) ORDER BY canonical, id", (world_type, keys))
            for canonical, country in cursor.fetchall():
                if canonical not in countries or (country and countries[canonical] == canonical):
                    countries[canonical] = country or canonical
            cursor.execute('SELECT DISTINCT ON (lower(canonical)) lower(canonical), qid '
                           'FROM knowledgebase."words" WHERE type=%s AND lower(canonical) = ANY(%s) '
                           'AND qid IS NOT NULL ORDER BY lower(canonical), qid',
                           (world_type, [key.lower() for key in keys]))
            qids = dict(cursor.fetchall())
        return {key: {"country": countries.get(key, key if world_type == "country" else None),
                      "qid": qids.get(key.lower())} for key in keys}

    def _reached_rows(self, table, qids):
        """{"columns", "rows"} of the knowledgebase table's rows with ``qids``. Read at preparation."""
        if not qids:
            return None
        cursor = decimal_cursor(self._rconn())
        cursor.execute("SELECT to_regclass(%s)", (f'knowledgebase.{qident(table)}',))
        if cursor.fetchone()[0] is None:
            return None
        cursor.execute(f"SELECT * FROM knowledgebase.{qident(table)} WHERE qid = ANY(%s) ORDER BY qid", (qids,))
        return {"columns": [description[0] for description in cursor.description],
                "rows": [[stored_value(value) for value in row] for row in cursor.fetchall()]}

    def _world_candidates(self, values, label):
        """value -> every entity of type ``label`` the value's word names, in the order a name two entities share picks
        among them (``_resolve_world_qids``): {value: [qid, ...]}, empty for a value with no word. Read at preparation."""
        from engine.kb_columns import kb_columns
        reader = kb_columns()
        matched = reader.match(list(values), label)
        out = {value: [] for value in values}
        surfaces = sorted({surface for surface, _sim in matched.values()})
        if not surfaces:
            return out
        cursor = self._rconn().cursor()
        cursor.execute(f'SELECT surface, qid FROM knowledgebase."words" WHERE type=%s '  # nosec B608: a constant order
                       f'AND norm = ANY(%s) AND surface = ANY(%s) AND qid IS NOT NULL '
                       f'ORDER BY surface, canonical = surface DESC, {_ENTITY_TIE_BREAK}',
                       (label, reader.norms(label, surfaces), surfaces))
        candidates = {}
        for surface, qid in cursor.fetchall():
            if qid not in candidates.setdefault(surface, []):
                candidates[surface].append(qid)
        for value, (surface, _sim) in matched.items():
            if value in out:
                out[value] = list(candidates.get(surface, []))
        return out

    def _resolve_world_qids(self, values, label, required=None):
        """value -> the world qid of type ``label`` (None when none): the entity of the value's word of that type
        (engine/kb_columns.py ``match``: its nearest by meaning, else the Decisions API's choice among its nearest),
        so a name in another language, script or spelling names it. knowledgebase.words.type stores the exact
        Wikidata label ('academic journal'). The word is read back by its own surface; a name two entities share
        picks one the same way every time: the entity whose own name it is (its canonical name), then the primary
        entity of the name, then the lowest numeric QID (2026-10-02: 87 hospital names named two QIDs, and either could
        be served). ``required`` ({value: {(kind, qid), ...}}): a value whose other fields name entities takes the first
        of its word's entities ``_keyed`` keeps. Every distinct value at once, at preparation."""
        found = self._world_candidates(values, label)
        required = {value: need for value, need in (required or {}).items() if need}
        references = self._references(label[:63], {qid for value in required for qid in found.get(value, ())}) if required else {}
        out = {}
        for value in values:
            options = found.get(value, [])
            if value in required:
                options = self._keyed(options, required[value], references)
            out[value] = options[0] if options else None
        return out

    def _nongeo_matches(self, table, column):
        """{cell: qid or None} for a column joining a non-place knowledgebase table, as its preparation resolved
        every distinct cell (``_resolve_world_qids``); the knowledgebase rows they reach join the request's
        database."""
        preparation = self._prepared(table)
        found = preparation.nongeo[column]
        return dict(found["matches"])

    @staticmethod
    def _compiled_column(norm, name):
        """Whether the sheet compiler names a column of the request's workbook ``name`` (engine/prepared.py
        prepared_workbook: compiled once per content). True where the workbook cannot be compiled: the planner's own
        names are then all there is."""
        from engine.prepared import prepared_workbook
        from engine.program.semantics import fold
        try:
            _key, prepared = prepared_workbook(norm)
        except Exception as error:                       # noqa: BLE001 - the planner's names stand
            print(f"workbook not compiled for a column's name: {type(error).__name__}", flush=True)
            return True
        return any(fold(column.name) == fold(name) for table in prepared.catalog.tables for column in table.columns)

    @staticmethod
    def _compiled_numbers(norm, name):
        """Whether every column of the request's workbook the sheet compiler names ``name`` is a column of numbers, its
        cells that are no number set apart by kind (engine/sheet/compiler.py _type_column). False where it names none,
        or the workbook cannot be compiled."""
        from engine.prepared import prepared_workbook
        from engine.program.semantics import fold
        from engine.sheet.names import V_NUMBER
        try:
            _key, prepared = prepared_workbook(norm)
        except Exception as error:                       # noqa: BLE001 - the refusal stands
            print(f"workbook not compiled for a column's type: {type(error).__name__}", flush=True)
            return False
        kinds = [column.kind for table in prepared.catalog.tables for column in table.columns if fold(column.name) == fold(name)]
        return bool(kinds) and all(kind == V_NUMBER for kind in kinds)

    @classmethod
    def _measure_refusal(cls, norm, question, graph):
        """The refusal of a total or average whose named column holds cells that are no number
        (query_contract.unreadable_measure_violation), or None where it is not made."""
        unreadable = unreadable_measure_violation(question, graph)
        if not unreadable:
            return None
        operand = unreadable_operand(question, graph)[0]
        if not cls._compiled_column(norm, operand):
            # The name is the sheet's title, which the request's first line holds over its real header: no column,
            # and the cells under it are the sheet's labels. "Which state had the highest monthly average number of
            # total TANF recipient families" was refused naming the 59 states under "TANF: Total Number of Families"
            # as values that are no numbers (fresh dev as served, 2026-11-28).
            return None
        if not figured_cells(graph, operand) and cls._compiled_numbers(norm, operand):
            # The reader reads the sheet compiler's column, a column of numbers whose cells that say a value is withheld
            # or missing ("(D)", "Suppressed", "N/A", "-": no digit) stand apart from its numbers: a total of the numbers
            # leaves no amount out. A cell that holds a figure ("118 (accounting says 11800)") still refuses. Government sheets hold such cells by the
            # thousand (fresh dev's 172 workbooks: 37,047 in their columns of numbers), and the never-read set's read
            # of 2026-12-10 asked 23 of 1,774 questions back with this refusal (which cells, its wall does not say).
            return None
        return unreadable

    def serve(self, tables, question, as_of=None, explicit_fks=(), dataset_semantics=()):
        """The answer to ``question`` over the request's ``tables``: the own-data path's (engine/tables.py
        TableQuery.serve), over the workbook the request's links connect (``link_request``), with its mark. A total or
        average of a column the question names whose cells are not all numbers is refused naming the cells
        (``_measure_refusal``); a question longer than one query asks for its decomposition; a calculation the reading
        did not realize says why (engine/calculations calculation_clarify); an aggregate over no row says no row
        matches (``empty_answer``). An answer that reads amounts converted at the
        knowledgebase's exchange rates says when that table is past its declared cadence (``_table_freshness``)."""
        as_of = as_of or date.today().isoformat()
        norm, fks = self.ingest(tables, explicit_fks=explicit_fks)
        sch, _, _ = self.schema(norm, fks)
        unreadable = self._measure_refusal(norm, question, SchemaGraph.from_planner(sch, fks))
        if unreadable:
            return {"question": question, "as_of": as_of, "clarify": True, "reason": unreadable,
                    "result": None, "error": None, "model": UNREADABLE_MEASURE_MODEL}
        own = TableQuery.serve(self, tables, question, explicit_fks=explicit_fks)
        if own.get("decomposition_required"):
            return {"question": question, "as_of": as_of, "clarify": True,
                    "decomposition_required": own["decomposition_required"], "model": DECOMPOSITION_MODEL}
        res = {"question": question, "as_of": as_of, "sql": own.get("sql"), "result": own.get("result"),
               "error": own.get("error"), "provenance": None, "warnings": [],
               "planner": {"ast": own.get("ast"), "candidate_count": own.get("candidate_count"),
                           "evidence": own.get("evidence", []), "features": own.get("features", {}),
                           "selection": own.get("selection")},
               "computation": own.get("computation"), "model": own.get("model"),
               "dataset_semantics": list(dataset_semantics or ())}
        res.update({key: own[key] for key in _ANSWER_KEYS if own.get(key) is not None})
        if res.get("clarify") or res.get("error"):
            return res
        calculations = tuple(res.get("calculations") or ())
        if calculations and any(unserved(row) for row in calculations):
            return calculation_clarify(question, res, calculations)
        if (res.get("currency") or {}).get("realization") == "converted":
            database = self._database()
            res["warnings"] = self._table_freshness(database.connection, "exchange_rate", as_of)
        return empty_answer(res, question)
