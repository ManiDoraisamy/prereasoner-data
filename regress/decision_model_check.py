"""Does another Decisions API model id return the probabilities the engine was measured on? Each recorded request
body of a pinned sample (one per line, the exact bytes engine/llm.py sent under the old id) is sent through the engine's
own transport (engine.llm.DECISIONS_TRANSPORT) to the old id, the new id, the old id again and the new id again.

The sample is checked before any call: its digest (sha256 of its decompressed bytes), its count of bodies and of closed
questions are the ones given; it is not empty; every body is a JSON object naming its questions, each with its options
(``criteria``), and no two bodies hash alike (engine.llm.decision_hash); every body has its answer recorded in the dev
references' store (regress/sets/calls), and that answer is whole. A sample that fails exits 2 and calls nothing.

An answer is whole when it holds exactly its body's questions and, for each, exactly its options (the set engine/llm.py
decide requires; an absent option is never read as 0), each probability and the confidence a finite number from 0 to 1,
and the choice one of the options. Two whole answers are identical when every probability and confidence is equal and
every choice and type is the same.

The gate is the new id: every body's answer whole and identical to its recorded answer, and identical again when asked
a second time; else the check exits 1, and the dev references and the mark formula must be measured and fitted again
on the new id (training/marks/). The old id's answers (to its record, to itself, to the new id) are controls, reported
on their own: once the provider retires the old id they fail, and the gate does not read them.

usage: python -m regress.decision_model_check OLD NEW BODIES OUT --sha256 HEX --bodies N --questions Q [--threads N]
       (GOOGLE_API_KEY in the environment)
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from engine import llm
from regress import eval_sets


class SampleError(ValueError):
    """The sample is not the one given, or is no sample: nothing is called."""


def _probability(value) -> bool:
    return (not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
            and 0.0 <= value <= 1.0)


def options_of(payload: bytes) -> dict[str, frozenset]:
    """Each question a body asks, with its options; SampleError for a body that is not one."""
    try:
        body = json.loads(payload)
    except ValueError:
        raise SampleError("a body is not JSON") from None
    questions = body.get("questions") if isinstance(body, dict) else None
    if not isinstance(questions, dict) or not questions or "model" not in body:
        raise SampleError("a body names no model or no questions")
    options = {}
    for name, question in questions.items():
        criteria = question.get("criteria") if isinstance(question, dict) else None
        if not isinstance(criteria, dict) or not criteria:
            raise SampleError(f"question {name!r} has no options")
        options[name] = frozenset(criteria)
    return options


def faults(answer, options: dict[str, frozenset]) -> list[str]:
    """What keeps an answer from being whole for its body's questions: nothing when it is."""
    answers = answer.get("answers") if isinstance(answer, dict) else None
    if not isinstance(answers, dict):
        return ["no answers"]
    found = []
    if set(answers) != set(options):
        found.append(f"questions {sorted(set(answers) ^ set(options))}")
    for name in sorted(set(answers) & set(options)):
        entry = answers[name]
        probabilities = entry.get("probabilities") if isinstance(entry, dict) else None
        if not isinstance(probabilities, dict) or set(probabilities) != options[name]:
            found.append(f"{name}: not its options")
            continue
        if not all(_probability(value) for value in probabilities.values()):
            found.append(f"{name}: a probability out of range")
        if not _probability(entry.get("confidence")):
            found.append(f"{name}: confidence out of range")
        if entry.get("choice") not in options[name]:
            found.append(f"{name}: choice not an option")
    return found


def compare(a: dict, b: dict, options: dict[str, frozenset]) -> dict:
    """Two whole answers to one body: the largest difference of a probability or the confidence, the questions whose
    choice or type differs, the questions compared."""
    worst, choices, types = 0.0, 0, 0
    for name in sorted(options):
        qa, qb = a["answers"][name], b["answers"][name]
        choices += qa["choice"] != qb["choice"]
        types += qa.get("type") != qb.get("type")
        worst = max([worst, abs(qa["confidence"] - qb["confidence"]),
                     *(abs(qa["probabilities"][o] - qb["probabilities"][o]) for o in options[name])])
    return {"largest_difference": worst, "choices_differ": choices, "types_differ": types, "questions": len(options)}


def identical(comparison: dict | None) -> bool:
    return (comparison is not None and comparison["largest_difference"] == 0.0 and comparison["choices_differ"] == 0
            and comparison["types_differ"] == 0)


def read_sample(bodies: Path, sha256: str, count: int, questions: int):
    """The sample's bodies, their questions' options and their recorded answers, checked as the module says."""
    with gzip.open(bodies, "rb") as source:
        raw = source.read()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != sha256:
        raise SampleError(f"sample sha256 {digest}, not {sha256}")
    lines = raw.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    if not lines:
        raise SampleError("the sample is empty")
    if any(not line.strip() for line in lines):
        raise SampleError("the sample has a blank line")
    hashes = [llm.decision_hash(line) for line in lines]
    if len(set(hashes)) != len(hashes):
        raise SampleError(f"{len(hashes) - len(set(hashes))} bodies repeat another")
    options = [options_of(line) for line in lines]
    store = eval_sets.CallStore(eval_sets.CALLS)
    recorded = [store.get(h) for h in hashes]
    missing = sum(r is None for r in recorded)
    if missing:
        raise SampleError(f"{missing} bodies have no recorded answer")
    broken = sum(bool(faults(r, o)) for r, o in zip(recorded, options))
    if broken:
        raise SampleError(f"{broken} recorded answers are not whole")
    asked = sum(len(o) for o in options)
    if (len(lines), asked) != (count, questions):
        raise SampleError(f"{len(lines)} bodies and {asked} questions, not {count} and {questions}")
    return lines, hashes, options, recorded, digest


def _ask(payload: bytes, model: str) -> dict:
    body = json.loads(payload)
    body["model"] = model
    try:
        return llm.DECISIONS_TRANSPORT(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    except llm.LLMUnavailable as error:
        return {"error": str(error)}


GATE = ("new_vs_recorded", "new_again_vs_new")
CONTROLS = ("old_vs_recorded", "old_again_vs_old", "new_vs_old")
PAIRS = {"new_vs_recorded": ("recorded", "new"), "new_again_vs_new": ("new", "new_again"),
         "old_vs_recorded": ("recorded", "old"), "old_again_vs_old": ("old", "old_again"), "new_vs_old": ("old", "new")}


def check(old: str, new: str, bodies: Path, sha256: str, count: int, questions: int, threads: int) -> dict:
    lines, hashes, options, recorded, digest = read_sample(bodies, sha256, count, questions)

    def one(index: int) -> dict:
        payload, asked = lines[index], options[index]
        answers = {"recorded": recorded[index]}
        for label, model in (("old", old), ("new", new), ("old_again", old), ("new_again", new)):
            answers[label] = _ask(payload, model)
        row = {"body": index, "hash": hashes[index], "unanswered": {}}
        for label in ("old", "new", "old_again", "new_again"):
            answer = answers[label]
            problem = [answer["error"]] if isinstance(answer, dict) and "error" in answer else faults(answer, asked)
            if problem:
                row["unanswered"][label] = problem
        for field, (left, right) in PAIRS.items():
            whole = all(side == "recorded" or side not in row["unanswered"] for side in (left, right))
            row[field] = compare(answers[left], answers[right], asked) if whole else None
        return row

    with ThreadPoolExecutor(max_workers=threads) as pool:
        rows = list(pool.map(one, range(len(lines))))

    def tally(field: str) -> dict:
        have = [row[field] for row in rows if row[field] is not None]
        return {"bodies": len(rows), "compared": len(have), "unanswered": len(rows) - len(have),
                "identical": sum(identical(h) for h in have),
                "largest_difference": max((h["largest_difference"] for h in have), default=None),
                "questions": sum(h["questions"] for h in have), "choices_differ": sum(h["choices_differ"] for h in have),
                "types_differ": sum(h["types_differ"] for h in have)}

    summary = {"old": old, "new": new,
               "sample": {"path": bodies.as_posix(), "sha256": digest, "bodies": len(lines), "distinct": len(set(hashes)),
                          "recorded": len(recorded), "questions": sum(len(o) for o in options)},
               **{field: tally(field) for field in GATE},
               "controls": {field: tally(field) for field in CONTROLS}}
    summary["gate"] = all(summary[field]["identical"] == len(lines) for field in GATE)
    return {"summary": summary, "rows": rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("old")
    parser.add_argument("new")
    parser.add_argument("bodies", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--sha256", required=True, help="the sample's digest: sha256 of its decompressed bytes")
    parser.add_argument("--bodies", dest="count", type=int, required=True, help="the sample's bodies")
    parser.add_argument("--questions", type=int, required=True, help="the closed questions its bodies ask")
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args(argv)
    try:
        record = check(args.old, args.new, args.bodies, args.sha256, args.count, args.questions, args.threads)
    except SampleError as error:
        print(f"sample refused: {error}")
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(record["summary"], indent=1))
    return 0 if record["summary"]["gate"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
