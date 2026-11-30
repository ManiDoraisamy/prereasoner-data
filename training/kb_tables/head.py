"""The knowledgebase-table head: one sigmoid per knowledgebase table (training.kb_tables.TABLES) and one for none, a
linear layer on the served bge-m3's vector of a column's text ("<header>: a; b; c", 128 tokens), solved by L-BFGS with
an L2 penalty chosen on validation, each table's threshold the lowest that keeps 95% of its validation fires right. A
column takes the table whose sigmoid is highest among those at or over their threshold, else none (engine/kb_columns.py
``KbColumns.tables``).

Training rows: the knowledgebase's own columns and Wikidata's multilingual ones (kb_train_columns.jsonl, labelled by
table: training.kb_tables.columns) and the judged columns of the training workbooks (train_judged.jsonl, a table or
none). One row in seven, by a hash of its group (its table, or its workbook and sheet), is validation. Scored: the
development columns (dev_texts.jsonl) and the held-out multilingual columns, whose labels the pod never sees.

Writes OUT_DIR/kb_table_head.npz (weight, bias), OUT_DIR/kb_table_head.json (classes, thresholds, penalty, the
inputs' hashes) and the two prediction files.

usage (repository root, on a GPU pod): python -m training.kb_tables.head IN_DIR OUT_DIR"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import torch

from engine.named.backbone import BACKBONES, load_backbone
from training.kb_tables import CLASSES

REAL_WEIGHT = 4.0      # a judged real-workbook column's labels weigh this many knowledgebase-drawn ones
MIN_REAL = 5           # a table's threshold reads the real-workbook validation columns when they hold this many
PENALTIES = (1e-9, 1e-8, 3e-8, 1e-7, 3e-7, 1e-6, 3e-6)
PRECISION = 0.95
INPUTS = ("kb_train_columns.jsonl", "train_judged.jsonl", "dev_texts.jsonl", "kb_heldout_multilingual.jsonl")


def main(argv: list[str]) -> int:
    source, out = Path(argv[0]), Path(argv[1])
    out.mkdir(parents=True, exist_ok=True)
    classes = list(CLASSES)

    def lines(name):
        return [json.loads(line) for line in (source / name).open(encoding="utf-8") if line.strip()]

    train_rows = [{"text": r["text"], "label": r["table"], "group": f"kb:{r['table']}:{r.get('language', '')}:{i % 50}"}
                  for i, r in enumerate(lines("kb_train_columns.jsonl"))]
    train_rows += [{"text": r["text"], "label": r["label"], "group": f"wb:{r['set']}:{r['book']}"}
                   for r in lines("train_judged.jsonl")]
    dev = lines("dev_texts.jsonl")
    multilingual = lines("kb_heldout_multilingual.jsonl")
    backbone = load_backbone("bge-m3").to("cuda")

    def encode(texts):
        distinct = sorted(set(texts))
        at = {text: i for i, text in enumerate(distinct)}
        matrix = torch.empty((len(distinct), backbone.dim), device="cuda")
        with torch.inference_mode():
            for start in range(0, len(distinct), 4096):
                part, vectors = backbone.encode_texts(distinct[start:start + 4096], max_tokens=128, batch=256)
                vectors = torch.nn.functional.normalize(vectors.float(), dim=-1)
                for text, vector in zip(part, vectors):
                    matrix[at[text]] = vector
        return matrix[torch.tensor([at[t] for t in texts], device="cuda")]

    x = encode([r["text"] for r in train_rows])
    y = torch.zeros((len(train_rows), len(classes)), device="cuda")
    for i, r in enumerate(train_rows):
        y[i, classes.index(r["label"])] = 1.0
    validation = torch.tensor([int(hashlib.sha256(r["group"].encode()).hexdigest(), 16) % 7 == 0 for r in train_rows],
                              device="cuda")
    real = torch.tensor([r["group"].startswith("wb:") for r in train_rows], device="cuda")
    fit_x, fit_y, val_x, val_y = x[~validation], y[~validation], x[validation], y[validation]
    fit_real, val_real = real[~validation], real[validation]
    row_weight = torch.where(fit_real, torch.tensor(REAL_WEIGHT, device="cuda"),
                             torch.tensor(1.0, device="cuda")).unsqueeze(1)
    positives = fit_y.sum(0).clamp(min=1.0)
    pos_weight = ((len(fit_y) - positives) / positives).clamp(max=50.0)

    def solve(penalty):
        weight = torch.zeros((x.shape[1], len(classes)), device="cuda", requires_grad=True)
        bias = torch.zeros(len(classes), device="cuda", requires_grad=True)
        optimizer = torch.optim.LBFGS([weight, bias], max_iter=500, tolerance_grad=1e-7, line_search_fn="strong_wolfe")

        def closure():
            optimizer.zero_grad()
            loss = torch.nn.functional.binary_cross_entropy_with_logits(fit_x @ weight + bias, fit_y, weight=row_weight,
                                                                        pos_weight=pos_weight)
            loss = loss + penalty * (weight ** 2).sum()
            loss.backward()
            return loss

        optimizer.step(closure)
        with torch.no_grad():
            val_loss = torch.nn.functional.binary_cross_entropy_with_logits(val_x[val_real] @ weight + bias,
                                                                            val_y[val_real]).item()
        return weight.detach(), bias.detach(), val_loss

    best = None
    for penalty in PENALTIES:
        weight, bias, val_loss = solve(penalty)
        print(f"penalty {penalty:.0e}: validation loss {val_loss:.5f}", flush=True)
        if best is None or val_loss < best[2]:
            best = (weight, bias, val_loss, penalty)
    weight, bias, _loss, penalty = best
    with torch.no_grad():
        val_scores = torch.sigmoid(val_x @ weight + bias).cpu().numpy()
    val_labels = val_y.cpu().numpy().astype(bool)
    val_real_np = val_real.cpu().numpy()
    thresholds = {}
    for k, name in enumerate(classes):
        rows = val_real_np if val_labels[val_real_np, k].sum() >= MIN_REAL else np.ones(len(val_real_np), dtype=bool)
        scores_k, labels_k = val_scores[rows, k], val_labels[rows, k]
        order = np.argsort(-scores_k, kind="stable")
        right = np.cumsum(labels_k[order])
        precision = right / np.arange(1, len(order) + 1)
        ok = np.nonzero((precision >= PRECISION) & (right > 0))[0]
        thresholds[name] = float(scores_k[order[ok.max()]]) if len(ok) else 1.01
    print("penalty", penalty, "thresholds", {k: round(v, 3) for k, v in thresholds.items()}, flush=True)
    threshold_vector = torch.tensor([thresholds[name] for name in classes], device="cuda")

    def predict(texts):
        with torch.no_grad():
            scores = torch.sigmoid(encode(texts) @ weight + bias)
        masked = torch.where(scores >= threshold_vector, scores, torch.full_like(scores, -1.0))
        best_score, best_class = masked.max(dim=1)
        names = [classes[i] if s >= 0 else "none" for i, s in zip(best_class.tolist(), best_score.tolist())]
        return names, scores.cpu().numpy()

    for name, rows, key in (("dev", dev, "column"), ("multilingual", multilingual, None)):
        names, scores = predict([r["text"] for r in rows])
        with (out / f"{name}_predictions.jsonl").open("w", encoding="utf-8", newline="\n") as target:
            for i, (r, choice) in enumerate(zip(rows, names)):
                record = {"choice": choice, "scores": {c: round(float(s), 4) for c, s in zip(classes, scores[i]) if s >= 0.05}}
                if key:
                    record[key] = r[key]
                else:
                    record.update({"table": r["table"], "language": r.get("language")})
                target.write(json.dumps(record, ensure_ascii=False) + "\n")
    np.savez(out / "kb_table_head.npz", weight=weight.cpu().numpy().astype(np.float32),
             bias=bias.cpu().numpy().astype(np.float32))
    meta = {"classes": classes, "thresholds": thresholds, "penalty": penalty, "precision": PRECISION,
            "backbone": "bge-m3", "backbone_revision": BACKBONES["bge-m3"].revision, "head_tokens": 128,
            "training_rows": len(train_rows), "validation_rows": int(validation.sum()),
            "inputs": {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in INPUTS},
            "weights_sha256": hashlib.sha256((out / "kb_table_head.npz").read_bytes()).hexdigest()}
    (out / "kb_table_head.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("done", len(train_rows), "training rows,", int(validation.sum()), "validation", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
