"""The links ledger: what the request's links (engine/knowledge_bridges.py request_links) connect on each set's workbooks
as they are served, and what the served answers take from them. Every later change to the typed column head, the
knowledgebase's tables, the keys or the links is judged on it.

For each workbook of a set, read as its client sends it (regress/run_dev_decisions.py tables_of: fresh dev as the Sheets
sidebar sends it, messy as a live host's grids, WikiTableQuestions and DataBench as CSV, the demo's datasets as the gate
sends them), the world layer's links are built on a request database with the live knowledgebase, as a served request
builds them, and recorded:

* columns.jsonl: every column the typed column head lists a table for (engine/knowledge_query.py ``_route_table``),
  as the head reads it (``text``): its fired types with each one's score and cut (kb_table_head.json), the table it
  was named, what named it (``named_by``) and that type's score, the share of its distinct cells that are words of
  that table, whether it joined and what it grounds to, its distinct cells and how many of them the Decisions API
  matched (a cell meaning left unmatched: engine/kb_columns.py ``KbColumns.chosen``), and its place link's cells and
  matched cells where it is one;
* keys.jsonl: every key taken between the workbook's tables (engine/relations.py discover_fks through
  engine/prepared.py table_links), its probability, whether the key head took it (its probability at the head's
  threshold or more), the Decisions API chose it or its cells did (a key of two columns: relations.py paired_keys,
  ``beside`` its second column), and its two judges' verdict where they read it (training/keys/features.py verdicts:
  fresh dev's workbooks);
* answers.jsonl: every served answer of the set's served records on a workbook whose links connect something, right or
  wrong (its first answer, whatever its mark), beside the same question replayed without links (``--linkless``: a
  regress.run_dev_decisions run of the same uploads with no links registered, its pick), with the links its read-as
  line takes (a column of the workbook's links followed by " → "); the summary counts them all and those apart.

No call is sent unless ``--record``. The Decisions API's answers are the recorded ones (regress/sets/calls, by body
hash): a body they lack is counted (``misses``) and answered as a call that cannot be answered is (engine.llm.
LLMUnavailable: a cell left unmatched, a key not chosen, a column the head leans on left unnamed), so a column or a key
the ledger shows short of production's is marked by its misses; with ``--record`` it is sent and its answer kept. Each
column's record says what named its table (``named_by``: the head, or the Decisions API where the head leaned).

usage: python -X utf8 -m regress.link_ledger [--sets freshdev,messy,wtq,databench,demo] [--tag NAME] [--limit N]
                                             [--served SET=PATH ...] [--linkless DIR] [--record]"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "regress" / "sets" / "dev_decisions"
# The served records each set's answers are read from: the last served run of the set as its client sends it
SERVED = {"freshdev": DEV / "served_runs" / "2026-12-05-land4" / "freshdev.served.jsonl.gz",
          "messy": DEV / "served_runs" / "2026-12-05-43ffd4b3" / "messy.served.jsonl.gz",
          "wtq": DEV / "served" / "wtq.jsonl.gz",
          "demo": DEV / "reference" / "demo.jsonl.gz"}
# How each set's workbooks reach the engine as served (regress/run_dev_decisions.py UPLOADS, fresh dev by the sidebar)
UPLOAD = {"freshdev": "sidebar", "messy": "grids", "wtq": "csv", "databench": "csv"}
DEMO_AS_OF = "2026-11-18"


class Recorded:
    """engine.llm's Decisions transport over the recorded answers: a body the store lacks raises LLMUnavailable,
    counted by the column or key being read (``misses``); with ``record`` it is sent through engine.llm's own transport
    instead and its answer kept in the batch ``batch`` (``sent``), so the run can be replayed."""

    def __init__(self, record: bool = False, batch: str = "link-ledger-never-written"):
        import engine.llm as llm
        from regress import eval_sets
        self.store = eval_sets.CallStore(eval_sets.CALLS, batch)
        self.record, self.send = record, llm.DECISIONS_TRANSPORT
        self.misses = self.sent = 0

    def __call__(self, payload: bytes) -> dict:
        import engine.llm as llm
        digest = llm.decision_hash(payload)
        held = self.store.get(digest)
        if held is None and self.record:
            answer = self.send(payload)
            held = {"answers": answer["answers"], "tokens": answer["tokens"]}
            self.store.keep(digest, held)
            self.sent += 1
        if held is None:
            self.misses += 1
            raise llm.LLMUnavailable("not recorded")
        return {"answers": held["answers"], "tokens": held["tokens"]}


class Capture:
    """The typed column head's scores of each column, by the table being routed (engine/knowledge_query.py
    ``_route_table`` calls engine/kb_columns.py ``KbColumns.scores`` in its own thread)."""

    def __init__(self):
        import engine.knowledge_query as knowledge_query
        from engine.kb_columns import KbColumns
        self.local, self.rows = threading.local(), {}
        route, scores, capture = knowledge_query.KnowledgeQuery._route_table, KbColumns.scores, self

        def routed(query, table):
            capture.local.table = table["name"]
            try:
                return route(query, table)
            finally:
                capture.local.table = None

        def scored(reader, header_cells):
            rows = scores(reader, header_cells)
            table = getattr(capture.local, "table", None)
            if table is not None:
                for (header, _cells), row in zip(header_cells, rows):
                    capture.rows.setdefault((table, header), row)
            return rows
        knowledge_query.KnowledgeQuery._route_table = routed
        KbColumns.scores = scored


def workbooks(name: str, limit: int | None):
    """[(workbook key, its tables as served, its questions' ids)] of set ``name``."""
    from engine.tables import normalize_tables
    from regress import run_dev_decisions as dev
    if name == "demo":
        import tests.test_datasets as gate
        items = dev.demo_items(limit)
        books = {}
        for item in items:
            books.setdefault(item.book, (item.folder, []))[1].append(item.id)
        return [(book, lambda folder=folder: normalize_tables(gate._tables(folder)), ids) for book, (folder, ids) in books.items()]
    items = dev.items_of(name, limit)
    books = {}
    for item in items:
        key = dev.workbook_key(item, UPLOAD[name])
        books.setdefault(key, (item, []))[1].append(item.id)
    return [(key, lambda item=item: dev.tables_of(item, UPLOAD[name]), ids) for key, (item, ids) in books.items()]


def judged() -> dict:
    """{(workbook, child table, child column, parent table, parent column): the two judges' verdict}, lowercased."""
    from training.keys.features import verdicts
    return {tuple(str(part).lower() for part in key): verdict for key, verdict in verdicts().items()}


def ledger_of(world, capture, recorded, book, tables, as_of, verdicts) -> tuple[list[dict], list[dict]]:
    """The columns and keys of one workbook's links."""
    from engine.entities import WORLD_TABLE_TYPE
    from engine.kb_columns import head_field, kb_columns, typing_text
    from engine.prepared import request_database
    from engine.relations import FEATURES, key_head, key_pairs, key_probabilities, request_memo
    from engine.request_state import request_scope
    reader = kb_columns()
    cut = dict(zip(reader.types, map(float, reader.thresholds)))
    columns, keys = [], []
    capture.rows.clear()          # a table's name is its workbook's: WikiTableQuestions names every one "table"
    with request_scope(), request_memo(), request_database():
        world.begin_request()
        try:
            before = recorded.misses
            links = world.request_links(tables, as_of)
            norm, _fks = world.ingest(tables)
            tab = {table["name"]: str(table["grid"]["name"]) for table in norm}
            places = {(link.tab, link.column): link for link in links.places}
            entities = {(link.tab, link.column): link for link in links.entities}
            for table in norm:
                for record in world._prepared(table).typing:
                    if record.get("key"):
                        continue
                    row = capture.rows.get((table["name"], record["column"])) or {}
                    fired = {t: [round(s, 4), cut[t]] for t, s in sorted(row.items(), key=lambda item: -item[1]) if s >= cut[t]}
                    place = places.get((tab[table["name"]], record["column"]))
                    entity = entities.get((tab[table["name"]], record["column"]))
                    at = table["columns"].index(record["column"])
                    cells = [row[at] for row in table["rows"] if at < len(row) and str(row[at] if row[at] is not None else "").strip()]
                    distinct = {str(cell).strip() for cell in cells}
                    kind = WORLD_TABLE_TYPE.get(record.get("grounded_to"), record.get("grounded_to"))
                    by_api = reader.chosen(kind, distinct | {head_field(cell) for cell in distinct}) if kind else set()
                    columns.append({"book": str(book), "tab": tab[table["name"]], "column": record["column"],
                                    "text": typing_text(record["column"], cells),
                                    "cells": len(distinct),
                                    "cells_by_decisions": sum(cell in by_api or head_field(cell) in by_api for cell in distinct),
                                    "fired": fired, "near": {t: [round(s, 4), cut[t]] for t, s in sorted(row.items(), key=lambda item: -item[1])[:6]
                                                             if t not in fired},
                                    "table_named": record.get("table_named"), "named_by": record.get("named_by"),
                                    "score": record.get("score"),
                                    "cell_share": record.get("cell_share"), "joined": bool(record.get("joined")),
                                    "grounded_to": record.get("grounded_to"), "row_type": record.get("row_type"),
                                    "place": None if place is None else {"type": place.world_type, "cells": place.cells, "matched": place.matched},
                                    "entity": None if entity is None else {"label": entity.label, "table": entity.entity_table,
                                                                           "matched": entity.matched}})
            probabilities = key_probabilities(norm)
            head = key_head()                   # None in the Gemini Embedding 2 bundle: the Decisions API decides keys
            threshold = None if head is None else head.threshold
            pairs, matrix = key_pairs(norm) if links.keys else ([], None)
            referring = {(child.table, child.name, parent.table, parent.name): float(row[FEATURES.index("child_reference")])
                         for (child, parent), row in zip(pairs, matrix if matrix is not None else [])}
            names = {tab[name]: name for name in tab}
            workbook = Path(str(book[0] if isinstance(book, tuple) else book)).name.lower()
            for link in links.keys:
                child, parent = names.get(link.tab, link.tab), names.get(link.other_tab, link.other_tab)
                p = probabilities.get((child, link.column, parent, link.other_column), (None,))[0]
                verdict = verdicts.get((workbook, child.lower(), link.column.lower(), parent.lower(), link.other_column.lower()))
                keys.append({"book": str(book), "tab": link.tab, "column": link.column, "other_tab": link.other_tab,
                             "other_column": link.other_column, "head": None if p is None else round(p, 4),
                             "beside": [links.columns[link.tab][own] for own, _theirs in link.beside],
                             "by": "cells" if link.beside else "head" if p is not None and threshold is not None and p >= threshold else "decisions",
                             "child_reference": referring.get((child, link.column, parent, link.other_column)),
                             "mapped": bool(link.mapping), "verdict": verdict})
            misses = recorded.misses - before
        finally:
            world.end_request()
    for record in (*columns, *keys):
        record["misses"] = misses
    return columns, keys


def takes(read_as: str, column: str) -> bool:
    """Whether a read-as line reads a link of ``column``: its name, its type in brackets or none, then " → ". A header
    broken over lines ("Census Division\\nand State") is read as the line says it, its spaces folded."""
    name = " ".join(str(column).split())
    return re.search(re.escape(name) + r"(?: \([^)]*\))? →", " ".join(str(read_as or "").split())) is not None


def answers_of(book, ids, columns, keys, records, linkless) -> list[dict]:
    """Every served answer of a workbook whose links connect something (a joined column or a key), beside the linkless
    replay's, with ``links`` the links its read-as line reads (``takes``). A link moves answers whose read-as line names
    none of it (a key the tables are joined on, a value its mapping matches, a world route it opens), so each answer of
    such a workbook is listed: those naming a link were the only ones counted until the review of 2026-12-08."""
    linked = sorted({record["column"] for record in columns if record["joined"]}
                    | {record["column"] for record in keys} | {record["other_column"] for record in keys})
    if not linked:
        return []
    by_key = {record["column"] for record in keys} | {record["other_column"] for record in keys}
    out = []
    for qid in ids:
        row = records.get(qid)
        if row is None:
            continue
        read_as = row.get("read_as") or ""
        through = [column for column in linked if takes(read_as, column)]
        out.append({"id": qid, "book": str(book), "right": right_of(row), "linkless_right": right_of(linkless.get(qid)),
                    "links": through, "kinds": sorted({"key" if column in by_key else "knowledgebase" for column in through}),
                    "read_as": read_as})
    return out


def compared(answers: list[dict]) -> dict:
    """Right and wrong with the links, and the answers the links won and lost against the linkless replay."""
    return {"answers": len(answers), "right": sum(a["right"] is True for a in answers),
            "wrong": sum(a["right"] is False for a in answers),
            "right_without_links_wrong_with": sum(a["right"] is False and a["linkless_right"] is True for a in answers),
            "wrong_without_links_right_with": sum(a["right"] is True and a["linkless_right"] is False for a in answers)}


def summary_of(books: int, columns: list[dict], keys: list[dict], answers: list[dict]) -> dict:
    """A set's counts; ``distinct``: each workbook file's column once (the sidebar sends a workbook once a tab in view)."""
    joined = [c for c in columns if c["joined"]]
    distinct = {}
    for c in columns:
        distinct.setdefault((c["book"].split("'")[1] if c["book"].startswith("(") else c["book"], c["tab"], c["column"]), c)
    return {
        "workbooks": books, "columns_read": len(columns), "columns_joined": len(joined),
        "columns_named_by": dict(Counter(c.get("named_by") or "head" for c in columns if c["table_named"])),
        "joined_named_by": dict(Counter(c.get("named_by") or "head" for c in joined)),
        "distinct_columns": len(distinct), "distinct_joined": sum(c["joined"] for c in distinct.values()),
        "joined_by_table": dict(Counter(c["grounded_to"] for c in joined).most_common()),
        "keys": len(keys), "keys_by": dict(Counter(k["by"] for k in keys)),
        "keys_judged": dict(Counter(k["verdict"] or "unjudged" for k in keys)),
        "answers_on_linked_workbooks": compared(answers),
        "answers_through_a_link": compared([a for a in answers if a["links"]]),
        "misses": sum(c.get("misses", 0) for c in {c["book"]: c for c in (*columns, *keys)}.values())}


def served_records(path: Path | None) -> dict:
    if path is None or not path.exists():
        return {}
    opened = gzip.open(path, "rt", encoding="utf-8") if path.suffix == ".gz" else open(path, encoding="utf-8")
    with opened as lines:
        return {(row := json.loads(line))["id"]: row for line in lines if line.strip()}


def right_of(row: dict) -> bool | None:
    """A record's first answer right, whatever its mark: a served record's ``first_right``; a replay record's pick, the
    listed answer the engine's selection served first, as the replay saved it (regress/run_dev_decisions.py
    ``pick_right``). The
    replay's side was its label "right", which leaves out a right answer marked likely wrong or retried, so the links
    were credited with answers the linkless side gave too (the review of 2026-12-08)."""
    if row is None or row.get("miss"):          # a replay whose call was not recorded did not answer
        return None
    if "first_right" in row:
        return bool(row["first_right"])
    from regress.run_dev_decisions import pick_right
    return pick_right(row)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sets", default="freshdev,messy,wtq,databench,demo")
    parser.add_argument("--tag", default="ledger")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--served", nargs="*", default=[], help="SET=PATH: that set's served records in place of SERVED's")
    parser.add_argument("--linkless", type=Path, help="a regress.run_dev_decisions results folder of the same uploads, no links")
    parser.add_argument("--rejoin", action="store_true", help="read the tag's columns and keys again and join the answers anew (no link is built)")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--record", action="store_true", help="a body the recorded answers lack is sent to the Decisions API and kept in regress/sets/calls")
    args = parser.parse_args()
    out = ROOT / "regress" / "results" / "link_ledger" / args.tag
    out.mkdir(parents=True, exist_ok=True)
    if not args.rejoin:
        import torch
        torch.set_num_threads(args.threads)
        import engine.llm as llm
        from engine.kb_columns import kb_columns
        from engine.knowledge_query import KnowledgeQuery
        from engine.prepared import knowledge
        import datetime
        import os
        recorded = Recorded(args.record, f"{datetime.date.today().isoformat()}-ledger-{args.tag}-{os.getpid()}"
                            if args.record else "link-ledger-never-written")
        llm.DECISIONS_TRANSPORT = recorded
        capture = Capture()
        world = KnowledgeQuery()
        knowledge().base()
        kb_columns().warm()
        verdicts = judged()
    served = {**SERVED, **{part.split("=", 1)[0]: Path(part.split("=", 1)[1]) for part in args.served}}
    held = out / "summary.json"
    summary = json.loads(held.read_text(encoding="utf-8")) if held.exists() else {}
    for name in args.sets.split(","):
        started = time.time()
        records = served_records(served.get(name))
        linkless = {}
        if args.linkless is not None and (args.linkless / f"{name}.jsonl").exists():
            linkless = served_records(args.linkless / f"{name}.jsonl")
        books = workbooks(name, args.limit)
        if args.rejoin:
            columns, keys = (served_records_list(out / f"{name}.{kind}.jsonl") for kind in ("columns", "keys"))
            answers = [answer for book, _load, ids in books
                       for answer in answers_of(book, ids, [c for c in columns if c["book"] == str(book)],
                                                [k for k in keys if k["book"] == str(book)], records, linkless)]
        else:
            columns, keys, answers = [], [], []
            for at, (book, load, ids) in enumerate(books):
                try:
                    mine, taken = ledger_of(world, capture, recorded, book, load(), DEMO_AS_OF if name == "demo" else None, verdicts)
                except Exception as error:     # a workbook the client cannot send (the importer refuses it) has no links
                    print(f"{name} {book}: {type(error).__name__}: {str(error)[:160]}", flush=True)
                    continue
                columns += mine
                keys += taken
                answers += answers_of(book, ids, mine, taken, records, linkless)
                if (at + 1) % 10 == 0:
                    print(f"{name} {at + 1}/{len(books)} workbooks {round(time.time() - started)}s misses {recorded.misses}", flush=True)
        for kind, rows in (("columns", columns), ("keys", keys), ("answers", answers)):
            if args.rejoin and kind != "answers":
                continue
            with open(out / f"{name}.{kind}.jsonl", "w", encoding="utf-8", newline="\n") as sink:
                for row in rows:
                    sink.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        summary[name] = {**summary_of(len(books), columns, keys, answers), "seconds": summary.get(name, {}).get("seconds") if args.rejoin
                         else round(time.time() - started, 1)}
        print(json.dumps({"set": name, **summary[name]}, ensure_ascii=False), flush=True)
        held.write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return 0


def served_records_list(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


if __name__ == "__main__":
    raise SystemExit(main())
