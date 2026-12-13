"""The stock reading's similarity scale for a vector source other than bge-m3 (engine/program/stock.py ``scaled``).

The decoder's cuts (engine/program/decoder.py Policy: strong_condition, shown_together, and its tests of a score over
nothing) and the stock reading's sum of a target's similarity and the word reader's score were set on stock bge-m3's
cosines. Gemini Embedding 2 holds texts closer: unrelated names of one kind stand at 0.85 where bge-m3 holds them far
lower, so on its raw cosines more conditions pass the cuts and the readings listed for the Decisions API carry filters
the question never asks for (fresh measurement 2026-12-13, messy: "visits per department" read as "where No Show is N";
1 won, 4 lost against the references). The scale maps a source's similarity onto bge-m3's by quantiles: on the same
phrases and targets of dev questions, read by both sources as the stock reading reads them (each target's best
similarity over the question's phrases), the source's q-th quantile goes to bge-m3's q-th quantile. The map is monotone,
so it keeps the source's order of targets and moves only where the cuts fall.

``collect`` (VECTORS set to the source; loads bge-m3 beside it, so it runs where torch is installed): the pairs, on a
seeded spread of the dev replay's questions (regress/run_dev_decisions.py), each Decisions call answered from the
recorded calls, the source's vectors through the evaluation's VectorStore.
``fit``: the quantile map (QUANTILES points) and its provenance, a candidate.
``promote``: the candidate into engine/data/stock_scale.json, pinned in weights_manifest.json's committed_artifacts: the
one writer of engine/data/stock_scale.json. Rollback: git checkout the previous stock_scale.json and manifest together.

usage: python -m training.vectors.scale collect PAIRS.npz [PER_SET]
       python -m training.vectors.scale fit PAIRS.npz CANDIDATE.json
       python -m training.vectors.scale promote CANDIDATE.json"""
from __future__ import annotations

import json
import random
import sys
import tempfile
from pathlib import Path

import numpy as np

QUANTILES = 201              # the map's points: the 0th, 0.5th, ... 100th percentiles
PER_SET = 40                 # questions of each dev set, spread over the set in its order
TARGETS_DRAWN = 60           # a table's targets read by both sources, a seeded draw of them where it holds more: bge-m3
                             # on a CPU reads a few dozen texts a second, and a draw keeps the targets' distribution
SETS = ("messy", "freshdev", "wtq", "databench")
NAME = "stock_scale.json"


def collect(out: Path, per_set: int = PER_SET) -> None:
    import engine.llm as llm
    import engine.program.stock as stock
    import regress.run_dev_decisions as dev
    from engine.named.backbone import load_backbone
    from engine.named.units import T_BAND, T_LINE, T_VALUE
    from engine.prepared import scratch_database
    from engine.program.index import question_words
    from engine.tables import TableQuery
    from regress import eval_sets

    if stock.vector_name() == stock.STOCK_BACKBONE:
        raise SystemExit("set VECTORS to the source the scale is for: bge-m3 is the scale itself")
    eval_sets.use_vector_source(4)
    unscaled = (np.array([-1.0, 1.0]), np.array([-1.0, 1.0]))
    stock._READER = stock.StockReader(stock.GeminiVectors(scale=unscaled))
    llm.DECISIONS_TRANSPORT = dev.Replay(eval_sets.CallStore(eval_sets.CALLS, None), out.parent / "scale-misses")
    onto = stock.StockReader(stock.BackboneVectors(load_backbone(stock.STOCK_BACKBONE)))
    source = stock.stock_reader()
    found = {"source": [], "onto": [], "value": [], "question": []}
    read = stock.StockReader.read

    def reading(self, question, catalog, decoder, targets):
        words = question_words(question)
        phrases = sorted({" ".join(words[at:at + size]) for size in range(1, stock.PHRASE_WORDS + 1)
                          for at in range(len(words) - size + 1)} | {question})
        asked, asked_onto = source.encode(phrases), onto.encode(phrases)
        for table in catalog.tables:
            held = targets.get(table.id)
            if held is None or not table.lines or not held[0]:
                continue
            texts = stock.target_texts(table, held[0])
            drawn = sorted(random.Random(f"{question}|{table.id}").sample(range(len(texts)), min(len(texts), TARGETS_DRAWN)))
            texts = [texts[at] for at in drawn]
            found["source"].append((asked @ source.encode(texts).T).max(axis=0))
            found["onto"].append((asked_onto @ onto.encode(texts).T).max(axis=0))
            found["value"].append(np.array([held[0][at].kind in (T_VALUE, T_LINE, T_BAND) for at in drawn]))
            found["question"].append(np.full(len(texts), len(found["question"])))
        return read(self, question, catalog, decoder, targets)

    stock.StockReader.read = reading
    planner = TableQuery()
    asked = []
    for name in SETS:
        items = dev.items_of(name, None)
        for item in items[::max(1, len(items) // per_set)][:per_set]:
            try:
                with scratch_database():
                    planner.select_query(item.question, dev.tables_of(item))
                asked.append(item.id)
                print(f"{item.id}: {sum(len(part) for part in found['source'])} pairs", flush=True)
            except Exception as error:      # noqa: BLE001 - a question the records cannot replay is left out, named
                print(f"{name} {item.id}: {type(error).__name__}", flush=True)
        print(f"{name}: {sum(len(part) for part in found['source'])} pairs so far", flush=True)
    stock.StockReader.read = read
    np.savez(out, source=np.concatenate(found["source"]), onto=np.concatenate(found["onto"]),
             value=np.concatenate(found["value"]), question=np.concatenate(found["question"]),
             asked=np.array(asked), name=np.array(stock.vector_name()))
    print(f"wrote {out}", flush=True)


def quantile_map(source: np.ndarray, onto: np.ndarray, points: int = QUANTILES) -> list[list[float]]:
    """[[x, y]]: the source's quantiles and bge-m3's at the same levels, both strictly rising (a level that repeats
    either is left out), so the map and its inverse are both functions."""
    levels = np.linspace(0.0, 1.0, points)
    xs, ys = np.quantile(source, levels), np.quantile(onto, levels)
    out = []
    for x, y in zip(xs, ys):
        x, y = round(float(x), 6), round(float(y), 6)
        if not out or (x > out[-1][0] and y > out[-1][1]):
            out.append([x, y])
    return out


def fit(pairs: Path, out: Path) -> dict:
    held = np.load(pairs)
    source, onto, value = held["source"].astype(np.float64), held["onto"].astype(np.float64), held["value"].astype(bool)
    points = quantile_map(source, onto)
    mapped = np.interp(source, [x for x, _y in points], [y for _x, y in points])
    report = {"pairs": int(len(source)), "value_pairs": int(value.sum()), "questions": int(len(held["asked"])),
              "spearman_source_onto": float(np.corrcoef(np.argsort(np.argsort(source)), np.argsort(np.argsort(onto)))[0, 1]),
              "mean_abs_gap": {"raw": float(np.abs(source - onto).mean()), "mapped": float(np.abs(mapped - onto).mean())},
              "value_map_gap": float(np.abs(np.interp(source[value], [x for x, _y in points], [y for _x, y in points])
                                            - np.interp(source[value], *zip(*quantile_map(source[value], onto[value])))).max())
              if value.any() else None}
    candidate = {"source": str(held["name"]), "onto": "bge-m3", "points": points,
                 "provenance": {"pairs_file": pairs.name, "sets": list(SETS), "per_set": PER_SET, **report}}
    out.write_text(json.dumps(candidate, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(report, indent=1), flush=True)
    return candidate


def promote(path: Path) -> None:
    from engine.artifact_provenance import json_artifact_bytes, sha256_file, validate_weight_bundle
    from engine.config import DATA_DIR
    from engine.program.stock import read_scale
    candidate = json.loads(path.read_text(encoding="utf-8"))
    body = json_artifact_bytes(candidate, indent=1)
    with tempfile.TemporaryDirectory() as folder:
        trial = Path(folder) / NAME
        trial.write_bytes(body)
        read_scale(trial, candidate["source"])
    runtime = Path(DATA_DIR)
    (runtime / NAME).write_bytes(body)
    manifest_path = runtime / "weights_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.setdefault("committed_artifacts", {})[NAME] = {
        "note": "tracked in git; the stock reading's similarity scale for its vector source (engine/program/stock.py, "
                "training/vectors/scale.py)",
        "sha256": sha256_file(runtime / NAME)}
    manifest_path.write_bytes(json_artifact_bytes(manifest, indent=2))
    validate_weight_bundle(runtime, manifest)
    print(f"promoted the {candidate['source']} scale {manifest['committed_artifacts'][NAME]['sha256'][:12]} from {path}", flush=True)


def main(argv: list[str]) -> int:
    if argv[0] == "collect":
        collect(Path(argv[1]), int(argv[2]) if len(argv) > 2 else PER_SET)
    elif argv[0] == "fit":
        fit(Path(argv[1]), Path(argv[2]))
    elif argv[0] == "promote":
        promote(Path(argv[1]))
    else:
        raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
