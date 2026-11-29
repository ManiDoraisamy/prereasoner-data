"""Choose the set's questions from the candidates the blind check agreed with: up to four a workbook, two in each
register where the workbook has them, preferring a kind and an answer type the workbook does not have yet.

  checked.json  ->  selected.json   (the chosen candidates in order, each with its id)
The choice is deterministic: candidates are taken in the writers' order and ties keep that order.
usage: python -X utf8 select_questions.py     (prints counts only)"""
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PER_WORKBOOK = 4
PER_REGISTER = 2
PREFIX = "FU"


def choose(pool: list[dict], kinds_so_far: Counter, types_so_far: Counter) -> list[dict]:
    """Two of each register where the workbook has them, then a kind and an answer type the workbook lacks; ties go to
    the kind, then the answer type, the set holds fewest of so far (``kinds_so_far``, ``types_so_far``, updated here),
    then to the writers' order."""
    chosen, kinds, types, registers = [], set(), set(), Counter()
    pool = list(pool)
    while pool and len(chosen) < PER_WORKBOOK:
        def worth(candidate):
            return ((registers[candidate["register"]] < PER_REGISTER) * 4 + (candidate["kind"] not in kinds) * 2
                    + (candidate["answer_type"] not in types), -kinds_so_far[candidate["kind"]],
                    -types_so_far[candidate["answer_type"]], -pool.index(candidate))
        best = max(pool, key=worth)
        chosen.append(best)
        kinds.add(best["kind"])
        types.add(best["answer_type"])
        registers[best["register"]] += 1
        kinds_so_far[best["kind"]] += 1
        types_so_far[best["answer_type"]] += 1
        pool.remove(best)
    return sorted(chosen, key=lambda candidate: int(candidate["candidate_id"].rsplit("#", 1)[1]))


def main() -> None:
    checked = json.loads((ROOT / "checked.json").read_text(encoding="utf-8"))
    sources = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    selected, kinds_so_far, types_so_far = [], Counter(), Counter()
    for source in sources:
        pool = [c for c in checked if c["workbook_id"] == source["id"] and c["status"] == "agree"]
        selected.extend(choose(pool, kinds_so_far, types_so_far))
    for at, candidate in enumerate(selected):
        candidate["id"] = f"{PREFIX}-{at + 1:04d}"
    (ROOT / "selected.json").write_text(json.dumps(selected, indent=1, ensure_ascii=False), encoding="utf-8", newline="\n")
    per_book = Counter(c["workbook_id"] for c in selected)
    print("selected", len(selected), "from", len(per_book), "workbooks of", len(sources), "| per workbook", dict(sorted(Counter(per_book.values()).items())))
    for key in ("register", "kind", "answer_type"):
        print(key, dict(Counter(c[key] for c in selected).most_common()))
    domains = {s["id"]: s["domain"] for s in sources}
    print("domain", dict(Counter(domains[c["workbook_id"]] for c in selected)))
    print("workbooks without a question", sorted(s["id"] for s in sources if s["id"] not in per_book))


if __name__ == "__main__":
    main()
