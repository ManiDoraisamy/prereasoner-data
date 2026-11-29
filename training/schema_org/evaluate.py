"""Score Schema.org property heads on held-out instances, on the properties they all serve.

    python -m training.schema_org.evaluate --corpus CORPUS.jsonl --cache CACHE.npz [--cache ...] \
        --head NAME=FOLDER[,FOLDER...] [--head ...] [--seen CORPUS.jsonl ...] [--out REPORT.json]

A head is a candidate folder (training/schema_org/data/experiments/<corpus>/) or the runtime bundle. The first
--head is the baseline. Rates are over the properties EVERY head qualifies, so two heads are never compared on
different label sets; the properties a head gains or loses against the baseline are listed apart, with their own
rates. --seen names a corpus a head was fitted on when the scored corpus is another one: an instance whose text or
split group that corpus holds outside its test split is left out, so no head is scored on what it trained on.

Several folders under one name are several fits of one corpus, a family, and two families differ on a measure only
where their ranges do not touch. The head is solved now and a corpus has one (train_property_head.fit_head); the
heads fitted before 2026-11-29 were one of many a seed could give, five seeds of one corpus standing more than a
point apart on half the properties (spider/results/RESULTS.md), and are compared as families.

Reads cached embeddings only (the trainer's cache format, any number of files). It never runs the encoder, and it
stops when a scored text has no embedding rather than scoring fewer.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np

from training.schema_org.instances import group_id, held_out, stratum_id

FIXTURES = ("demo_uploads", "product_templates")
ORDINARY = "ordinary_sheets"        # tables labelled fire by fire (corpus.ordinary_sheet_instances): a view of their own


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_head(folder: str | Path) -> dict:
    import torch

    folder = Path(folder)
    meta = json.loads((folder / "schema_property_model.json").read_text(encoding="utf-8"))
    state = torch.load(folder / "schema_property_head.pt", map_location="cpu")
    return {
        "folder": "/".join(folder.parts[-2:]), "corpus": meta["corpus_sha256"][:12], "seed": meta.get("seed"),
        "weights": meta["weights_sha256"][:12], "properties": tuple(meta["trained_properties"]),
        "weight": state["weight"].numpy().astype(np.float32), "bias": state["bias"].numpy().astype(np.float32),
        "thresholds": {uri: float(value) for uri, value in meta["thresholds"].items()},
        "qualified": frozenset(meta["qualified_properties"]),
    }


def fired(head: dict, vectors: np.ndarray) -> dict[str, np.ndarray]:
    """{property: which instances it fires on}, at the head's own thresholds, for the properties it qualifies."""
    scores = 1.0 / (1.0 + np.exp(-(vectors @ head["weight"].T + head["bias"])))
    return {uri: scores[:, column] >= head["thresholds"][uri]
            for column, uri in enumerate(head["properties"]) if uri in head["qualified"]}


def tally(decision: np.ndarray, truth: np.ndarray) -> np.ndarray:
    """[true positives, false positives, false negatives]."""
    return np.array([int((decision & truth).sum()), int((decision & ~truth).sum()), int((~decision & truth).sum())])


def rates(counts) -> dict:
    tp, fp, fn = (int(value) for value in counts)
    return {"labels": tp + fn, "recall": round(tp / (tp + fn), 4) if tp + fn else None,
            "precision": round(tp / (tp + fp), 4) if tp + fp else None}


def span(members: list[dict], measure: str) -> list | None:
    """[lowest, highest] of one rate across a family's fits; None where a fit has no such rate."""
    values = [member[measure] for member in members]
    return None if any(value is None for value in values) else [min(values), max(values)]


def against(family: list | None, baseline: list | None) -> str:
    """Where a family's range stands against the baseline's: apart only when the two ranges do not touch."""
    if family is None or baseline is None:
        return "unmeasured"
    if family[0] > baseline[1]:
        return "higher"
    if family[1] < baseline[0]:
        return "lower"
    return "within"


def served(family: list[dict]) -> frozenset[str]:
    """The properties every fit of a family qualifies."""
    return frozenset.intersection(*(member["qualified"] for member in family))


def views(items: list[dict]) -> dict[str, np.ndarray]:
    """Named subsets of the scored instances: all of them; the publishers' together, by whether their stratum was
    kept out of training, and each publisher alone; Wikidata's; the ordinary sheets'."""
    sources = [item["source"].removesuffix("_columns") for item in items]
    publisher = np.array([s not in ("wikidata", ORDINARY, *FIXTURES) for s in sources])
    unseen = np.array([held_out(item["instance_id"]) for item in items])
    stratified = np.array([stratum_id(item["instance_id"]) is not None for item in items])
    found = {"all": np.ones(len(items), dtype=bool), "publishers": publisher,
             "strata kept out of training": unseen, "strata trained on, other rows": publisher & stratified & ~unseen,
             "wikidata": np.array([s == "wikidata" for s in sources])}
    for source in sorted(set(sources) - {"wikidata", *FIXTURES}):
        found[source] = np.array([s == source for s in sources])
    return found


def compare(items: list[dict], vectors: np.ndarray, families: dict[str, list[dict]],
            subsets: dict[str, np.ndarray] | None = None) -> dict:
    """The report: every family's range on each view over the common properties, set against the first family."""
    names = list(families)
    baseline = names[0]
    offered = {name: served(family) for name, family in families.items()}
    common = sorted(frozenset.intersection(*offered.values()))
    every = sorted(frozenset.union(*(member["qualified"] for family in families.values() for member in family)))
    truth = {uri: np.array([uri in item["properties"] for item in items]) for uri in every}
    # A label nobody established (an instance's "unknown") is no part of a score: neither a miss nor a wrong fire.
    known = {uri: np.array([uri not in item.get("unknown", ()) for item in items]) for uri in every}
    decisions = {name: [fired(member, vectors) for member in family] for name, family in families.items()}
    short = lambda uri: uri.rsplit("/", 1)[-1]  # noqa: E731

    report = {
        "instances": len(items), "common_properties": len(common),
        "heads": {name: [{key: member[key] for key in ("folder", "corpus", "seed", "weights")}
                         | {"qualified": len(member["qualified"])} for member in family]
                  for name, family in families.items()},
        "gained": {name: sorted(short(uri) for uri in offered[name] - offered[baseline]) for name in names[1:]},
        "lost": {name: sorted(short(uri) for uri in offered[baseline] - offered[name]) for name in names[1:]},
        "unsteady": {name: sorted(short(uri) for uri in
                                  frozenset.union(*(member["qualified"] for member in family)) - offered[name])
                     for name, family in families.items()},
        "views": {},
    }
    for view, mask in (subsets or views(items)).items():
        if not mask.any():
            continue
        entry = {"instances": int(mask.sum()), "labels": int(sum(truth[uri][mask].sum() for uri in common)), "families": {}}
        for name in names:
            members, by_property = [], {uri: [] for uri in offered[name]}
            for decision in decisions[name]:
                counts = {uri: tally(decision[uri][mask & known[uri]], truth[uri][mask & known[uri]]) for uri in offered[name]}
                members.append(rates(sum((counts[uri] for uri in common), np.zeros(3, dtype=int))))
                for uri, value in counts.items():
                    by_property[uri].append(rates(value))
            entry["families"][name] = {
                "micro": {measure: span(members, measure) for measure in ("recall", "precision")},
                "properties": {short(uri): {"labels": fits[0]["labels"], "recall": span(fits, "recall"),
                                            "precision": span(fits, "precision")}
                               for uri, fits in sorted(by_property.items())},
            }
        base = entry["families"][baseline]
        for name in names[1:]:
            family = entry["families"][name]
            family["against_baseline"] = {measure: against(family["micro"][measure], base["micro"][measure])
                                          for measure in ("recall", "precision")}
            apart = {}
            for uri in common:
                mine, theirs = family["properties"][short(uri)], base["properties"][short(uri)]
                verdict = {measure: against(mine[measure], theirs[measure]) for measure in ("recall", "precision")}
                if "higher" in verdict.values() or "lower" in verdict.values():
                    apart[short(uri)] = {"labels": mine["labels"], **{
                        measure: {"is": verdict[measure], "baseline": theirs[measure], "family": mine[measure]}
                        for measure in ("recall", "precision")}}
            family["properties_apart"] = apart
        report["views"][view] = entry
    return report


def scored_instances(corpus: Path, split: str, seen: list[Path]) -> list[dict]:
    items = [row for row in map(json.loads, corpus.open(encoding="utf-8")) if row["split"] == split]
    for other in seen:
        held = [row for row in map(json.loads, other.open(encoding="utf-8")) if row["split"] != "test"]
        texts, groups = {row["text"] for row in held}, {group_id(row["instance_id"]) for row in held}
        items = [row for row in items if row["text"] not in texts and group_id(row["instance_id"]) not in groups]
    return items


def cache_encoders(caches: list[Path]) -> dict[str, str | None]:
    """The encoder each cache says embedded it: a record's reader can see that two caches are one encoder's."""
    stated = {}
    for cache in caches:
        held = np.load(cache, allow_pickle=False)
        stated[cache.name] = str(held["encoder_artifact_sha256"].item()) if "encoder_artifact_sha256" in held.files else None
    return stated


def code_identity() -> dict:
    """The commit this code is at and whether the checkout holds uncommitted changes."""
    root = Path(__file__).resolve().parents[2]
    run = lambda *command: subprocess.check_output(("git", "-C", str(root), *command), text=True).strip()  # noqa: E731
    return {"repository_commit": run("rev-parse", "HEAD"), "worktree_clean": not run("status", "--porcelain")}


def embeddings(texts: list[str], caches: list[Path]) -> np.ndarray:
    """The cached embedding of every text, from the trainer's caches; never the encoder."""
    known: dict[str, np.ndarray] = {}
    for cache in caches:
        held = np.load(cache, allow_pickle=False)
        known.update(zip([str(value) for value in held["text_hashes"]], held["embeddings"]))
    hashes = [_text_hash(text) for text in texts]
    missing = sum(1 for value in hashes if value not in known)
    if missing:
        raise SystemExit(f"{missing} of {len(texts)} texts have no embedding in {[c.as_posix() for c in caches]}")
    return np.stack([known[value] for value in hashes]).astype(np.float32)


def _show(report: dict) -> None:
    names = list(report["heads"])
    print(f"{report['instances']} instances scored; {report['common_properties']} properties every head qualifies")
    for name, members in report["heads"].items():
        print(f"  {name}: {len(members)} fit(s), corpus {members[0]['corpus']}, seeds {[m['seed'] for m in members]}, "
              f"qualified {sorted({m['qualified'] for m in members})}")
    for name in names[1:]:
        print(f"  {name} gains {report['gained'][name]} and loses {report['lost'][name]}")
    for name, uris in report["unsteady"].items():
        if uris:
            print(f"  {name}: qualified by some of its fits only: {uris}")
    for view, entry in report["views"].items():
        print(f"\n{view}: {entry['instances']} instances, {entry['labels']} labels")
        for name in names:
            family = entry["families"][name]
            verdict = family.get("against_baseline")
            print(f"  {name:12s} recall {family['micro']['recall']} precision {family['micro']['precision']}"
                  + (f"  ({verdict['recall']} / {verdict['precision']})" if verdict else ""))
        for name in names[1:]:
            for prop, row in entry["families"][name]["properties_apart"].items():
                parts = [f"{measure} {row[measure]['baseline']} -> {row[measure]['family']} {row[measure]['is']}"
                         for measure in ("recall", "precision") if row[measure]["is"] in ("higher", "lower")]
                print(f"    {name} {prop} ({row['labels']} labels): " + "; ".join(parts))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--cache", action="append", required=True)
    parser.add_argument("--head", action="append", required=True, help="NAME=FOLDER[,FOLDER...]; the first is the baseline")
    parser.add_argument("--seen", action="append", default=[], help="a corpus some scored head was fitted on")
    parser.add_argument("--split", default="test")
    parser.add_argument("--out")
    args = parser.parse_args()
    families = {}
    for spec in args.head:
        name, folders = spec.split("=", 1)
        families[name] = [load_head(folder) for folder in folders.split(",")]
    items = scored_instances(Path(args.corpus), args.split, [Path(value) for value in args.seen])
    report = compare(items, embeddings([item["text"] for item in items], [Path(value) for value in args.cache]), families)
    report = {"evaluator": code_identity(),
              "corpus": {"file": Path(args.corpus).name, "sha256": _file_sha256(Path(args.corpus)), "split": args.split},
              "seen": [{"file": Path(value).name, "sha256": _file_sha256(Path(value))} for value in args.seen],
              "caches": cache_encoders([Path(value) for value in args.cache]), **report}
    _show(report)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
