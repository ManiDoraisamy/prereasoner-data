"""The evaluation sets every measurement reads, from a clean clone.

Our own sets and records are tracked under regress/sets/ (sets/README.md); the public datasets are fetched by
``python -m regress.eval_sets fetch`` from their pinned sources (sets/sources.json) into PREREASONER_DATASETS
(default ~/.cache/prereasoner/datasets) and checked against their sha256 digests before any is read.

  wtq_dev_sample()            WikiTableQuestions dev (random-split-1-dev), the seeded 300 of the dev measurement
  wtq_train(n, skip)          seeded training questions (training.tsv minus dev) that SQUALL annotates, with its SQL
                              (annotated=False: the ones it leaves out, no SQL)
  wtq_training_tables()       the training tables no dev question reads, without questions: tables to fit on
  wtq_test(ids)               test questions (pristine-unseen-tables) by id: the public benchmark's samples only
  wtq_test_sample(n, seed, exclude)  a seeded sample of the test ids, leaving out the ids already sampled
  databench(split)            DataBench train 001-049, dev 050-065 (graded as the dev measurement graded), test 066-080
                              (graded by databench_eval's own default_compare: regress/databench_compare.py)
  fresh_dev()                 our 622 questions on 123 public US government workbooks (sets/fresh_dev; its second
                              round, FD-0209 on: 144 on 27 workbooks of other publications, 2026-11-29; its third,
                              FD-0353 on: 187 on 32 workbooks, the find half of 2026-11-30; its fourth, FD-0540 on: 115
                              on 20 workbooks, the find half of 2026-12-05)
  fresh_judge()               the third and fourth rounds' judge halves: 296 questions on 52 workbooks (186 on 32, then
                              110 on 20 from FJ-0187), read for totals only by regress/run_frozen.py --set judge, never
                              for development
  fresh_frozen(), fresh_unseen()  the frozen sets on other such workbooks, read only by regress/run_frozen.py
  fresh_unread()              the never-read set (sets/fresh_unread, 2026-12-08): fresh dev's fifth round on public
                              federal, state, county and city workbooks, moved there whole before any question was read;
                              read for totals only by regress/run_frozen.py --set unread, never for development
  fresh_mark()                the mark's sample (sets/fresh_mark, 2026-12-28): 246 questions on 46 public workbooks no
                              earlier set draws on, one more round of that pipeline, answered by the dev replay only
                              when named (--sets freshmark) and held to no reference there, so that the mark is read,
                              and a formula can be fitted, on answers no rule was written from; its questions and its
                              records are read by programs, for counts and for a fit, and never opened for development
  messy()                     regress/messy_cases.py's dev split on its seeded workbooks
  tabs()                      regress/tab_cases.py's questions on workbooks of several tabs, each asked with one open
  dated()                     regress/dated_cases.py's questions that say what day they are asked on, as a caller of the
                              API ends them, on workbooks made around that day
  semtab_2t()                 SemTab's Tough Tables, Wikidata version (180 tables, cell and column ground truth, the
                              type hierarchy), scored by semtab_cea_score and semtab_cta_score as SemTab 2020's own
                              evaluators score them; read by regress/run_semtab.py through the knowledgebase join

Every set is a list of Item: an id, the question, the workbook it reads (``load`` compiles it),
and ``grade`` over a result's rows (each row's first cell is its answer: the engine shows the answer column first).

CallStore holds recorded API answers by request-body hash (sets/calls/*.jsonl.gz for the Decisions API; the public
benchmark's frontier systems in sets/public/calls/): a replay reads them, and a run that sends a body none holds keeps
its answer in a batch of its own, ``pack``ed to .jsonl.gz before it is committed.

usage: python -m regress.eval_sets fetch [wtq squall databench semtab_2t]
       python -m regress.eval_sets pack [FOLDER]
"""
from __future__ import annotations

import ast
import csv
import functools
import gzip
import hashlib
import json
import math
import os
import random
import re
import shutil
import sys
import threading
import urllib.request
import zipfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from regress import answers
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from engine.program.catalog import Catalog

REPO = Path(__file__).resolve().parents[1]
SETS = REPO / "regress" / "sets"
CALLS = SETS / "calls"
SOURCES = json.loads((SETS / "sources.json").read_text(encoding="utf-8"))
WTQ_DEV_SAMPLE, WTQ_DEV_SEED = 300, 20261110
WTQ_TRAIN_SEED = 20261122


@dataclass
class Item:
    """One question, however a set finds its workbook and grades it. label: gold, ambiguous or refusal; alternate grades
    the second reading of an ambiguous one."""
    id: str
    question: str
    book: str
    family: str
    form: str
    label: str
    load: Callable[[], Catalog]
    grade: Callable[[list], bool]
    alternate: Callable[[list], bool] | None
    links: list[dict]
    program: str = ""      # the program the set's gold was computed by, where it has one (fresh dev's pandas)
    answer: str = ""       # its gold, as the set states it: what a teacher shown the program is told it computes
    tab: str = ""          # the tab open when it is asked, where the set states it of each question (tabs)


def datasets() -> Path:
    return Path(os.environ.get("PREREASONER_DATASETS") or Path.home() / ".cache" / "prereasoner" / "datasets")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _need(path: Path) -> Path:
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing: run python -m regress.eval_sets fetch")
    return path


# ------------------------------------------------------------------------------------------------------------ fetch
def _download(url: str, target: Path, sha256: str) -> None:
    if target.exists() and _sha256(target) == sha256:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    print("fetch", url, flush=True)
    request = urllib.request.Request(url, headers={"User-Agent": "prereasoner-eval"})
    with urllib.request.urlopen(request, timeout=120) as response, open(partial, "wb") as sink:      # noqa: S310 (pinned https sources)
        shutil.copyfileobj(response, sink)
    if _sha256(partial) != sha256:
        partial.unlink()
        raise RuntimeError(f"{url}: its sha256 is not the pinned {sha256}")
    os.replace(partial, target)


PUBLIC_SETS = ("wtq", "squall", "databench", "semtab_2t", "hitab")


def fetch(names=PUBLIC_SETS) -> None:
    """Download each public dataset from its pinned source and check every file the evaluation reads."""
    root = datasets()
    if "semtab_2t" in names:
        source = SOURCES["semtab_2t"]
        archive = root / source["folder"] / "ToughTables-WD_v3.zip"
        _download(source["url"], archive, source["sha256"])
        if not (root / source["folder"] / source["root"] / "Test" / "gt" / "cea_gt.csv").exists():
            with zipfile.ZipFile(archive) as packed:
                packed.extractall(root / source["folder"])
    if "wtq" in names:
        source = SOURCES["wtq"]
        archive = root / source["folder"] / Path(source["url"]).name
        _download(source["url"], archive, source["sha256"])
        if not (root / source["folder"] / "WikiTableQuestions" / "data" / "training.tsv").exists():
            with zipfile.ZipFile(archive) as packed:
                packed.extractall(root / source["folder"])
    if "hitab" in names:
        source = SOURCES["hitab"]
        for name, sha256 in source["sha256"].items():
            _download(source["url"] + name, root / source["folder"] / name, sha256)
        if not (root / source["folder"] / "tables" / "raw").exists():
            with zipfile.ZipFile(root / source["folder"] / "tables.zip") as packed:
                packed.extractall(root / source["folder"])
    if "squall" in names:
        source = SOURCES["squall"]
        _download(source["url"], root / source["path"], source["sha256"])
    if "databench" in names:
        from huggingface_hub import hf_hub_download
        source = SOURCES["databench"]
        for relative, sha256 in source["sha256"].items():
            target = root / source["folder"] / relative
            if target.exists() and _sha256(target) == sha256:
                continue
            fetched = Path(hf_hub_download(source["repo"], relative, repo_type=source["repo_type"], revision=source["revision"],
                                           local_dir=root / source["folder"]))
            if _sha256(fetched) != sha256:
                raise RuntimeError(f"databench {relative}: its sha256 is not the pinned {sha256}")
    print("datasets ready in", root, flush=True)


# ------------------------------------------------------------------------------------------------- WikiTableQuestions
def _wtq_root() -> Path:
    return datasets() / SOURCES["wtq"]["folder"] / "WikiTableQuestions"


def _wtq_rows(split: str) -> list[dict]:
    with open(_need(_wtq_root() / "data" / split), encoding="utf-8") as source:
        reader = csv.reader(source, delimiter="\t", quoting=csv.QUOTE_NONE)
        header = next(reader)
        return [dict(zip(header, row)) for row in reader]


def _wtq_canon(tagged: str) -> dict[str, str]:
    canon = {}
    with open(_need(_wtq_root() / "tagged" / "data" / tagged), encoding="utf-8") as source:
        reader = csv.reader(source, delimiter="\t", quoting=csv.QUOTE_NONE)
        header = next(reader)
        for row in reader:
            record = dict(zip(header, row))
            canon[record["id"]] = record.get("targetCanon", "")
    return canon


def wtq_grader(target: str, canon: str = ""):
    """The release's own evaluator (regress/wtq_evaluator.py) over the gold strings and their CoreNLP canonical forms;
    the answer is every row's answer cell (regress/answers.py: the first column of numbers for a gold of numbers, of
    text for a gold of text), a number as the number the cell is: the evaluator reads "£7.50" and "30%" as text.

    The evaluator also takes an answer written as its key is, by a rule of its own (Value.match on its normalize: a
    citation mark and a closing parenthesis dropped), and reads a key by its canonical form, which may be of another
    kind than the key's own text: "4th" is the number 4 to it and text in its table, "£750" text to it and a number
    in its table. So the result's cells are handed to it as the result writes them too. The column of the kind the
    sheet reads the key's own text as (answer_readings' key): "4th" answers the key "4th" before the year it was
    placed in, "£750" the key "£750" after the item's name. For a number key, where the result holds no column of
    numbers, its first column of figures under a mark or written as a place: "4th" after the runner's name, "129*"
    after the driver's. And each row's first cell, the answer the release's evaluator is itself given: the grader
    takes every answer that evaluator takes alone ("129*" for the key 129, "1997 (Jan)" for 1997), as it did until
    2026-12-25, when a number key's answer was first read from a column of numbers alone. The evaluator decides each:
    "4th" does not answer the key 4."""
    from regress import wtq_evaluator as evaluator

    strings = evaluator.tsv_unescape_list(target)
    canons = evaluator.tsv_unescape_list(canon) if canon else None
    gold = evaluator.to_value_list(strings, canons if canons and len(canons) == len(strings) else None)
    # the gold's kind as the evaluator reads it, by its canonical form: "1 year" is the number 1
    kind = (answers.NUMBER if all(isinstance(value, evaluator.NumberValue) for value in gold)
            else answers.TEXT if all(isinstance(value, evaluator.StringValue) for value in gold) else answers.FIRST)

    def grade(rows) -> bool:
        readings = answers.answer_readings(rows, kind, key=strings)
        readings += [first for first in answers.answer_readings(rows, answers.FIRST) if first not in readings]
        for reading in readings:
            predicted = [str(int(value) if isinstance(value, float) and value.is_integer() else value) for value in reading]
            if evaluator.check_denotation(gold, evaluator.to_value_list(predicted)):
                return True
        return False
    return grade


def _wtq_typed(cell: str):
    text = cell.strip()
    try:
        return float(text) if text and text.replace(".", "", 1).lstrip("-").isdigit() else text
    except ValueError:
        return text


def _wtq_loader(context: str):
    def load():
        from engine.program.catalog import Catalog
        from engine.sheet import compile_workbook, workbook_from_json
        # The dataset's csv escapes a quote inside a quoted cell as \" ("\"Die 4\""), so it is read that way.
        with open(_wtq_root() / context, encoding="utf-8") as source:
            rows = [[_wtq_typed(cell) for cell in row] for row in csv.reader(source, escapechar="\\", doublequote=False)]
        header = [str(h) if h != "" else f"column {i + 1}" for i, h in enumerate(rows[0])]
        return Catalog.from_model(compile_workbook(workbook_from_json({"name": context, "tabs": [{"name": "table", "rows": [header, *rows[1:]]}]})))
    return load


def _wtq_items(rows: list[dict], canon: dict[str, str]) -> list[Item]:
    return [Item(r["id"], r["utterance"], r["context"], r["context"], "", "gold", _wtq_loader(r["context"]),
                 wtq_grader(r["targetValue"], canon.get(r["id"], "")), None, []) for r in rows]


def wtq_dev_sample(n: int = WTQ_DEV_SAMPLE, seed: int = WTQ_DEV_SEED) -> list[Item]:
    """The dev measurement's seeded sample of WikiTableQuestions dev, in workbook order."""
    rows = sorted(_wtq_rows("random-split-1-dev.tsv"), key=lambda r: (r["context"], r["id"]))
    keep = set(random.Random(seed).sample(sorted(r["id"] for r in rows), n))
    return _wtq_items([r for r in rows if r["id"] in keep], _wtq_canon("training.tagged"))


def wtq_train(n: int = 600, skip: int = 0, seed: int = WTQ_TRAIN_SEED, annotated: bool = True) -> tuple[list[Item], dict[str, str]]:
    """Seeded training questions outside random-split-1-dev that SQUALL annotates (n after skipping the first skip of
    its order), with SQUALL's human-written query for each: the find set, read for diagnosis. With annotated=False, the
    ones SQUALL leaves out instead (a fifth of training: the questions its SQL did not write), with no query."""
    squall = {entry["nt"]: entry for entry in json.loads(_need(datasets() / SOURCES["squall"]["path"]).read_text(encoding="utf-8"))}
    dev = {r["id"] for r in _wtq_rows("random-split-1-dev.tsv")}
    rows = sorted((r for r in _wtq_rows("training.tsv") if r["id"] not in dev and (r["id"] in squall) == annotated),
                  key=lambda r: (r["context"], r["id"]))
    items = _wtq_items(rows, _wtq_canon("training.tagged"))
    items.sort(key=lambda item: item.id)
    random.Random(seed).shuffle(items)
    chosen = sorted(items[skip:skip + n], key=lambda item: (item.book, item.id))
    return chosen, {item.id: " ".join(token[1] for token in squall[item.id]["sql"]) for item in chosen if item.id in squall}


def wtq_training_tables() -> list[Item]:
    """One item with no question per WikiTableQuestions training table that no dev question reads (random-split-1-dev),
    by the table's name: ordinary tables a model may be fitted on, never a measure."""
    dev = {row["context"] for row in _wtq_rows("random-split-1-dev.tsv")}
    tables = sorted({row["context"] for row in _wtq_rows("training.tsv")} - dev)
    return [Item(f"wtq-table/{context}", "", context, context, "", "gold", _wtq_loader(context), lambda rows: False, None, [])
            for context in tables]


def wtq_test_ids() -> list[str]:
    return sorted(r["id"] for r in _wtq_rows("pristine-unseen-tables.tsv"))


def wtq_test(ids) -> list[Item]:
    """WikiTableQuestions test questions by id (the public benchmark's samples), in workbook order."""
    keep = set(ids)
    rows = sorted((r for r in _wtq_rows("pristine-unseen-tables.tsv") if r["id"] in keep), key=lambda r: (r["context"], r["id"]))
    return _wtq_items(rows, _wtq_canon("pristine-unseen-tables.tagged"))


def wtq_test_sample(n: int, seed: int, exclude=()) -> list[str]:
    """A seeded sample of n test ids, the ids already sampled (exclude) left out."""
    left = [key for key in wtq_test_ids() if key not in set(exclude)]
    return sorted(random.Random(seed).sample(left, n))


# -------------------------------------------------------------------------------------------------------------- HiTab
HITAB_SOURCES = ("statcan", "nsf")     # the statistical reports' tables; ToTTo's Wikipedia half repeats WikiTableQuestions


def _hitab_root() -> Path:
    return datasets() / SOURCES["hitab"]["folder"]


def _hitab_indents(table: dict) -> list[list[int]]:
    """[[line, indent]] of a HiTab table's lines whose label stands under another label of its own column: one level
    (engine/sheet/payload.py INDENT_LEVEL) for each such label above it in the table's row hierarchy (``left_root``).
    The reports' own files show that hierarchy as indentation, HiTab's annotators read it from there, and the texts
    HiTab ships hold no leading space, so the tab says it as a client that read the report's file would: its row
    indents. A label in a further header column stands under no label of its own column, and is told by its merges."""
    from engine.sheet.payload import INDENT_LEVEL
    indents: dict[int, int] = {}

    def walk(node: dict, above: tuple[int, ...]) -> None:
        for child in node.get("children") or ():
            row, column = int(child["row_index"]), int(child["column_index"])
            depth = sum(1 for other in above if other == column)
            if row >= 0 and depth:
                indents[row] = max(indents.get(row, 0), depth)
            walk(child, above + ((column,) if row >= 0 else ()))

    walk(table.get("left_root") or {}, ())
    return [[row + 1, INDENT_LEVEL * depth] for row, depth in sorted(indents.items())]     # the title is line 0


def _hitab_grid(table_id: str) -> dict:
    """A HiTab table as the tab a client sends: its title on the first line over the table's cells (HiTab's ``texts``,
    each merged region's text in its first cell), the merged regions as the tab's merges, numbers as numbers, and its
    row hierarchy as the lines' indents (_hitab_indents)."""
    table = json.loads(_need(_hitab_root() / "tables" / "raw" / f"{table_id}.json").read_text(encoding="utf-8"))
    texts = table["texts"]
    width = max(len(row) for row in texts)
    rows = [[table.get("title") or ""] + [""] * (width - 1)] + [[_wtq_typed(str(cell)) for cell in row] + [""] * (width - len(row)) for row in texts]
    merges = [{"s": {"r": 0, "c": 0}, "e": {"r": 0, "c": width - 1}}] if width > 1 else []
    merges += [{"s": {"r": int(m["first_row"]) + 1, "c": int(m["first_column"])}, "e": {"r": int(m["last_row"]) + 1, "c": int(m["last_column"])}}
               for m in table.get("merged_regions") or ()
               if (int(m["first_row"]), int(m["first_column"])) != (int(m["last_row"]), int(m["last_column"]))]
    return {"name": "table", "rows": rows, "merges": merges, "rowIndents": _hitab_indents(table)}


def _hitab_loader(table_id: str):
    def load():
        from engine.program.catalog import Catalog
        from engine.sheet import compile_workbook, workbook_from_json
        return Catalog.from_model(compile_workbook(workbook_from_json({"name": table_id, "tabs": [_hitab_grid(table_id)]})))
    return load


def _hitab_number(value):
    try:
        return float(str(value).replace(",", "").replace("%", "").strip())
    except ValueError:
        return None


def hitab_grader(answer: list):
    """HiTab's answer list against the result's answer cells (regress/answers.py: every row's, or one row's first cells
    of the gold's kind where it gives the gold's several values in one row; a number as the number the cell is, a
    percent as its fraction or its figure), as a multiset: a number is right when rounded to the gold's decimals it is
    the gold (HiTab rounds its computed answers), a text when it is the gold ignoring case and outer space. A gold's
    kind is HiTab's own reading of it (_hitab_number); where the sheet reads the gold's text as another kind
    ("1.115 (0.521" is text to HiTab and a number to the sheet), that kind's column answers too, as the result writes
    it (answer_readings' key)."""
    gold = list(answer)
    kind = answers.kind_of(gold, _hitab_number)

    def same(value, truth) -> bool:
        number, target = _hitab_number(value), _hitab_number(truth)
        if target is not None and number is not None:
            text = str(truth)
            decimals = len(text.split(".", 1)[1]) if "." in text else 0
            return round(number, decimals) == round(target, decimals)
        return str(value).strip().lower() == str(truth).strip().lower()

    def matches(predicted) -> bool:
        if len(predicted) != len(gold):
            return False
        left = list(predicted)
        for truth in gold:
            match = next((at for at, value in enumerate(left) if same(value, truth)), None)
            if match is None:
                return False
            left.pop(match)
        return True

    def grade(rows) -> bool:
        return any(matches(reading) for reading in answers.answer_readings(rows, kind, items=len(gold), key=gold))
    return grade


def hitab(split: str = "test", ids=None) -> list[Item]:
    """HiTab's questions on the statistical reports' tables (HITAB_SOURCES) of a split, in workbook order; ``ids``:
    only those (the public benchmark's sample)."""
    keep = set(ids) if ids is not None else None
    items = []
    with open(_need(_hitab_root() / f"{split}_samples.jsonl"), encoding="utf-8") as source:
        for row in map(json.loads, source):
            if row["table_source"] not in HITAB_SOURCES or (keep is not None and f"ht/{row['id']}" not in keep):
                continue
            answer = ast.literal_eval(row["answer"]) if isinstance(row["answer"], str) else row["answer"]
            aggregation = ast.literal_eval(row["aggregation"]) if isinstance(row["aggregation"], str) else row["aggregation"]
            items.append(Item(f"ht/{row['id']}", row["question"], row["table_id"], row["table_source"], "+".join(aggregation), "gold",
                              _hitab_loader(row["table_id"]), hitab_grader(answer), None, []))
    return sorted(items, key=lambda item: (item.book, item.id))


def hitab_sample(n: int, seed: int, split: str = "test") -> list[str]:
    """A seeded sample of n of a split's ids on the statistical reports' tables."""
    return sorted(random.Random(seed).sample(sorted(item.id for item in hitab(split)), n))


# ---------------------------------------------------------------------------------------------------------- DataBench
DATABENCH_SPLITS = {"train": range(1, 50), "dev": range(50, 66), "test": range(66, 81)}
STRIP = "[]'\" "


def _databench_root() -> Path:
    return datasets() / SOURCES["databench"]["folder"] / "data"


def _databench_cell(value):
    """A DataBench cell as the loader writes it. A list cell (parquet's lists come as numpy arrays) is written from its
    plain values (``tolist``), never from its elements' reprs: numpy 2 writes a number in a list as np.int64(270815203)
    where numpy 1.26.4, the locks' and the recordings', writes 270815203, and every body of the workbook changed (a
    checkout on numpy 2 missed DataBench's 050_ING, 2026-12-21). Under numpy 1.26.4 the two read alike on all 1,569,667
    list cells of DataBench's 80 datasets. A missing date is a blank cell, as a sheet sends it: pandas writes it NaT,
    which is no Timestamp, and str() made it the text "NaT" on ten training tables, 18,693 of London's 75,241 last
    reviews among them, one value the engine grouped and counted, and NYC's due_date (71,788 of 100,000 missing) a
    column of texts (the generated sweep, 2026-12-24)."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, bool):
        return str(value)
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            value = value.item()
        except (ValueError, AttributeError):
            return str(value.tolist() if hasattr(value, "tolist") else list(value))
        if isinstance(value, float) and math.isnan(value):
            return None
        return str(value) if isinstance(value, bool) else value
    if isinstance(value, (int, float, str)):
        return value
    import pandas as pd
    if value is pd.NaT or isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else str(value)
    if isinstance(value, (list, tuple)):
        return str(list(value))
    return str(value)


def _databench_number(text) -> float:
    """An answer's number or a gold as the number it wholly is, at DataBench's two decimals; a text that is no number
    raises (until 2026-12-25 every character but a digit, "." and "-" was dropped first: "Route 66" read 66)."""
    number = answers.number_of(text)
    if number is None:
        raise ValueError(text)
    return round(number, 2)


def _databench_written(value):
    """A value as the comparisons read it: a number as plain decimal text ("0.00001", "7.5"), anything else as it
    is. The official comparison keeps a response's digits, "." and "-" and nothing else, so it reads the "1e-05" a
    float prints as no number and "1.5e+16" as 1.516."""
    if isinstance(value, bool) or not isinstance(value, float):
        return value
    text = repr(value)
    return format(Decimal(text), "f") if "e" in text else text


def _databench_items_of(text) -> list[str]:
    text = str(text).strip()
    try:
        value = ast.literal_eval(text)
        if isinstance(value, (list, tuple)):
            return [str(v).strip(STRIP) for v in value]
    except (ValueError, SyntaxError):
        pass
    return [part.strip(STRIP) for part in text.strip("[]").split(",") if part.strip(STRIP)]


def databench_same(value, truth, kind: str) -> bool:
    """The dev measurement's comparison per answer type (databench_eval's default_compare as reimplemented for
    development, stricter on a few forms; the test split is graded by the official one)."""
    import pandas as pd
    try:
        if kind == "boolean":     # as databench_eval's default_compare reads one: true, yes, y / false, no, n
            truths, falses = ("true", "yes", "y"), ("false", "no", "n")
            a, b = str(value).strip(STRIP).lower(), str(truth).strip(STRIP).lower()
            return (a in truths and b in truths) or (a in falses and b in falses)
        if kind == "category":
            a, b = str(value).strip(STRIP), str(truth).strip(STRIP)
            if a == b:
                return True
            try:
                return pd.to_datetime(a).date() == pd.to_datetime(b).date()
            except (ValueError, TypeError, OverflowError):
                return False
        if kind == "number":
            return _databench_number(value) == _databench_number(truth)
        if kind == "list[category]":
            return sorted(_databench_items_of(value)) == sorted(_databench_items_of(truth))
        if kind == "list[number]":
            return sorted(_databench_number(v) for v in _databench_items_of(value)) == sorted(_databench_number(v) for v in _databench_items_of(truth))
    except (ValueError, TypeError):
        return False
    return False


def databench_answers(rows, kind: str, truth) -> list:
    """Every value the result answers a gold of this type with (regress/answers.py): its answer cell, or for a list
    every row's, as its Python list text. A number is read from the first column of numbers, as the number the cell is
    ("£7.50" is 7.5): the engine shows a rank's or a group's row as its name, then its figure ("list the three highest
    rebound totals" is answered "Andre Drummond 1247, Andre Drummond 1232, ..."), and a label holding a digit is a
    label ("B2" and "S1", the kinds of "the median number of claims for the B2 and S1 kinds", DataBench dev
    053_Patents/18, were once read as 2 and 1). A category from the first column of text, or the first column where
    the gold is itself a number; a truth value from the first column. A model that writes its query is told to put
    the answer first. One value; the tied lines of a rank each (DataBench's gold names one of them: 063_Influencers/8,
    "What is the most common name?", is four names at 2, and the gold the second); a percent's fraction and its
    figure; or none. A list answer is one value, or two where a list of numbers holds a percent (answer_readings)."""
    if kind == "list[number]":
        return ["[" + ", ".join(_databench_written(number) for number in reading) + "]" for reading in answers.answer_readings(rows, answers.NUMBER)]
    if kind.startswith("list"):
        return [str(reading) for reading in answers.answer_readings(rows, _category_kind(_databench_items_of(truth)))]
    return answers.answer_choices(rows, answers.NUMBER if kind == "number" else answers.FIRST if kind == "boolean" else _category_kind([truth]), tied=True)


def _category_kind(golds) -> str:
    """The column a category gold is read from: the first of text, or the first where a gold is a number (a year, a
    code, a count kept as a category)."""
    return answers.TEXT if answers.kind_of(golds) == answers.TEXT else answers.FIRST


def databench_grader(kind: str, truth, official: bool = False):
    from regress.databench_compare import default_compare

    def grade(rows) -> bool:
        values = databench_answers(rows, kind, truth)
        if official:     # the official comparison reads an absent answer too
            return any(bool(default_compare(_databench_written(value), truth, kind)) for value in values or [None])
        return any(databench_same(value, truth, kind) for value in values)
    return grade


def _databench_tab(folder: Path) -> str:
    return re.sub(r"^\d+_", "", folder.name).replace("_", " ")


def databench_training_tables(rows: int, books=None):
    """(dataset, tab, header, the first ``rows`` rows) of DataBench's training datasets, each cell as the loader reads
    it, without questions: tables to fit on. ``books``: only these datasets."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    for n in DATABENCH_SPLITS["train"]:
        folder = next(_need(_databench_root()).glob(f"{n:03d}_*"))
        if books is not None and folder.name not in books:
            continue
        source = pq.ParquetFile(folder / "all.parquet")
        groups, held = [], 0
        for index in range(source.num_row_groups):      # a dataset of a million rows is not read whole for its first
            groups.append(source.read_row_group(index))
            held += groups[-1].num_rows
            if held >= rows:
                break
        frame = pa.concat_tables(groups).slice(0, rows).to_pandas()
        yield (folder.name, _databench_tab(folder), [str(c) for c in frame.columns],
               [[_databench_cell(v) for v in record] for record in frame.itertuples(index=False, name=None)])


def _databench_loader(folder: Path, tab: str):
    def load():
        import pandas as pd
        from engine.program.catalog import Catalog
        from engine.sheet import compile_workbook, workbook_from_json
        frame = pd.read_parquet(folder / "all.parquet")
        rows = [[_databench_cell(v) for v in record] for record in frame.itertuples(index=False, name=None)]
        return Catalog.from_model(compile_workbook(workbook_from_json({"name": folder.name, "tabs": [{"name": tab, "rows": [[str(c) for c in frame.columns], *rows]}]})))
    return load


def databench_book_size(folder: Path) -> tuple[int, int]:
    import pyarrow.parquet as pq
    meta = pq.ParquetFile(folder / "all.parquet").metadata
    return meta.num_rows, meta.num_columns


def databench(split: str = "dev", max_rows: int | None = None) -> list[Item]:
    """DataBench's questions of a split, one workbook per dataset (every row as an upload gives it). The test split is
    graded by the official comparison; max_rows leaves out larger datasets (the dev measurement read at most 60,000)."""
    import pandas as pd
    items = []
    for n in DATABENCH_SPLITS[split]:
        folder = next(_need(_databench_root()).glob(f"{n:03d}_*"))
        if max_rows and databench_book_size(folder)[0] > max_rows:
            continue
        tab = _databench_tab(folder)
        load = _databench_loader(folder, tab)
        for at, row in enumerate(pd.read_parquet(folder / "qa.parquet").itertuples(index=False)):
            items.append(Item(f"db/{folder.name}/{at}", row.question, folder.name, folder.name, row.type, "gold", load,
                              databench_grader(row.type, row.answer, official=split == "test"), None, []))
    return items


# ------------------------------------------------------------------------------------------------------- fresh dev
FRESH_DEV = SETS / "fresh_dev"
FRESH_FROZEN = SETS / "fresh_frozen"
FRESH_UNSEEN = SETS / "fresh_unseen"
FRESH_JUDGE = SETS / "fresh_judge"
FRESH_UNREAD = SETS / "fresh_unread"
FRESH_MARK = SETS / "fresh_mark"
FRESH_ROOTS = {"fd": FRESH_DEV, "ff": FRESH_FROZEN, "fu": FRESH_UNSEEN, "fj": FRESH_JUDGE, "fn": FRESH_UNREAD, "fm": FRESH_MARK}     # a fresh item's id prefix -> its set's folder
RELATIVE = 1e-4
SERIAL_FIRST, SERIAL_LAST = 1, 2958465     # Excel's serial days (1900-01-01 .. 9999-12-31)


def _common():
    """The set's own normalizers (sets/fresh_dev/scripts/common.py: norm_text, norm_yes_no, parse_list, to_number), the
    one copy the answer reader loads (regress/answers.py common)."""
    return answers.common()


def _numbers_agree(a, b) -> bool:
    return a is not None and b is not None and (a == b or abs(a - b) <= RELATIVE * max(abs(a), abs(b)))


def _day(value):
    """A cell read as a day: an ISO date (with or without a time), a serial day, or a written date; None otherwise."""
    import datetime as dt
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if float(value).is_integer() and SERIAL_FIRST <= value <= SERIAL_LAST and not 1000 <= value <= 2999:
            return (dt.date(1899, 12, 30) + dt.timedelta(days=int(value))).isoformat()
        return None
    text = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ][\d:.]+)?", text):
        return text[:10]
    try:
        import pandas as pd
        return pd.to_datetime(text, errors="raise").date().isoformat()
    except (ValueError, TypeError, OverflowError, NotImplementedError):    # a stamp outside Python's dates is no day
        return None


# The months as the fresh sets' keys and sheets write them, named here: strptime's %B and %b follow the process's
# locale, and under a German one the grader refused "March" and "Oct-23" (the review of 2026-12-18)
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")


def _month_of(word) -> int | None:
    """A month's English name, written out or in its first three letters, in any case ("March", "mar"): its number;
    None for any other text."""
    text = str(word).strip().casefold()
    return next((number for number, name in enumerate(_MONTHS, 1) if text in (name, name[:3])), None)


def _month_headed(answer) -> str | None:
    """A month as a sheet heads its column, "Sep-23" (the month's short name, then the year's last two digits, 69 to 99
    the 1900s and 00 to 68 the 2000s, as strptime's %y reads them): that month as YYYY-MM. Read as a written date the
    same text is the 23rd of September of the current year."""
    held = re.fullmatch(r"([A-Za-z]{3})-(\d{2})", str(answer).strip())
    month = _month_of(held.group(1)) if held else None
    if month is None:
        return None
    year = int(held.group(2))
    return f"{year + (1900 if year >= 69 else 2000):04d}-{month:02d}"


def _year_fixed(question) -> str | None:
    """The one year a question names ("In which month of 2026 ..."): None where it names none, two or more, or a span
    ("2025-26", "2025 to 2026" names two)."""
    if not question:
        return None
    text = str(question)
    if re.search(r"(?<!\d)[12]\d{3}\s*[-\u2013/]\s*\d{2,4}(?!\d)", text):
        return None
    years = set(re.findall(r"(?<![\d.,])([12]\d{3})(?![\d.,]\d|\d)", text))
    return years.pop() if len(years) == 1 else None


def _dates_agree(answer, gold, question=None) -> bool:
    """At the gold's precision: a gold year takes any day of that year, the year itself, or a text whose only number is
    that year ("FY 2023"; not "2023-24", not "Q4 2023"); a gold month any day of it, the month as a sheet heads a
    column ("Sep-23"), or the month named alone ("March") where the question fixes the gold's year (_year_fixed), and
    nowhere else."""
    common = _common()
    gold = common.norm_date(gold)
    plain = common.norm_date(answer)
    if plain and plain == gold:
        return True
    if re.fullmatch(r"\d{4}", gold):
        number = common.to_number(answer)
        if number is not None and number == int(gold):
            return True
        if re.findall(r"\d+", str(answer)) == [gold]:
            return True
        day = _day(answer)
        return day is not None and day[:4] == gold
    if re.fullmatch(r"\d{4}-\d{2}", gold):
        if _month_headed(answer) == gold:
            return True
        month = _month_of(answer)
        if month is not None:
            return month == int(gold[5:]) and _year_fixed(question) == gold[:4]
        day = _day(answer)
        return day is not None and day[:7] == gold
    want, day = _day(gold), _day(answer)
    return want is not None and day is not None and day == want


def _lists_agree(answer, gold) -> bool:
    common = _common()
    a, b = common.parse_list(answer), common.parse_list(gold)
    if len(a) != len(b):
        return False
    numbers_a, numbers_b = [common.to_number(v) for v in a], [common.to_number(v) for v in b]
    if all(n is not None for n in numbers_a + numbers_b):
        return all(_numbers_agree(x, y) for x, y in zip(sorted(numbers_a), sorted(numbers_b)))
    return sorted(common.norm_text(v) for v in a) == sorted(common.norm_text(v) for v in b)


def fresh_answer(rows, answer_type: str, gold=None):
    """The answer a result states for a key of this type (regress/answers.py): a number from the first column of
    numbers (a rank row is its key, then its figure), as the number the cell is; a name from the first column of text,
    or the first column where the key is itself a number or no key is given; a date or a yes or no from the first
    column; a list every row's answer cell, of the kind the key's items are, or one row's first cells of that kind
    where it holds every item. Where the result answers in several ways (_fresh_choices, _fresh_lists), the first."""
    return next(iter(_fresh_lists(rows, gold) if answer_type == "list" else _fresh_choices(rows, answer_type, gold)), None)


def _fresh_lists(rows, gold) -> list[list]:
    """Every way the result answers a list key (regress/answers.py answer_readings): one, or two where a list of
    numbers holds a percent. The kind of the key's items is the sets' own reading of them."""
    items = _common().parse_list(gold) if gold is not None else []
    return answers.answer_readings(rows, answers.kind_of(items, _common().to_number) if items else answers.FIRST, items=len(items) or None)


def _fresh_choices(rows, answer_type: str, gold) -> list:
    """Every value the result answers a one-value key with (regress/answers.py answer_choices): one, a percent's
    fraction and its figure, or none. A fresh set's question has exactly one right answer by the set's own rule
    (sets/fresh_dev/scripts/gen.py; a question with two was dropped), and any other form it accepts stands beside its
    key: rows that tie are no answer to it."""
    named = answer_type == "name" and gold is not None and _common().to_number(gold) is None
    return answers.answer_choices(rows, answers.NUMBER if answer_type == "number" else answers.TEXT if named else answers.FIRST)


def fresh_grade(rows, answer_type: str, gold, question=None) -> bool:
    """A result against a fresh set's key: its answer for that key (fresh_answer; of a percent's two numbers, either)
    by the sets' rules (fresh_agree)."""
    rows = list(rows)
    return any(fresh_agree(answer_type, value, gold, question)
               for value in (_fresh_lists(rows, gold) if answer_type == "list" else _fresh_choices(rows, answer_type, gold)))


def fresh_agree(answer_type: str, answer, gold, question=None) -> bool:
    """The frozen set's rules: numbers within 1e-4 relative, lists order-free, yes/no and text through the set's own
    normalizers, a date at the gold's precision (a month named alone in the year the question fixes, _dates_agree)."""
    common = _common()
    if answer is None or gold is None:
        return False
    if answer_type == "number":
        return _numbers_agree(common.to_number(answer), common.to_number(gold))
    if answer_type == "list":
        return _lists_agree(answer, gold)
    if answer_type == "yes_no":
        said = common.norm_yes_no(answer)
        return said in ("yes", "no") and said == common.norm_yes_no(gold)
    if answer_type == "date":
        return _dates_agree(answer, gold, question)
    a, b = common.to_number(answer), common.to_number(gold)     # a name: a year or a code written as a number reads as that number
    if a is not None and b is not None:
        return _numbers_agree(a, b)
    return common.norm_text(answer) != "" and common.norm_text(answer) == common.norm_text(gold)


def fresh_workbook(path: Path) -> dict:
    """The whole file as a user uploads it: every tab of an .xlsx (engine/sheet/xlsx_reader.py), a .csv as one tab of
    text cells with a plain number read as a number."""
    if path.suffix.lower() == ".xlsx":
        from engine.sheet.xlsx_reader import read_workbook
        return read_workbook(str(path))
    from engine.tables import sheet_cell
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            with open(path, encoding=encoding, newline="") as source:
                rows = [[sheet_cell(cell) for cell in row] for row in csv.reader(source)]
            break
        except UnicodeDecodeError:
            continue
    return {"name": path.name, "tabs": [{"name": path.stem, "rows": rows}]}


def fresh_file(item) -> Path:
    """The workbook file a fresh set's item reads, as downloaded: its set's folder (by the id's prefix), then its book."""
    return FRESH_ROOTS[item.id.split("/", 1)[0]] / item.book


@functools.lru_cache(maxsize=None)
def _fresh_tabs(prefix: str) -> dict[str, str]:
    with open(FRESH_ROOTS[prefix] / "questions.jsonl", encoding="utf-8") as source:
        return {f"{prefix}/{row['id']}": str(row.get("sheet") or "") for row in map(json.loads, source)}


def fresh_tab(item) -> str:
    """The tab a fresh set's question was written on ("sheet"), read from that item's own set alone: the tab in view
    when the Sheets sidebar sends the workbook."""
    return _fresh_tabs(item.id.split("/", 1)[0]).get(item.id, "")


def open_tab(item) -> str:
    """The tab in view when the item's question is asked in the Sheets sidebar: the one its set asks it with (tabs), or
    the one a fresh set's question was written on; none where the set records no tab."""
    return item.tab or (fresh_tab(item) if item.id.split("/", 1)[0] in FRESH_ROOTS else "")


def _fresh_loader(name: str, root: Path = FRESH_DEV):
    def load():
        from engine.program.catalog import Catalog
        from engine.sheet import compile_workbook, workbook_from_json
        return Catalog.from_model(compile_workbook(workbook_from_json(fresh_workbook(root / "workbooks" / Path(name).name))))
    return load


def fresh_dev_accepted() -> dict[str, list]:
    """{question id: the answers a review accepts beside the key} (sets/fresh_dev/accepted.json): another form of the
    key's answer, or a second reading as good as the key's. The record names the review it comes from and is made for
    one questions file, by hash."""
    record = json.loads((FRESH_DEV / "accepted.json").read_text(encoding="utf-8"))
    if _sha256(FRESH_DEV / "questions.jsonl") != record["questions_sha256"]:
        raise RuntimeError("fresh_dev/questions.jsonl is not the file its accepted answers were reviewed for")
    return {key: held["answers"] for key, held in record["also_accept"].items()}


def fresh_dev() -> list[Item]:
    """Our development questions on public US government workbooks (sets/fresh_dev/manifest.json), graded by the frozen
    set's rules: by the key, and by any answer a review accepts beside it (fresh_dev_accepted; Item.alternate, so the
    key alone is still each item's own grade). The workbooks from a publication the frozen set also draws on are left
    out (work/same_publication_as_frozen.json), so nothing is developed on a layout family the frozen gate meets."""
    left_out = {Path(name).name for name in json.loads((FRESH_DEV / "work" / "same_publication_as_frozen.json").read_text(encoding="utf-8"))["files"]}
    accepted = fresh_dev_accepted()
    items = []
    with open(FRESH_DEV / "questions.jsonl", encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            if Path(row["workbook_file"]).name in left_out:
                continue
            answer_type, gold = row["answer_type"], row["gold"]
            others = accepted.get(row["id"]) or []
            also = (lambda rows, t=answer_type, others=others, q=row["question"]: any(fresh_grade(rows, t, other, q) for other in others)) if others else None
            items.append(Item(f"fd/{row['id']}", row["question"], row["workbook_file"], row["domain"], row["kind"], "gold",
                              _fresh_loader(row["workbook_file"]),
                              lambda rows, t=answer_type, g=gold, q=row["question"]: fresh_grade(rows, t, g, q), also, [],
                              program=row["program"], answer=str(gold)))
    return items


def fresh_frozen() -> list[Item]:
    """The frozen twin (sets/fresh_frozen): the questions its review found right (verification.json "scored", 212 of
    216), graded by the same rules as the dev set. Read once at a launch gate (regress/run_frozen.py, which reports
    totals only) and never for development: nothing else loads it."""
    verification = json.loads((FRESH_FROZEN / "verification.json").read_text(encoding="utf-8"))
    if _sha256(FRESH_FROZEN / "questions.jsonl") != verification["questions_sha256"]:
        raise RuntimeError("fresh_frozen/questions.jsonl is not the file its review verified")
    scored = set(verification["scored"])
    items = []
    with open(FRESH_FROZEN / "questions.jsonl", encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            if row["id"] not in scored:
                continue
            answer_type, gold = row["answer_type"], row["gold"]
            items.append(Item(f"ff/{row['id']}", row["question"], row["workbook_file"], row["domain"], row["kind"], "gold",
                              _fresh_loader(row["workbook_file"], FRESH_FROZEN),
                              lambda rows, t=answer_type, g=gold, q=row["question"]: fresh_grade(rows, t, g, q), None, []))
    return items


def fresh_judge() -> list[Item]:
    """The judge halves of fresh dev's third and fourth rounds (sets/fresh_judge, 2026-11-30 and 2026-12-05): questions
    on 52 public US government workbooks built as the find halves were (fresh_dev, FD-0353 on) and split from them by
    workbook, so that a change written from a find half is judged on workbooks it was not written for. Graded by the fresh sets' rules, by the key alone.
    Read for totals only (regress/run_frozen.py --set judge) and never for development: nothing else loads it."""
    items = []
    with open(FRESH_JUDGE / "questions.jsonl", encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            answer_type, gold = row["answer_type"], row["gold"]
            items.append(Item(f"fj/{row['id']}", row["question"], row["workbook_file"], row["domain"], row["kind"], "gold",
                              _fresh_loader(row["workbook_file"], FRESH_JUDGE),
                              lambda rows, t=answer_type, g=gold, q=row["question"]: fresh_grade(rows, t, g, q), None, []))
    return items


def fresh_unread() -> list[Item]:
    """The never-read set (sets/fresh_unread, 2026-12-08): questions on public US federal, state, county and city
    workbooks no one working on the engine has read, built as fresh dev's fifth round and moved there whole, each
    workbook kept with three or more questions that passed both checks. Graded by the fresh sets' rules, by the key
    alone. Read for totals only (regress/run_frozen.py --set unread) and never for development: nothing else loads it.
    The manifest pins its questions file and every workbook by hash; the workbooks, too large for git, are the
    archive's group fresh-unread-workbooks (python -m training.archive fetch fresh-unread-workbooks)."""
    manifest = json.loads((FRESH_UNREAD / "manifest.json").read_text(encoding="utf-8"))
    if _sha256(FRESH_UNREAD / "questions.jsonl") != manifest["questions_file"]["sha256"]:
        raise RuntimeError("fresh_unread/questions.jsonl is not the file its manifest was built for")
    missing = [source["file"] for source in manifest["sources"] if not (FRESH_UNREAD / source["file"]).is_file()]
    if missing:
        raise RuntimeError(f"{len(missing)} of fresh_unread's workbooks are not here: python -m training.archive fetch fresh-unread-workbooks")
    items = []
    with open(FRESH_UNREAD / "questions.jsonl", encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            answer_type, gold = row["answer_type"], row["gold"]
            items.append(Item(f"fn/{row['id']}", row["question"], row["workbook_file"], row["domain"], row["kind"], "gold",
                              _fresh_loader(row["workbook_file"], FRESH_UNREAD),
                              lambda rows, t=answer_type, g=gold, q=row["question"]: fresh_grade(rows, t, g, q), None, []))
    return items


def fresh_mark() -> list[Item]:
    """The mark's sample (sets/fresh_mark, 2026-12-28): 246 questions on 46 public government workbooks (US federal and
    local, UK, Canadian, Queensland) no earlier set draws on, built as fresh dev's third round was (six candidates a
    workbook, each kept key a program's result reached again by a second pass), each workbook kept with three or more
    questions that passed both checks. Graded by the fresh sets' rules, by the key alone. The dev replay answers it
    only when it is named (regress/run_dev_decisions.py --sets freshmark) and holds it to no reference, so that the
    mark is read, and a formula can be fitted, on answers no rule was written from: its questions and its per-question
    records are read by programs, for counts and for a fit, and never opened for development. The manifest pins its
    questions file and every workbook by hash."""
    manifest = json.loads((FRESH_MARK / "manifest.json").read_text(encoding="utf-8"))
    if _sha256(FRESH_MARK / "questions.jsonl") != manifest["questions_file"]["sha256"]:
        raise RuntimeError("fresh_mark/questions.jsonl is not the file its manifest was built for")
    changed = [source["file"] for source in manifest["sources"] if _sha256(FRESH_MARK / source["file"]) != source["sha256"]]
    if changed:
        raise RuntimeError(f"{len(changed)} of fresh_mark's workbooks are not the files its manifest pins")
    items = []
    with open(FRESH_MARK / "questions.jsonl", encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            answer_type, gold = row["answer_type"], row["gold"]
            items.append(Item(f"fm/{row['id']}", row["question"], row["workbook_file"], row["domain"], row["kind"], "gold",
                              _fresh_loader(row["workbook_file"], FRESH_MARK),
                              lambda rows, t=answer_type, g=gold, q=row["question"]: fresh_grade(rows, t, g, q), None, []))
    return items


def fresh_unseen() -> list[Item]:
    """The unseen set (sets/fresh_unseen): questions on public U.S. federal workbooks from sites neither fresh set draws
    on, each key computed by a program and reached again by a blind check; the questions verification.json "scored",
    graded by the same rules, an answer in the form the sheet writes it (gold_as_written) right too (Item.alternate).
    Read at a launch gate only (regress/run_frozen.py --set unseen, totals only) and never for development: nothing
    else loads it."""
    verification = json.loads((FRESH_UNSEEN / "verification.json").read_text(encoding="utf-8"))
    if _sha256(FRESH_UNSEEN / "questions.jsonl") != verification["questions_sha256"]:
        raise RuntimeError("fresh_unseen/questions.jsonl is not the file its review verified")
    scored = set(verification["scored"])
    items = []
    with open(FRESH_UNSEEN / "questions.jsonl", encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            if row["id"] not in scored:
                continue
            answer_type, gold, written = row["answer_type"], row["gold"], row.get("gold_as_written")
            also = (lambda rows, t=answer_type, w=written, q=row["question"]: fresh_grade(rows, t, w, q)) if written not in (None, "") else None
            items.append(Item(f"fu/{row['id']}", row["question"], row["workbook_file"], row["domain"], row["kind"], "gold",
                              _fresh_loader(row["workbook_file"], FRESH_UNSEEN),
                              lambda rows, t=answer_type, g=gold, q=row["question"]: fresh_grade(rows, t, g, q), also, []))
    return items


def messy() -> list[Item]:
    """regress/messy_cases.py's dev split on its seeded workbooks, graded by its own grade. The frozen split is run
    later, once, and never from here."""
    from engine.program.catalog import Catalog
    from engine.sheet import compile_workbook, workbook_from_json
    from engine.tables import sheet_cell
    from regress.messy_cases import cases, grade_case
    from regress.messy_workbooks import workbook

    def load(name: str) -> Catalog:
        tabs = [{"name": tab["name"], "rows": [list(tab["columns"]), *[[sheet_cell(cell) for cell in row] for row in tab["rows"]]]} for tab in workbook(name)]
        return Catalog.from_model(compile_workbook(workbook_from_json({"name": name, "tabs": tabs})))

    def right(case, rows, key_alone=False) -> bool:
        return grade_case(case, {"result": {"columns": [], "rows": rows}}, key_alone=key_alone)[0] == "right"

    # the grade is the key as written, but where the review replaces it (case.instead); the alternate, the forms the
    # review accepts beside the key (regress/messy_cases.py _reviewed): one grade by both, the key alone still reported
    return [Item(f"messy{at}", case.question, case.workbook, case.workbook, case.family, "gold", lambda name=case.workbook: load(name),
                 lambda rows, c=case: right(c, rows, key_alone=not c.instead), (lambda rows, c=case: right(c, rows)) if case.also and not case.instead else None, [])
            for at, case in enumerate(cases()) if case.split == "dev"]


def tabs() -> list[Item]:
    """regress/tab_cases.py's questions on its workbooks of several tabs, each with the tab open when it is asked, graded
    by the messy benchmark's grade."""
    from engine.program.catalog import Catalog
    from engine.sheet import compile_workbook, workbook_from_json
    from regress.messy_cases import grade
    from regress.tab_cases import WORKBOOKS, cases

    def load(name: str) -> Catalog:
        return Catalog.from_model(compile_workbook(workbook_from_json({"name": name, "tabs": [{"name": tab, "rows": rows} for tab, rows in WORKBOOKS[name].items()]})))

    return [Item(f"tabs{at}", case.question, case.workbook, case.workbook, case.family, "gold", lambda name=case.workbook: load(name),
                 lambda rows, c=case: grade(c.expected, {"result": {"columns": [], "rows": rows}})[0] == "right", None, [], tab=case.view)
            for at, case in enumerate(cases())]


def dated() -> list[Item]:
    """regress/dated_cases.py's questions, each saying what day it is asked on, on the workbooks it makes. Graded by the
    messy benchmark's grade and held to the period asked: a grouped answer's lines are the key's groups and no other,
    and an answer of names ("names") is the key's names and no other."""
    from engine.program.catalog import Catalog
    from engine.sheet import compile_workbook, workbook_from_json
    from regress.dated_cases import WORKBOOKS, cases
    from regress.messy_cases import grade

    def load(name: str) -> Catalog:
        return Catalog.from_model(compile_workbook(workbook_from_json({"name": name, "tabs": [{"name": tab, "rows": rows} for tab, rows in WORKBOOKS[name].items()]})))

    def right(expected, rows) -> bool:
        kind, gold = expected
        rows = [list(row) for row in rows]
        if kind in ("names", "groups") and len(rows) != len(gold):
            return False
        if kind == "names":
            return {str(name) for name in gold} <= {str(cell) for row in rows for cell in row}
        return grade(expected, {"result": {"columns": [], "rows": rows}})[0] == "right"

    return [Item(f"dated{at}", case.question, case.workbook, case.workbook, case.family, "gold", lambda name=case.workbook: load(name),
                 lambda rows, c=case: right(c.expected, rows), (lambda rows, c=case: any(right(also, rows) for also in c.also)) if case.also else None, [])
            for at, case in enumerate(cases())]


# ------------------------------------------------------------------------------- SemTab: Tough Tables, Wikidata (2T_WD)
SEMTAB_SPLITS = ("Valid", "Test")
WIKIDATA_ENTITY = "http://www.wikidata.org/entity/"


def _semtab_qid(uri: str) -> str:
    return uri[len(WIKIDATA_ENTITY):] if uri.startswith(WIKIDATA_ENTITY) else uri


def _semtab_depths(held) -> dict[str, int]:
    return {_semtab_qid(uri): int(depth) for uri, depth in held.items()} if isinstance(held, dict) else {}


def semtab_2t() -> dict:
    """Tough Tables' Wikidata version as SemTab 2020 laid it out (sets/sources.json semtab_2t), both splits, 180 tables:
    {"tables": {id: {"split", "header", "rows"}}, "cea": {(table, row, column): (QID, ...)}, "cta": {(table, column):
    (type QID, ...)}, "ancestors" / "descendants": {type QID: {QID: levels}}}. A target's row counts the header as row
    0, so a table's data row r is rows[r - 1]; a target with several QIDs is right for any of them; "nil" is a target
    whose cell names no entity. The type hierarchy is SemTab's own (cta_gt_ancestor.json, cta_gt_descendent.json)."""
    root = _semtab_root()
    tables, cea, cta, ancestors, descendants = {}, {}, {}, {}, {}
    for split in SEMTAB_SPLITS:
        for path in sorted((root / split / "tables").glob("*.csv")):
            with open(path, encoding="utf-8", newline="") as source:
                grid = list(csv.reader(source))
            tables[path.stem] = {"split": split, "header": grid[0], "rows": grid[1:]}
        with open(root / split / "gt" / "cea_gt.csv", encoding="utf-8", newline="") as source:
            for table, row, column, entities in csv.reader(source):
                cea[(table, int(row), int(column))] = tuple(_semtab_qid(uri) for uri in entities.split())
        with open(root / split / "gt" / "cta_gt.csv", encoding="utf-8", newline="") as source:
            for table, column, types in csv.reader(source):
                cta[(table, int(column))] = tuple(_semtab_qid(uri) for uri in types.split())
        for name, into in (("cta_gt_ancestor.json", ancestors), ("cta_gt_descendent.json", descendants)):
            held = json.loads((root / split / "gt" / name).read_text(encoding="utf-8"))
            into.update({_semtab_qid(uri): _semtab_depths(depths) for uri, depths in held.items()})
    return {"tables": tables, "cea": cea, "cta": cta, "ancestors": ancestors, "descendants": descendants}


def _semtab_root() -> Path:
    source = SOURCES["semtab_2t"]
    return _need(datasets() / source["folder"] / source["root"])


def _semtab_f1(precision: float, recall: float) -> float:
    return 2 * precision * recall / (precision + recall) if precision + recall > 0 else 0.0


def semtab_cea_score(truth: dict, annotated: dict) -> dict:
    """SemTab 2020's CEA score, as its CEA_WD_Evaluator.py (shipped in the archive) computes it: an annotated target
    cell is right when its QID is one of the cell's ground-truth QIDs; precision is right / annotated targets, recall is
    right / targets. ``annotated``: {(table, row, column): QID}; cells that are no target are ignored, as there."""
    marked = [cell for cell in annotated if cell in truth]
    right = sum(1 for cell in marked if annotated[cell].lower() in {qid.lower() for qid in truth[cell]})
    precision = right / len(marked) if marked else 0.0
    recall = right / len(truth)
    return {"targets": len(truth), "annotated": len(marked), "right": right, "precision": precision, "recall": recall,
            "f1": _semtab_f1(precision, recall)}


def semtab_cta_column(types, annotation: str, ancestors: dict, descendants: dict) -> float:
    """One column's CTA score (SemTab 2020's CTA_WD_Evaluator.py): its best over the column's ground-truth types of 1
    for the type itself, 0.8 ** d for an ancestor d <= 5 levels up, 0.7 ** d for a descendant d <= 3 levels down, else
    0. (The published file reads Valid's hierarchy for every split; this reads each type's own split's.)"""
    best = 0.0
    for kind in types:
        if annotation == kind:
            score = 1.0
        elif annotation in ancestors.get(kind, {}):
            depth = ancestors[kind][annotation]
            score = 0.8 ** depth if depth <= 5 else 0.0
        elif annotation in descendants.get(kind, {}):
            depth = descendants[kind][annotation]
            score = 0.7 ** depth if depth <= 3 else 0.0
        else:
            score = 0.0
        best = max(best, score)
    return best


def semtab_cta_score(truth: dict, annotated: dict, ancestors: dict, descendants: dict) -> dict:
    """SemTab 2020's CTA score: approximate precision is the columns' summed score (``semtab_cta_column``) over the
    annotated targets, approximate recall the same sum over every target. ``annotated``: {(table, column): type QID}."""
    marked = [column for column in annotated if column in truth]
    total = sum(semtab_cta_column(truth[column], annotated[column], ancestors, descendants) for column in marked)
    exact = sum(1 for column in marked if annotated[column] in truth[column])
    precision = total / len(marked) if marked else 0.0
    recall = total / len(truth)
    return {"targets": len(truth), "annotated": len(marked), "score": total, "exact": exact, "precision": precision,
            "recall": recall, "f1": _semtab_f1(precision, recall)}


# ------------------------------------------------------------------------------------------------------- call store
class CallStore:
    """Recorded answers by request-body hash: every *.jsonl.gz and *.jsonl of ``folder`` (one line each: hash and the
    recorded answer), read once on first use. ``keep`` adds a new answer to this run's own batch (``batch``.jsonl in the
    folder), so parallel runs never write one file; ``pack`` compresses a finished batch for commit."""

    def __init__(self, folder: Path = CALLS, batch: str | None = None):
        self.folder, self.batch = Path(folder), batch
        self.lock, self.held = threading.Lock(), None

    def _load(self) -> dict:
        if self.held is None:
            held = {}
            for path in sorted(self.folder.glob("*.jsonl*")):
                opener = gzip.open if path.suffix == ".gz" else open
                with opener(path, "rt", encoding="utf-8") as source:
                    for line in source:
                        if line.strip() and line.endswith("\n"):     # a last line without its end is another run's write in progress
                            record = json.loads(line)
                            held[record.pop("hash")] = record
            self.held = held
        return self.held

    def get(self, digest: str) -> dict | None:
        with self.lock:
            return self._load().get(digest)

    def keep(self, digest: str, answer: dict) -> None:
        if self.batch is None:
            raise RuntimeError("this store records nothing: give it a batch name")
        with self.lock:
            self._load()[digest] = answer
            self.folder.mkdir(parents=True, exist_ok=True)
            with open(self.folder / f"{self.batch}.jsonl", "a", encoding="utf-8", newline="\n") as sink:
                sink.write(json.dumps({"hash": digest, **answer}, ensure_ascii=False, sort_keys=True) + "\n")


VECTORS = SETS / "vectors"


def use_vector_source(threads: int, live: bool = True) -> "VectorStore | None":
    """An evaluation's vectors from the configured source (engine/config.py VECTORS): Gemini Embedding 2's through
    the VectorStore (each text read from the endpoint once, kept by text under the served identity; ``live`` False, a
    plain replay, reads none from the endpoint), or bge-m3's on ``threads`` CPU threads. Returns the store, if any."""
    from engine import config
    if config.VECTORS == "bge-m3":
        import torch
        torch.set_num_threads(threads)
        return None
    return VectorStore(live=live).install()


class VectorMiss(RuntimeError):
    """A plain replay met a text whose vector the store does not hold under the served identity."""


class VectorStore:
    """Text vectors read from the embedding endpoint (engine/llm.py ``embed``, the VECTORS source), kept by text in one
    SQLite file a source and width (``folder``/<source>-<width>.sqlite; not in git, 4 KB a text: the archive's group
    vectors-<source>), so an evaluation or a build reads each text's vector from the endpoint once. The endpoint gives a
    text the same vector every time (2026-12-13), so the store saves time and never changes an answer. Installed as
    engine/llm.py EMBED_TRANSPORT (``install``).

    A vector is kept under the identity the engine serves it by (engine/program/stock.py vector_identity: the model,
    its width, the task a text is asked under and the characters read), each identity in a table of its own listed in
    ``identities``: a vector read under another task is never returned for this one (the 2026-12-15 review). A text it
    lacks is read through the transport it replaced and counted (``read_live``); with ``live`` False, a plain replay, it
    fails the read (VectorMiss)."""

    # The identity the store's first table was read under, 2026-12-13 to its stamping on 2026-12-15: 12 of its texts,
    # sampled and read again live that day, gave the same vectors (cosine 1.0).
    FIRST_IDENTITY = 'gemini-embedding-2/768|{"characters": 512, "task": "task: sentence similarity | query: "}'

    def __init__(self, folder: Path = VECTORS, live: bool = True):
        from engine import config
        self.path = Path(folder) / f"{config.VECTORS}-{config.VECTORS_DIMENSIONS}.sqlite"
        self.width = config.VECTORS_DIMENSIONS
        self.lock = threading.Lock()
        self.inner = None
        self.live = live
        self.read_live = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        import sqlite3
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=120)
        self.db.execute("CREATE TABLE IF NOT EXISTS vectors (text TEXT PRIMARY KEY, vector BLOB NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS identities (identity TEXT PRIMARY KEY, held TEXT NOT NULL)")
        self.db.execute("INSERT OR IGNORE INTO identities VALUES (?, 'vectors')", (self.FIRST_IDENTITY,))
        self.db.commit()
        self.tables: dict[str, str] = {}

    def table(self) -> str:
        """The table holding the vectors of the identity the engine serves now (read at each call: a run may change it)."""
        import hashlib

        from engine.program.stock import vector_identity
        identity = vector_identity()
        with self.lock:
            if identity not in self.tables:
                row = self.db.execute("SELECT held FROM identities WHERE identity = ?", (identity,)).fetchone()
                held = row[0] if row else "vectors_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
                if row is None:
                    self.db.execute(f'CREATE TABLE IF NOT EXISTS "{held}" (text TEXT PRIMARY KEY, vector BLOB NOT NULL)')
                    self.db.execute("INSERT OR IGNORE INTO identities VALUES (?, ?)", (identity, held))
                    self.db.commit()
                self.tables[identity] = held
            return self.tables[identity]

    def install(self) -> "VectorStore":
        from engine import llm
        if self.inner is None:
            self.inner = llm.EMBED_TRANSPORT
        llm.EMBED_TRANSPORT = self
        return self

    def held(self, texts: list[str], table: str | None = None) -> dict:
        """The stored vectors of ``texts`` under the served identity: {text: float32 vector}."""
        import numpy as np
        table = table or self.table()
        found = {}
        with self.lock:
            for start in range(0, len(texts), 900):
                part = texts[start:start + 900]
                rows = self.db.execute(f'SELECT text, vector FROM "{table}" WHERE text IN ({",".join("?" * len(part))})', part)
                found.update((text, np.frombuffer(blob, dtype=np.float32)) for text, blob in rows)
        return found

    def keep(self, texts: list[str], vectors, table: str | None = None) -> None:
        import numpy as np
        table = table or self.table()
        with self.lock:
            self.db.executemany(f'INSERT OR IGNORE INTO "{table}" VALUES (?, ?)',
                                [(text, np.ascontiguousarray(vector, dtype=np.float32).tobytes()) for text, vector in zip(texts, vectors)])
            self.db.commit()

    def __call__(self, texts: list[str]):
        import numpy as np
        table = self.table()
        found = self.held(list(texts), table)
        missing = list(dict.fromkeys(text for text in texts if text not in found))
        if missing:
            if not self.live:
                raise VectorMiss(f"{len(missing)} texts' vectors are not held under the served identity (a plain replay reads none live)")
            vectors = self.inner(missing)
            self.keep(missing, vectors, table)
            with self.lock:
                self.read_live += len(missing)
            found.update(zip(missing, vectors))
        return np.stack([found[text] for text in texts]).astype(np.float32)


def pack(folder: Path = CALLS) -> None:
    """Each plain batch of ``folder`` compressed to .jsonl.gz (sorted by hash, no timestamp, so the same answers give
    the same bytes), the plain file removed. A batch packed before keeps its lines: a run still writing it starts the
    plain file again, and the next pack adds those lines to the packed ones rather than replacing them."""
    for path in sorted(Path(folder).glob("*.jsonl")):
        target = path.with_name(path.name + ".gz")
        held = gzip.decompress(target.read_bytes()).decode("utf-8").splitlines() if target.exists() else []
        lines = sorted({line for line in [*held, *path.read_text(encoding="utf-8").splitlines()] if line.strip() and line.endswith("}")},
                       key=lambda line: json.loads(line)["hash"])
        with open(target, "wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as sink:
            for line in lines:
                sink.write((line + "\n").encode("utf-8"))
        path.unlink()
        print("packed", target, len(lines), flush=True)


def main(argv: list[str]) -> int:
    if argv[:1] == ["fetch"]:
        fetch(tuple(argv[1:]) or PUBLIC_SETS)
        return 0
    if argv[:1] == ["pack"]:
        pack(Path(argv[1]) if len(argv) > 1 else CALLS)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
