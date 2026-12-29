"""Which knowledgebase table a request table's column holds, and which knowledgebase word each of its cells is: by
meaning, through the deployment's text vectors (engine/program/stock.py: Gemini Embedding 2, or stock bge-m3), never
by a key or a word list.

A column joins knowledgebase table T when both of two checks pass:

1. The column's type. Where the bundle holds no typed column head (the Gemini Embedding 2 bundle: no model of the
   engine's own), the Decisions API names every column's type among every type with a table (kb_words/words.json
   ``types``) and none (``KbColumns.named``, ``decide_types``), and the column is listed that type's table, then the
   tables of the types under it (``KbColumns.listed``; the order is the knowledgebase's own, kb_words/words.json
   ``under``), the likelier by the API first: for a table under the named type the check is the named type over it,
   as the head's is. A State column of 'VIC' or 'Bayern' is named an administrative territorial entity, whose table
   holds no state; U.S. state, whose table holds eight countries' states, lies under it (2026-12-22). Where it
   holds the head (the bge-m3 bundle), named dimensions: the typed column head, one sigmoid per user-defined type of the knowledgebase (54: city, country,
   U.S. state, human, politician, business, sports team ...; engine/data/kb_table_head.npz, its types, thresholds,
   order and tables in kb_table_head.json; training/kb_tables), reads the column's header and a sample of its cells as
   one text (``typing_text``: a composite cell by its head field) and fires every type at or over its threshold, one
   half at least (engine/type_order.py ``fires_at``: a sigmoid under one half fires nothing, whatever the fit's cut). The
   column's type is the most specific fired type (``most_specific``: politician, not human). The tables it may join are
   listed the likeliest first (``KbColumns.candidates``): that of the most specific fired type that has one, then those
   of the types under a fired type, whatever their own sigmoid, then those of the other fired types; it joins the first
   whose words pass check 2 (``join_columns``). For a table under a fired type the head's check is the fired type over
   it: a misspelled or headerless column of cities fires administrative territorial entity alone, and a column of
   counties joins the cities so (spider/results/RESULTS.md, 2026-12-05). The head decides first; the Decisions API is
   its fallback where it is unsure: a column it lists no table for but leans to (``leans``: a type with a table at a
   sigmoid of LIKELY or more, under the type's cut, more likely than not and short of the precision it fires at) is
   asked of the API, which names the column's type among every type with a table and none (``decide_types``); the
   column is listed that type's table, and those of the types under it by the head's sigmoids (``listed``), when the
   API names one the head leans to, the two readers agreeing. Over the
   frozen test columns (regress/sets/kb_types, the API's recorded answers) this names 8 more right and 1 wrong with the
   head in production, where the API's type taken on every column the head lists no table for names 12 more right and
   13 wrong (spider/results/RESULTS.md, 2026-12-08). A column the head neither lists nor leans on joins nothing, and no
   model is asked.
2. Words. CELL_SHARE or more of the column's distinct cells (CHECK_CELLS at most, a seeded draw: ``shares``) have a word
   of T at T's floor or more, by the cosine of their vectors (engine/data/kb_words/: every distinct surface of
   knowledgebase."words" a table, vectors.npy int8 with scale.npy a row's scale, words.json each table's rows, their
   surfaces, the table's floor and the source the vectors were built on, which must be the deployment's; built from
   the knowledgebase by training/kb_tables/vectors.py, each floor the
   lowest cosine at which a nearest word that is not the cell's own name names the cell's entity 95 times in 100,
   training/kb_tables/calibrate.py).

A cell's entity is its nearest word of T when that word is the cell's own name (spelled the same once normalized,
engine/embeddings.py normalize_surface) or stands at T's floor or more: the word's own surface then names the knowledgebase
rows (engine/entities.py, engine/knowledge_query.py), so "Inde", "भारत" and "India" all reach India. Ties are broken
by the higher similarity, then by the surface's text.

Datatypes, in SQL's terms. A cell's primitive type is an SQL type (``sql_type``: INTEGER, NUMERIC, DATE, TIMESTAMP,
BOOLEAN, TEXT); a column whose distinct cells are under CELL_SHARE TEXT names no entity (``names_entities``) and no
table reads it. Each knowledgebase table is a user-defined
type (city, country, state, political party ...). A surrogate key (``key_role``: PRIMARY KEY) is no type of the
knowledgebase. A column whose cells write several values together is an SQL row type (``read_split``): its written
form, read from its own cells by Unicode character class and no pattern list (``cell_parts``: "Adair County, Kentucky"
is P,P; "$1,004,000" is SP; "Action Party (Italy)" is P(P)), holds when a field after its head is a currency or a
knowledgebase type; each field's type is read on the field, the cell is the entity its head field names, and its
other fields qualify it through the knowledgebase's keys (engine/knowledge_query.py ``prepare_table``)."""
from __future__ import annotations

import hashlib
import json
import random
import threading
import unicodedata
from collections import Counter, OrderedDict
from pathlib import Path

import numpy as np

from engine.config import DATA_DIR
from engine.embeddings import normalize_surface, same_name
from engine.llm import NONE
from engine.sheet.names import P_DAY, P_MONTH
from engine.sheet.values import _TIME_MARK, COMMA, parse_number, parse_period
from engine.type_order import LIKELY, fires_at, most_specific

HEAD_TOKENS = 128          # tokens of a column's text the head reads (as it was fitted: training/kb_tables/typed_head.py)
SAMPLE_CELLS = 12          # distinct cells of a column its text shows
CELL_CHARS = 40            # characters of a cell its text shows
CELL_SHARE = 0.5           # the share of a column's distinct cells that must have a nearest word of the table
CHECK_CELLS = 128          # distinct cells the share is read on at most, a seeded draw
CHECK_FIRST = 32           # the first of them, which settle a share under CLEAR_BELOW or over CLEAR_ABOVE
CLEAR_BELOW, CLEAR_ABOVE = 0.2, 0.8
SEARCH_ROWS = 32_768       # rows of a table's word vectors one similarity product reads at a time
SEARCH_CELLS = 512         # cells one similarity product reads at a time: a product, its negation and argpartition's
                           # indices hold about 0.7 MB a cell, 3.7 GB for a column of 4,000 cells on an 8 GiB instance
MEMO_CELLS = 200_000       # (table, cell) nearest words, and Decisions choices, a process keeps
OPTIONS = 5                # a cell's nearest entities (canonical names) the Decisions API chooses among
SEARCH_WORDS = 24          # a cell's nearest words its OPTIONS entities are drawn from
DECIDE_FLOOR = 0.8         # the probability its choice must reach (decisions_cells_eval, 2026-11-30)
DECIDE_BATCH = 30          # cells one Decisions call asks about
CONTEXT_CELLS = 12         # the column's values a Decisions call is shown beside the cells it asks about
CELL_CONTEXTS = 8          # the columns' contexts a process keeps a cell's Decisions choices for, the latest ones
SPLIT_LEAST = 3            # distinct cells a written form must hold for the column to be read by that form's parts
SPLIT_FORMS = 4            # the written forms of a column read for a split, the most cells first
KEY_SHARE = 0.9            # the share of a surrogate key's cells that are codes
CANDIDATE_TABLES = 4       # the knowledgebase tables a column's join is read on at most, the likeliest first
TYPE_BATCH = 30            # columns one Decisions call asks the type of
SCORED_TEXTS = 4_096       # column texts whose sigmoids a process keeps (``scores``)
SQL_TYPES = ("INTEGER", "NUMERIC", "DATE", "TIMESTAMP", "BOOLEAN", "TEXT")
SQL_FAMILIES = (("INTEGER", "NUMERIC"), ("DATE", "TIMESTAMP"), ("BOOLEAN",), ("TEXT",))   # each family narrowest first
HEAD = DATA_DIR / "kb_table_head.npz"
HEAD_META = DATA_DIR / "kb_table_head.json"
WORDS = DATA_DIR / "kb_words"


def column_text(header, cells) -> str:
    """A column as the head reads it: its header, then SAMPLE_CELLS of its distinct cells, a draw seeded by the column
    itself, so a column always reads the same."""
    distinct = sorted({str(cell).strip() for cell in cells if str(cell).strip()})
    seed = hashlib.sha256(json.dumps([str(header), distinct[:200]], ensure_ascii=False).encode("utf-8")).hexdigest()
    sample = random.Random(seed).sample(distinct, min(SAMPLE_CELLS, len(distinct)))
    return f"{str(header)[:80]}: " + "; ".join(cell[:CELL_CHARS] for cell in sample)


def sql_type(text: str) -> str:
    """A cell's SQL type, read as the sheet compiler reads a cell's value (engine/sheet/values.py, the one reading of
    it): INTEGER or NUMERIC (``parse_number``: a figure with its sign, grouping, currency mark, brackets or percent,
    its decimals after a point or a comma, whole or not: "(1,234)" INTEGER, "45%" and "1.234,56 €" NUMERIC), DATE (``parse_period``: a day or a month written in digits with
    its year: "2005-03-04", "03/04/2005", "4/2019"), TIMESTAMP (such a day with its time of day: "2026-01-07 10:30:00"),
    BOOLEAN (SQL's literals TRUE and FALSE), and TEXT, any other. A month written as a word ("Aug 1960") is TEXT here:
    a month's name is the model's to read when the workbook is loaded (engine/program/dates.py), never a list."""
    number = parse_number(text) or parse_number(text, COMMA)
    if number is not None:
        return "INTEGER" if float(number.value).is_integer() else "NUMERIC"
    period = parse_period(text)
    if period is not None and period.start is not None and period.kind in (P_DAY, P_MONTH):
        return "TIMESTAMP" if _TIME_MARK.search(text) else "DATE"
    return "BOOLEAN" if text.lower() in ("true", "false") else "TEXT"


def sql_type_shares(cells) -> dict[str, float]:
    """The share of a column's filled cells of each SQL type (``sql_type``). A column with no TEXT names no entity:
    neither the head nor the knowledgebase reads it."""
    kinds = Counter(sql_type(text) for text in (str(cell).strip() for cell in cells) if text)
    total = sum(kinds.values())
    return {kind: kinds[kind] / total if total else 0.0 for kind in SQL_TYPES}


def column_sql_type(shares: dict[str, float]) -> str:
    """A column's SQL type from its filled cells' shares (``sql_type_shares``): the family most of them are in (numbers,
    days, booleans, text; a tie is TEXT, which holds any value), then the type of that family that holds every one of
    them, as SQL widens: 12, 13.50 and 7 are NUMERIC; three days and one day with its time are TIMESTAMP. A cell
    outside the column's family violates its type and does not retype it: "N/A" among amounts, "1984" among titles."""
    family = max(SQL_FAMILIES, key=lambda kinds: (sum(shares[kind] for kind in kinds), kinds == ("TEXT",)))
    return next(kind for kind in reversed(family) if shares[kind] > 0 or kind == family[0])


def names_entities(cells) -> bool:
    """Whether a column can name entities: CELL_SHARE or more of its distinct filled cells are TEXT (``sql_type``). A
    number, a date or a boolean is a value, not a name, so a column with fewer TEXT cells can never have CELL_SHARE of
    its distinct cells be words of a knowledgebase table (``shares``), and neither the head nor the knowledgebase reads
    it. 132 of the knowledgebase's 560,471 words are written as numbers (a film '100', a hospital '202'): a column of
    counts is not a column of their names. Two hospital report tabs of 354 columns under a title line had 696 columns
    with TEXT; in 582 of them that line was the only TEXT cell. Reading all 696 was more than half of the workbook's
    first question, which ran past the request's deadline. 87 of them can name entities (2026-12-02)."""
    distinct = {text for text in (str(cell).strip() for cell in cells) if text}
    return bool(distinct) and sum(sql_type(text) == "TEXT" for text in distinct) >= CELL_SHARE * len(distinct)


def key_role(cells) -> str | None:
    """PRIMARY KEY when a column is a surrogate key, a value with no meaning of its own that names its row: three or
    more filled cells, every one distinct, and KEY_SHARE of them a code (an INTEGER, or TEXT of letters and digits with
    a digit and no space, its punctuation between them: 'C-001', 'ORD1002'); else None. Such a column is no
    knowledgebase type: its rows are reached through the key (engine/relations.py ``discover_fks`` between a request's
    tables), never by the meaning of its values."""
    texts = [str(cell).strip() for cell in cells if str(cell).strip()]
    if len(texts) < 3 or len(set(texts)) != len(texts):
        return None
    codes = sum(1 for text in texts if sql_type(text) == "INTEGER" or (
        " " not in text and any(char.isdigit() for char in text) and cell_parts(text)[0] == "P"))
    return "PRIMARY KEY" if codes / len(texts) >= KEY_SHARE else None


def cell_parts(text) -> tuple[str, tuple[str, ...]]:
    """A cell's written form and its parts. Parts are separated by punctuation (any character that is neither a letter,
    a digit, a combining mark nor a space) that does not stand between two letters or digits: "1,004,000", "BB-8" and
    "O'Brien" are one part each, and so is "डानडोंग", whose vowel signs are marks of its letters. A full stop that follows
    a letter or a digit abbreviates or ends its word and separates nothing: "A. Nageswara Rao", "St. Louis" and "Al
    Unser, Jr." keep their stops (read as a separator, a column of "A. Nageswara Rao; N. T. Rama Rao" was typed on "A;
    N", 2026-12-03). A currency symbol (Unicode category Sc) is a part of its own. Spaces never separate parts: "Peugeot 107"
    and "New  Jersey" are one part each. The form writes each part as P, a currency symbol as S, between the separators:
    "Adair County, Kentucky" is ("P,P", ("Adair County", "Kentucky")) and "$1,004,000" is ("SP", ("$", "1,004,000"))."""
    text = str(text).strip()
    form, parts, current = [], [], []

    def close():
        part = " ".join("".join(current).split())
        current.clear()
        if part:
            form.append("P")
            parts.append(part)

    for at, char in enumerate(text):
        if char.isalnum() or char.isspace() or unicodedata.category(char).startswith("M"):    # a mark is its letter's
            current.append(char)
        elif char == "." and at > 0 and text[at - 1].isalnum():                               # a stop is its word's
            current.append(char)
        elif unicodedata.category(char) == "Sc":
            close()
            form.append("S")
            parts.append(char)
        elif 0 < at < len(text) - 1 and text[at - 1].isalnum() and text[at + 1].isalnum():
            current.append(char)
        else:
            close()
            form.append(char)
    close()
    return "".join(form), tuple(parts)


def head_field(cell) -> str:
    """The part of a cell that names its entity: its first part when it writes two or more (``cell_parts``: "Rock Island
    County, Illinois" is "Rock Island County", "Liverpool (Walton)" is "Liverpool"), else the cell itself ("Puma[75]")."""
    form, parts = cell_parts(cell)
    kinds = [kind for kind in form if kind in "PS"]
    return parts[kinds.index("P")] if len(kinds) >= 2 and "P" in kinds else str(cell).strip()


def typing_text(header, cells) -> str:
    """A column as its type is read: its text (``column_text``) over each cell's head field when CELL_SHARE of its
    distinct cells write two or more parts, a composite cell naming the entity of its head field (``read_split``): a
    column of "Rock Island County, Illinois" is a column of counties, not of the states that qualify them."""
    distinct = sorted({str(cell).strip() for cell in cells if str(cell).strip()})
    heads = {cell: head_field(cell) for cell in distinct}
    composite = sum(heads[cell] != cell for cell in distinct)
    return column_text(header, [heads[cell] for cell in distinct] if distinct and composite >= CELL_SHARE * len(distinct)
                       else distinct)


def field_types(reader, fields: list[tuple[str, list, bool]]) -> list[dict]:
    """Each composite field's type, read on the field's distinct values, for each (header, values, read): ``currency``
    (the knowledgebase's currencies) when every value is a currency symbol; else their SQL type (``sql_type_shares``; a
    column of INTEGER and NUMERIC values is NUMERIC, of DATE and TIMESTAMP values TIMESTAMP, as SQL widens it) when none
    is TEXT; else, for a field ``read`` for a knowledgebase type, the first of the tables listed for its values
    (``listings``) of which CELL_SHARE of them are words, with that share, as a whole column joins one
    (``join_columns``), else its likeliest with its share, or TEXT when none is listed; TEXT for a field not ``read``
    (a form's head field, whose entity is its column's own table's: ``read_split``). Every field asked is listed in one
    batch, and their shares are read together. Read on its likeliest table alone, the state field of 'Geelong, VIC'
    (an administrative territorial entity to the Decisions API, whose table holds no state) was no type, the cell no
    row, and a City column so written joined nothing; 'Austin, TX' joined as the city's own alias (2026-12-22)."""
    out, asked = [], []
    for header, values, read in fields:
        distinct = sorted({value for value in values if value})
        if distinct and all(len(value) == 1 and unicodedata.category(value) == "Sc" for value in distinct):
            out.append({"type": "currency"})
            continue
        shares = sql_type_shares(distinct)
        if shares["TEXT"] == 0:
            held = {kind for kind, share in shares.items() if share}
            widened = next((wide if wide in held else narrow for narrow, wide in (("INTEGER", "NUMERIC"), ("DATE", "TIMESTAMP"))
                            if held <= {narrow, wide}), None)     # SQL widens a mixed column
            out.append({"type": widened or max(SQL_TYPES[:-1], key=lambda kind: (shares[kind], kind))})
            continue
        out.append({"type": "TEXT"})
        if read:
            asked.append((len(out) - 1, header, distinct))
    columns = [(header, distinct) for _at, header, distinct in asked]
    listed = {i: found for i, found in enumerate(reader.listings(columns) if columns else ()) if found}
    for i, (table, _score, share) in sorted(join_columns(reader, columns, listed, {}).items()):
        out[asked[i][0]] = {"type": table, "share": round(share, 4)}
    return out


def read_split(reader, header: str, cells, whole_table: str | None) -> dict | None:
    """The column read as an SQL row type (``cell_parts``), or None when no written form of it holds. Each form of two or
    more parts that SPLIT_LEAST or more distinct cells share is read (SPLIT_FORMS at most, the most cells first): each
    field's values as a column (``field_types``; its head field, its first TEXT field, by its SQL type alone). A form
    holds when a field other than its head field is a currency, or a knowledgebase type in CELL_SHARE or more of its
    values; it does not when CELL_SHARE of a draw of its cells (CHECK_FIRST) are themselves words of ``whole_table``, the
    table the head names for the whole column, by meaning (``nearest``, every form's draw at once): such cells are
    names, not rows. {"share": the share of the column's distinct cells a holding form reads, "forms": [{"form",
    "cells", "fields": [each field's type]}], "heads": {cell: its head field}, "qualifiers": {cell: [(knowledgebase
    type, value), ...]}: each cell's other fields of a knowledgebase type, which qualify its head (``prepare_table``:
    'Plymouth, Massachusetts' is the Plymouth that lies in Massachusetts)}."""
    distinct = sorted({str(cell).strip() for cell in cells if str(cell).strip()})
    written = {cell: cell_parts(cell) for cell in distinct}
    counts = Counter(form for form, _parts in written.values())
    candidates = sorted((form for form, count in counts.items()
                         if count >= SPLIT_LEAST and sum(kind in "PS" for kind in form) >= 2),
                        key=lambda form: (-counts[form], form))[:SPLIT_FORMS]
    held = []
    for form in candidates:
        members = [cell for cell in distinct if written[cell][0] == form]
        kinds = [kind for kind in form if kind in "PS"]
        if "P" in kinds:
            held.append((form, members, kinds, kinds.index("P")))
    if whole_table and held:
        draws = [check_sample(members)[:CHECK_FIRST] for _form, members, _kinds, _head in held]
        named = reader.nearest([cell for draw in draws for cell in draw], whole_table)
        held = [item for item, draw in zip(held, draws) if sum(cell in named for cell in draw) / len(draw) < CELL_SHARE]
    types = field_types(reader, [(f"{header} {k + 1}", [written[cell][1][k] for cell in members], k != head)
                                 for _form, members, kinds, head in held for k in range(len(kinds))])
    forms, heads, qualifiers, at = [], {}, {}, 0
    for form, members, kinds, head in held:
        fields, at = types[at:at + len(kinds)], at + len(kinds)
        typed = [k for k, field in enumerate(fields) if k != head and field.get("share", 0.0) >= CELL_SHARE]
        if not typed and not any(field["type"] == "currency" for k, field in enumerate(fields) if k != head):
            continue
        forms.append({"form": form, "cells": len(members), "fields": fields})
        for cell in members:
            heads[cell] = written[cell][1][head]
            if typed:
                qualifiers[cell] = [(fields[k]["type"], written[cell][1][k]) for k in typed]
    if not forms:
        return None
    return {"share": round(len(heads) / len(distinct), 4), "forms": forms, "heads": heads, "qualifiers": qualifiers}


def check_sample(cells) -> list[str]:
    """The distinct cells a column's share of matched cells is read on, in the order they are read: CHECK_CELLS of
    them at most, a draw seeded by the column's cells."""
    distinct = sorted({str(cell).strip() for cell in cells if str(cell).strip()})
    seed = hashlib.sha256("\n".join(distinct[:200]).encode("utf-8")).hexdigest()
    return random.Random(seed).sample(distinct, min(CHECK_CELLS, len(distinct)))


def column_context(cells) -> tuple[str, ...]:
    """The values of a column a Decisions call about its cells is shown beside them: the first CONTEXT_CELLS of the
    column's seeded draw (``check_sample``), the same whichever of its cells a call asks about."""
    return tuple(check_sample(cells)[:CONTEXT_CELLS])


class KbColumns:
    """The head and the knowledgebase's word vectors, loaded once a process (kb_columns). The vectors stay int8 in
    memory, one contiguous block of rows a table (a surface of two tables, 'Georgia', is a row of each), and are read
    in single precision SEARCH_ROWS rows at a time; each cell's nearest word of a table is computed once a process
    (MEMO_CELLS at most)."""

    def __init__(self, data: Path = DATA_DIR):
        from engine.program.stock import vector_name
        words = json.loads((data / WORDS.name / "words.json").read_text(encoding="utf-8"))
        source = words.get("vectors", "bge-m3")
        if source != vector_name():
            raise RuntimeError(f"the knowledgebase's word vectors were built on {source}, and this engine reads {vector_name()}")
        self.head = (data / HEAD.name).is_file()
        if self.head:
            head = np.load(data / HEAD.name, allow_pickle=False)
            meta = json.loads((data / HEAD_META.name).read_text(encoding="utf-8"))
            self.types: list[str] = list(meta["types"])
            self.weight = head["weight"].astype(np.float32)
            self.bias = head["bias"].astype(np.float32)
            self.thresholds = np.array([fires_at(meta["thresholds"][name]) for name in self.types], dtype=np.float32)
            self.under: dict[str, list[str]] = {t: list(meta["hierarchy"].get(t, ())) for t in self.types}
            self.table_of: dict[str, str] = dict(meta["tables"])      # a type -> the knowledgebase table of its words
        else:
            self.types = []
            self.table_of = dict(words["types"])                       # a type with a table -> that table
            self.under = {t: [u for u in words.get("under", {}).get(t, ()) if u in self.table_of] for t in self.table_of}
        q = np.load(data / WORDS.name / "vectors.npy", allow_pickle=False)
        scale = np.load(data / WORDS.name / "scale.npy", allow_pickle=False).astype(np.float32)
        surfaces, canonicals = words["surfaces"], words["canonicals"]
        self.floors: dict[str, float] = {table: float(floor) for table, floor in words["floors"].items()}
        self.words: dict[str, tuple[list[str], np.ndarray, np.ndarray]] = {
            table: (surfaces[start:end], q[start:end], scale[start:end]) for table, (start, end) in words["tables"].items()}
        self.canonical: dict[str, list[str]] = {table: canonicals[start:end] for table, (start, end) in words["tables"].items()}
        self.keys: dict[str, list[str]] = {table: words["norms"][start:end] for table, (start, end) in words["tables"].items()}
        self._row_of: dict[str, dict[str, int]] = {}                # table -> {surface: its row}, read on first use
        self._memo: OrderedDict = OrderedDict()        # (table, cell) -> its OPTIONS nearest words
        self._chosen: OrderedDict = OrderedDict()      # (table, cell) -> {a column's context: the Decisions API's word, or None}
        self._scored: OrderedDict = OrderedDict()      # a column's text -> its types' sigmoids
        self._typed: OrderedDict = OrderedDict()       # (a table's name, its columns' texts) -> the Decisions API's tables for them
        self._memo_lock = threading.Lock()

    def scores(self, header_cells: list[tuple[str, list]]) -> list[dict[str, float]]:
        """For each (header, cells): every type's sigmoid, the column read as its type is read (``typing_text``); a
        text's sigmoids are computed once a process (SCORED_TEXTS at most), so a second read of a column (``leans``
        after ``candidates``) encodes nothing."""
        if not header_cells:
            return []
        texts = [typing_text(header, cells) for header, cells in header_cells]
        with self._memo_lock:
            known = {text: self._scored[text] for text in texts if text in self._scored}
        missing = sorted(set(texts) - set(known))
        if missing:
            import torch
            from engine import request_timing
            from engine.program.stock import stock_reader
            distinct, vectors = stock_reader().forward(missing, max_tokens=HEAD_TOKENS, batch=16)
            request_timing.count("kb_head_texts", len(distinct))
            vectors = torch.nn.functional.normalize(vectors.float(), dim=-1).numpy()
            rows = 1.0 / (1.0 + np.exp(-np.clip(vectors @ self.weight + self.bias, -60, 60)))
            found = {text: dict(zip(self.types, map(float, row))) for text, row in zip(distinct, rows)}
            with self._memo_lock:
                self._scored.update(found)
                while len(self._scored) > SCORED_TEXTS:
                    self._scored.popitem(last=False)
            known.update(found)
        return [dict(known[text]) for text in texts]

    def fired(self, header_cells: list[tuple[str, list]]) -> list[dict[str, float]]:
        """For each (header, cells): the types whose sigmoid is at or over its threshold, with their sigmoids."""
        return [{t: score for t, score in row.items() if score >= self.thresholds[self.types.index(t)]}
                for row in self.scores(header_cells)]

    def types_of(self, header_cells: list[tuple[str, list]]) -> list[str | None]:
        """For each (header, cells): its user-defined type, the most specific type that fires (``most_specific``), or
        None: 'Herculano Borges; Hermann Helewegh; ...' fires human and politician, and is a column of politicians."""
        return [most_specific(fired, self.under) for fired in self.fired(header_cells)]

    def candidates(self, header_cells: list[tuple[str, list]]) -> list[list[tuple[str, float]]]:
        """For each (header, cells): the knowledgebase tables it may join, the likeliest first, each with its type's
        sigmoid: the table of the most specific fired type that has one; then the tables of the types under a fired type,
        the higher sigmoid first; then those of the other fired types. None fired with a table under or of it: none.
        'Gilroy; Morgantown; Somerville' fires administrative territorial entity, whose table holds no city: city lies
        under it (``_route_table`` takes the first whose words are half the column's cells). 'business' has no table:
        a column of businesses may join nothing."""
        out = []
        for row in self.scores(header_cells):
            fired = {t: score for t, score in row.items() if score >= self.thresholds[self.types.index(t)]}
            held = {t: score for t, score in fired.items() if t in self.table_of}
            first = most_specific(held, self.under)
            below = {u for t in fired for u in self.under.get(t, ()) if u in self.table_of and u not in fired}
            order = ([first] if first else []) + sorted(below, key=lambda t: (-row[t], t)) + \
                sorted((t for t in held if t != first), key=lambda t: (-row[t], t))
            seen, tables = set(), []
            for t in order:
                if self.table_of[t] not in seen:
                    seen.add(self.table_of[t])
                    tables.append((self.table_of[t], row[t]))
            out.append(tables[:CANDIDATE_TABLES])
        return out

    def leans(self, header_cells: list[tuple[str, list]]) -> list[dict[str, float]]:
        """For each (header, cells): the types with a table the head leans to without firing them, each with its sigmoid:
        LIKELY or more, under the type's cut. A column of 'Gondwana; Laurasia' may score city .6 under city's cut .9."""
        return [{t: score for t, score in row.items()
                 if t in self.table_of and LIKELY <= score < self.thresholds[self.types.index(t)]}
                for row in self.scores(header_cells)]

    def listings(self, header_cells: list[tuple[str, list]]) -> list[list[tuple[str, float]]]:
        """For each (header, cells) read on its own, as a composite cell's field is (``field_types``): the tables it may
        be, the likeliest first. With the head, its likeliest table alone (``candidates``); with none, the table of the
        type the Decisions API names for it, then those of the types under it (``named``)."""
        if self.head:
            return [found[:1] for found in self.candidates(header_cells)]
        return self.named("", header_cells)

    def tables(self, header_cells: list[tuple[str, list]]) -> list[tuple[str | None, float]]:
        """For each (header, cells): its likeliest knowledgebase table (``listings``), or (None, 0.0)."""
        return [found[0] if found else (None, 0.0) for found in self.listings(header_cells)]

    def listed(self, kind: str, scores: dict[str, float]) -> list[tuple[str, float]]:
        """The knowledgebase tables a column of the type ``kind`` may join, the likeliest first, each with its type's
        score (``scores``: the Decisions API's probability of each type, or the head's sigmoids): the type's own table,
        then those of the types under it (``under``), the higher score first, CANDIDATE_TABLES at most. A table under
        the type holds things of the type, so the type is the check for it too, and the column's cells decide between
        them (``join_columns``): a State column of 'VIC' is an administrative territorial entity to the API, that
        type's table holds no state, and U.S. state lies under it. An Australian entry list's State column joined
        nothing so, and "customers from US" found no country to read (2026-12-22)."""
        order = [kind] + sorted((u for u in self.under.get(kind, ()) if u in self.table_of),
                                key=lambda t: (-scores.get(t, 0.0), t))
        seen, tables = set(), []
        for t in order:
            if self.table_of[t] not in seen:
                seen.add(self.table_of[t])
                tables.append((self.table_of[t], float(scores.get(t, 0.0))))
        return tables[:CANDIDATE_TABLES]

    def named(self, table_name: str, header_cells: list[tuple[str, list]]) -> list[list[tuple[str, float]]]:
        """For each (header, cells): the knowledgebase tables it may join by the type the Decisions API names for it
        among every type with a table and none (``decide_types``, ``named_type``), the likeliest first, each with the
        API's probability of its type (``listed``: the named type's table, then those of the types under it); none
        where the API names none. A table's columns are asked together and their answers kept once a process by the
        table's name and every column's text (SCORED_TEXTS tables at most), so a table reads the same whichever request
        asks first; a call left unanswered is not kept, so a later request asks again."""
        key = (str(table_name), tuple(typing_text(header, cells) for header, cells in header_cells))
        with self._memo_lock:
            known = self._typed.get(key)
        if known is None:
            from engine import llm
            before = llm.unanswered()
            answers = decide_types(str(table_name), list(header_cells), sorted(self.table_of))
            known = [self.listed(kind, scores) if kind else [] for scores in answers for kind in (named_type(scores),)]
            if llm.unanswered() == before:
                with self._memo_lock:
                    self._typed[key] = known
                    while len(self._typed) > SCORED_TEXTS:
                        self._typed.popitem(last=False)
        return [list(found) for found in known]

    def _top(self, cells: list[str], table: str) -> dict[str, list[tuple[str, str, float]]]:
        """Each cell's nearest words of ``table`` by meaning, nearest first, one a canonical name (the nearest of its
        surfaces), OPTIONS of them among its SEARCH_WORDS nearest: {cell: [(surface, canonical name, cosine)]}. Computed
        once a process for a (table, cell), in single precision SEARCH_CELLS cells and SEARCH_ROWS rows at a time (a
        cell's similarities do not depend on the cells read beside it); ties are broken by the lower row."""
        held = self.words[table]
        with self._memo_lock:
            known = {cell: self._memo[(table, cell)] for cell in cells if (table, cell) in self._memo}
        missing = [cell for cell in cells if cell not in known]
        if missing:
            from engine.program.stock import stock_reader
            surfaces, q, scale = held
            encoded = np.ascontiguousarray(stock_reader().encode(missing), dtype=np.float32)
            value, index = [], []
            for first in range(0, len(missing), SEARCH_CELLS):
                queries = encoded[first:first + SEARCH_CELLS]
                values, indices = [], []
                for start in range(0, len(surfaces), SEARCH_ROWS):
                    sims = (queries @ q[start:start + SEARCH_ROWS].astype(np.float32).T) * scale[start:start + SEARCH_ROWS]
                    take = min(SEARCH_WORDS, sims.shape[1])
                    nearest = np.argpartition(-sims, take - 1, axis=1)[:, :take] if take < sims.shape[1] else \
                        np.tile(np.arange(sims.shape[1]), (len(sims), 1))
                    values.append(np.take_along_axis(sims, nearest, axis=1))
                    indices.append(nearest + start)
                part_value, part_index = np.concatenate(values, axis=1), np.concatenate(indices, axis=1)
                order = np.lexsort((part_index, -part_value), axis=1)[:, :SEARCH_WORDS]
                value += np.take_along_axis(part_value, order, axis=1).tolist()
                index += np.take_along_axis(part_index, order, axis=1).tolist()
            canonical = self.canonical[table]
            found = {}
            for cell, sims_, rows_ in zip(missing, value, index):
                kept, seen = [], set()
                for sim, row in zip(sims_, rows_):
                    if canonical[int(row)] not in seen and len(kept) < OPTIONS:
                        seen.add(canonical[int(row)])
                        kept.append((surfaces[int(row)], canonical[int(row)], float(sim)))
                found[cell] = kept
            with self._memo_lock:
                for cell, item in found.items():
                    self._memo[(table, cell)] = item
                while len(self._memo) > MEMO_CELLS:
                    self._memo.popitem(last=False)
            known.update(found)
        return known

    def nearest(self, cells: list[str], table: str) -> dict[str, tuple[str, float]]:
        """Each cell's nearest word of ``table`` when it is the cell's own name (spelled the same once normalized) or
        stands at the table's floor or more: {cell: (surface, cosine)}."""
        cells = [cell for cell in dict.fromkeys(str(c).strip() for c in cells) if cell]
        if table not in self.words or not cells:
            return {}
        top, floor = self._top(cells, table), self.floors[table]
        return {cell: (top[cell][0][0], top[cell][0][2]) for cell in cells
                if top[cell] and (top[cell][0][2] >= floor or same_name(top[cell][0][0], cell))}

    def match(self, cells: list[str], table: str) -> dict[str, tuple[str, float]]:
        """Each cell's word of ``table``: its nearest word by meaning (``nearest``); for a cell meaning leaves unmatched,
        the entity the Decisions API chooses among its OPTIONS nearest, by canonical name, at DECIDE_FLOOR or more
        (``decide_columns``), as that entity's nearest surface and its cosine. {cell: (surface, cosine)}."""
        return self.matches([(cells, table)])[0]

    def matches(self, columns: list[tuple[list, str]], contexts: list | None = None) -> list[dict[str, tuple[str, float]]]:
        """``match`` for each (cells, table), the Decisions API asked about every column's unmatched cells at once
        (``decide_columns``): each call is the one ``match`` makes for its column, and the calls run side by side
        rather than a column at a time. A hospital report's tab of 354 columns asked about 28 typed columns' cells, one
        column after another, at every table a column was read on (fresh dev's FD-0278, 2026-12-10).

        The API reads a cell beside its column's other values (``contexts``: each column's, by default its own
        ``column_context``), and its choice is kept for those values and shared by them alone: 'WA' among VIC, NSW and
        QLD is Western Australia, among CA, TX and NY it is Washington. Kept by the table and the cell alone, the first
        sheet a process read decided the cell for every later one, whoever's it was: a list of American customers read
        after an Australian one had its 'WA' lines counted as Australia's (2026-12-22). A column read again (its
        share, then its cells) finds its own choices; two columns of a round that hold the same values ask once, and
        two that do not ask each for itself."""
        held, jobs, pending = [], [], set()
        for (cells, table), context in zip(columns, contexts if contexts is not None else [None] * len(columns)):
            cells = [cell for cell in dict.fromkeys(str(c).strip() for c in cells) if cell]
            context = column_context(cells) if context is None else tuple(context)
            found = self.nearest(cells, table)
            rest = [cell for cell in cells if cell not in found]
            top = self._top(rest, table) if rest else {}
            with self._memo_lock:
                asked = {cell: self._chosen[(table, cell)][context] for cell in rest
                         if context in self._chosen.get((table, cell), ())}
            unasked = [cell for cell in rest if cell not in asked and (table, cell, context) not in pending and top[cell]]
            if unasked:
                pending.update((table, cell, context) for cell in unasked)
                jobs.append((table, {cell: [name for _surface, name, _sim in top[cell]] for cell in unasked}, context))
            held.append((table, rest, found, top, asked, context))
        answered = {}
        if jobs:
            from engine import request_timing
            with request_timing.span("kb_cell_decisions"):
                answers = decide_columns(jobs)
            answered = {(table, cell, context): surface for (table, _options, context), chosen in zip(jobs, answers)
                        for cell, surface in chosen.items()}
        out = []
        with self._memo_lock:
            for table, rest, _found, _top, asked, context in held:
                for cell in rest:
                    if cell not in asked and (table, cell, context) in answered:
                        asked[cell] = answered[(table, cell, context)]
                        kept = self._chosen.setdefault((table, cell), {})
                        kept[context] = asked[cell]
                        self._chosen.move_to_end((table, cell))
                        while len(kept) > CELL_CONTEXTS:
                            del kept[next(iter(kept))]
            while len(self._chosen) > MEMO_CELLS:
                self._chosen.popitem(last=False)
        for _table, _rest, found, top, asked, _context in held:
            for cell, name in asked.items():
                if name is not None:
                    found[cell] = next((surface, sim) for surface, canonical, sim in top[cell] if canonical == name)
            out.append(found)
        return out

    def shares(self, columns: list[tuple[list, str]]) -> list[float]:
        """For each (cells, table): the share of the column's distinct cells (check_sample) with a word of ``table``
        (``match``): read on the first CHECK_FIRST of the draw, and on all of it only when that share is neither under
        CLEAR_BELOW nor over CLEAR_ABOVE (a column whose share is CELL_SHARE reads under CLEAR_BELOW in CHECK_FIRST
        draws three times in 10,000). Encoding a cell is most of the cost: four in five of a column's cells are never
        encoded when the first ones settle it (a 12,165-row file of addresses, 2026-11-30), and the cells each stage
        reads are encoded for all the columns at once (``_encode_cells``), in full batches rather than a column's few
        at a time, and the Decisions API is asked about them for all the columns at once (``matches``)."""
        samples = [check_sample(cells) for cells, _table in columns]
        contexts = [tuple(sample[:CONTEXT_CELLS]) for sample in samples]          # each column's own (column_context)
        self._encode_cells([(table, cell) for sample, (_cells, table) in zip(samples, columns) for cell in sample[:CHECK_FIRST]])
        read = [i for i, sample in enumerate(samples) if sample]
        found = [0.0] * len(columns)
        for i, matched in zip(read, self.matches([(samples[i][:CHECK_FIRST], columns[i][1]) for i in read],
                                                 [contexts[i] for i in read])):
            found[i] = len(matched) / len(samples[i][:CHECK_FIRST])
        unsettled = [i for i, sample in enumerate(samples)
                     if len(sample) > CHECK_FIRST and CLEAR_BELOW <= found[i] <= CLEAR_ABOVE]
        self._encode_cells([(columns[i][1], cell) for i in unsettled for cell in samples[i][CHECK_FIRST:]])
        for i, matched in zip(unsettled, self.matches([(samples[i], columns[i][1]) for i in unsettled],
                                                      [contexts[i] for i in unsettled])):
            found[i] = len(matched) / len(samples[i])
        return found

    def decided(self, table: str, cells) -> dict[str, str | None]:
        """Of ``cells``, those the Decisions API was asked about as words of ``table`` (``matches``), each with its
        choice in the column's context it was last asked in: the entity's canonical name, or None where it chose
        none."""
        out = {}
        with self._memo_lock:
            for cell in dict.fromkeys(str(c).strip() for c in cells):
                kept = self._chosen.get((table, cell))
                if kept:
                    out[cell] = next(reversed(kept.values()))
        return out

    def chosen(self, table: str, cells) -> set[str]:
        """Of ``cells``, those whose word of ``table`` is the Decisions API's choice (``match``), not their nearest by
        meaning: the API's share of a column's cell decisions."""
        return {cell for cell, name in self.decided(table, cells).items() if name is not None}

    def _encode_cells(self, pairs: list[tuple[str, str]]) -> None:
        """Encode, in one batched encoding, the cells of ``pairs`` (table, cell) whose nearest words of their table are
        not yet known (``_top``), so the reads that follow find their vectors in the stock reader's cache."""
        with self._memo_lock:
            missing = list(dict.fromkeys(cell for table, cell in pairs if (table, cell) not in self._memo))
        if missing:
            from engine.program.stock import stock_reader
            stock_reader().encode(missing)

    def norms(self, table: str, surfaces) -> list[str]:
        """The keys (``norm``) the knowledgebase's rows of ``table``'s ``surfaces`` are read by (knowledgebase."words",
        its index on norm and type): each surface's stored keys as the vectors record them, its own key, and its
        canonical name's. A row's stored key need not be what today's normalizer makes of its surface ('Charite' was
        stored as 'charit', its name's key), and the database read need not be the export the vectors were built
        from: an install's seed is older, and a key corrected in the knowledgebase is newer until the next vectors
        (the image built with 'charite' recorded missed the seed's row under 'charit', 2026-12-04). The read is still
        of these surfaces alone; the keys only reach them through the index."""
        rows = self._row_of.get(table)
        if rows is None:
            rows = self._row_of[table] = {surface: at for at, surface in enumerate(self.words[table][0])}
        keys, canonical = self.keys[table], self.canonical[table]
        return sorted({key for surface in surfaces if surface in rows
                       for key in (*keys[rows[surface]].split(), normalize_surface(surface),
                                   normalize_surface(canonical[rows[surface]])) if key})

    def warm(self) -> KbColumns:
        """Load the head and the word vectors before an instance takes questions (kb_columns)."""
        return self


_COLUMNS = None
_LOCK = threading.Lock()


def kb_columns() -> KbColumns:
    """The process's one KbColumns, loaded on first use."""
    global _COLUMNS
    with _LOCK:
        if _COLUMNS is None:
            _COLUMNS = KbColumns()
        return _COLUMNS


def join_columns(reader, columns: list[tuple[str, list[str]]], listed: dict[int, list[tuple[str, float]]],
                 splits: dict) -> dict[int, tuple[str, float, float]]:
    """Which listed table each column joins, the one rule serving's preparation (engine/knowledge_query.py
    ``_route_table``) and the datatype readout (engine/dimension.py) read: for each column ``i`` of ``columns`` (header,
    cells) with tables ``listed[i]`` (``KbColumns.candidates``, the likeliest first), (table, its sigmoid, share) of the
    first table of which CELL_SHARE of the column's cells have a word (``reader.shares``: serving's ``KbColumns.shares``,
    or the readout's by meaning alone), else its likeliest with its share, unjoined. A composite cell is read by its field
    of that table where its row type (``splits``, column index -> ``read_split``) has one, else by its head field. Each
    column's tables are tried in turn, all columns' next ones at once."""

    def member(cell, split, table):
        field = next((value for kind, value in split.get("qualifiers", {}).get(cell, ()) if kind == table), None)
        return field or split.get("heads", {}).get(cell, cell)

    best, pending = {}, {i: list(found) for i, found in listed.items() if found}
    while pending:
        tried = [(i, pending[i].pop(0)) for i in sorted(pending)]
        shares = reader.shares([([member(cell, splits.get(i) or {}, table) for cell in columns[i][1]], table)
                                for i, (table, _score) in tried])
        for (i, (table, score)), share in zip(tried, shares):
            if i not in best or share >= CELL_SHARE:
                best[i] = (table, score, share)
            if share >= CELL_SHARE or not pending[i]:
                del pending[i]
    return best


def named_type(scores: dict[str, float] | None) -> str | None:
    """The type the Decisions API names for a column (``decide_types``): its likeliest option, the first by name of two
    as likely; None when that is none of the types, or the call went unanswered."""
    if not scores:
        return None
    best = max(sorted(scores), key=lambda option: scores[option])
    return None if best == NONE else best


def decide_types(table_name: str, columns: list[tuple[str, list]], types: list[str]) -> list[dict[str, float] | None]:
    """The Decisions API's reading of the type of each of ``columns`` (header, cells) of one request table: a closed
    choice among ``types`` (every type with a table) and none, each column read as the head reads it (``typing_text``),
    TYPE_BATCH columns a call. For each column, the API's probability of every option; its likeliest is the type it
    names (``named_type``). A column of a call that cannot be answered is None (the preparation is then not kept:
    engine/llm.py ``unanswered``)."""
    from engine.llm import LLMUnavailable, decide
    criteria = {name: f"a {name}" for name in types}
    criteria[NONE] = "none of these kinds of thing"
    out: list[dict[str, float] | None] = []
    for start in range(0, len(columns), TYPE_BATCH):
        batch = columns[start:start + TYPE_BATCH]
        state = {"table": table_name,
                 "columns": [{"id": f"c{i}", "text": typing_text(header, cells)} for i, (header, cells) in enumerate(batch)]}
        questions = {f"c{i}": {"instructions": f"What kind of thing is each value of the column c{i}? Go by the values "
                                               "first and the header second.", "criteria": criteria}
                     for i in range(len(batch))}
        try:
            fields = decide(state, questions).fields
        except LLMUnavailable:
            out.extend([None] * len(batch))
            continue
        out.extend({option: float(p) for option, p in fields[f"c{i}"].items()} for i in range(len(batch)))
    return out


def decide_columns(columns: list[tuple[str, dict[str, list[str]], tuple]]) -> list[dict[str, str | None]]:
    """The Decisions API's entity for each cell of each (table, options, context): of ``table``, among the cell's options
    (its nearest entities by meaning, by canonical name) and none. The question asks whether the cell IS one of them:
    asked which state 'Middlesex County, Massachusetts' was, the API named the state it lies in, and 'Kerala' was read
    as India (SemTab's Tough Tables, 2026-12-01). ``context``, a seeded draw of the column's values (CONTEXT_CELLS), is
    the call's state: 'Vienne' among Berlin, Le Caire and Varsovie is Vienna, not the French town of that name. For each
    column, {cell: the name it chose at DECIDE_FLOOR or more, else None}. DECIDE_BATCH cells of one column a call, every
    column's calls at once (eight at a time); a call that cannot be answered leaves its cells out, so a later request
    asks again."""
    from concurrent.futures import ThreadPoolExecutor

    from engine.llm import LLMUnavailable, decide
    batches = []
    for at, (_table, options, _context) in enumerate(columns):
        cells = sorted(options)
        batches.extend((at, cells[start:start + DECIDE_BATCH]) for start in range(0, len(cells), DECIDE_BATCH))

    def ask(item):
        at, batch = item
        table, options, context = columns[at]
        questions = {}
        for n, cell in enumerate(batch):
            criteria = {f"w{i + 1}": f"the {table} named \"{name}\"" for i, name in enumerate(options[cell])}
            criteria[NONE] = (f"none of these: the value is not itself one of them, but another {table}, something "
                              f"inside or part of one, its language or people, or no {table}")
            questions[f"c{n}"] = {"instructions": f"A spreadsheet column holds the knowledgebase's {table} table's kind "
                                                  f"of thing. Is the cell value \"{cell}\" itself one of these {table}s, "
                                                  "by its name? It may be written in another language, abbreviated or "
                                                  "misspelt.",
                                  "criteria": criteria}
        try:
            answer = decide({"knowledgebase table": table, **({"other values of the column": list(context)} if context else {})},
                            questions)
        except LLMUnavailable:
            return {}
        out = {}
        for n, cell in enumerate(batch):
            probabilities = answer.fields[f"c{n}"]
            best = max(sorted(probabilities), key=lambda option: probabilities[option])
            out[cell] = (options[cell][int(best[1:]) - 1] if best != NONE and probabilities[best] >= DECIDE_FLOOR
                         else None)
        return out

    found: list[dict[str, str | None]] = [{} for _column in columns]
    with ThreadPoolExecutor(max_workers=min(8, len(batches) or 1)) as pool:
        for (at, _batch), part in zip(batches, pool.map(ask, batches)):
            found[at].update(part)
    return found


__all__ = ["CELL_SHARE", "KbColumns", "SQL_TYPES", "cell_parts", "column_context", "column_text", "check_sample", "decide_columns", "decide_types",
           "field_types", "head_field", "join_columns", "kb_columns", "key_role", "most_specific", "named_type", "read_split",
           "sql_type", "sql_type_shares", "typing_text"]
