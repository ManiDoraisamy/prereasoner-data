"""wtq_key_as_written.py [--test]: WikiTableQuestions' and HiTab's graders before and after a key is looked for as the
result writes it (spider/results/RESULTS.md, the entry of 2026-12-29 on WikiTableQuestions' grader).

Before: the reading both graders took from 2026-12-25 until that change, the first column of the key's kind and
nothing else (regress/answers.py answer_readings without its key). After: the checkout's graders.

Without --test it reads the training split alone (dev's questions and the find sets are of it; no test question):

  the kinds of the split's keys, to WikiTableQuestions' evaluator and as their tables write them;
  a result that is the key's own text, counted wrong: alone, before a text cell, before a number, after a text cell;
  the kept training runs' recorded answers (regress/sets/public/records/*/wtq-train*/engine.jsonl.gz): the published
  evaluator alone on each row's first cell beside both graders, every question whose grade moves, and what is left,
  the answers counted wrong that hold their key, as written, in a later column. A record keeps three rows of its
  answer, four cells a row and sixty characters a cell (regress/run_public.py _first): a kept answer under those is
  the whole answer and its grade here is the grade a run gives; a longer one is marked cut;
  HiTab's dev sample: its keys' own text, and the kept runs' answers under both graders;
  the graders this change leaves alone, fresh dev's and DataBench dev's: each key's own text under its grader.

With --test it prints totals and nothing of any question: the public test samples' kept answers (fix-d081964f, and
Neon's and Opus's of 2026-11-22-benchmark with the grades launch-12367052 gave their queries run again) under the
checkout's graders. A kept answer holds three rows at the most (regress/run_public.py _first), and the checkout's
graders only add readings, so a count is a floor: a right stays right, and a wrong whose kept answer is now taken is
counted right."""
import argparse
import ast
import collections
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
from regress import answers, eval_sets
from regress import wtq_evaluator as evaluator

RECORDS = eval_sets.SETS / "public" / "records"
SHAPES = {"alone": lambda text: [text], "before a text cell": lambda text: [text, "beside"],
          "before a number": lambda text: [text, 2008.0], "after a text cell": lambda text: ["beside", text]}
NAMES = {answers.NUMBER: "number", answers.TEXT: "text", answers.FIRST: "date or mixed"}


def packed(path):
    with gzip.open(path, "rt", encoding="utf-8") as source:
        for line in source:
            if line.strip():
                yield json.loads(line)


def written(value) -> str:
    return str(int(value) if isinstance(value, float) and value.is_integer() else value)


def wtq_key(target: str, canon: str):
    """(the key's strings, the evaluator's reading of them, the kind that reading names): as eval_sets.wtq_grader."""
    strings = evaluator.tsv_unescape_list(target)
    canons = evaluator.tsv_unescape_list(canon) if canon else None
    gold = evaluator.to_value_list(strings, canons if canons and len(canons) == len(strings) else None)
    kind = (answers.NUMBER if all(isinstance(value, evaluator.NumberValue) for value in gold)
            else answers.TEXT if all(isinstance(value, evaluator.StringValue) for value in gold) else answers.FIRST)
    return strings, gold, kind


def takes(gold, cells) -> bool:
    return bool(cells) and bool(evaluator.check_denotation(gold, evaluator.to_value_list([written(cell) for cell in cells])))


def wtq_before(target: str, canon: str):
    """WikiTableQuestions' grader as it stood from 2026-12-25: the key's kind's column and no other."""
    strings, gold, kind = wtq_key(target, canon)
    return lambda rows: any(takes(gold, reading) for reading in answers.answer_readings(rows, kind))


def alone(target: str, canon: str):
    """The published evaluator given each row's first cell as written: the grader until 2026-12-25."""
    strings, gold, kind = wtq_key(target, canon)
    return lambda rows: takes(gold, [row[0] for row in rows if row and row[0] not in (None, "")])


def whole(rows) -> bool:
    """Whether a kept answer is the whole answer (regress/run_public.py _first keeps three rows, four cells a row and
    sixty characters a cell)."""
    return len(rows) < 3 and all(len(row) < 4 and all(len(str(cell)) < 60 for cell in row) for row in rows)


def training() -> dict:
    """{id: (question, key, canonical form)} of the training split (dev's questions are of it)."""
    canon = eval_sets._wtq_canon("training.tagged")
    return {row["id"]: (row["utterance"], row["targetValue"], canon.get(row["id"], "")) for row in eval_sets._wtq_rows("training.tsv")}


def kinds(keys: dict) -> None:
    counts, shown = collections.Counter(), collections.defaultdict(list)
    for key, (question, target, canon) in sorted(keys.items()):
        strings, gold, kind = wtq_key(target, canon)
        pair = (kind, answers.kind_of(strings))
        counts[pair] += 1
        if pair[0] != pair[1] and len(shown[pair]) < 8:
            shown[pair].append(target)
    print(f"The training split's {len(keys)} keys, to the evaluator / as their tables write them:")
    for pair, count in sorted(counts.items(), key=lambda item: -item[1]):
        print(f"   {NAMES[pair[0]]:14} / {NAMES[pair[1]]:14} {count:6}   {', '.join(repr(text) for text in shown[pair])}")


def own_text(keys: dict) -> None:
    fails = collections.defaultdict(collections.Counter)
    for key, (question, target, canon) in sorted(keys.items()):
        strings, gold, kind = wtq_key(target, canon)
        pair = f"{NAMES[kind]} / {NAMES[answers.kind_of(strings)]}"
        for shape, build in SHAPES.items():
            rows = [build(text) for text in strings]
            for name, grade in (("before", wtq_before(target, canon)), ("after", eval_sets.wtq_grader(target, canon))):
                if not grade(rows):
                    fails[(shape, name)][pair] += 1
    print("\nA result that is the key's own text, counted wrong (the first column of text is the answer, so a key after a text cell is not read):")
    for shape in SHAPES:
        for name in ("before", "after"):
            count = fails[(shape, name)]
            print(f"   {shape:20} {name:7} {sum(count.values()):6}   {dict(count)}")


def runs(keys: dict) -> None:
    files = sorted(RECORDS.glob("*/wtq-train*/engine.jsonl.gz"))
    table, moved, left = collections.Counter(), collections.OrderedDict(), collections.OrderedDict()
    sample = {}
    answered = 0
    for path in files:
        tally = collections.Counter()
        for record in packed(path):
            rows = record.get("answer")
            if not isinstance(rows, list) or not rows:
                continue
            if record["id"] not in keys:
                raise SystemExit(f"{path}: {record['id']} is no training question")
            question, target, canon = keys[record["id"]]
            strings, gold, kind = wtq_key(target, canon)
            published, before, after = alone(target, canon)(rows), bool(wtq_before(target, canon)(rows)), bool(eval_sets.wtq_grader(target, canon)(rows))
            answered += 1
            table[(published, before, after)] += 1
            tally["answers"] += 1
            tally["recorded"] += bool(record.get("engine"))
            tally["moved"] += before != after
            tally["whole"] += before != after and whole(rows)
            tally["recorded wrong"] += before != after and not record.get("engine")
            if before != after:
                moved.setdefault(record["id"], (question, target, canon, collections.OrderedDict()))[3].setdefault(
                    json.dumps(rows, ensure_ascii=False)[:120], f"{'right' if before else 'wrong'} -> {'right' if after else 'wrong'}{'' if whole(rows) else ' (cut)'}")
            if not after:
                for at in range(1, max(len(row) for row in rows)):
                    if takes(gold, [row[at] for row in rows if at < len(row) and row[at] not in (None, "")]):
                        left.setdefault((record["id"], json.dumps(rows, ensure_ascii=False)[:120]), (question, target, NAMES[kind], NAMES[answers.kind_of(strings)]))
                        break
        sample[f"{path.parent.parent.name}/{path.parent.name}"] = tally
    print(f"\nThe {len(files)} kept training runs' {answered} recorded answers (each as kept: three rows at the most):")
    for (published, before, after), count in sorted(table.items()):
        print(f"   the published evaluator alone {'right' if published else 'wrong'} | before {'right' if before else 'wrong'} | after {'right' if after else 'wrong'}: {count}")
    print("   by run: answers, recorded right, grades this change moves (each wrong -> right), those whose kept answer is whole, those the run recorded wrong")
    for name, tally in sample.items():
        print(f"      {name:44} {tally['answers']:5} {tally['recorded']:5} {tally['moved']:3} {tally['whole']:3} {tally['recorded wrong']:3}")
    print(f"\n{len(moved)} questions hold an answer whose grade moves:")
    for key, (question, target, canon, shown) in moved.items():
        print(f"   {key}: {question!r}  key {target!r} (canonical {canon!r})")
        for rows, move in shown.items():
            print(f"        {move}: {rows}")
    print(f"\nWhat is left: {len(left)} answers counted wrong hold their key, as written, in a later column: "
          f"{dict(collections.Counter(f'{kind} / {text}' for question, target, kind, text in left.values()))}")
    for (key, rows), (question, target, kind, text) in left.items():
        print(f"   {key}: {question[:70]!r}  key {target[:40]!r} ({kind} / {text})  {rows}")


def hitab() -> None:
    ids = set(json.loads((eval_sets.SETS / "public" / "samples" / "hitab-dev.json").read_text(encoding="utf-8"))["ids"])
    gold = {}
    with open(eval_sets._hitab_root() / "dev_samples.jsonl", encoding="utf-8") as source:
        for row in map(json.loads, source):
            if f"ht/{row['id']}" in ids:
                gold[f"ht/{row['id']}"] = ast.literal_eval(row["answer"]) if isinstance(row["answer"], str) else row["answer"]

    def before(answer):
        kind = answers.kind_of(list(answer), eval_sets._hitab_number)
        full = eval_sets.hitab_grader(answer)
        # the grader's own comparison over the reading it took before: the reader without the key
        reading = answers.answer_readings

        def grade(rows) -> bool:
            answers.answer_readings = lambda rows, kind, items=None, key=None: reading(rows, kind, items)
            try:
                return bool(full(rows))
            finally:
                answers.answer_readings = reading
        return grade, kind

    fails = collections.Counter()
    differ = 0
    for key, answer in sorted(gold.items()):
        old, kind = before(answer)
        differ += answers.written_kind(list(answer), kind) is not None
        for shape, build in SHAPES.items():
            rows = [build(value) for value in answer]
            fails[(shape, "before")] += not old(rows)
            fails[(shape, "after")] += not eval_sets.hitab_grader(answer)(rows)
    print(f"\nHiTab's dev sample, {len(gold)} keys; {differ} that HiTab's number and the sheet read as different kinds. The key's own text counted wrong:")
    for shape in SHAPES:
        print(f"   {shape:20} before {fails[(shape, 'before')]:4}   after {fails[(shape, 'after')]:4}")
    for path in sorted(RECORDS.glob("*/hitab-dev/engine.jsonl.gz")):
        tally = collections.Counter()
        for record in packed(path):
            rows = record.get("answer")
            if record["id"] in gold and isinstance(rows, list):
                tally["answers"] += 1
                tally["before"] += bool(before(gold[record["id"]])[0](rows))
                tally["after"] += bool(eval_sets.hitab_grader(gold[record["id"]])(rows))
        print(f"   {path.parent.parent.name:28} {tally['answers']:4} kept answers: right before {tally['before']}, after {tally['after']}")


def others() -> None:
    """The graders this change leaves alone: a result that is the key's own values, under fresh dev's grader and
    DataBench dev's (the development comparison and the published one)."""
    import pandas as pd

    def report(name: str, cases: list) -> None:
        fails, shown = collections.Counter(), []
        for key, text, values, grade in cases:
            for shape, build in list(SHAPES.items())[:3]:
                try:
                    right = bool(grade([build(value) for value in values]))
                except Exception as error:      # a grader that raises on its own key
                    right, text = False, f"{text} ({type(error).__name__})"
                if not right:
                    fails[shape] += 1
                    shown.append(f"{key} {shape}: {text[:90]}")
        print(f"   {name}: {len(cases)} keys; the key's own text counted wrong: " + ", ".join(f"{shape} {fails[shape]}" for shape in list(SHAPES)[:3]))
        for line in shown[:6]:
            print(f"      {line}")

    print("\nThe graders left alone, each key's own text:")
    common = answers.common()
    cases = []
    with open(eval_sets.FRESH_DEV / "questions.jsonl", encoding="utf-8") as source:
        for row in map(json.loads, source):
            values = common.parse_list(row["gold"]) if row["answer_type"] == "list" else [row["gold"]]
            cases.append((row["id"], f"{row['answer_type']}: {row['gold']!r}", values,
                          lambda rows, kind=row["answer_type"], gold=row["gold"], question=row["question"]: eval_sets.fresh_grade(rows, kind, gold, question)))
    report("fresh dev", cases)
    for official in (False, True):
        cases = []
        for number in eval_sets.DATABENCH_SPLITS["dev"]:
            folder = next(eval_sets._databench_root().glob(f"{number:03d}_*"))
            for at, row in enumerate(pd.read_parquet(folder / "qa.parquet").itertuples(index=False)):
                values = eval_sets._databench_items_of(row.answer) if str(row.type).startswith("list") else [row.answer]
                if values:
                    cases.append((f"db/{folder.name}/{at}", f"{row.type}: {row.answer!r}", values, eval_sets.databench_grader(row.type, row.answer, official=official)))
        report(f"DataBench dev, {'the published comparison' if official else 'the development comparison'}", cases)


def test_totals() -> None:
    """Totals alone: nothing of a question, a key or an answer is printed."""
    crashed = 0

    def now(item, rows) -> bool:
        nonlocal crashed
        try:
            return bool(rows) and bool(item.grade([list(row) for row in rows]))
        except Exception:
            crashed += 1
            return False

    def step(retried, first: bool, item) -> bool:      # a retry's outcome as run_public counts it, its kept answer graded again
        return retried["outcome"] == "right" or now(item, retried.get("answer")) or (retried["outcome"] == "failed" and first)

    for name in ("wtq-test", "hitab-test"):
        engine = {row["id"]: row for row in packed(RECORDS / "fix-d081964f" / name / "engine.jsonl.gz")}
        served = {row["id"]: row for row in packed(RECORDS / "fix-d081964f" / name / "prereasoner.jsonl.gz")}
        ids = sorted(set(engine) & set(served))
        items = {item.id: item for item in (eval_sets.wtq_test(ids) if name == "wtq-test" else eval_sets.hitab("test", ids))}
        counts = collections.OrderedDict((column, [0, 0]) for column in ("engine alone", "very likely wrong retried", "likely wrong retried too"))
        for key in ids:
            item, row = items[key], served[key]
            first = bool(engine[key]["engine"])
            counts["engine alone"][0] += first
            counts["engine alone"][1] += first or now(item, engine[key].get("answer"))
            mine = bool(row["engine"]) or now(item, row.get("answer"))
            was = bool(row["served"])
            after = was or (step(row["retry"], mine, item) if "retry" in row else mine)
            counts["very likely wrong retried"][0] += was
            counts["very likely wrong retried"][1] += after
            clicked = bool(row.get("clicked", row["served"]))
            counts["likely wrong retried too"][0] += clicked
            counts["likely wrong retried too"][1] += clicked or (step(row["click"], mine, item) if "click" in row else after)
        print(f"{name}: {len(ids)} questions")
        for column, (was, after) in counts.items():
            print(f"   {column:28} as recorded {was:4}   with the checkout's grader at least {after:4}")
        for system in ("neon", "opus"):
            first = RECORDS / "2026-11-22-benchmark" / name / f"{system}.jsonl.gz"
            if not first.exists():
                print(f"   {system:28} its answers to this set are not among 2026-11-22-benchmark's records: not graded again")
                continue
            answered = {row["id"]: row for row in packed(first)}
            again = {row["id"]: row for row in packed(RECORDS / "launch-12367052" / name / f"{system}-regraded.jsonl.gz")}
            was = [bool(again[key]["right"]) if key in again else bool(answered[key]["right"]) for key in ids]
            after = [right or now(items[key], answered[key].get("answer")) for key, right in zip(ids, was)]
            print(f"   {system:28} as recorded {sum(was):4}   with the checkout's grader at least {sum(after):4}")
    print(f"grader exceptions: {crashed}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true", help="the public test samples' kept answers, totals alone")
    if parser.parse_args().test:
        test_totals()
    else:
        split = training()
        kinds(split)
        own_text(split)
        runs(split)
        hitab()
        others()
