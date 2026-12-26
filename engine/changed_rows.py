"""An API key's chat that sends the rows that changed: a request's files applied to the tables its conversation stores.

A caller that keeps a table of its own (a form's responses) asks many questions over rows that change a few at a time.
It sends the table whole once, then with each question, or ahead of one, only the rows that changed since, or nothing
(orchestrator/openai_api.py reads the request). A file is {display_name, data} for a whole table, or
{display_name, data, key} for changed rows: the table's header and one or more rows, ``key`` the column that says which
row is which. Each key value's rows take the place of the stored rows holding it, so a row edited, added or removed by
the caller ends as the caller's own table has it, and the same file applied twice leaves the table as applied once.

Records move as their own text (engine/tables.py csv_records): the table changed rows make is, byte for byte, the table
sent whole, under the same snapshot hash. A refusal stores nothing and carries the ``code`` its caller acts on: it
answers ``table_not_held`` and ``columns_differ`` by sending its tables whole. The sync route (engine/server.py
_post_conv_sync) applies them, and stores the result only over the tables it was made from.
"""
from __future__ import annotations

from engine.request_validation import RequestValidationError, display_names
from engine.tables import csv_records


def held_tables(stored: list[dict], files: list[dict]) -> list[dict]:
    """The tables a chat holds after a request that changes rows, or attaches nothing, given the ones it ``stored``: its
    ``files`` (engine/request_validation.py validate_files) applied in their order, the tables they do not name as they
    are. A file is of the table its person calls by its name (display_names): identifiers are given among the tables of
    one request, so the one a file has alone may be another table's in the chat. A table left with no row is held no
    more, as no file could have sent it."""
    tables = [{**table, "display_name": name} for table, name in zip(stored, display_names(stored))]
    if not files and not tables:
        raise RequestValidationError("no table is attached and this session holds none: send every table its question "
                                     "reads", 400, "table_required")
    at: dict[str, int] = {}
    for place, table in enumerate(tables):
        at.setdefault(table["display_name"], place)
    for file in files:
        name = file["display_name"]
        if name in at and "key" in file:
            # Its import record told how the rows lay when the table was sent whole, so it goes with them.
            data, rows = _with_changed_rows(tables[at[name]]["data"], file)
            tables[at[name]] = {"display_name": name, "data": data, "rows": rows}
        elif name in at:
            tables[at[name]] = file
        elif "key" in file:
            raise RequestValidationError(f"{name} is not held by this session: send every table whole", 409,
                                         "table_not_held")
        else:
            at[name] = len(tables)
            tables.append(file)
    return [table for table in tables if table.get("rows") != 0]


def _with_changed_rows(stored: str, file: dict) -> tuple[str, int]:
    """(the ``stored`` CSV with the changed rows of ``file``, the rows it then holds). The rows of each key value in the
    file, in the order the values first appear, take the place of the first stored row holding it, and every other
    stored row holding it goes; those of a value no stored row holds come at the end. A row that holds nothing but its
    key removes that value's rows. A blank line is no row (engine/tables.py parse_rows)."""
    name, key = file["display_name"], file["key"]
    changes = list(csv_records(file["data"]))
    header = changes[0][1] if changes else []
    if not key or key not in header:
        raise RequestValidationError(f"{name}: its changed rows have no column {key!r} to tell rows by", 400, "key_missing")
    (heading, columns), *rows = list(csv_records(stored)) or [("", [])]
    if columns != header:
        raise RequestValidationError(f"{name}: the columns are not the ones this session holds: send every table whole",
                                     409, "columns_differ")
    at = header.index(key)

    def value_of(cells):
        return cells[at] if at < len(cells) else ""

    changed: dict[str, list[str]] = {}
    for text, cells in changes[1:]:
        if not any(cell.strip() for cell in cells):
            continue
        value = value_of(cells)
        if not value.strip():
            raise RequestValidationError(f"{name}: a changed row has no {key!r} to tell it by", 400, "key_missing")
        texts = changed.setdefault(value, [])
        if any(cell for place, cell in enumerate(cells) if place != at):
            texts.append(text)
    out, placed, held = [heading], set(), sum(map(len, changed.values()))
    for text, cells in rows:
        value = value_of(cells)
        if value not in changed:
            out.append(text)
            held += any(cell.strip() for cell in cells)
        elif value not in placed:
            placed.add(value)
            out.extend(changed[value])
    for value, texts in changed.items():
        if value not in placed:
            out.extend(texts)
    return "".join(text if text.endswith("\n") else text + "\n" for text in out), held
