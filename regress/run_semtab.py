"""SemTab's Tough Tables (2T_WD; Zenodo 7419275; 180 tables, 667,244 cell targets, 540 column targets) through the
knowledgebase join as served, scored by SemTab 2020's own precision, recall and F1 (regress/eval_sets.py
``semtab_cea_score``, ``semtab_cta_score``).

Each table is read as a client's CSV gives it (engine/tables.py csv_table, normalize_tables) and prepared as serving
prepares a request's table (engine/knowledge_query.py KnowledgeQuery.prepare_table): the typed column head lists
each column's tables (engine/kb_columns.py KbColumns.candidates: that of the most specific type it fires that has one,
then those of the types under a fired type, then those of the other fired types; where it lists none but leans to a
type, the table of the Decisions API's type when the head leans to it: ``leans``, ``decide_types``), the column joins
the first of them half of whose cells have a word of it (``join_columns``, ``shares``), and each cell of a
joined column takes its word (``match``: nearest by meaning, else the Decisions API's choice among its nearest
entities) and the knowledgebase rows that word names (engine/entities.py _nearest_rows, engine/knowledge_query.py
_resolve_world_qids).

* CTA, named: a target column's annotation is the Wikidata class (knowledgebase."types") of the table the head
  names for it (``named_by``: the columns the head named and those its fallback, the Decisions API, named).
* CTA, joined: the same for the columns that join the table they are named (the share gate passed).
* CEA, served: a target cell's QID is the entity serving joins its row to: in a city column whose rows hold a key
  column (a country or state column the knowledgebase's keys tie to it, engine/knowledge_query.py _row_context) the
  city the join pins for the (cell, the row's key cell) pair, and none where the pair has none, as the join drops
  that row (engine/entities.py context_column, _city_disamb_pairs); in another city column the city its word names
  that serving picks (_city_pairs, city_of); in a country or state column its canonical name's QID (_name_pairs,
  _canonical_names); in a column of any other table its word's QID (_resolve_world_qids); a cell of a column that
  joins nothing has none.
* CEA, served, by decider: the served cells split by what chose each one's word (``decided_cells``): its nearest word
  by meaning (the knowledgebase's word vectors at their floors) or, for a cell meaning left unmatched, the Decisions
  API, the head's fallback; each part's precision is its own.
* CEA, served, by cell: the same with one entity per city cell, the pick of most of its rows (_city_pairs), as the
  runs before 2026-12-02 scored every city column; kept to compare with them.
* CEA, given the table (an oracle ablation, labelled so: it reads the ground truth's types): each column the ground
  truth types is listed the one of our tables SemTab's CTA score rates highest for its types alone (none where none
  scores), in place of the head's list; every other column, and a composite column's fields, is listed the head's own.
  The columns then join and their cells are matched and looked up exactly as served (``given_head``). It measures what
  a right table on the typed columns would change, the row keys beside them as served; scored on all targets and on
  the cells of the columns given a table.
* Coverage: the target cells one of whose QIDs knowledgebase."words" holds as an entity of the head's tables, and the
  target columns one of those tables' classes earns a CTA score for (the best each column can get).

The knowledgebase is read through a read-only session (PGOPTIONS default_transaction_read_only). The Decisions API's
answers are replayed by request-body hash from regress/sets/semtab/calls (``--record`` sends a body the store lacks and
keeps its answer). Which cells a Decisions call asks about depends on the cells asked before in the process (the
reader's memo), so a replay is a whole run in table order: ``--resume`` and ``--limit`` are for recording only.

usage: python -m regress.eval_sets fetch semtab_2t
       python -m regress.run_semtab [--tag T] [--record] [--threads 8] [--limit N] [--resume]

Writes regress/results/semtab/<tag>/: progress.jsonl (each table's typing records and annotations), totals.json.
"""
from __future__ import annotations

import os

os.environ["PGOPTIONS"] = f"{os.environ.get('PGOPTIONS', '')} -c default_transaction_read_only=on".strip()

import argparse
import contextlib
import datetime
import json
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import torch

import engine.kb_columns as kb_columns_module
import engine.llm as llm
from engine import config
from engine.entities import WORLD_TABLE_TYPE
from engine.prepared import TablePreparation
from engine.relations import request_memo
from engine.request_state import request_scope
from engine.tables import csv_table, normalize_tables
from regress import eval_sets
from regress.run_dev_decisions import Replay

ROOT = Path(__file__).resolve().parents[1]
CALLS = eval_sets.SETS / "semtab" / "calls"
RESULTS = ROOT / "regress" / "results" / "semtab"
KB_ARTIFACTS = ("kb_table_head.npz", "kb_words/scale.npy", "kb_words/vectors.npy", "kb_words/words.json")


def classes(world) -> dict[str, str]:
    """The tables the head's types may join, each with the Wikidata class knowledgebase."types" names it by."""
    from engine.kb_columns import kb_columns
    return {label: world._type_qid(label) for label in sorted(set(kb_columns().table_of.values()))}


def given_tables(truth: dict, ancestors: dict, descendants: dict, held: dict[str, str]) -> dict:
    """Each target column's table of ours that SemTab's CTA score rates highest for its ground-truth types, with that
    score, where one scores above zero: {(table, column): (label, score)}; a tie goes to the label first in order."""
    out = {}
    for column, types in truth.items():
        for label, qid in sorted(held.items()):
            score = eval_sets.semtab_cta_column(types, qid, ancestors, descendants) if qid else 0.0
            if score > out.get(column, (None, 0.0))[1]:
                out[column] = (label, score)
    return out


def coverage(world, data: dict, held: dict[str, str], given: dict) -> dict:
    """What the knowledgebase's tables hold of the targets at all: the target cells (and distinct target entities) one
    of whose QIDs knowledgebase."words" holds as an entity of the head's tables, by table; the target columns one of
    the tables' classes scores for, exactly (1.0) or in part, and the sum of those best scores (CTA recall's ceiling)."""
    qids = sorted({qid for entities in data["cea"].values() for qid in entities if qid.lower() != "nil"})
    found: dict[str, set] = {}
    cursor = world._rconn().cursor()
    for start in range(0, len(qids), 5000):
        cursor.execute('SELECT DISTINCT qid, type FROM knowledgebase."words" WHERE qid = ANY(%s) AND type = ANY(%s)',
                       (qids[start:start + 5000], sorted(held)))
        for qid, kind in cursor.fetchall():
            found.setdefault(qid, set()).add(kind)
    cells, entities, by_table = 0, set(), Counter()
    for entity in data["cea"].values():
        kinds = sorted({kind for qid in entity for kind in found.get(qid, ())})
        if kinds:
            cells += 1
            entities.add(entity)
            by_table[kinds[0] if len(kinds) == 1 else "+".join(kinds)] += 1
    scores = [score for _label, score in given.values()]
    return {"cells": cells, "cell_targets": len(data["cea"]), "entities": len(entities),
            "entity_targets": len(set(data["cea"].values())), "cells_by_table": dict(by_table.most_common()),
            "columns_exact": sum(1 for score in scores if score == 1.0), "columns_partial": sum(1 for score in scores if 0 < score < 1),
            "column_targets": len(data["cta"]), "cta_ceiling": sum(scores),
            "columns_by_table": dict(Counter(label for label, _score in given.values()).most_common())}


@contextlib.contextmanager
def given_head(world, named: dict[str, str], untyped: set[str] = frozenset()):
    """The ablation's head: each column the ground truth types is listed the table of ours its types score highest for
    (``named``, {column: table}) alone, or none where no table of ours scores (``untyped``), and leans nowhere (no
    Decisions question names its type); every other column, a composite column's fields among them, is listed and leans
    as the head lists and leans (``KbColumns.candidates``, ``leans``, which serving's preparation reads). A listed table
    joins by serving's own rule (``join_columns``: CELL_SHARE of the column's cells its words), so the ablation measures
    what a right table on the typed columns would change, the row keys and fields beside them as served."""
    reader = kb_columns_module.kb_columns()
    own, own_leans = reader.candidates, reader.leans

    def listed(header_cells):
        return [[(named[column], 1.0)] if column in named else [] if column in untyped else found
                for (column, _cells), found in zip(header_cells, own(header_cells))]

    def leaning(header_cells):
        return [{} if column in named or column in untyped else lean
                for (column, _cells), lean in zip(header_cells, own_leans(header_cells))]
    reader.candidates, reader.leans = listed, leaning
    try:
        yield
    finally:
        del reader.candidates, reader.leans


def entities_of(world, table: dict, preparation: TablePreparation) -> tuple[dict[str, dict], dict[str, tuple]]:
    """The entity each cell of each joined column is, read from ``preparation`` by serving's own pairs (_city_pairs,
    _name_pairs: the mapping the request's links join through) and its non-geographic matches: {column: {cell: QID}};
    and, for a city column whose join pins each (cell, row's key cell) pair (context_column, _city_disamb_pairs),
    {column: (the key column, {(cell, key cell): QID})}. A composite column's cell is the entity its head field names
    (its ``identity``), not the entity a field of it joins ('Adair County, Kentucky' joins the state table as Kentucky
    and is no state)."""
    world._prepared = lambda _table: preparation
    out, pinned = {}, {}
    try:
        for (_name, column), world_table in sorted(preparation.routes.items()):
            identity = preparation.columns.get(column, {}).get("identity")
            if WORLD_TABLE_TYPE.get(world_table) == "city":
                out[column] = dict(identity) if identity is not None else dict(world._city_pairs([table], table["name"], column))
                key = world.context_column([table], table["name"], column) if identity is None else None
                if key:
                    pinned[column] = (key, dict(world._city_disamb_pairs([table], table["name"], column, key)))
            else:
                names = preparation.columns.get(column, {}).get("names", {})
                pairs = identity.items() if identity is not None else world._name_pairs([table], table["name"], column)
                out[column] = {cell: (names.get(key) or {}).get("qid") if key else None for cell, key in pairs}
        for column, held in sorted(preparation.nongeo.items()):
            out[column] = dict(held["matches"])
    finally:
        del world._prepared
    return {column: {cell: qid for cell, qid in cells.items() if qid} for column, cells in out.items()}, pinned


def decided_cells(table: dict, preparation: TablePreparation) -> dict[str, list[str]]:
    """Each joined column's cells whose word the Decisions API chose (engine/kb_columns.py ``KbColumns.chosen``: a cell
    meaning left unmatched), not their nearest by meaning, a cell read as itself or by its head field: {column:
    [cell, ...]}. Read right after the table's preparation, while the process's memo holds its cells."""
    from engine.kb_columns import head_field
    reader = kb_columns_module.kb_columns()
    kinds = {column: WORLD_TABLE_TYPE.get(world) for (_name, column), world in preparation.routes.items()}
    kinds.update({column: held["label"] for column, held in preparation.nongeo.items()})
    out = {}
    for column, kind in sorted(kinds.items()):
        at = table["columns"].index(column)
        cells = {str(row[at]).strip() for row in table["rows"] if at < len(row) and str(row[at]).strip()}
        chosen = reader.chosen(kind, cells | {head_field(cell) for cell in cells}) if kind else set()
        picked = sorted(cell for cell in cells if cell in chosen or head_field(cell) in chosen)
        if picked:
            out[column] = picked
    return out


def asked_cells(table: dict, preparation: TablePreparation) -> list[list]:
    """Each joined column's cells meaning left unmatched and the Decisions API was asked about (``KbColumns.match``), a
    cell read as itself or by its head field: [column, cell, meaning's nearest entity (canonical name), its cosine, the
    API's choice or None]. What a lower floor (``KbColumns.floors``) would let meaning decide, beside what the API chose.
    Read right after the table's preparation, from the process's memo (a cell it has let go of is left out)."""
    from engine.kb_columns import head_field
    reader = kb_columns_module.kb_columns()
    kinds = {column: WORLD_TABLE_TYPE.get(world) for (_name, column), world in preparation.routes.items()}
    kinds.update({column: held["label"] for column, held in preparation.nongeo.items()})
    out = []
    for column, kind in sorted(kinds.items()):
        if not kind:
            continue
        at = table["columns"].index(column)
        cells = {str(row[at]).strip() for row in table["rows"] if at < len(row) and str(row[at]).strip()}
        with reader._memo_lock:
            for cell in sorted(cells | {head_field(cell) for cell in cells}):
                top = reader._memo.get((kind, cell))
                if (kind, cell) in reader._chosen and top:
                    _surface, name, cosine = top[0]
                    out.append([column, cell, name, round(float(cosine), 4), reader._chosen[(kind, cell)]])
    return out


def annotate(cells: dict, table: dict, targets: list, found: tuple[dict, dict], by_row: bool = True) -> dict[str, str]:
    """The targets' QIDs: {"row,column": QID} for each target (row counting the header as 0) whose cell has one; a
    pinned city column's (``entities_of``) by its row's pair unless ``by_row`` is off."""
    found, pinned = found
    out = {}
    for row, column in targets:
        name = table["columns"][column]
        cell = str(cells[row - 1][column])
        if by_row and name in pinned:
            key, pairs = pinned[name]
            at = table["columns"].index(key)
            qid = pairs.get((cell, str(cells[row - 1][at]))) if at < len(cells[row - 1]) else None
        else:
            qid = found.get(name, {}).get(cell)
        if qid:
            out[f"{row},{column}"] = qid
    return out


def measure(world, tid: str, text: str, targets: list, given: dict, typed: list[int] = ()) -> dict:
    """One table: its preparation as served and its cells given the ground truth's tables (``given``) on the columns
    it types (``typed``, by position)."""
    table = normalize_tables([csv_table(text, tid)])[0]
    started = time.time()
    preparation = world._prepared(table)
    found = entities_of(world, table, preparation)
    served = annotate(table["rows"], table, targets, found)
    by_cell = annotate(table["rows"], table, targets, found, by_row=False)
    decided = {column: set(cells) for column, cells in decided_cells(table, preparation).items()}
    asked = asked_cells(table, preparation)
    served_seconds = time.time() - started
    named = {table["columns"][column]: label for (_t, column), (label, _score) in given.items()}
    oracle = {}
    if named:
        with given_head(world, named, {table["columns"][column] for column in typed} - set(named)):
            record = world.prepare_table(table)
        oracle = annotate(table["rows"], table, targets, entities_of(world, table, TablePreparation("given", "given", record)))
    by_api = sorted(key for key in served
                    if str(table["rows"][int(key.split(",")[0]) - 1][int(key.split(",")[1])]).strip()
                    in decided.get(table["columns"][int(key.split(",")[1])], ()))
    return {"table": tid, "typing": preparation.typing, "served": served, "served_by_cell": by_cell, "given": oracle,
            "served_by_decisions": by_api, "asked": asked, "columns": table["columns"], "seconds": round(served_seconds, 2),
            "given_seconds": round(time.time() - started - served_seconds, 2)}


def totals(data: dict, held: dict[str, str], given: dict, measured: list[dict]) -> dict:
    """SemTab's scores of the measured tables' annotations, over the measured tables' targets."""
    done = {row["table"] for row in measured}
    cea = {cell: entity for cell, entity in data["cea"].items() if cell[0] in done}
    cta = {column: types for column, types in data["cta"].items() if column[0] in done}
    named, joined, sources, served, by_cell, oracle, by_api = {}, {}, Counter(), {}, {}, {}, set()
    for row in measured:
        by_api.update((row["table"], *map(int, key.split(","))) for key in row.get("served_by_decisions", ()))
        at = {name: index for index, name in enumerate(row["columns"])}
        for record in row["typing"]:
            column = (row["table"], at[record["column"]])
            if record.get("table_named") and column in cta:
                named[column] = held[record["table_named"]]
                sources[record["named_by"]] += 1
                if record["joined"]:
                    joined[column] = held[record["table_named"]]
        for into, kept in ((served, row["served"]), (by_cell, row.get("served_by_cell", row["served"])), (oracle, row["given"])):
            for key, qid in kept.items():
                r, c = map(int, key.split(","))
                into[(row["table"], r, c)] = qid
    given_cea = {cell: entity for cell, entity in cea.items() if (cell[0], cell[2]) in given}
    return {
        "tables": len(done),
        "cta_named": eval_sets.semtab_cta_score(cta, named, data["ancestors"], data["descendants"]) | {"named_by": dict(sources)},
        "cta_joined": eval_sets.semtab_cta_score(cta, joined, data["ancestors"], data["descendants"]),
        "cea_served": eval_sets.semtab_cea_score(cea, served),
        "cea_served_by_decider": {
            "meaning": eval_sets.semtab_cea_score(cea, {cell: qid for cell, qid in served.items() if cell not in by_api}),
            "decisions": eval_sets.semtab_cea_score(cea, {cell: qid for cell, qid in served.items() if cell in by_api})},
        "cea_served_by_cell": eval_sets.semtab_cea_score(cea, by_cell),
        "cea_given_table": eval_sets.semtab_cea_score(cea, oracle),
        "cea_given_table_on_its_columns": eval_sets.semtab_cea_score(given_cea, oracle),
        "seconds": round(sum(row["seconds"] for row in measured), 1),
        "given_seconds": round(sum(row["given_seconds"] for row in measured), 1),
    }


def provenance(args, replay: Replay) -> dict:
    """What the run read: the code, the ground truth, the weights, the knowledgebase (its entity version: the last
    refresh of a table entity matching reads, knowledgebase."schedule"; and the export the word vectors were built
    from) and the Decisions API's answers."""
    from engine.kb_columns import kb_columns
    from engine.prepared import knowledge
    manifest = json.loads((ROOT / "engine" / "data" / "weights_manifest.json").read_text(encoding="utf-8"))
    run = lambda *command: subprocess.run(command, capture_output=True, text=True, cwd=ROOT).stdout.strip()   # noqa: E731
    words = json.loads((config.DATA_DIR / "kb_words" / "words.json").read_text(encoding="utf-8"))
    return {"commit": run("git", "rev-parse", "HEAD"), "dirty": bool(run("git", "status", "--porcelain", "--untracked-files=no")),
            "dataset": eval_sets.SOURCES["semtab_2t"], "weights_revision": manifest["revision"],
            "knowledgebase_entity_version": knowledge().versions()[1].split("|")[0],
            "words_export_sha256": words.get("words_export_sha256"), "head_types": len(kb_columns().types), "head_tables": len(set(kb_columns().table_of.values())),
            "artifacts": {name: manifest["files"][name] for name in KB_ARTIFACTS},
            "decisions_model": config.DECISIONS_MODEL, "decisions_calls": len(replay.used),
            "flags": {"record": args.record, "limit": args.limit, "resume": args.resume, "threads": args.threads}}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", default="run")
    parser.add_argument("--record", action="store_true", help="a body the recorded answers lack is sent to the Decisions API and kept in regress/sets/semtab/calls")
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--limit", type=int, help="the first N tables in order (recording only: not a replay)")
    parser.add_argument("--resume", action="store_true", help="skip the tables already measured under the tag (recording only: not a replay)")
    args = parser.parse_args()
    torch.set_num_threads(args.threads)
    from engine.knowledge_query import KnowledgeQuery
    out = RESULTS / args.tag
    out.mkdir(parents=True, exist_ok=True)
    replay = Replay(eval_sets.CallStore(CALLS, f"{datetime.date.today().isoformat()}-{args.tag}-{os.getpid()}"), out / "misses", args.record)
    llm.DECISIONS_TRANSPORT = replay
    data = eval_sets.semtab_2t()
    world = KnowledgeQuery()
    held = classes(world)
    given = given_tables(data["cta"], data["ancestors"], data["descendants"], held)
    covered = coverage(world, data, held, given)
    print("coverage", json.dumps(covered), flush=True)
    targets: dict[str, list] = {}
    for tid, row, column in sorted(data["cea"]):
        targets.setdefault(tid, []).append((row, column))
    typed: dict[str, list] = {}
    for tid, column in sorted(data["cta"]):
        typed.setdefault(tid, []).append(column)
    progress = out / "progress.jsonl"
    measured = [json.loads(line) for line in progress.read_text(encoding="utf-8").splitlines() if line.strip()] if args.resume and progress.exists() else []
    if not args.resume:
        progress.write_text("", encoding="utf-8")
    done = {row["table"] for row in measured}
    order = sorted(data["tables"])[:args.limit] if args.limit else sorted(data["tables"])
    root = eval_sets._semtab_root()
    for n, tid in enumerate(order, 1):
        if tid in done:
            continue
        split = data["tables"][tid]["split"]
        text = (root / split / "tables" / f"{tid}.csv").read_text(encoding="utf-8")
        own = {column: value for column, value in given.items() if column[0] == tid}
        with request_scope(), request_memo():
            world.begin_request()
            try:
                row = measure(world, tid, text, targets.get(tid, []), own, typed.get(tid, []))
            finally:
                world.end_request()
        measured.append(row)
        with open(progress, "a", encoding="utf-8", newline="\n") as sink:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"[{n}/{len(order)}] {tid} {split} rows={len(data['tables'][tid]['rows'])} served={len(row['served'])} "
              f"given={len(row['given'])} {row['seconds']}s+{row['given_seconds']}s calls={len(replay.used)}", flush=True)
    result = {"coverage": covered, **totals(data, held, given, measured), "provenance": provenance(args, replay)}
    (out / "totals.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({key: value for key, value in result.items() if key != "provenance"}, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
