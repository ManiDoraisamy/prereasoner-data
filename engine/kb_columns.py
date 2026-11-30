"""Which knowledgebase table a request table's column holds, and which knowledgebase word each of its cells is: by
meaning, through the one served multilingual encoder (bge-m3, engine/program/stock.py), never by a key or a word list.

A column joins knowledgebase table T when both of two checks pass:

1. Named dimensions. The knowledgebase-table head, one sigmoid per entity table of the knowledgebase and one for none
   (engine/data/kb_table_head.npz, its classes and thresholds in kb_table_head.json; training/kb_tables), reads the
   column's header and a sample of its cells as one text and names T: the table whose sigmoid is highest among those
   at or over their thresholds. Where it names none, the Decisions API is asked once for the table's silent columns
   (engine/llm.py decide), a closed choice among the same tables and none.
2. Words. CELL_SHARE or more of the column's distinct cells (CHECK_CELLS at most, a seeded draw: ``share``) have a word
   of T at T's floor or more, by the cosine of their bge-m3 vectors (engine/data/kb_words/: every distinct surface of
   knowledgebase."words" a table, vectors.npy int8 with scale.npy a row's scale, words.json each table's rows, their
   surfaces and the table's floor; built from the knowledgebase by training/kb_tables/vectors.py, each floor the
   lowest cosine at which a nearest word that is not the cell's own name names the cell's entity 95 times in 100,
   training/kb_tables/calibrate.py).

A cell's entity is its nearest word of T when that word is the cell's own name (spelled the same once normalized,
engine/embeddings.py normalize_surface) or stands at T's floor or more: the word's own surface then names the knowledgebase
rows (engine/entities.py, engine/knowledge_query.py), so "Inde", "भारत" and "India" all reach India. Ties are broken
by the higher similarity, then by the surface's text."""
from __future__ import annotations

import hashlib
import json
import random
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np

from engine.config import DATA_DIR
from engine.embeddings import normalize_surface

HEAD_TOKENS = 128          # tokens of a column's text the head reads (as it was fitted: training/kb_tables/head.py)
SAMPLE_CELLS = 12          # distinct cells of a column its text shows
CELL_CHARS = 40            # characters of a cell its text shows
CELL_SHARE = 0.5           # the share of a column's distinct cells that must have a nearest word of the table
CHECK_CELLS = 128          # distinct cells the share is read on at most, a seeded draw
CHECK_FIRST = 32           # the first of them, which settle a share under CLEAR_BELOW or over CLEAR_ABOVE
CLEAR_BELOW, CLEAR_ABOVE = 0.2, 0.8
SEARCH_ROWS = 32_768       # rows of a table's word vectors one similarity product reads at a time
MEMO_CELLS = 200_000       # (table, cell) nearest words, and Decisions choices, a process keeps
OPTIONS = 5                # a cell's nearest entities (canonical names) the Decisions API chooses among
SEARCH_WORDS = 24          # a cell's nearest words its OPTIONS entities are drawn from
DECIDE_FLOOR = 0.8         # the probability its choice must reach (decisions_cells_eval, 2026-11-30)
DECIDE_BATCH = 30          # cells one Decisions call asks about
NONE = "none"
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


def check_sample(cells) -> list[str]:
    """The distinct cells a column's share of matched cells is read on, in the order they are read: CHECK_CELLS of
    them at most, a draw seeded by the column's cells."""
    distinct = sorted({str(cell).strip() for cell in cells if str(cell).strip()})
    seed = hashlib.sha256("\n".join(distinct[:200]).encode("utf-8")).hexdigest()
    return random.Random(seed).sample(distinct, min(CHECK_CELLS, len(distinct)))


class KbColumns:
    """The head and the knowledgebase's word vectors, loaded once a process (kb_columns). The vectors stay int8 in
    memory, one contiguous block of rows a table (a surface of two tables, 'Georgia', is a row of each), and are read
    in single precision SEARCH_ROWS rows at a time; each cell's nearest word of a table is computed once a process
    (MEMO_CELLS at most)."""

    def __init__(self, data: Path = DATA_DIR):
        head = np.load(data / HEAD.name, allow_pickle=False)
        meta = json.loads((data / HEAD_META.name).read_text(encoding="utf-8"))
        self.classes: list[str] = list(meta["classes"])
        self.weight = head["weight"].astype(np.float32)
        self.bias = head["bias"].astype(np.float32)
        self.thresholds = np.array([meta["thresholds"][name] for name in self.classes], dtype=np.float32)
        words = json.loads((data / WORDS.name / "words.json").read_text(encoding="utf-8"))
        import torch
        q = torch.from_numpy(np.load(data / WORDS.name / "vectors.npy", allow_pickle=False))
        scale = torch.from_numpy(np.load(data / WORDS.name / "scale.npy", allow_pickle=False).astype(np.float32))
        surfaces, canonicals = words["surfaces"], words["canonicals"]
        self.floors: dict[str, float] = {table: float(floor) for table, floor in words["floors"].items()}
        self.words: dict[str, tuple[list[str], object, object]] = {
            table: (surfaces[start:end], q[start:end], scale[start:end]) for table, (start, end) in words["tables"].items()}
        self.canonical: dict[str, list[str]] = {table: canonicals[start:end] for table, (start, end) in words["tables"].items()}
        self.keys: dict[str, list[str]] = {table: words["norms"][start:end] for table, (start, end) in words["tables"].items()}
        self._row_of: dict[str, dict[str, int]] = {}                # table -> {surface: its row}, read on first use
        self._memo: OrderedDict = OrderedDict()        # (table, cell) -> its OPTIONS nearest words
        self._chosen: OrderedDict = OrderedDict()      # (table, cell) -> the Decisions API's word, or None
        self._memo_lock = threading.Lock()

    def tables(self, header_cells: list[tuple[str, list]]) -> list[tuple[str | None, float]]:
        """For each (header, cells): the table the head names, with its sigmoid, or (None, its none sigmoid)."""
        if not header_cells:
            return []
        from engine.program.stock import stock_reader
        import torch
        texts = [column_text(header, cells) for header, cells in header_cells]
        with torch.inference_mode():
            distinct, vectors = stock_reader().backbone.encode_texts(texts, max_tokens=HEAD_TOKENS, batch=16)
        vectors = torch.nn.functional.normalize(vectors.float(), dim=-1).numpy()
        at = {text: i for i, text in enumerate(distinct)}
        scores = 1.0 / (1.0 + np.exp(-(np.stack([vectors[at[t]] for t in texts]) @ self.weight + self.bias)))
        out = []
        for row in scores:
            passed = [(float(row[k]), self.classes[k]) for k in range(len(self.classes)) if row[k] >= self.thresholds[k]]
            best = max(passed, key=lambda item: (item[0], item[1])) if passed else None
            if best is None or best[1] == NONE:
                out.append((None, float(row[self.classes.index(NONE)])))
            else:
                out.append((best[1], best[0]))
        return out

    def _top(self, cells: list[str], table: str) -> dict[str, list[tuple[str, str, float]]]:
        """Each cell's nearest words of ``table`` by meaning, nearest first, one a canonical name (the nearest of its
        surfaces), OPTIONS of them among its SEARCH_WORDS nearest: {cell: [(surface, canonical name, cosine)]}. Computed
        once a process for a (table, cell)."""
        held = self.words[table]
        with self._memo_lock:
            known = {cell: self._memo[(table, cell)] for cell in cells if (table, cell) in self._memo}
        missing = [cell for cell in cells if cell not in known]
        if missing:
            import torch
            from engine.program.stock import stock_reader
            surfaces, q, scale = held
            queries = torch.from_numpy(np.ascontiguousarray(stock_reader().encode(missing), dtype=np.float32))
            values, indices = [], []
            with torch.inference_mode():
                for start in range(0, len(surfaces), SEARCH_ROWS):
                    sims = (queries @ q[start:start + SEARCH_ROWS].float().T) * scale[start:start + SEARCH_ROWS]
                    value, index = sims.topk(min(SEARCH_WORDS, sims.shape[1]), dim=1)
                    values.append(value)
                    indices.append(index + start)
                value, index = torch.cat(values, dim=1), torch.cat(indices, dim=1)
                order = torch.sort(value, dim=1, descending=True, stable=True).indices[:, :SEARCH_WORDS]
                value, index = torch.gather(value, 1, order).tolist(), torch.gather(index, 1, order).tolist()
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
                if top[cell] and (top[cell][0][2] >= floor or normalize_surface(top[cell][0][0]) == normalize_surface(cell))}

    def match(self, cells: list[str], table: str) -> dict[str, tuple[str, float]]:
        """Each cell's word of ``table``: its nearest word by meaning (``nearest``); for a cell meaning leaves unmatched,
        the entity the Decisions API chooses among its OPTIONS nearest, by canonical name, at DECIDE_FLOOR or more
        (``decide_cells``), as that entity's nearest surface and its cosine. {cell: (surface, cosine)}."""
        cells = [cell for cell in dict.fromkeys(str(c).strip() for c in cells) if cell]
        found = self.nearest(cells, table)
        rest = [cell for cell in cells if cell not in found]
        if rest:
            top = self._top(rest, table)
            with self._memo_lock:
                asked = {cell: self._chosen[(table, cell)] for cell in rest if (table, cell) in self._chosen}
            unasked = [cell for cell in rest if cell not in asked and top[cell]]
            if unasked:
                from engine import request_timing
                with request_timing.span("kb_cell_decisions"):
                    chosen = decide_cells(table, {cell: [name for _surface, name, _sim in top[cell]] for cell in unasked})
                with self._memo_lock:
                    for cell, surface in chosen.items():
                        self._chosen[(table, cell)] = surface
                    while len(self._chosen) > MEMO_CELLS:
                        self._chosen.popitem(last=False)
                asked.update(chosen)
            for cell, name in asked.items():
                if name is not None:
                    found[cell] = next((surface, sim) for surface, canonical, sim in top[cell] if canonical == name)
        return found

    def share(self, cells, table: str) -> float:
        """The share of a column's distinct cells (check_sample) with a word of ``table`` (``match``): read on the
        first CHECK_FIRST of the draw, and on all of it only when that share is neither under CLEAR_BELOW nor over
        CLEAR_ABOVE (a column whose share is CELL_SHARE reads under CLEAR_BELOW in CHECK_FIRST draws three times in
        10,000). Encoding a cell is most of the cost: four in five of a column's cells are never encoded when the
        first ones settle it (a 12,165-row file of addresses, 2026-11-30)."""
        sample = check_sample(cells)
        if not sample:
            return 0.0
        first = sample[:CHECK_FIRST]
        found = len(self.match(first, table)) / len(first)
        if len(sample) <= CHECK_FIRST or found < CLEAR_BELOW or found > CLEAR_ABOVE:
            return found
        return len(self.match(sample, table)) / len(sample)

    def norms(self, table: str, surfaces) -> list[str]:
        """The stored keys (``norm``) the knowledgebase's rows of ``table``'s ``surfaces`` are read by
        (knowledgebase."words", its index on norm and type): a row's stored key need not be what today's normalizer
        makes of its surface ('Charite' is stored as 'charit')."""
        rows = self._row_of.get(table)
        if rows is None:
            rows = self._row_of[table] = {surface: at for at, surface in enumerate(self.words[table][0])}
        keys = self.keys[table]
        return sorted({key for surface in surfaces if surface in rows for key in keys[rows[surface]].split()})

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


def decide_tables(table_name: str, columns: list[tuple[str, list]], classes: list[str]) -> list[str | None]:
    """The Decisions API's table for each of ``columns`` (header, cells) of one request table, in one call: a closed
    choice among ``classes`` (the head's, none included). A table it cannot answer for is None for every column."""
    from engine.llm import LLMUnavailable, decide
    if not columns:
        return []
    criteria = {name: f"the knowledgebase's {name} table" if name != NONE else "none of these tables" for name in classes}
    state = {"table": table_name,
             "columns": [{"id": f"c{i}", "text": column_text(header, cells)} for i, (header, cells) in enumerate(columns)]}
    questions = {f"c{i}": {"instructions": "Which knowledgebase table holds the kind of thing the values of the column "
                                           f"c{i} are? Go by the values first and the header second.", "criteria": criteria}
                 for i in range(len(columns))}
    try:
        answer = decide(state, questions)
    except LLMUnavailable:
        return [None] * len(columns)
    out = []
    for i in range(len(columns)):
        probabilities = answer.fields[f"c{i}"]
        best = max(sorted(probabilities), key=lambda option: probabilities[option])
        out.append(None if best == NONE else best)
    return out


def decide_cells(table: str, options: dict[str, list[str]]) -> dict[str, str | None]:
    """The Decisions API's entity of ``table`` for each cell, among the cell's options (its nearest entities by
    meaning, by canonical name) and none: {cell: the name it chose at DECIDE_FLOOR or more, else None}. DECIDE_BATCH cells a call, the calls at
    once; a call that cannot be answered leaves its cells out, so a later request asks again."""
    from concurrent.futures import ThreadPoolExecutor

    from engine.llm import LLMUnavailable, decide
    cells = sorted(options)
    batches = [cells[at:at + DECIDE_BATCH] for at in range(0, len(cells), DECIDE_BATCH)]

    def ask(batch):
        questions = {}
        for n, cell in enumerate(batch):
            criteria = {f"w{i + 1}": f"the {table} named \"{name}\"" for i, name in enumerate(options[cell])}
            criteria[NONE] = f"none of these: the value names another {table}, or no {table}"
            questions[f"c{n}"] = {"instructions": f"A spreadsheet column holds the knowledgebase's {table} table's kind "
                                                  f"of thing. Which {table} is the cell value \"{cell}\"? It may be "
                                                  "written in another language, abbreviated or misspelt.",
                                  "criteria": criteria}
        try:
            answer = decide({"knowledgebase table": table}, questions)
        except LLMUnavailable:
            return {}
        out = {}
        for n, cell in enumerate(batch):
            probabilities = answer.fields[f"c{n}"]
            best = max(sorted(probabilities), key=lambda option: probabilities[option])
            out[cell] = (options[cell][int(best[1:]) - 1] if best != NONE and probabilities[best] >= DECIDE_FLOOR
                         else None)
        return out

    found: dict[str, str | None] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(batches) or 1)) as pool:
        for part in pool.map(ask, batches):
            found.update(part)
    return found


__all__ = ["CELL_SHARE", "KbColumns", "column_text", "check_sample", "decide_cells", "decide_tables", "kb_columns"]
