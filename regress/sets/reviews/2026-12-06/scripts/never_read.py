"""What moved on questions never read, beside the rows that were read (review of 2026-12-06).

usage (repository root): python regress/sets/reviews/2026-12-06/scripts/never_read.py

Reads committed records (``regress/sets/public/records``, ``regress/sets/frozen_reads``) and, for the keep gate's base
(its sets are read in totals only, so its per-question records are not committed), the replay's working copy
(``regress/results/public``; ``python -m regress.run_public --run 2026-12-05-gate-605293b5 --set SET --system engine``
on 605293b5 replays it from the committed calls). Prints totals: for each pair of runs of one set, the engine's first
answers right, the questions with a right reading listed, and the answers won and lost between the two with a
two-sided sign test. No question's text is printed.
"""
from __future__ import annotations

import gzip
import json
import math
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[5]
RECORDS = REPO / "regress" / "sets" / "public" / "records"
WORKING = REPO / "regress" / "results" / "public"
READS = REPO / "regress" / "sets" / "frozen_reads"

# (label, read while rules were written?, (run, set, system) then, (run, set, system) now)
PAIRS = (
    ("WikiTableQuestions test sample", "read since 2026-11-25", ("2026-11-26-s3a", "wtq-test", "engine"), ("2026-12-05-605293b5", "wtq-test", "prereasoner")),
    ("wtq-fresh3 (same tables, other questions)", "never read", ("2026-11-26-fresh3-base", "wtq-fresh3", "engine"), ("2026-12-05-gate-605293b5", "wtq-fresh3", "engine")),
    ("DataBench test", "read on 2026-11-26", ("2026-11-26-readings", "databench-test", "engine"), ("2026-12-05-605293b5", "databench-test", "prereasoner")),
    ("databench-unread (training's 368 after the find set)", "never read", ("2026-11-27-parts-unread-before", "databench-train", "engine"), ("2026-12-05-gate-605293b5", "databench-unread", "engine")),
    ("HiTab test sample", "never read (found on HiTab dev)", ("2026-12-02-hitab", "hitab-test", "prereasoner"), ("2026-12-05-605293b5", "hitab-test", "prereasoner")),
)
FROZEN = (
    ("the unseen set (208)", "fresh_unseen"),
    ("round three's judge half (186)", "fresh_judge"),
)


def rows(run: str, name: str, system: str) -> dict | None:
    for path, opener in ((RECORDS / run / name / f"{system}.jsonl.gz", gzip.open), (WORKING / run / name / f"{system}.jsonl", open)):
        if path.exists():
            with opener(path, "rt", encoding="utf-8") as source:
                return {row["id"]: row for row in map(json.loads, filter(str.strip, source))}
    return None


def sign_test(wins: int, losses: int) -> float:
    n, k = wins + losses, min(wins, losses)
    if n == 0:
        return 1.0
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def main() -> None:
    print("first answers of the engine alone; built = some listed reading returns the key's answer\n")
    for label, read, then, now in PAIRS:
        a, b = rows(*then), rows(*now)
        if a is None or b is None:
            print(f"{label}: {then[0] if a is None else now[0]} is not here (replay it: see the docstring)")
            continue
        ids = sorted(set(a) & set(b))
        right = [sum(bool(side[i]["engine"]) for i in ids) for side in (a, b)]
        built = [sum(side[i].get("right_at") is not None for i in ids) for side in (a, b)]
        wins = sum(1 for i in ids if b[i]["engine"] and not a[i]["engine"])
        losses = sum(1 for i in ids if a[i]["engine"] and not b[i]["engine"])
        print(f"{label} [{read}]: {len(ids)} questions; right {right[0]} -> {right[1]}; built {built[0]} -> {built[1]}; "
              f"won {wins}, lost {losses}, p {sign_test(wins, losses):.2f}   ({then[0]} -> {now[0]})")
    print()
    for label, name in FROZEN:
        print(f"{label}, every read of the engine (first answer right / after the owed retry / with every Retry):")
        for path in sorted(READS.glob("*.json")):
            read = json.loads(path.read_text(encoding="utf-8"))
            if read.get("set") != name or "system" in read:
                continue
            totals = read["totals"]
            print(f"   {read['date']} {read['tag']}: {totals['first_right']} / {totals['final_right']} / {totals.get('clicked_right', 'not read')}")


if __name__ == "__main__":
    sys.exit(main())
