"""The SQL datatype readout of one table (POST /api/dimension). No served answer reads it.

Datatypes are SQL's (engine/kb_columns.py): a cell's base type by parser (``sql_type``: INTEGER, NUMERIC, DATE,
TIMESTAMP, BOOLEAN, TEXT); a column's SQL type is the family most of its filled cells are in, widened to hold them
all (``column_sql_type``), beside each type's share (``sql_type_shares``); a column holding TEXT that is a surrogate key is its PRIMARY KEY (``key_role``, read as serving
reads it: never on a column of numbers, dates or booleans alone); a column that can name entities
(``names_entities``) and is no key has the user-defined type of the knowledgebase table the typed column head
names for it (``KbColumns.candidates``, on stock bge-m3: the first of its tables of which half its cells are words,
by serving's own rule, engine/kb_columns.py ``join_columns``), and where its cells write several values together, the
SQL row type ``read_split`` reads.

No Postgres. Where the bundle holds no typed column head (the Gemini Embedding 2 bundle), a column's tables are those of
the type the Decisions API names and of the types under it, as serving's preparation reads them (``KbColumns.named``). Where serving also asks the Decisions
API about a cell meaning leaves unmatched (engine/knowledge_query.py ``_route_table``), this readout asks nothing: a row
type's fields are matched to a table's words by meaning alone (``KbColumns.nearest``).
"""
from __future__ import annotations

from engine.kb_columns import (check_sample, column_sql_type, join_columns, kb_columns, key_role, names_entities, read_split,
                               sql_type, sql_type_shares)

ROWS_SHOWN = 24            # the rows whose cells the readout types one by one
SHARE_DIGITS = 4


class _ByMeaning:
    """The knowledgebase readers ``read_split`` reads, by meaning alone: a field's listed tables
    (``KbColumns.listings``), a cell's nearest word (``KbColumns.nearest``), and a column's share of drawn cells
    (``check_sample``) whose nearest word of the table is their own name or stands at the table's floor. Serving's
    share (``KbColumns.shares``) also asks the Decisions API about the cells meaning leaves unmatched, so this share is
    at most serving's."""

    def __init__(self, columns):
        self.columns = columns

    def listings(self, header_cells):
        return self.columns.listings(header_cells)

    def nearest(self, cells, table):
        return self.columns.nearest(cells, table)

    def shares(self, columns):
        out = []
        for cells, table in columns:
            sample = check_sample(cells)
            out.append(len(self.columns.nearest(sample, table)) / len(sample) if sample else 0.0)
        return out


def _text(value) -> str:
    """A cell as the typing reads it (engine/knowledge_query.py ``_route_table``): its text, stripped; empty for none."""
    return "" if value is None else str(value).strip()


class DimensionModel:
    """The SQL datatype readout. One per process (engine/server.py DIM_MODEL); the typed column head and word
    vectors are the process's one KbColumns, loaded on the first table with a column that can name entities."""

    def analyze(self, table: dict, max_rows: int = ROWS_SHOWN) -> dict:
        """{"table", "columns": [{"name", "sql_type", "sql_types", "key", "knowledgebase_type", "row_type"}], "rows":
        [{"cells": [{"col", "value", "sql_type"}]}]}: each column read over all its rows, each cell of the first
        ``max_rows`` rows typed alone. An empty column's and an empty cell's sql_type is None."""
        names = [str(column) for column in table["columns"]]
        rows = list(table.get("rows") or ())
        cells = [[_text(row[at]) if at < len(row) else "" for row in rows] for at in range(len(names))]
        filled = [[cell for cell in column if cell] for column in cells]
        shares = [sql_type_shares(column) for column in filled]
        keys = [key_role(column) if share["TEXT"] else None for column, share in zip(filled, shares)]
        read = [at for at, column in enumerate(filled) if keys[at] is None and names_entities(column)]
        reader = _ByMeaning(kb_columns()) if read else None
        asked = [(names[at], filled[at]) for at in read]
        if read and not reader.columns.head:
            listed = dict(enumerate(reader.columns.named(str(table["name"]), asked)))
        else:
            listed = dict(enumerate(reader.columns.candidates(asked))) if read else {}
        # a composite column is read as the row type of its likeliest table, and a column's type is the table it joins
        # as serving's preparation joins one (join_columns), its words read by meaning alone
        splits = {i: split for i, found in listed.items() if found
                  for split in (read_split(reader, names[read[i]], filled[read[i]], found[0][0]),) if split}
        joined = join_columns(reader, [(names[at], filled[at]) for at in read], listed, splits) if read else {}
        types = {read[i]: table for i, (table, _score, _share) in joined.items()}
        row_types = {read[i]: split for i, split in splits.items()}
        columns = []
        for at, name in enumerate(names):
            split = row_types.get(at)
            columns.append({"name": name,
                            "sql_type": column_sql_type(shares[at]) if filled[at] else None,
                            "sql_types": {kind: round(share, SHARE_DIGITS) for kind, share in shares[at].items()},
                            "key": keys[at],
                            "knowledgebase_type": types.get(at),
                            "row_type": split["forms"] if split else None})
        shown = [{"cells": [{"col": names[at], "value": cells[at][i], "sql_type": sql_type(cells[at][i]) if cells[at][i] else None}
                            for at in range(len(names))]}
                 for i in range(min(len(rows), max_rows))]
        return {"table": str(table["name"]), "columns": columns, "rows": shown}


__all__ = ["DimensionModel", "ROWS_SHOWN"]
