"""The key detector as served (engine/relations.py discover_fks: the key head, then the Decisions API for a child with no
key at the threshold) on the held-out halves of Spider's and BIRD's training databases, in each reading, scored as
training/keys/fit.py scores the head. The head is a candidate (training.keys.fit) or the promoted one; the names' and
cells' bge-m3 vectors come from the experiment's store (training.keys.features Store); each Decisions call is answered from
the experiment's recorded calls (calls/, by the body's hash: regress/eval_sets.py CallStore), and with --record a body they
lack is sent to the API and kept.

The head alone is ``--ask-floor`` over 1 (no child is asked about); the Decisions API alone is ``--head-floor`` over 1
with ``--ask-floor 0`` (the head takes no key, and every candidate that holds the value floor of the child's values is
asked about), and with ``--value-floor`` at engine/relations.py CANDIDATE_SHARE it is asked about every candidate. A live
call that fails is counted (``failed``): its children are left out, as serving leaves them.

usage: python -m training.keys.measure EXPERIMENT [--head CANDIDATE.json] [--head-floor P] [--decide-floor P] [--ask-floor P]
                                          [--value-floor P] [--question TEXT] [--record]"""
from __future__ import annotations

import argparse
import json
import os
import time
from collections import Counter
from pathlib import Path

import engine.llm as llm
import engine.prepared as prepared
import engine.relations as relations
from engine.tables import normalize_tables
from training.keys import MEASURED
from training.keys.features import CORPORA, DATA, TESTS, UNDECLARED, Store, databases, held_out, key, reading, truth, verdicts


def main(argv: list[str] | None = None) -> None:
    from regress.eval_sets import CallStore

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("experiment")
    parser.add_argument("--head", type=Path)
    parser.add_argument("--decide-floor", type=float, help="the probability the Decisions API's choice must reach "
                                                             "(engine/relations.py DECIDE_FLOOR) for this measurement")
    parser.add_argument("--ask-floor", type=float, help="the head's probability a candidate needs for the Decisions API to be asked "
                                                          "about it (engine/relations.py ASK_FLOOR) for this measurement")
    parser.add_argument("--corpora", nargs="*", default=[], help="only these corpora (default: every fitted corpus and test)")
    parser.add_argument("--head-floor", type=float, help="the head's probability at which it takes a key without the API (the "
                                                           "head's own threshold) for this measurement")
    parser.add_argument("--value-floor", type=float, help="the share of a child's values a parent must hold for the Decisions API "
                                                            "to be asked about it (engine/relations.py VALUE_FLOOR) for this measurement")
    parser.add_argument("--question", help="the closed question asked of a child column (engine/relations.py KEY_QUESTION, "
                                           "with {column} and {table}) for this measurement")
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args(argv)
    if args.question:
        relations.KEY_QUESTION = args.question
    if args.decide_floor is not None:
        relations.DECIDE_FLOOR = args.decide_floor
    if args.ask_floor is not None:
        relations.ASK_FLOOR = args.ask_floor
    if args.value_floor is not None:
        relations.VALUE_FLOOR = args.value_floor
    folder = DATA / args.experiment
    if args.head:
        relations._HEAD = relations.KeyHead(args.head)
    if args.head_floor is not None:
        relations.key_head().threshold = args.head_floor
    prepared.WORD_ENCODER = Store(folder)
    calls = CallStore(folder / "calls", batch=f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}" if args.record else None)
    sent = Counter()
    live = llm.DECISIONS_TRANSPORT

    def transport(payload: bytes) -> dict:
        digest = llm.decision_hash(payload)
        held = calls.get(digest)
        if held is not None:
            sent["replayed"] += 1
            return held
        if not args.record:
            raise llm.LLMUnavailable(f"no recorded answer for {digest[:12]}: run with --record")
        try:
            answer = live(payload)
        except Exception:
            sent["failed"] += 1
            raise
        calls.keep(digest, answer)
        sent["sent"] += 1
        return answer

    llm.DECISIONS_TRANSPORT = transport
    labels, judged = truth(), verdicts()
    report = {}
    for corpus in (*CORPORA, *TESTS):     # the held-out half of each fitted corpus, and the test workbooks whole
        if args.corpora and corpus not in args.corpora:
            continue
        names = [db for db in databases(corpus) if corpus in TESTS or held_out(db["db"])]
        for mode in (("clean",) if corpus in UNDECLARED else MEASURED):
            counts = Counter()
            for db in names:
                tables = reading(db, mode)
                norm = normalize_tables([{"name": t["name"], "columns": t["columns"], "rows": t["rows"]} for t in tables])
                index = {table["name"]: at for at, table in enumerate(norm)}
                found = set()
                for edge in relations.discover_fks(norm):
                    a, b = index[edge["from_table"]], index[edge["to_table"]]
                    found.add(key(tables[a]["name"], tables[a]["original"][norm[a]["columns"].index(edge["from_col"])],
                                  tables[b]["name"], tables[b]["original"][norm[b]["columns"].index(edge["to_col"])]))
                expected = labels[(corpus, db["db"])]
                for k in found:
                    counts["right" if k in expected else "undecided" if judged.get((db["db"], *k)) == "undecided"
                           else "unjudged" if corpus in UNDECLARED and (db["db"], *k) not in judged else "wrong"] += 1
                counts["missed"] += len(expected - found)
            total = sum(len(labels[(corpus, db["db"])]) for db in names)
            report[f"{corpus}:{mode}"] = {**dict(counts), "of": total}
            print(f"{corpus:8s} {mode:8s} right {counts['right']:3d} wrong {counts['wrong']:3d} undecided {counts['undecided']:3d} "
                  f"never read {counts['unjudged']:3d} missed {counts['missed']:3d} of {total}   (Decisions calls: {dict(sent)})", flush=True)
    if prepared.WORD_ENCODER.added:
        prepared.WORD_ENCODER.save()
    name = (f"measure-{Path(args.head).stem if args.head else 'promoted'}-{relations.DECIDE_FLOOR:g}-ask{relations.ASK_FLOOR:g}"
            f"{'' if args.head_floor is None else f'-head{args.head_floor:g}'}"
            f"{'' if args.value_floor is None else f'-value{args.value_floor:g}'}{'-question' if args.question else ''}"
            f"{''.join('-' + corpus for corpus in args.corpora)}.json")
    (folder / name).write_text(json.dumps({"head": str(args.head or relations.KEY_HEAD), "head_floor": relations.key_head().threshold,
                                           "decide_floor": relations.DECIDE_FLOOR, "ask_floor": relations.ASK_FLOOR,
                                           "value_floor": relations.VALUE_FLOOR, "report": report, "calls": dict(sent)}, indent=1),
                                          encoding="utf-8")


if __name__ == "__main__":
    main()
