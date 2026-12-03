"""The typed column head's fit: one sigmoid per user-defined type of the knowledgebase, a linear layer on the served
bge-m3's vector of a column's text (128 tokens, unit length; as training/kb_tables/head.py and serving encode it),
several types to a column. An experiment beside the knowledgebase-table head (training/kb_tables/typed_columns.py).

Rows (IN_DIR/rows.jsonl.gz): a column's text, its split, and its targets: 1 or 0 for the types it is labelled on, no
entry for a type it says nothing about, which then adds nothing to that type's loss. Each type's loss is the mean
binary cross-entropy over its labelled training columns (a judged real-workbook column weighs REAL_WEIGHT drawn ones;
positives weighed up to POSITIVE_MOST as head.py weighs them), with an L2 penalty, solved by L-BFGS from zero for each
penalty of the grid; a type keeps the penalty whose validation loss is lowest. Its threshold is the lowest score that
keeps a precision of its validation fires right, every validation column labelled for it read, a real one weighing
REAL_WEIGHT drawn ones, with FIRES_LEAST right fires at least (``cut``). The precision, one for all types, is the one of
PRECISIONS under which the validation columns' types (the most specific fired: typed_columns.most_specific) are right
most often less wrong, each column by its weight (``net``).

With ``--hidden H`` the named outputs sit on one hidden layer of H units (GELU) instead of the vector itself, fitted by
AdamW for each weight decay of DECAYS, stopped on the validation loss; the decay whose validation loss is lowest is kept.

Writes OUT_DIR/typed_head.npz (weight, bias; hidden_weight, hidden_bias with ``--hidden``), typed_head.json (types,
thresholds, each type's penalty and validation counts, the inputs' hashes) and scores.npz (every evaluation text's
sigmoids, IN_DIR/eval_texts.json's groups).

usage (a GPU pod): python -m training.kb_tables.typed_head IN_DIR OUT_DIR [--hidden H]"""
from __future__ import annotations

import gzip
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import torch

from engine.named.backbone import BACKBONES, load_backbone

REAL_WEIGHT = 4.0
FIRES_LEAST = 10           # right validation columns a type's cut must hold
POSITIVE_MOST = 50.0
PENALTIES = (1e-11, 1e-10, 1e-9, 1e-8, 1e-7, 1e-6)
DECAYS = (1e-4, 1e-3, 1e-2)                 # the hidden layer's weight decays (``--hidden``)
EPOCHS, PATIENCE, BATCH = 80, 6, 2048
PRECISIONS = (0.95, 0.9, 0.85, 0.8)       # the precision each cut keeps, one for all types, chosen on validation
INPUTS = ("rows.jsonl.gz", "order.json", "eval_texts.json", "implies.json")


def cut(scores: np.ndarray, labels: np.ndarray, weights: np.ndarray, target: float) -> float:
    """The lowest score at which ``target`` of the columns at or over it, each by its weight, are the type's, with
    FIRES_LEAST of them right; 1.01 when none is: a type its validation shows too few columns of never fires (a cut
    read on three columns of polling organizations was 0.003, and it fired on every column of brands, 2026-12-03)."""
    if not len(scores):
        return 1.01
    order = np.argsort(-scores, kind="stable")
    right_weight = np.cumsum((labels * weights)[order])
    precision = right_weight / np.cumsum(weights[order])
    right = np.cumsum(labels[order])
    ok = np.nonzero((precision >= target) & (right >= FIRES_LEAST))[0]
    return float(scores[order[ok.max()]]) if len(ok) else 1.01


def main(argv: list[str]) -> int:
    source, out = Path(argv[0]), Path(argv[1])
    hidden = int(argv[argv.index("--hidden") + 1]) if "--hidden" in argv else 0
    out.mkdir(parents=True, exist_ok=True)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    types = json.loads((source / "order.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in gzip.open(source / "rows.jsonl.gz", "rt", encoding="utf-8")]
    evaluation = json.loads((source / "eval_texts.json").read_text(encoding="utf-8"))
    backbone = load_backbone("bge-m3").to(device)

    def encode(texts):
        distinct = sorted(set(texts))
        at = {text: i for i, text in enumerate(distinct)}
        matrix = torch.empty((len(distinct), backbone.dim), device=device)
        with torch.inference_mode():
            for start in range(0, len(distinct), 4096):
                part, vectors = backbone.encode_texts(distinct[start:start + 4096], max_tokens=128, batch=256 if device == "cuda" else 16)
                vectors = torch.nn.functional.normalize(vectors.float(), dim=-1)
                for text, vector in zip(part, vectors):
                    matrix[at[text]] = vector
                print(f"  encoded {min(start + 4096, len(distinct))}/{len(distinct)}", flush=True)
        return matrix[torch.tensor([at[t] for t in texts], device=device)].clone()

    x = encode([r["text"] for r in rows])
    column = {t: k for k, t in enumerate(types)}
    y = torch.zeros((len(rows), len(types)), device=device)
    known = torch.zeros((len(rows), len(types)), device=device)
    for i, r in enumerate(rows):
        for t, value in r["targets"].items():
            y[i, column[t]], known[i, column[t]] = float(value), 1.0
    validation = torch.tensor([r["split"] == "validation" for r in rows], device=device)
    real = torch.tensor([bool(r["real"]) for r in rows], device=device)
    weight_of = torch.where(real, torch.tensor(REAL_WEIGHT, device=device), torch.tensor(1.0, device=device)).unsqueeze(1)
    fit_x, fit_y, fit_w = x[~validation], y[~validation], (known * weight_of)[~validation]
    val_x, val_y, val_w = x[validation], y[validation], (known * weight_of)[validation]
    labelled_positives = (fit_y * known[~validation]).sum(0)
    positives = labelled_positives.clamp(min=1.0)
    negatives = ((1 - fit_y) * known[~validation]).sum(0)
    positive_weight = (negatives / positives).clamp(max=POSITIVE_MOST)
    share = fit_w / fit_w.sum(0).clamp(min=1.0)                    # each type's loss is the mean over its own columns

    def solve(penalty):
        weight = torch.zeros((x.shape[1], len(types)), device=device, requires_grad=True)
        bias = torch.zeros(len(types), device=device, requires_grad=True)
        optimizer = torch.optim.LBFGS([weight, bias], max_iter=500, tolerance_grad=1e-7, line_search_fn="strong_wolfe")

        def closure():
            optimizer.zero_grad()
            each = torch.nn.functional.binary_cross_entropy_with_logits(fit_x @ weight + bias, fit_y, reduction="none",
                                                                        pos_weight=positive_weight)
            loss = (each * share).sum() / len(types) + penalty * (weight ** 2).sum()
            loss.backward()
            return loss

        optimizer.step(closure)
        with torch.no_grad():
            each = torch.nn.functional.binary_cross_entropy_with_logits(val_x @ weight + bias, val_y, reduction="none")
            loss = (each * val_w).sum(0) / val_w.sum(0).clamp(min=1.0)
        return weight.detach(), bias.detach(), loss.cpu().numpy()

    def solve_hidden(decay):
        """One hidden layer of ``hidden`` units under the named outputs, AdamW from a seeded start, stopped when the
        validation loss has not fallen for PATIENCE epochs; the best epoch's weights."""
        torch.manual_seed(0)
        model = torch.nn.Sequential(torch.nn.Linear(x.shape[1], hidden), torch.nn.GELU(),
                                    torch.nn.Linear(hidden, len(types))).to(device)
        optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=decay)
        best, best_state, stale = None, None, 0
        order = torch.Generator(device="cpu").manual_seed(0)
        for epoch in range(EPOCHS):
            model.train()
            for batch in torch.randperm(len(fit_x), generator=order).split(BATCH):
                batch = batch.to(device)
                optimizer.zero_grad()
                each = torch.nn.functional.binary_cross_entropy_with_logits(model(fit_x[batch]), fit_y[batch], reduction="none",
                                                                            pos_weight=positive_weight)
                loss = (each * share[batch]).sum() * (len(fit_x) / len(batch)) / len(types)
                loss.backward()
                optimizer.step()
            model.eval()
            with torch.no_grad():
                each = torch.nn.functional.binary_cross_entropy_with_logits(model(val_x), val_y, reduction="none")
                per_type = ((each * val_w).sum(0) / val_w.sum(0).clamp(min=1.0)).cpu().numpy()
            if best is None or per_type.mean() < best.mean() - 1e-5:
                best, best_state, stale = per_type, {k: v.detach().clone() for k, v in model.state_dict().items()}, 0
            else:
                stale += 1
                if stale >= PATIENCE:
                    break
        model.load_state_dict(best_state)
        print(f"hidden {hidden}, decay {decay:g}: stopped at epoch {epoch + 1}, mean validation loss {best.mean():.5f}", flush=True)
        return model, best

    if hidden:
        fitted = {decay: solve_hidden(decay) for decay in DECAYS}
        decay = min(DECAYS, key=lambda d: (fitted[d][1].mean(), d))
        model = fitted[decay][0].eval()
        chosen = [decay] * len(types)

        def logits(inputs):
            return model(inputs)
    else:
        fitted = {}
        for penalty in PENALTIES:
            fitted[penalty] = solve(penalty)
            print(f"penalty {penalty:.0e}: mean validation loss {float(fitted[penalty][2].mean()):.5f}", flush=True)
        chosen = [min(PENALTIES, key=lambda p: (fitted[p][2][k], p)) for k in range(len(types))]
        weight = torch.stack([fitted[chosen[k]][0][:, k] for k in range(len(types))], dim=1)
        bias = torch.stack([fitted[chosen[k]][1][k] for k in range(len(types))])

        def logits(inputs):
            return inputs @ weight + bias
    with torch.no_grad():
        val_scores = torch.sigmoid(logits(val_x)).cpu().numpy()
    val_labels = val_y.cpu().numpy().astype(bool)
    val_known = known[validation].cpu().numpy().astype(bool)
    val_real = real[validation].cpu().numpy()
    from training.kb_tables.typed_columns import most_specific, under
    below = under(json.loads((source / "implies.json").read_text(encoding="utf-8")))
    row_weight = np.where(val_real, REAL_WEIGHT, 1.0)

    def cuts(precision):
        return {name: cut(val_scores[val_known[:, k], k], val_labels[val_known[:, k], k],
                          np.where(val_real[val_known[:, k]], REAL_WEIGHT, 1.0), precision) for k, name in enumerate(types)}

    def net(found):
        """Right minus wrong, each column by its weight, of each validation column's type (the most specific fired)."""
        vector, total = np.array([found[t] for t in types]), 0.0
        for i in range(len(val_scores)):
            fired = {t: float(val_scores[i, k]) for k, t in enumerate(types) if val_scores[i, k] >= vector[k]}
            picked = most_specific(fired, below)
            if picked is not None and val_known[i, types.index(picked)]:
                total += row_weight[i] * (1.0 if val_labels[i, types.index(picked)] else -1.0)
        return total

    tried = {precision: cuts(precision) for precision in PRECISIONS}
    nets = {precision: net(found) for precision, found in tried.items()}
    precision = max(PRECISIONS, key=lambda p: (round(nets[p], 6), p))
    thresholds = tried[precision]
    print("validation right minus wrong by precision:", {p: round(v, 1) for p, v in nets.items()}, "kept", precision, flush=True)
    counts = {}
    for k, name in enumerate(types):
        read = val_known[:, k]
        scores_k, labels_k = val_scores[read, k], val_labels[read, k]
        fired = scores_k >= thresholds[name]
        counts[name] = {"positives": int(labels_k.sum()), "real_positives": int(labels_k[val_real[read]].sum()),
                        "negatives": int((~labels_k).sum()), "fired": int(fired.sum()), "right": int(labels_k[fired].sum()),
                        "penalty": chosen[k], "training_positives": int(labelled_positives[k].item())}
    print("thresholds", {k: round(v, 3) for k, v in thresholds.items()}, flush=True)
    groups = {}
    with torch.no_grad():
        for group, texts in evaluation.items():
            groups[group] = torch.sigmoid(logits(encode(texts))).cpu().numpy().astype(np.float16) if texts \
                else np.zeros((0, len(types)), dtype=np.float16)
    np.savez_compressed(out / "scores.npz", **groups)
    if hidden:
        state = {name: value.cpu().numpy().astype(np.float32) for name, value in model.state_dict().items()}
        np.savez(out / "typed_head.npz", hidden_weight=state["0.weight"].T, hidden_bias=state["0.bias"],
                 weight=state["2.weight"].T, bias=state["2.bias"])
    else:
        np.savez(out / "typed_head.npz", weight=weight.cpu().numpy().astype(np.float32), bias=bias.cpu().numpy().astype(np.float32))
    meta = {"types": types, "thresholds": thresholds, "validation": counts, "precision": precision, "hidden": hidden,
            "precision_net": {str(p): round(v, 1) for p, v in nets.items()}, "hierarchy": below,
            "backbone": "bge-m3", "backbone_revision": BACKBONES["bge-m3"].revision, "head_tokens": 128,
            "training_rows": int((~validation).sum()), "validation_rows": int(validation.sum()), "device": device,
            "inputs": {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in INPUTS},
            "weights_sha256": hashlib.sha256((out / "typed_head.npz").read_bytes()).hexdigest()}
    (out / "typed_head.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    (out / "done.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    print("done", int((~validation).sum()), "training rows,", int(validation.sum()), "validation", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
