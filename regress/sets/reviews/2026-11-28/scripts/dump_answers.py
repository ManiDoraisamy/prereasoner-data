"""The engine's own first answer to every question of a dev set, replayed through the one selection on the recorded
API answers (never a new call), with its rows kept: what the as-served records leave out.
usage (repository root): python -X utf8 regress/sets/reviews/2026-11-28/scripts/dump_answers.py SET {whole|sidebar|upload} OUT.json [IDS.json]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
import json

import engine.llm as llm
import regress.run_dev_decisions as dev
from engine.prepared import scratch_database
from engine.tables import TableQuery
from regress import eval_sets

name, way, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
upload = None if way == "whole" else ("sidebar" if way == "sidebar" and dev.UPLOADS[name] == "file" else dev.UPLOADS[name])
replay = dev.Replay(eval_sets.CallStore(eval_sets.CALLS, "review-scratch"), out.parent / "replay_misses", False)
llm.DECISIONS_TRANSPORT = replay
retry_store = eval_sets.CallStore(dev.RETRY_CALLS, "review-scratch")


def recorded_retry(payload: bytes) -> dict:
    """The retry's recorded answer by body hash; a body no record holds is never sent."""
    held = retry_store.get(llm.decision_hash(payload))
    if held is None:
        raise dev.ReplayMiss("retry " + llm.decision_hash(payload))
    return held


llm.QUERY_TRANSPORT = recorded_retry
planner = TableQuery()
done = []


def plain(value):
    return value if isinstance(value, (int, float, str, bool)) or value is None else str(value)


wanted = set(json.loads(Path(sys.argv[4]).read_text(encoding="utf-8"))) if len(sys.argv) > 4 else None
for item in dev.items_of(name, None):
    if wanted is not None and item.id not in wanted:
        continue
    row = {"id": item.id, "question": item.question}
    try:
        tables = dev.tables_of(item, upload)
        with scratch_database():
            selection = planner.select_query(item.question, tables)
            shown = selection.selected if selection.selected is not None else selection.erred
            rows = [list(map(plain, r)) for r in (selection.answer(shown) if shown is not None else ())]
            listed = []
            for at, candidate in enumerate(selection.pool):
                answer = [list(map(plain, r)) for r in selection.answer(at)]
                listed.append({"at": at, "right": dev.graded(item, answer), "read_as": candidate.evidence[0][:400], "rows": answer[:6],
                               "p": (selection.probabilities or {}).get(f"r{at:02d}")})
            row.update({"kind": dev.kind_of(selection), "confidence": selection.confidence, "shown": shown, "rows": rows[:40], "row_count": len(rows),
                        "right": dev.graded(item, rows), "read_as": selection.pool[shown].evidence[0][:400] if shown is not None else None,
                        "listed_right": [c for c in listed if c["right"]][:3], "listed": len(listed),
                        "top": sorted(listed, key=lambda c: -(c["p"] or 0))[:4]})
            if selection.selected is None:      # very likely wrong: served with the retry's answer in its place
                try:
                    row["retry"] = dev.retry_row(planner, item, selection)
                    row["retry"]["rows"] = [list(map(plain, r)) for r in row["retry"]["rows"]]
                except dev.ReplayMiss as miss:
                    row["retry"] = {"outcome": f"not recorded for this code ({miss})"}
                except Exception as error:      # noqa: BLE001
                    row["retry"] = {"outcome": f"{type(error).__name__}: {str(error)[:200]}"}
    except dev.ReplayMiss as miss:
        row["error"] = f"replay miss {miss}"
    except dev.UploadRefused as refused:
        row["error"] = f"upload refused: {refused}"
    except Exception as error:      # noqa: BLE001
        row["error"] = f"{type(error).__name__}: {str(error)[:300]}"
    done.append(row)
    print(item.id, row.get("kind"), row.get("right"), row.get("error", ""), flush=True)
out.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
print("right", sum(bool(r.get("right")) for r in done), "of", len(done), "errors", sum("error" in r for r in done))
