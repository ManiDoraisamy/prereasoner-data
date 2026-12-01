"""What the property head fires on real workbooks, and how much of it is right.

The corpus's held-out splits are publishers' rows and Wikidata's entities. A person's sheet is neither: on the
development workbooks four in five of the specific properties any head fired were wrong (numberOfEmployees on a
column of counts, dissolutionDate on a column of years), and no held-out split of the corpus showed it
(spider/results/RESULTS.md, 2026-11-29).

    python -m training.schema_org.real_sheets texts --out TEXTS.jsonl [--sets demo messy databench wtq freshdev]
    python -m training.schema_org.real_sheets fires --texts TEXTS.jsonl --cache CACHE.npz [--cache ...] \
        --head NAME=FOLDER[,FOLDER...] [--head ...] --out DIR

`texts` writes what the head reads on each development workbook as a client sends it: every request table's summary
(what engine.schema_model interpret_table profiles) and every column the served column path types
(engine/knowledge_typing.py: three cells or more, short, not all numbers, dates or TRUE/FALSE). It needs the
evaluation's own dependencies (regress/eval_sets.py) and the fetched public datasets.

`fires` pools every (text, specific property) any fit of any family fires and scores each family against the
judgements kept in regress/sets/schema_columns: two blind judges read the text and the property's schema.org
definition and nothing else, and a fire counts as right or wrong only where both say so. A fire nobody has judged
is written to DIR/to_judge.jsonl, without which head fired it, and counted apart; judge those before reading a
precision off a new head. A property every entity has (name, description, identifier) is not judged.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

SETS = ("demo", "messy", "databench", "wtq", "freshdev")       # the development workbooks: the measure
# Ordinary tables the corpus is fitted on, never a measure: WikiTableQuestions' training tables that no dev question
# reads, the tables of BIRD's training databases (not fetched by regress.eval_sets: bird_training_databases), and
# DataBench's training datasets, whose dev datasets are one of SETS.
TRAINING = ("wtq-train", "bird-train", "databench-train")
TRAINING_ROWS = 500             # the rows of a database table or of a dataset read as a sheet someone uploads
MAXVALS = 40                    # the cells of one column the head reads as a one-column table


def pair_id(text: str, uri: str) -> str:
    return hashlib.sha256(f"{text}\0{uri}".encode("utf-8")).hexdigest()[:16]


def table_texts(table: dict):
    """(column or '*', kind, text) of what the head reads on one request table."""
    from engine.kb_columns import sql_type_shares
    from engine.knowledge_typing import KnowledgeTypingMixin
    from engine.schema_model import summarize_table

    yield "*", "table", summarize_table(table)
    for index, column in enumerate(table["columns"]):
        cells = [str(row[index]) for row in table["rows"] if index < len(row) and row[index] not in (None, "")]
        kept = [cell for cell in cells if cell.strip()]
        if (len(cells) < 3 or not kept or sql_type_shares(cells)["TEXT"] == 0
                or sum(len(cell) for cell in kept) / len(kept) > KnowledgeTypingMixin.FREETEXT_MIN_AVGLEN):
            continue
        yield str(column), "column", summarize_table(
            {"name": str(column or "column"), "columns": [str(column or "value")], "rows": [[cell] for cell in kept][:MAXVALS]})


def uploaded_sheet(header, rows, name: str, position: int) -> dict:
    """A header and its rows as a client would upload them: a CSV, read as an uploaded sheet is. A carriage return in
    a cell becomes a line feed: a CSV writer quotes a line feed under every Python, and a bare carriage return only
    since 3.13, where an older reader then refuses the row."""
    from engine.tables import canonical_table_name, csv_table
    from regress.run_dev_decisions import csv_text

    rows = [[cell.replace("\r\n", "\n").replace("\r", "\n") if isinstance(cell, str) else cell for cell in row]
            for row in rows]
    return csv_table(csv_text([header, *rows]), canonical_table_name(name, position))


def databench_training_tables(books=None):
    """(dataset, request tables) of DataBench's training datasets (Osés Grijalba et al., LREC-COLING 2024; MIT), each
    dataset's first TRAINING_ROWS rows as a client would upload them (regress.eval_sets.databench_training_tables)."""
    from engine.tables import normalize_tables
    from regress import eval_sets

    for book, tab, header, rows in eval_sets.databench_training_tables(TRAINING_ROWS, books):
        yield book, normalize_tables([uploaded_sheet(header, rows, tab, 0)])


def bird_training_databases(books=None):
    """(database, request tables) of BIRD's training databases (Li et al., NeurIPS 2023; CC BY-SA 4.0), each table's
    first TRAINING_ROWS rows as a client would upload them. The databases are BIRD's train.zip
    (https://bird-bench.github.io/) unpacked under PREREASONER_DATASETS/bird/extracted/train/train_databases;
    regress.eval_sets does not fetch them."""
    import sqlite3

    from engine.tables import normalize_tables
    from regress import eval_sets

    root = eval_sets.datasets() / "bird" / "extracted" / "train" / "train_databases"
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is missing: unpack BIRD's train.zip there (https://bird-bench.github.io/)")
    for path in sorted(root.glob("*/*.sqlite")):
        if books is not None and path.parent.name not in books:
            continue
        connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        connection.text_factory = lambda value: value.decode("utf-8", errors="replace")
        try:
            names = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            request = []
            for position, name in enumerate(names):
                quoted = '"' + name.replace('"', '""') + '"'        # a table's own name, from the database's catalog
                cursor = connection.execute(f"SELECT * FROM {quoted} LIMIT {TRAINING_ROWS}")  # nosec B608
                header = [column[0] for column in cursor.description]
                rows = cursor.fetchall()
                if len(rows) >= 3:
                    request.append(uploaded_sheet(header, rows, name, position))
        finally:
            connection.close()
        yield path.parent.name, normalize_tables(request)


def workbook_tables(name: str, books=None):
    """(workbook, request tables) of a set, each workbook as a client uploads it: a development set, or a training
    set (TRAINING; ``books``: only these)."""
    from engine.tables import csv_table
    from regress import eval_sets
    from regress import run_dev_decisions as dev

    if name == "wtq-train":
        for item in eval_sets.wtq_training_tables():
            if books is None or item.book in books:
                yield item.book, dev.tables_of(item, "csv")
        return
    if name == "bird-train":
        yield from bird_training_databases(books)
        return
    if name == "databench-train":
        yield from databench_training_tables(books)
        return
    if name == "demo":
        for folder in sorted(Path("web/public/dataset").iterdir()):
            for path in sorted(folder.glob("*.csv")):
                yield folder.name, [csv_table(path.read_text(encoding="utf-8-sig", errors="replace"), path.stem)]
        return
    upload = "sidebar" if name == "freshdev" else dev.UPLOADS[name]
    seen = set()
    for item in dev.items_of(name, None):
        key = dev.workbook_key(item, upload)
        if key in seen:
            continue
        seen.add(key)
        try:
            yield str(key), dev.tables_of(item, upload)
        except dev.UploadRefused as refused:        # what the person uploading it meets; no table reaches the head
            print(f"   {name} {item.book}: {refused}", flush=True)


def write_texts(out: Path, names) -> None:
    held, counts = set(), Counter()
    with out.open("w", encoding="utf-8", newline="\n") as target:
        for name in names:
            for book, request in workbook_tables(name):
                for table in request:
                    for column, kind, text in table_texts(table):
                        if text in held:
                            continue
                        held.add(text)
                        counts[name] += 1
                        target.write(json.dumps({"set": name, "book": book, "table": table["name"], "column": column,
                                                 "kind": kind, "text": text}, ensure_ascii=False) + "\n")
    print(f"{sum(counts.values())} texts: {dict(counts)}")


def pooled_fires(rows: list[dict], vectors, families: dict[str, list[dict]]) -> dict[tuple[int, str], dict]:
    """{(text index, property): {family: the seeds of its fits that fired}} over the specific properties."""
    from engine.schema_org import load_contract
    from training.schema_org.evaluate import fired
    from training.schema_org.source_adapters import generic_evidence

    generic = generic_evidence(load_contract())
    pairs: dict[tuple[int, str], dict] = {}
    for name, family in families.items():
        for member in family:
            for uri, mask in fired(member, vectors).items():
                if uri in generic:
                    continue
                for index in mask.nonzero()[0]:
                    pairs.setdefault((int(index), uri), {}).setdefault(name, []).append(member["seed"])
    return pairs


def score(pairs: dict, rows: list[dict], verdicts: dict[str, str], families: dict[str, list[dict]]) -> dict:
    """Per family, across its fits: fires both judges call right, call wrong, set aside, not yet judged; precision
    over the fires judged right or wrong; and the right and wrong fires by development set."""
    report = {"texts": len(rows), "pairs": len(pairs), "families": {}}
    sets = sorted({row["set"] for row in rows})
    for name, family in families.items():
        fits = []
        for member in family:
            said = Counter((rows[index]["set"], verdicts.get(pair_id(rows[index]["text"], uri), "unjudged"))
                           for (index, uri), by in pairs.items() if member["seed"] in by.get(name, ()))
            counts = Counter()
            for (_set, verdict), count in said.items():
                counts[verdict] += count
            judged = counts["right"] + counts["wrong"]
            fits.append({"seed": member["seed"], "right": counts["right"], "wrong": counts["wrong"],
                         "set_aside": counts["set aside"], "unjudged": counts["unjudged"],
                         "precision": round(counts["right"] / judged, 4) if judged else None,
                         "by_set": {each: {"right": said[(each, "right")], "wrong": said[(each, "wrong")]} for each in sets}})
        span = lambda key: [min(fit[key] for fit in fits), max(fit[key] for fit in fits)]  # noqa: E731
        within = lambda each, key: [min(fit["by_set"][each][key] for fit in fits), max(fit["by_set"][each][key] for fit in fits)]  # noqa: E731
        report["families"][name] = {
            "fits": fits, "right": span("right"), "wrong": span("wrong"), "unjudged": span("unjudged"),
            "precision": span("precision") if all(fit["precision"] is not None for fit in fits) else None,
            # Where the fires fall: a head fitted on one public set's tables is read on the other sets too.
            "by_set": {each: {"right": within(each, "right"), "wrong": within(each, "wrong")} for each in sets}}
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    texts = commands.add_parser("texts")
    texts.add_argument("--out", required=True)
    texts.add_argument("--sets", nargs="+", default=list(SETS), choices=(*SETS, *TRAINING))
    fires = commands.add_parser("fires")
    fires.add_argument("--texts", required=True)
    fires.add_argument("--cache", action="append", required=True)
    fires.add_argument("--head", action="append", required=True)
    fires.add_argument("--out", required=True)
    args = parser.parse_args()
    if args.command == "texts":
        write_texts(Path(args.out), args.sets)
        return

    from engine.schema_org import load_contract
    from regress.eval_sets import schema_column_verdicts
    from training.schema_org.evaluate import cache_encoders, code_identity, embeddings, load_head

    contract = load_contract()
    rows = [json.loads(line) for line in open(args.texts, encoding="utf-8")]
    caches = [Path(value) for value in args.cache]
    families = {spec.split("=", 1)[0]: [load_head(folder) for folder in spec.split("=", 1)[1].split(",")] for spec in args.head}
    pairs = pooled_fires(rows, embeddings([row["text"] for row in rows], caches), families)
    verdicts = schema_column_verdicts()
    report = {"evaluator": code_identity(), "caches": cache_encoders(caches),
              "heads": {name: [{key: member[key] for key in ("folder", "corpus", "seed", "weights")} for member in family]
                        for name, family in families.items()},
              "judged": dict(Counter(verdicts.values())), **score(pairs, rows, verdicts, families)}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "pairs.jsonl").open("w", encoding="utf-8", newline="\n") as full, \
            (out / "to_judge.jsonl").open("w", encoding="utf-8", newline="\n") as blind:
        for (index, uri), by in sorted(pairs.items(), key=lambda item: pair_id(rows[item[0][0]]["text"], item[0][1])):
            row, prop = rows[index], contract.properties[uri]
            pair = pair_id(row["text"], uri)
            full.write(json.dumps({"pair": pair, **{key: row[key] for key in ("set", "book", "table", "column", "kind", "text")},
                                   "property": prop.name, "fired_by": by}, ensure_ascii=False) + "\n")
            if pair not in verdicts:
                blind.write(json.dumps({"pair": pair, "text": row["text"], "property": prop.name, "definition": prop.comment},
                                       ensure_ascii=False) + "\n")
    (out / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"{report['texts']} texts, {report['pairs']} (text, property) fires pooled; judged so far {report['judged']}")
    for name, family in report["families"].items():
        print(f"  {name:16s} right {family['right']} wrong {family['wrong']} unjudged {family['unjudged']} precision {family['precision']}")
        print("      " + "; ".join(f"{each} {found['right']} right {found['wrong']} wrong" for each, found in family["by_set"].items()))


if __name__ == "__main__":
    main()
