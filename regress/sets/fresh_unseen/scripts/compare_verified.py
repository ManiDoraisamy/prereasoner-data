"""Each candidate's key beside the blind check's answer, by the set's own grader (regress.eval_sets.fresh_agree).

  candidates.json + verified/answers_K.json  ->  checked.json

  agree          the check's answer is the key (or the form the sheet writes it in), and any other reading it named
                 gives the key too
  other reading  the check's answer is the key, and it named another reading whose answer is another or none
  key is other   the check's own answer differs, and the key equals the reading it named second
  disagree       the check's answer differs from the key
  problem        the check could not answer from the workbook
  unchecked      the check returned nothing for it
usage: python -X utf8 compare_verified.py     (prints counts only)"""
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from regress.eval_sets import fresh_agree  # noqa: E402


def same(answer_type, answer, candidate) -> bool:
    forms = [candidate["gold"]] + ([candidate["gold_as_written"]] if candidate.get("gold_as_written") not in (None, "") else [])
    return any(fresh_agree(answer_type, answer, form) for form in forms)


def main() -> None:
    candidates = [c for c in json.loads((ROOT / "candidates.json").read_text(encoding="utf-8")) if not c["problem"]]
    checks = {}
    for path in sorted((ROOT / "verified").glob("answers_*.json")):
        for row in json.loads(path.read_text(encoding="utf-8")):
            checks[row["candidate_id"]] = row
    adjudications = ROOT / "adjudications.json"
    adjudicated = json.loads(adjudications.read_text(encoding="utf-8")) if adjudications.exists() else {}
    outcome = Counter()
    for candidate in candidates:
        check = checks.get(candidate["candidate_id"])
        answer_type = candidate["answer_type"]
        if check is None:
            status = "unchecked"
        elif check.get("answer") is None:
            status = "problem"
        elif same(answer_type, check["answer"], candidate):
            other = check.get("other_answer")
            # a named second reading drops the question unless its answer is the key too; one the check could not
            # answer (null) is a second reading all the same
            status = "other reading" if check.get("other_reading") and (other is None or not same(answer_type, other, candidate)) else "agree"
        elif check.get("other_answer") is not None and same(answer_type, check["other_answer"], candidate):
            status = "key is other"
        else:
            status = "disagree"
        candidate["check"] = check
        held = adjudicated.get(candidate["candidate_id"])
        if held:     # a reading the check described in its notes without naming it (adjudications.json, with its reason)
            status = held["status"]
            candidate["adjudication"] = held["why"]
        candidate["status"] = status
        outcome[status] += 1
    (ROOT / "checked.json").write_text(json.dumps(candidates, indent=1, ensure_ascii=False), encoding="utf-8", newline="\n")
    print("checked", len(candidates), dict(outcome))
    for key in ("register", "kind", "answer_type"):
        table = Counter((c[key], c["status"] == "agree") for c in candidates)
        print(key, {name: f"{table[(name, True)]}/{table[(name, True)] + table[(name, False)]}" for name in sorted({k for k, _ in table})})
    books = Counter(c["workbook_id"] for c in candidates if c["status"] == "agree")
    every = {c["workbook_id"] for c in candidates}
    print("workbooks", len(every), "| agreed questions per workbook", dict(sorted(Counter(books[b] for b in every).items())))
    same_sheet = sum(1 for c in candidates if c["status"] == "agree" and str((c["check"] or {}).get("sheet", "")).strip() == str(c["sheet"]).strip())
    print("agreed on the writer's sheet", same_sheet, "of", outcome["agree"])


if __name__ == "__main__":
    main()
