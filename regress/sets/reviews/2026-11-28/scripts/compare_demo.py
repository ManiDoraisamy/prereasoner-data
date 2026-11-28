"""Demo gate: each independent reviewer's answer against the shipped expectation (tests/test_datasets.py EXPECTED for a
prompt, eval.txt for its follow-ups).
usage (repository root): python -X utf8 regress/sets/reviews/2026-11-28/scripts/compare_demo.py [--all]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
import json

from tests import test_datasets as gate

HERE = Path(__file__).resolve().parents[1] / "demo"
answers = {}
for path in sorted(HERE.glob("answers_*.json")):
    for row in json.loads(path.read_text(encoding="utf-8")):
        answers[(row["dataset"], int(row["n"]))] = row


def scalar(value):
    while isinstance(value, list) and len(value) == 1:
        value = value[0]
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", "").replace("%", "").replace("$", "").strip())
    except (ValueError, TypeError):
        return None


def table(value):
    if isinstance(value, dict) and "rows" in value:
        value = value["rows"]
    if isinstance(value, list):
        return [[str(cell) for cell in (list(row.values()) if isinstance(row, dict) else row if isinstance(row, list) else [row])] for row in value]
    return None


def rows_agree(answer, want):
    """The expected rows in order; a reviewer's extra columns to the right are ignored (as the gate's grader ignores them)."""
    got = table(answer)
    want = [[str(c) for c in row] for row in want]
    return got is not None and len(got) == len(want) and all(row[:len(wanted)] == wanted for row, wanted in zip(got, want))


out, counts = [], {"agree": 0, "disagree": 0, "fx_within_1pct": 0, "fx_beyond_1pct": 0, "missing": 0}
for name in sorted(gate.EXPECTED):
    folder = gate.DATASET_DIR / name
    kind, want = gate.EXPECTED[name]
    expectations = [(0, False, folder.joinpath("prompt.txt").read_text(encoding="utf-8").strip(), want, "fx" in kind)]
    for at, (question, expected, fx, chat) in enumerate(gate._eval_cases(folder) or [], 1):
        expectations.append((at, chat, question, expected, fx))
    for n, chat, question, expected, fx in expectations:
        said = answers.get((name, n))
        if said is None:
            counts["missing"] += 1
            continue
        answer = said["answer"]
        note = ""
        if expected is None:
            same = isinstance(answer, str) and answer.strip().lower() == "clarify"
        elif isinstance(expected, dict):
            same = rows_agree(answer, expected["rows"])
        elif isinstance(expected, list):
            same = rows_agree(answer, expected)
        else:
            got = scalar(answer)
            if got is None:
                same = False
            elif fx:
                off = abs(got - expected) / abs(expected) if expected else abs(got)
                same = off <= gate.FX_TOLERANCE
                note = f"fx off {off:.2%}"
                counts["fx_within_1pct" if off <= 0.01 else "fx_beyond_1pct"] += 1
            else:
                same = abs(got - expected) <= 0.01
        counts["agree" if same else "disagree"] += 1
        out.append({"dataset": name, "n": n, "chat": chat, "question": question, "expected": expected, "fx": fx, "reviewer": answer, "agree": same, "note": note,
                    "resolved": said.get("resolved"), "how": said.get("how"), "native": said.get("native"), "ambiguity": said.get("ambiguity"), "confidence": said.get("confidence")})
(HERE / "comparison.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
print(counts, "compared", len(out))
for r in out:
    if not r["agree"] or r["note"] or (r["ambiguity"] and "--all" in sys.argv):
        if r["agree"] and r["note"] and "--all" not in sys.argv and float(r["note"].split()[-1].rstrip("%")) <= 1.0:
            continue
        print(f"\n--- {r['dataset']} / {r['n']} {'chat ' if r['chat'] else ''}agree={r['agree']} {r['note']} conf={r['confidence']}\n  Q: {r['question']}\n  EXPECTED: {json.dumps(r['expected'], ensure_ascii=False)[:300]}{' (fx)' if r['fx'] else ''}"
              f"\n  REVIEWER: {json.dumps(r['reviewer'], ensure_ascii=False)[:300]}\n  resolved: {r['resolved']}\n  how: {str(r['how'])[:400]}\n  native: {json.dumps(r['native'], ensure_ascii=False)[:200]}\n  ambiguity: {r['ambiguity']}")
