"""The knowledgebase's user-defined types as named dimensions on single values: one sigmoid per type over a value's
bge-m3 vector, as serving encodes a cell (engine/program/stock.py: TextBackbone.encode_texts at TEXT_TOKENS, unit
length, float16).

The contract (spider/results/RESULTS.md and DECISIONS.md, 2026-12-02): a value's base type is the parser's
(engine/kb_columns.py sql_type) and is not learned; only TEXT values carry a user-defined type. A name is 1 on every
type a bearer of it belongs to (training/kb_tables/dims_data.py's lookups: Wikidata class by P31/P279*, an occupation by
P106/P279* of a human) and on the type it was drawn for; a known name is 0 on the rest; an unknown name is masked on the
rest, never a negative. A type is under another where nearly all of its known names are also the other's (the
hierarchy, from the labels). Names split by their folded spelling, so one name never sits on both sides; each training
and calibration name also travels as one seeded misspelling with its labels.

  assemble EXP   dataset.jsonl.gz (train and calibration rows), tests.json (T1 single names, T2 columns of names, T4
                 confusers; frozen before any fit), semtab.json (the SemTab columns' sampled values), texts.jsonl.gz
                 (every text the fit encodes), hierarchy.json
  fit EXP OUT    encode every text, fit the sigmoids (all types at once, masked binary cross-entropy, L2 penalty picked
                 per type on the calibration names, full-batch L-BFGS), set each threshold at the lowest score with 95%
                 precision on the calibration names plus a 0.01 dead band, score every evaluation text. Writes
                 OUT/dims.npz, dims.json, scores.npz, done.json. Runs on a leased GPU (training/kb_tables/lease.py) or here.

usage: python -m training.kb_tables.dims assemble EXP
       python -m training.kb_tables.dims fit EXP OUT [--device cuda|cpu]"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import random
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

SPLIT_SEED, NOISE_SEED, SAMPLE_SEED = "kbdims-split-v1", "kbdims-noise-v1", "kbdims-sample-v1"
PRECISION, DEAD_BAND = 0.95, 0.01
PENALTIES = (1e-6, 1e-5, 1e-4, 1e-3)
SUBTYPE_SHARE, SUBTYPE_SUPPORT = 0.95, 30
T1_PER_TYPE, T2_COLUMNS, T2_CELLS, T4_NAMES = 100, 10, 12, 500
TEXT_TOKENS = 32


def fold(name: str) -> str:
    """A name's spelling for the split: case and every non-word character dropped."""
    return re.sub(r"\W+", "", name.casefold())


def split_of(name: str) -> str:
    """train (80%), calibration (10%) or test (10%), by the folded spelling."""
    bucket = int(hashlib.sha256(f"{SPLIT_SEED}:{fold(name)}".encode("utf-8")).hexdigest()[:8], 16) % 100
    return "train" if bucket < 80 else "calibration" if bucket < 90 else "test"


def misspelt(name: str) -> str | None:
    """One seeded misspelling: a doubled, dropped or swapped letter, or the case changed (SemTab's kinds)."""
    rng = random.Random(f"{NOISE_SEED}:{name}")
    letters = [i for i, ch in enumerate(name) if ch.isalpha()]
    if len(name) < 4 or len(letters) < 3:
        return None
    kind, at = rng.randrange(4), rng.choice(letters[1:-1])
    out = (name[:at] + name[at] + name[at:] if kind == 0 else name[:at] + name[at + 1:] if kind == 1
           else name[:at] + name[at + 1] + name[at] + name[at + 2:] if kind == 2 and at + 1 < len(name)
           else name.upper() if rng.random() < 0.5 else name.lower())
    return out if out != name else None


def labelled(exp: Path) -> tuple[list[str], dict[str, dict], list[dict]]:
    """(the type names in order, {name: {"pos": set, "known": bool, "drawn": set, "confuser": bool}}, the types)."""
    held = json.loads((exp / "types.json").read_text(encoding="utf-8"))
    types = held["types"]
    order = [t["type"] for t in types]
    names: dict[str, dict] = {}
    for draw in map(json.loads, (exp / "draws.jsonl").open(encoding="utf-8")):
        for name in draw["names"]:
            entry = names.setdefault(name, {"pos": set(), "known": False, "drawn": set(), "confuser": False})
            if draw["source"] == "confuser":
                entry["confuser"] = True
            else:
                entry["drawn"].add(draw["of"])
    looked = {row["name"]: row for row in map(json.loads, (exp / "lookups.jsonl").open(encoding="utf-8"))}
    out = {}
    for name, entry in names.items():
        row = looked.get(name)
        if row is None:                                    # not usable (not TEXT, too long) or not yet looked up
            continue
        entry["known"] = row["known"]
        entry["pos"] = set(row["types"]) | entry["drawn"]
        out[name] = entry
    return order, out, types


def hierarchy(order: list[str], names: dict[str, dict]) -> dict[str, list[str]]:
    """{type: the types it lies under}: B is over A where SUBTYPE_SHARE of A's known names are also B's."""
    count, both = Counter(), Counter()
    for entry in names.values():
        if not entry["known"]:
            continue
        for a in entry["pos"]:
            count[a] += 1
            for b in entry["pos"]:
                if a != b:
                    both[a, b] += 1
    return {a: sorted(b for b in order if b != a and count[a] >= SUBTYPE_SUPPORT and both[a, b] >= SUBTYPE_SHARE * count[a])
            for a in order}


def semtab_columns() -> list[dict]:
    """Every column of SemTab's Tough Tables the typing reads, with the values a column's share is read on."""
    from engine.kb_columns import check_sample, key_role, sql_type_shares
    from engine.tables import csv_table, normalize_tables
    from regress import eval_sets
    data = eval_sets.semtab_2t()
    root = eval_sets._semtab_root()
    out = []
    for tid in sorted(data["tables"]):
        text = (root / data["tables"][tid]["split"] / "tables" / f"{tid}.csv").read_text(encoding="utf-8")
        table = normalize_tables([csv_table(text, tid)])[0]
        for ci, column in enumerate(table["columns"]):
            cells = [str(row[ci]).strip() for row in table["rows"] if ci < len(row) and str(row[ci]).strip()]
            if len(cells) < 3 or sql_type_shares(cells)["TEXT"] == 0 or key_role(cells):
                continue
            out.append({"table": tid, "position": ci, "header": column, "values": check_sample(cells),
                        "cells": len(cells)})
    return out


def assemble(exp: Path) -> None:
    order, names, types = labelled(exp)
    tree = hierarchy(order, names)
    rows, by_type_test = [], defaultdict(list)
    confusers = []
    for name in sorted(names):
        entry = names[name]
        split = split_of(name)
        targets = {t: 1 for t in entry["pos"]}
        if entry["known"]:
            targets.update({t: 0 for t in order if t not in entry["pos"]})
        if split == "test":
            if entry["confuser"] and not entry["drawn"]:
                confusers.append({"text": name, "pos": sorted(entry["pos"]), "known": entry["known"]})
            for t in entry["pos"]:
                by_type_test[t].append(name)
            continue
        rows.append({"text": name, "split": split, "targets": targets})
        noisy = misspelt(name)
        if noisy and noisy not in names:
            rows.append({"text": noisy, "split": split, "targets": targets, "noise_of": name})
    rng = random.Random(SAMPLE_SEED)
    t1, t2 = [], []
    for t in order:
        pool = sorted(by_type_test[t])
        if len(pool) < T1_PER_TYPE:
            continue
        for name in rng.sample(pool, T1_PER_TYPE):
            t1.append({"text": name, "type": t, "pos": sorted(names[name]["pos"]), "known": names[name]["known"]})
        for k in range(T2_COLUMNS):
            t2.append({"type": t, "values": rng.sample(pool, T2_CELLS)})
    t4 = rng.sample(confusers, min(T4_NAMES, len(confusers)))
    semtab = semtab_columns()
    tests = {"t1": t1, "t2": t2, "t4": t4}
    texts = sorted({r["text"] for r in rows} | {i["text"] for i in t1} | {v for c in t2 for v in c["values"]}
                   | {i["text"] for i in t4} | {v for c in semtab for v in c["values"]})
    (exp / "tests.json").write_text(json.dumps(tests, ensure_ascii=False), encoding="utf-8")
    (exp / "semtab.json").write_text(json.dumps(semtab, ensure_ascii=False), encoding="utf-8")
    (exp / "hierarchy.json").write_text(json.dumps(tree, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    with gzip.open(exp / "dataset.jsonl.gz", "wt", encoding="utf-8", newline="\n") as sink:
        for row in rows:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
    with gzip.open(exp / "texts.jsonl.gz", "wt", encoding="utf-8", newline="\n") as sink:
        for text in texts:
            sink.write(json.dumps(text, ensure_ascii=False) + "\n")
    (exp / "order.json").write_text(json.dumps(order, ensure_ascii=False), encoding="utf-8")
    split_counts = Counter(r["split"] for r in rows)
    positives = Counter(t for r in rows if r["split"] == "train" for t, v in r["targets"].items() if v == 1)
    print(f"{len(names)} names; rows {dict(split_counts)}; texts {len(texts)}; T1 {len(t1)} over "
          f"{len({i['type'] for i in t1})} types, T2 {len(t2)}, T4 {len(t4)}, SemTab columns {len(semtab)}")
    print("train positives by type:", dict(sorted(positives.items(), key=lambda kv: -kv[1])))
    print("hierarchy:", {a: b for a, b in tree.items() if b})


def encode(texts: list[str], device: str):
    """Unit fp32 vectors, then float16, as serving keeps a cell's (engine/program/stock.py encode)."""
    import torch
    from engine.named.backbone import load_backbone
    backbone = load_backbone("bge-m3").to(device)
    out = []
    started = time.time()
    with torch.inference_mode():
        for at in range(0, len(texts), 4096):
            chunk = texts[at:at + 4096]
            distinct, vectors = backbone.encode_texts(chunk, max_tokens=TEXT_TOKENS, batch=256 if device == "cuda" else 64)
            vectors = torch.nn.functional.normalize(vectors.float(), dim=-1).cpu()
            index = {text: i for i, text in enumerate(distinct)}
            out.append(torch.stack([vectors[index[text]] for text in chunk]).half())
            print(f"  encoded {min(at + 4096, len(texts))}/{len(texts)} in {time.time() - started:.0f} s", flush=True)
    return torch.cat(out)


def fit(exp: Path, out: Path, device: str) -> None:
    import numpy as np
    import torch
    out.mkdir(parents=True, exist_ok=True)
    order = json.loads((exp / "order.json").read_text(encoding="utf-8"))
    texts = [json.loads(line) for line in gzip.open(exp / "texts.jsonl.gz", "rt", encoding="utf-8")]
    at = {text: i for i, text in enumerate(texts)}
    vectors = encode(texts, device)
    rows = [json.loads(line) for line in gzip.open(exp / "dataset.jsonl.gz", "rt", encoding="utf-8")]
    k = len(order)
    column = {t: j for j, t in enumerate(order)}

    def matrices(split):
        chosen = [r for r in rows if r["split"] == split]
        x = vectors[[at[r["text"]] for r in chosen]].float().to(device)
        y = np.zeros((len(chosen), k), dtype=np.float32)
        m = np.zeros((len(chosen), k), dtype=np.float32)
        for i, r in enumerate(chosen):
            for t, v in r["targets"].items():
                y[i, column[t]], m[i, column[t]] = float(v), 1.0
        return x, torch.from_numpy(y).to(device), torch.from_numpy(m).to(device)

    xt, yt, mt = matrices("train")
    xc, yc, mc = matrices("calibration")
    torch.manual_seed(0)
    fitted, losses = {}, {}
    for penalty in PENALTIES:
        w = torch.zeros((xt.shape[1], k), device=device, requires_grad=True)
        b = torch.zeros(k, device=device, requires_grad=True)
        optimizer = torch.optim.LBFGS([w, b], lr=1.0, max_iter=300, history_size=20, line_search_fn="strong_wolfe")
        weight = mt / mt.sum(0).clamp(min=1.0)                             # each type's loss is its own mean

        def closure():
            optimizer.zero_grad()
            loss = (torch.nn.functional.binary_cross_entropy_with_logits(xt @ w + b, yt, reduction="none") * weight).sum() \
                + penalty * (w * w).sum()
            loss.backward()
            return loss
        optimizer.step(closure)
        with torch.no_grad():
            calib = torch.nn.functional.binary_cross_entropy_with_logits(xc @ w + b, yc, reduction="none")
            losses[penalty] = ((calib * mc).sum(0) / mc.sum(0).clamp(min=1.0)).cpu().numpy()
            fitted[penalty] = (w.detach().clone(), b.detach().clone())
        print(f"  penalty {penalty:g}: calibration loss {float(losses[penalty].mean()):.4f}", flush=True)
    chosen = [min(PENALTIES, key=lambda p: losses[p][j]) for j in range(k)]
    weights = torch.stack([fitted[chosen[j]][0][:, j] for j in range(k)], dim=1)
    biases = torch.stack([fitted[chosen[j]][1][j] for j in range(k)])
    with torch.no_grad():
        scores = torch.sigmoid(xc @ weights + biases).cpu().numpy()
    yc, mc = yc.cpu().numpy(), mc.cpu().numpy()
    thresholds, calibration = [], {}
    for j, t in enumerate(order):
        known = mc[:, j] > 0
        s, y = scores[known, j], yc[known, j]
        threshold = 1.01
        if y.sum() >= 5:
            for cut in np.unique(np.round(s, 4)):
                fires = s >= cut
                if fires.sum() and y[fires].mean() >= PRECISION:
                    threshold = float(cut)
                    break
        fired = s >= threshold
        calibration[t] = {"positives": int(y.sum()), "negatives": int((1 - y).sum()), "penalty": chosen[j],
                          "precision": round(float(y[fired].mean()), 4) if fired.sum() else None,
                          "recall": round(float(fired[y == 1].mean()), 4) if y.sum() else None}
        thresholds.append(min(1.01, threshold + DEAD_BAND) if threshold <= 1.0 else threshold)
    evaluation = sorted({i["text"] for i in json.loads((exp / "tests.json").read_text(encoding="utf-8"))["t1"]}
                        | {v for c in json.loads((exp / "tests.json").read_text(encoding="utf-8"))["t2"] for v in c["values"]}
                        | {i["text"] for i in json.loads((exp / "tests.json").read_text(encoding="utf-8"))["t4"]}
                        | {v for c in json.loads((exp / "semtab.json").read_text(encoding="utf-8")) for v in c["values"]})
    with torch.no_grad():
        ev = torch.sigmoid(vectors[[at[t] for t in evaluation]].float().to(device) @ weights + biases).cpu().numpy()
    np.savez(out / "dims.npz", weight=weights.cpu().numpy().astype(np.float32), bias=biases.cpu().numpy().astype(np.float32))
    np.savez_compressed(out / "scores.npz", scores=ev.astype(np.float16))
    (out / "scores_texts.json").write_text(json.dumps(evaluation, ensure_ascii=False), encoding="utf-8")
    inputs = {name: hashlib.sha256((exp / name).read_bytes()).hexdigest()
              for name in ("types.json", "draws.jsonl", "lookups.jsonl", "dataset.jsonl.gz", "tests.json", "semtab.json")}
    declared = {t["type"]: t for t in json.loads((exp / "types.json").read_text(encoding="utf-8"))["types"]}
    (out / "dims.json").write_text(json.dumps({
        "types": order, "qids": {t: declared[t]["qid"] for t in order},
        "words_types": {t: declared[t]["words_type"] for t in order if declared[t]["words"]},
        "thresholds": dict(zip(order, thresholds)), "dead_band": DEAD_BAND, "precision": PRECISION,
        "calibration": calibration, "hierarchy": json.loads((exp / "hierarchy.json").read_text(encoding="utf-8")),
        "backbone": "bge-m3", "text_tokens": TEXT_TOKENS, "inputs": inputs, "device": device,
        "rows": {s: sum(r["split"] == s for r in rows) for s in ("train", "calibration")}}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    (out / "done.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    print("fit done:", {t: (round(th, 3), calibration[t]["recall"]) for t, th in zip(order, thresholds)}, flush=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("assemble", "fit"))
    parser.add_argument("exp", type=Path)
    parser.add_argument("out", type=Path, nargs="?")
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args(argv)
    if args.step == "assemble":
        assemble(args.exp)
    else:
        fit(args.exp, args.out or args.exp / "out", args.device)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
