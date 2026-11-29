"""Train and calibrate the explicit Schema.org named-property head.

The Qwen encoder is frozen.  Only the URI-indexed linear property head is fitted, so this
cannot regress SQL intent or the existing world router.  Run on a GPU for embedding speed;
the head itself is small and is solved, with no seed: one corpus, one head (fit_head).
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import subprocess
from collections import Counter
from pathlib import Path

import numpy as np

from engine.artifact_provenance import (
    canonical_json_sha256,
    semantic_encoder_fingerprint,
    write_json_artifact,
)
from engine.config import BASE_MODEL_ID, BASE_MODEL_REVISION, DATA_DIR
from engine.schema_decode import ClassDecoder
from engine.schema_org import load_contract
from training.schema_org.instances import group_id, read_jsonl
from training.schema_org.paths import (
    CORPUS_PATH,
    EMBEDDINGS_PATH,
    MANIFEST_PATH,
    experiment_dir,
)
from training.schema_org.signatures import SIGNATURES_NAME

CACHE_PATH = EMBEDDINGS_PATH
ROOT = Path(__file__).resolve().parents[2]
TRAINER_INPUTS = (
    "training/schema_org/train_property_head.py",
    "training/schema_org/instances.py",
    "training/schema_org/signatures.py",
    "training/schema_org/paths.py",
    "training/tools/run_schema_training.sh",
    "training/tools/install_dependencies.py",
    "engine/schema_model.py",
    "engine/schema_decode.py",
    "engine/encoder.py",
    "engine/schema_org.py",
    "engine/artifact_provenance.py",
    "training/requirements.txt",
    "training/requirements.lock.txt",
)
MIN_PROPERTY_TRAIN = 25
MIN_PROPERTY_VALIDATION = 10
# Held-out floors additionally counted in DISTINCT SPLIT GROUPS. Column instances add instances without
# adding groups, so an instance-count floor can be satisfied by clones of a single row group — the
# threshold would then certify statistical support that does not exist. Groups are independent
# observations; instances are not.
MIN_PROPERTY_VALIDATION_GROUPS = 10
MIN_PROPERTY_PRECISION = 0.95
MIN_PROPERTY_RECALL = 0.60
MIN_CLASS_PRECISION = 0.97
MIN_CLASS_RECALL = 0.70
MIN_CLASS_EVIDENCE_PROPERTIES = 2
MIN_CLASS_EVIDENCE_COVERAGE = 0.25
MIN_CLASS_TEST_PRECISION = 0.90
MIN_CLASS_TEST_RECALL = 0.60
MIN_CLASS_TEST_EVIDENCE_COVERAGE = 0.20
# How many times a label of an ordinary table weighs in the loss against a publisher's. One instance in sixteen
# is an ordinary table, and at an equal weight the head still fired, on the ordinary tables it was fitted on, 40
# labels the judges call wrong. Read on the judged development workbooks at single precision (right / wrong
# fires): 89 / 52 at a weight of 1, 88 / 39 at 4, 78 / 29 where the two populations weigh the same (16.4); the
# corpus's own held-out rows stand level at all three (spider/results/RESULTS.md, 2026-11-29). Chosen on those
# development fires, so their precision is no longer an estimate free of this choice.
ORDINARY_TABLE_WEIGHT = 4.0
# The level at which the ordinary tables refuse a threshold (shown_under). A property has a handful of validation
# instances among them, and a floor of .95 read off seven fires cannot survive one wrong fire: with every training
# table in the corpus, duration, right on eleven columns of the development workbooks and wrong on one, stopped
# qualifying on a single wrong fire among its validation's (spider/results/RESULTS.md, 2026-11-29).
ORDINARY_FLOOR_LEVEL = 0.05


def shown_under(wrong: int, fires: int, floor: float) -> bool:
    """Whether ``wrong`` wrong fires among ``fires`` SHOW a precision under ``floor``: more wrong than a property
    exactly at the floor would give by chance one time in twenty (a one-sided binomial test at ORDINARY_FLOOR_LEVEL).
    One wrong fire among seven shows nothing; two among two, or three among ten, do."""
    if wrong <= 0:
        return False
    rate = 1.0 - floor
    by_chance = sum(math.comb(fires, k) * rate ** k * (1.0 - rate) ** (fires - k) for k in range(wrong, fires + 1))
    return by_chance < ORDINARY_FLOOR_LEVEL - 1e-12


def _training_properties(property_order, property_support, property_groups) -> tuple[str, ...]:
    """Select dimensions from train/validation only; test remains untouched evidence."""
    return tuple(
        uri for uri in property_order
        if property_support["train"][uri] >= MIN_PROPERTY_TRAIN
        and property_support["validation"][uri] >= MIN_PROPERTY_VALIDATION
        and len(property_groups.get(uri, {}).get("validation", ()))
        >= MIN_PROPERTY_VALIDATION_GROUPS
    )


def _precision_threshold(scores: np.ndarray, labels: np.ndarray,
                         min_precision: float, *, margin: bool = True,
                         apart: np.ndarray | None = None) -> tuple[float, bool]:
    """Choose the highest-recall validation threshold satisfying precision.

    Test labels must never be passed here: they are reserved for the final release gate.
    The grouped scan makes ties deterministic and avoids evaluating between score values.

    ``apart`` marks instances whose fires must not show the precision broken on their own (shown_under): the
    ordinary tables among a property's validation instances. Nine validation instances in ten are a publisher's
    rows, on which a property is read at its floor while most of what it fires on a person's sheet is wrong
    (spider/results/RESULTS.md, 2026-11-29); a threshold certified on the whole says little of the tenth that is
    what a person uploads. They are few, so they refuse a threshold only where their wrong fires are more than
    chance gives at the floor.
    """
    positives = int(labels.sum())
    if positives == 0:
        return 1.0, False
    order = np.argsort(-scores, kind="stable")
    sorted_scores = scores[order]
    sorted_labels = labels[order].astype(np.int64)
    sorted_apart = np.zeros(len(order), dtype=bool) if apart is None else apart[order].astype(bool)
    tp = 0
    fp = 0
    tp_apart = 0
    fp_apart = 0
    candidates = []
    start = 0
    while start < len(order):
        end = start + 1
        while end < len(order) and sorted_scores[end] == sorted_scores[start]:
            end += 1
        group = sorted_labels[start:end]
        tp += int(group.sum())
        fp += len(group) - int(group.sum())
        own = sorted_apart[start:end]
        tp_apart += int(group[own].sum())
        fp_apart += int(own.sum()) - int(group[own].sum())
        precision = tp / max(tp + fp, 1)
        recall = tp / positives
        if precision >= min_precision and not shown_under(fp_apart, tp_apart + fp_apart, min_precision):
            # `lower` is the next DISTINCT score below this group. Everything strictly between the two
            # separates the identical set of instances, so the whole interval is free margin.
            lower = float(sorted_scores[end]) if end < len(order) else 0.0
            candidates.append((recall, precision, float(sorted_scores[start]), lower))
        start = end
    if not candidates:
        return float(np.nextafter(float(scores.max()), math.inf)), False
    recall, precision, chosen, lower = max(candidates, key=lambda item: (item[0], item[1], -item[2]))
    # Place the boundary in the MIDDLE of the separating interval, not at its upper edge.
    #
    # Pinning the threshold to the lowest positive score is what made the head brittle out of distribution.
    # A prior release pinned perfectly separable thresholds to the lowest positive score. That made
    # an emphatic unseen positive fall just below the boundary. Every point in the separating interval
    # has identical validation counts, so the midpoint gives the released model distance from both classes.
    # Where the classes are not separable the interval is narrow and this is a no-op.
    # `margin` applies only to independently decoded property thresholds. Class thresholds are calibrated
    # on a joint logistic score and are kept at an observed validation boundary; moving that boundary below
    # the selected score can admit a different combination of dimensions that validation never certified.
    threshold = (chosen + lower) / 2.0 if margin and lower < chosen else chosen
    return threshold, True


def _metrics(scores: np.ndarray, labels: np.ndarray, threshold: float) -> dict:
    predicted = scores >= threshold
    labels = labels.astype(bool)
    tp = int((predicted & labels).sum()); fp = int((predicted & ~labels).sum())
    fn = int((~predicted & labels).sum()); tn = int((~predicted & ~labels).sum())
    precision = tp / max(tp + fp, 1); recall = tp / max(tp + fn, 1)
    f1 = 2 * precision * recall / max(precision + recall, 1e-12)
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": round(precision, 6), "recall": round(recall, 6),
            "f1": round(f1, 6)}


def _class_metrics(
    scores: np.ndarray, truth: np.ndarray, property_sets: list[frozenset[str]],
    signature: list[dict], threshold: float,
) -> tuple[dict, np.ndarray]:
    """Evaluate class inference only where its named property evidence is observable.

    Source identity tells us an entity's class even when a packed facet exposes only one broad property.
    That fragment is still useful property supervision, but it cannot establish a class superposition and
    must not be counted as a class false negative. Negatives always remain in scope. Coverage is reported
    and gated separately so a tiny, convenient subset cannot certify a class.
    """
    signature_properties = {item["property"] for item in signature}
    positive = truth.astype(bool)
    positive_count = int(positive.sum())
    evidenced_positive = np.array([
        bool(is_positive) and len(signature_properties & properties) >= MIN_CLASS_EVIDENCE_PROPERTIES
        for is_positive, properties in zip(positive, property_sets)
    ])
    scope = ~positive | evidenced_positive
    metrics = _metrics(scores[scope], truth[scope], threshold)
    eligible = int(evidenced_positive.sum())
    metrics.update({
        "all_positives": positive_count,
        "evidence_eligible_positives": eligible,
        "evidence_coverage": round(eligible / max(positive_count, 1), 6),
        "min_evidence_properties": MIN_CLASS_EVIDENCE_PROPERTIES,
    })
    return metrics, scope


def _fit_continuous_class_model(
    signature: list[dict], train_profiles: list[dict[str, float]],
    train_truth: np.ndarray, validation_profiles: list[dict[str, float]],
    validation_truth: np.ndarray, validation_property_sets: list[frozenset[str]],
) -> tuple[list[dict], float, float, bool, dict, float]:
    """Fit and calibrate one interpretable class superposition without test data.

    Every feature is an ontology-named property probability. Training fits signed
    contributions and a bias; validation chooses both regularization and the highest-
    recall threshold satisfying the class precision floor. No hidden feature enters
    the score, and untouched test labels are not accepted by this API.
    """
    from sklearn.linear_model import LogisticRegression

    ordered = sorted(copy.deepcopy(signature), key=lambda item: item["property"])
    if len(ordered) < 2:
        empty_scores = np.zeros(len(validation_truth))
        metrics, _scope = _class_metrics(
            empty_scores, validation_truth, validation_property_sets, ordered, 1.0,
        )
        return ordered, 0.0, 1.0, False, metrics, 0.0

    def matrix(profiles):
        return np.array([
            [float(profile.get(item["property"], 0.0)) for item in ordered]
            for profile in profiles
        ], dtype=np.float64)

    train_x = matrix(train_profiles)
    validation_x = matrix(validation_profiles)
    if not int(train_truth.sum()) or int(train_truth.sum()) == len(train_truth):
        metrics, _scope = _class_metrics(
            np.zeros(len(validation_truth)), validation_truth,
            validation_property_sets, ordered, 1.0,
        )
        return ordered, 0.0, 1.0, False, metrics, 0.0

    candidates = []
    for regularization in (0.001, 0.003, 0.01, 0.03, 0.1, 0.3, 1.0, 3.0,
                           10.0, 30.0, 100.0, 300.0, 1000.0):
        model = LogisticRegression(
            C=regularization, class_weight="balanced", solver="liblinear",
            random_state=19, max_iter=3000,
        )
        model.fit(train_x, train_truth)
        validation_scores = model.predict_proba(validation_x)[:, 1]
        provisional, scope = _class_metrics(
            validation_scores, validation_truth, validation_property_sets, ordered, 1.0,
        )
        threshold, feasible = _precision_threshold(
            validation_scores[scope], validation_truth[scope],
            MIN_CLASS_PRECISION,
        )
        metrics, _scope = _class_metrics(
            validation_scores, validation_truth, validation_property_sets, ordered, threshold,
        )
        assert provisional["evidence_coverage"] == metrics["evidence_coverage"]
        rank = (
            int(feasible), metrics["recall"] * metrics["evidence_coverage"],
            metrics["recall"], metrics["precision"], -regularization,
        )
        candidates.append((rank, regularization, model, threshold, feasible, metrics))

    _rank, regularization, model, threshold, feasible, metrics = max(
        candidates, key=lambda item: item[0]
    )
    for item, coefficient in zip(ordered, model.coef_[0]):
        item["ontology_weight"] = item["weight"]
        item["weight"] = round(float(coefficient), 8)
    return (
        ordered, round(float(model.intercept_[0]), 8), threshold, feasible, metrics,
        regularization,
    )


def _error_sources(scores: np.ndarray, labels: np.ndarray, threshold: float,
                   indices: np.ndarray, instances, scope: np.ndarray | None = None) -> dict:
    """Compact diagnostics; test errors are reported but never used for calibration."""
    predicted = scores >= threshold
    labels = labels.astype(bool)
    false_positive = Counter()
    false_negative = Counter()
    for local_index, corpus_index in enumerate(indices):
        if scope is not None and not scope[local_index]:
            continue
        source = instances[int(corpus_index)].source
        if predicted[local_index] and not labels[local_index]:
            false_positive[source] += 1
        elif labels[local_index] and not predicted[local_index]:
            false_negative[source] += 1
    return {
        "false_positive_sources": dict(sorted(false_positive.items())),
        "false_negative_sources": dict(sorted(false_negative.items())),
    }


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _trainer_identity() -> dict:
    """Bind a candidate to immutable Git blobs, independent of checkout line endings."""
    commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, encoding="utf-8",
    ).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=ROOT, text=True, encoding="utf-8",
    ).strip()
    files = {}
    for relative in TRAINER_INPUTS:
        content = subprocess.check_output(
            ["git", "show", f"{commit}:{relative}"], cwd=ROOT,
            stderr=subprocess.DEVNULL,
        )
        files[relative] = hashlib.sha256(content).hexdigest()
    return {
        "entrypoint": "training.schema_org.train_property_head",
        "repository_commit": commit,
        "worktree_clean": not status,
        "source_files": files,
        "source_files_sha256": canonical_json_sha256(files),
    }


def _runtime_identity(torch, device, runner_image: str) -> dict:
    cuda = torch.version.cuda
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "numpy": np.__version__,
        "scikit_learn": importlib.metadata.version("scikit-learn"),
        "torch": str(torch.__version__),
        "cuda_runtime": str(cuda) if cuda else None,
        "cudnn": torch.backends.cudnn.version() if cuda else None,
        "device": str(device),
        "device_name": torch.cuda.get_device_name(device) if device.type == "cuda" else "cpu",
        "runner_image": runner_image,
    }


EMBEDDING_PRECISION = "float32"     # serving's arithmetic; a cache says which it was computed in


def _cached_embeddings(cache_path: Path, encoder_artifact_sha256: str) -> dict[str, np.ndarray]:
    """A cache's embeddings by text hash, if the adapter that made them is this one and they were computed in
    single precision. A cache that does not say how it was computed is not reused: a GPU's used to be computed
    under bfloat16 autocast (_embeddings)."""
    if not cache_path.exists():
        return {}
    cached = np.load(cache_path, allow_pickle=False)
    if (
        "encoder_artifact_sha256" not in cached.files
        or str(cached["encoder_artifact_sha256"].item()) != encoder_artifact_sha256
        or "text_hashes" not in cached.files
        or "precision" not in cached.files
        or str(cached["precision"].item()) != EMBEDDING_PRECISION
    ):
        return {}
    return dict(zip([str(h) for h in cached["text_hashes"]], cached["embeddings"]))


def _embeddings(instances, *, cache_path: Path, device, batch_size: int,
                encoder_artifact_sha256: str) -> np.ndarray:
    """Per-text cache bound to the exact encoder adapter that produced every embedding.

    Every text is embedded in single precision, on a GPU as on a CPU: what serving computes. LiveQwen.encode
    computes under bfloat16 autocast on a GPU, and a head fitted on those embeddings is calibrated for scores
    serving never produces (on the released corpus the two stand a cosine of .9996 apart and move 263 of 2.7
    million decisions; spider/results/RESULTS.md, 2026-11-29). The pooling is the same call without the autocast."""
    import torch

    texts = [item.text for item in instances]
    hashes = [_text_hash(text) for text in texts]
    texts_hash = hashlib.sha256("\0".join(texts).encode("utf-8")).hexdigest()
    known = _cached_embeddings(cache_path, encoder_artifact_sha256)
    missing = [i for i, h in enumerate(hashes) if h not in known]
    if missing:
        from engine.encoder import LiveQwen, pooled_vectors
        print(f"encoding {len(missing)} new texts ({len(texts) - len(missing)} cached)", flush=True)
        encoder = LiveQwen(device, warm_lora=str(DATA_DIR / "qwen_lora"), serving=True)
        for start in range(0, len(missing), batch_size):
            batch = missing[start:start + batch_size]
            with torch.no_grad():
                encoded = pooled_vectors(encoder.qwen, encoder.tok, [texts[i] for i in batch], 128, device,
                                         budget=batch_size * 128).cpu().numpy()
            for i, row in zip(batch, encoded):
                known[hashes[i]] = row.astype(np.float32)
            print(f"embedded {min(start + batch_size, len(missing))}/{len(missing)}", flush=True)
    else:
        print(f"using cached embeddings {cache_path}", flush=True)
    embeddings = np.stack([known[h] for h in hashes]).astype(np.float32)
    if not missing and cache_path.exists():
        return embeddings          # nothing new to persist; recompressing ~170MB buys nothing
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    unique = dict(zip(hashes, embeddings))                          # one row per distinct text
    np.savez_compressed(cache_path, embeddings=np.stack(list(unique.values())),
                        text_hashes=np.array(list(unique.keys())),
                        texts_sha256=np.array(texts_hash),
                        encoder_artifact_sha256=np.array(encoder_artifact_sha256),
                        precision=np.array(EMBEDDING_PRECISION))
    return embeddings


def load_training_set(corpus_path: str | Path, contract) -> dict:
    """The corpus as the head is fitted on it: its instances, the properties with enough support (chosen from train
    and validation only; test remains untouched evidence), their labels, which of those labels are known
    (SemanticInstance.unknown), and the three splits, whole and of the instances that state their classes."""
    instances = list(read_jsonl(corpus_path))
    property_support = {split: Counter() for split in ("train", "validation", "test")}
    property_groups: dict[str, dict[str, set]] = {}
    for item in instances:
        property_support[item.split].update(item.properties)
        group = group_id(item.instance_id)
        for uri in item.properties:
            property_groups.setdefault(uri, {}).setdefault(item.split, set()).add(group)
    properties = _training_properties(contract.property_order, property_support, property_groups)
    if not properties:
        raise ValueError("no Schema.org properties clear the support gates")
    prop_index = {uri: index for index, uri in enumerate(properties)}
    labels = np.zeros((len(instances), len(properties)), dtype=np.float32)
    known = np.ones((len(instances), len(properties)), dtype=bool)
    for row, item in enumerate(instances):
        for uri in item.properties:
            index = prop_index.get(uri)
            if index is not None:
                labels[row, index] = 1.0
        for uri in item.unknown:
            index = prop_index.get(uri)
            if index is not None:
                known[row, index] = False
    split_index = {
        split: np.array([i for i, item in enumerate(instances) if item.split == split], dtype=np.int64)
        for split in ("train", "validation", "test")
    }
    class_index = {
        split: np.array([i for i in rows if instances[int(i)].states_classes], dtype=np.int64)
        for split, rows in split_index.items()
    }
    # The instances labelled fire by fire are the ordinary tables: what a person uploads (calibrate_properties).
    ordinary = np.array([not item.states_classes for item in instances], dtype=bool)
    return {"instances": instances, "properties": properties, "prop_index": prop_index, "labels": labels,
            "known": known, "ordinary": ordinary, "weights": label_weights(known, ordinary),
            "property_support": property_support, "property_groups": property_groups,
            "split_index": split_index, "class_index": class_index}


def label_weights(known: np.ndarray, ordinary: np.ndarray) -> np.ndarray:
    """What each label weighs in the loss: nothing where it is not known, ORDINARY_TABLE_WEIGHT on an ordinary
    table, one on any other instance."""
    weights = known.astype(np.float64)
    weights[ordinary] *= ORDINARY_TABLE_WEIGHT
    return weights


# The L2 penalties tried, strongest first: each solve starts from the stronger one's solution, and the search ends
# once the validation loss has risen twice. The one with the lowest validation loss is the head.
PENALTIES = (1e-3, 3e-4, 1e-4, 3e-5, 1e-5, 3e-6, 1e-6)
GRADIENT_TOLERANCE = 1e-7       # the largest coordinate of the gradient at which a solve has ended
MAX_ITERATIONS = 5000


def fit_head(embeddings: np.ndarray, labels: np.ndarray, split_index: dict, properties, *, device,
             weights: np.ndarray | None = None):
    """SOLVE the head; do not search for it.

    The head is one linear layer under a convex loss, so a corpus has one best head for a given penalty. It was
    reached by shuffled minibatches stopped at the epoch of lowest validation loss, five to ten epochs in, and where
    that left each property was the seed's doing: five seeds of the released corpus qualified 56, 61, 62, 57 and 62
    properties, released 11 to 13 classes and stood more than a point apart on 41 of the 54 properties they shared; on
    the corpus drawn alike from every stratum the seed of record alone lost addressCountry
    (spider/results/RESULTS.md, 2026-11-29). The loss is the same (each property's positives weighted by its
    negatives over positives, capped at 30) with an L2 penalty on the weights of the standardised features,
    minimised from zero by full-batch L-BFGS to a gradient tolerance. No step draws a random number.

    ``weights`` (instances x properties; label_weights) says what each label weighs: nothing where it is not
    established, more on an ordinary table. The loss, on train and on validation, is the weighted mean over the
    labels, and a property's negatives over positives are counted by weight.

    -> (state, the probability of every property on every instance, what the fit did)."""
    import torch

    from engine.schema_model import NamedPropertyHead

    raw = torch.from_numpy(embeddings).to(device).double()
    y = torch.from_numpy(labels).to(device).double()
    train = torch.from_numpy(split_index["train"]).to(device)
    validation = torch.from_numpy(split_index["validation"]).to(device)
    mean, scale = raw[train].mean(0), raw[train].std(0).clamp(min=1e-12)
    x_train, x_held = (raw[train] - mean) / scale, (raw[validation] - mean) / scale
    y_train, y_held = y[train], y[validation]
    counted = torch.ones_like(y) if weights is None else torch.from_numpy(weights).to(device).double()
    k_train, k_held = counted[train], counted[validation]
    positives = (y_train * k_train).sum(0)
    pos_weight = ((k_train.sum(0) - positives) / positives.clamp(min=1)).clamp(max=30)

    def loss_fn(logits, target, kept):
        # The weighted mean over the labels: an unknown one weighs nothing, and the mean over all of them is
        # rescaled. Written so, a corpus of publishers' rows alone is the plain mean in every operation, forward and
        # backward, and keeps the head it had to the last bit (a mean rewritten as a sum over a count moved the last
        # bits of the gradient and, on real data, of the solved weights).
        mean = torch.nn.functional.binary_cross_entropy_with_logits(logits, target, weight=kept, pos_weight=pos_weight)
        return mean * (kept.numel() / kept.sum())

    weight = torch.zeros(len(properties), raw.shape[1], dtype=torch.float64, device=device, requires_grad=True)
    bias = torch.zeros(len(properties), dtype=torch.float64, device=device, requires_grad=True)

    def solve(penalty: float) -> dict:
        solver = torch.optim.LBFGS([weight, bias], max_iter=MAX_ITERATIONS, max_eval=MAX_ITERATIONS * 2,
                                   tolerance_grad=GRADIENT_TOLERANCE, tolerance_change=0.0, history_size=30,
                                   line_search_fn="strong_wolfe")
        evaluations = [0]

        def closure():
            evaluations[0] += 1
            solver.zero_grad()
            loss = loss_fn(x_train @ weight.T + bias, y_train, k_train) + penalty * (weight ** 2).sum()
            loss.backward()
            return loss

        solver.step(closure)
        closure()
        steepest = float(max(weight.grad.abs().max(), bias.grad.abs().max()))
        with torch.no_grad():
            held = float(loss_fn(x_held @ weight.T + bias, y_held, k_held))
        return {"penalty": penalty, "validation_bce": held, "evaluations": evaluations[0],
                "steepest_gradient": steepest, "at_tolerance": steepest <= GRADIENT_TOLERANCE}

    tried, best, rising = [], None, 0
    for penalty in PENALTIES:
        step = solve(penalty)
        tried.append(step)
        print(f"penalty={penalty:.0e} validation_bce={step['validation_bce']:.6f} evaluations={step['evaluations']} "
              f"at_tolerance={step['at_tolerance']}", flush=True)
        if not step["at_tolerance"]:
            raise RuntimeError(f"the solve at penalty {penalty:.0e} ended at a gradient of {step['steepest_gradient']:.1e}, "
                               f"not at its tolerance: this is a search stopped early, not the head")
        if best is None or step["validation_bce"] < best[0]["validation_bce"] - 1e-9:
            best, rising = (step, weight.detach().clone(), bias.detach().clone()), 0
        else:
            rising += 1
            if rising == 2:
                break
    chosen, solved, offset = best
    # The head as serving loads it: weights on the raw embedding, single precision.
    head = NamedPropertyHead(raw.shape[1], properties).module.to(device)
    with torch.no_grad():
        head.weight.copy_((solved / scale).float())
        head.bias.copy_((offset - (solved * (mean / scale)).sum(1)).float())
    head.eval()
    with torch.no_grad():
        probabilities = torch.sigmoid(head(torch.from_numpy(embeddings).to(device))).cpu().numpy()
    return copy.deepcopy(head.state_dict()), probabilities, {
        "penalty": chosen["penalty"], "best_validation_bce": chosen["validation_bce"], "penalties_tried": tried,
        "gradient_tolerance": GRADIENT_TOLERANCE,
    }


def calibrate_properties(probabilities: np.ndarray, labels: np.ndarray, split_index: dict, prop_index: dict,
                         property_support: dict, property_groups: dict, known: np.ndarray | None = None,
                         ordinary: np.ndarray | None = None):
    """Each property's threshold, from validation alone; whether it qualifies; its metrics. An instance whose label
    for the property is not known (``known``) is no part of its threshold or of its metrics. ``ordinary`` marks the
    instances that are ordinary tables: a threshold holds the precision floor on all of its validation instances and
    is not shown under it by the ordinary tables among them (_precision_threshold); their own metrics are kept beside.

    -> (thresholds, metrics, the qualified properties)."""
    thresholds, property_metrics, qualified_properties = {}, {}, set()
    for uri, index in prop_index.items():
        rows = {split: found if known is None else found[known[found, index]] for split, found in split_index.items()}
        validation_scores = probabilities[rows["validation"], index]
        validation_labels = labels[rows["validation"], index]
        threshold, feasible = _precision_threshold(
            validation_scores, validation_labels, MIN_PROPERTY_PRECISION,
            apart=None if ordinary is None else ordinary[rows["validation"]],
        )
        validation_metrics = _metrics(validation_scores, validation_labels, threshold)
        qualified = (
            feasible
            and validation_metrics["precision"] >= MIN_PROPERTY_PRECISION
            and validation_metrics["recall"] >= MIN_PROPERTY_RECALL
        )
        if qualified:
            qualified_properties.add(uri)
        thresholds[uri] = threshold
        property_metrics[uri] = {
            "support": {split: property_support[split][uri]
                        for split in ("train", "validation", "test")},
            "group_support": {split: len(property_groups.get(uri, {}).get(split, ()))
                              for split in ("train", "validation", "test")},
            "threshold": round(threshold, 8),
            "calibration_feasible": feasible,
            "qualified": qualified,
            "validation": validation_metrics,
            "test": _metrics(probabilities[rows["test"], index], labels[rows["test"], index], threshold),
        }
        if ordinary is not None and ordinary.any():
            property_metrics[uri]["ordinary_tables"] = {
                split: _metrics(probabilities[rows[split][ordinary[rows[split]]], index],
                                labels[rows[split][ordinary[rows[split]]], index], threshold)
                for split in ("validation", "test")
            }
    return thresholds, property_metrics, qualified_properties


def main() -> None:
    import torch

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", default=str(CORPUS_PATH))
    parser.add_argument("--manifest", default=str(MANIFEST_PATH))
    parser.add_argument("--signatures", default=None)
    parser.add_argument("--cache", default=str(CACHE_PATH))
    parser.add_argument("--batch-size", type=int, default=128, help="texts embedded at a time")
    parser.add_argument(
        "--runner-image",
        default=os.environ.get("PREREASONER_TRAINING_IMAGE", "local"),
        help="immutable container image digest, or 'local' for a non-container run",
    )
    args = parser.parse_args()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    contract = load_contract()
    corpus_manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    # Candidates go to a disposable, corpus-keyed experiment directory. engine/data/ is the PROMOTED
    # bundle and is written only by training.schema_org.promote, after the gates pass.
    out_dir = experiment_dir(corpus_manifest["corpus"]["sha256"])
    out_dir.mkdir(parents=True, exist_ok=True)
    model_path = out_dir / "schema_property_head.pt"
    meta_path = out_dir / "schema_property_model.json"
    signatures_path = Path(args.signatures) if args.signatures else out_dir / SIGNATURES_NAME
    training_set = load_training_set(args.corpus, contract)
    instances, properties = training_set["instances"], training_set["properties"]
    prop_index, labels, split_index = training_set["prop_index"], training_set["labels"], training_set["split_index"]
    known, class_index = training_set["known"], training_set["class_index"]

    encoder_artifact_sha256 = semantic_encoder_fingerprint(
        DATA_DIR / "qwen_lora", BASE_MODEL_ID, BASE_MODEL_REVISION
    )
    embeddings = _embeddings(
        instances, cache_path=Path(args.cache), device=device,
        batch_size=args.batch_size, encoder_artifact_sha256=encoder_artifact_sha256,
    )
    best_state, probabilities, fit = fit_head(
        embeddings, labels, split_index, properties, device=device, weights=training_set["weights"],
    )
    thresholds, property_metrics, qualified_properties = calibrate_properties(
        probabilities, labels, split_index, prop_index,
        training_set["property_support"], training_set["property_groups"], known, training_set["ordinary"],
    )

    signatures = json.loads(signatures_path.read_text(encoding="utf-8"))
    by_uri = {row["uri"]: row for row in signatures["classes"]}
    class_metrics = {}
    profiles = [dict(zip(properties, row)) for row in probabilities]
    # A class is fitted, calibrated and tested on the instances that say what they are (class_index).
    validation_profiles = [profiles[int(index)] for index in class_index["validation"]]
    train_profiles = [profiles[int(index)] for index in class_index["train"]]
    validation_property_sets = [
        frozenset(instances[int(index)].properties) for index in class_index["validation"]
    ]
    for uri, row in by_uri.items():
        if row["state"] != "data_ready_uncalibrated":
            continue
        row["raw_signature"] = row["signature"]
        row["signature"] = [item for item in row["signature"]
                            if item["property"] in prop_index]
        if len(row["signature"]) < 2:
            row["threshold"] = None
            row["servable"] = False
            row["state"] = "calibration_failed"
            class_metrics[uri] = {
                "threshold": None,
                "reason": "fewer_than_two_trained_properties",
                "trained_property_count": len(row["signature"]),
            }
            continue
        truth = np.array([1 if uri in item.classes else 0 for item in instances], dtype=np.int8)
        (
            row["signature"], row["bias"], threshold, feasible,
            validation_metrics, row["regularization_c"],
        ) = _fit_continuous_class_model(
            row["signature"], train_profiles, truth[class_index["train"]],
            validation_profiles, truth[class_index["validation"]],
            validation_property_sets,
        )
        row["score_model"] = "logistic_property_probability"
        scores = np.array([
            ClassDecoder.score_signature(
                profile, row["signature"], thresholds,
                bias=row["bias"], score_model=row["score_model"],
            )
            for profile in profiles
        ])
        test_scores = scores[class_index["test"]]
        test_truth = truth[class_index["test"]]
        test_property_sets = [
            frozenset(instances[int(index)].properties) for index in class_index["test"]
        ]
        test_metrics, test_scope = _class_metrics(
            test_scores, test_truth, test_property_sets, row["signature"], threshold,
        )
        test_metrics.update(_error_sources(
            test_scores, test_truth, threshold, class_index["test"], instances, test_scope,
        ))
        servable = (
            feasible
            and validation_metrics["precision"] >= MIN_CLASS_PRECISION
            and validation_metrics["recall"] >= MIN_CLASS_RECALL
            and validation_metrics["evidence_coverage"] >= MIN_CLASS_EVIDENCE_COVERAGE
        )
        row["threshold"] = round(threshold, 8)
        row["servable"] = servable
        row["state"] = "servable" if servable else "calibration_failed"
        class_metrics[uri] = {
            "threshold": round(threshold, 8),
            "calibration_feasible": feasible,
            "trained_property_count": len(row["signature"]),
            "regularization_c": row["regularization_c"],
            "validation": validation_metrics,
            "test": test_metrics,
        }
    signatures["schema_version"] = 2
    signatures.pop("artifact_sha256", None)
    signatures["property_model_pending"] = False
    signatures["artifact_sha256"] = canonical_json_sha256(signatures)
    write_json_artifact(signatures_path, signatures)

    torch.save(best_state, model_path)
    meta = {
        "schema_version": 1,
        "model_kind": "frozen-qwen-linear-named-property-head",
        "base_model": BASE_MODEL_ID,
        "base_model_revision": BASE_MODEL_REVISION,
        "encoder_artifact_sha256": encoder_artifact_sha256,
        "ontology_version": contract.version,
        "ontology_contract_sha256": contract.contract_sha256,
        "corpus_sha256": corpus_manifest["corpus"]["sha256"],
        "input_dim": int(embeddings.shape[1]),
        "all_property_count": len(contract.properties),
        "trained_properties": properties,
        "unsupported_properties": tuple(uri for uri in contract.property_order if uri not in prop_index),
        "thresholds": thresholds,
        "calibration_gates": {
            "property_min_precision": MIN_PROPERTY_PRECISION,
            "property_min_precision_on_ordinary_tables": MIN_PROPERTY_PRECISION,
            "property_ordinary_tables_level": ORDINARY_FLOOR_LEVEL,
            "property_min_recall": MIN_PROPERTY_RECALL,
            "property_min_validation_groups": MIN_PROPERTY_VALIDATION_GROUPS,
            "class_min_precision": MIN_CLASS_PRECISION,
            "class_min_recall": MIN_CLASS_RECALL,
            "class_min_evidence_properties": MIN_CLASS_EVIDENCE_PROPERTIES,
            "class_min_evidence_coverage": MIN_CLASS_EVIDENCE_COVERAGE,
        },
        "release_gates": {
            "class_test_min_precision": MIN_CLASS_TEST_PRECISION,
            "class_test_min_recall": MIN_CLASS_TEST_RECALL,
            "class_test_min_evidence_coverage": MIN_CLASS_TEST_EVIDENCE_COVERAGE,
            "class_weight_model": "logistic_on_named_property_probabilities",
        },
        "property_metrics": property_metrics,
        "qualified_properties": tuple(uri for uri in properties if uri in qualified_properties),
        "class_metrics": class_metrics,
        "fit": fit,
    }
    state_bytes = model_path.read_bytes()
    meta["weights_sha256"] = hashlib.sha256(state_bytes).hexdigest()
    meta["artifact_sha256"] = canonical_json_sha256(meta)
    write_json_artifact(meta_path, meta)
    artifact_paths = {
        "schema_property_head.pt": model_path,
        "schema_property_model.json": meta_path,
        "schema_class_signatures.json": signatures_path,
    }
    training_manifest = {
        "schema_version": 1,
        "generator": corpus_manifest.get("generator"),
        "trainer": _trainer_identity(),
        "runtime": _runtime_identity(torch, device, args.runner_image),
        "corpus": corpus_manifest["corpus"],
        "source_manifest": corpus_manifest.get("source_manifest"),
        "split_policy": corpus_manifest.get("split_policy"),
        "model": {
            "base_model": BASE_MODEL_ID,
            "base_model_revision": BASE_MODEL_REVISION,
            "encoder_artifact_sha256": encoder_artifact_sha256,
            "ontology_version": contract.version,
            "ontology_contract_sha256": contract.contract_sha256,
        },
        "training": {
            "fit": "weighted cross-entropy with an L2 penalty, solved by full-batch L-BFGS; no seed",
            "penalty": fit["penalty"],
            "penalties_tried": fit["penalties_tried"],
            "gradient_tolerance": fit["gradient_tolerance"],
            "embedding_batch_size": args.batch_size,
            "embedding_precision": EMBEDDING_PRECISION,
            "best_validation_bce": fit["best_validation_bce"],
            "unknown_labels": int((~known).sum()),
            "ordinary_table_weight": ORDINARY_TABLE_WEIGHT,
            "selection_data": ("train", "validation"),
            "evaluation_data": ("test",),
        },
        "metrics": {"properties": property_metrics, "classes": class_metrics},
        "artifacts": {
            name: hashlib.sha256(path.read_bytes()).hexdigest()
            for name, path in artifact_paths.items()
        },
    }
    training_manifest["artifact_sha256"] = canonical_json_sha256(training_manifest)
    write_json_artifact(out_dir / "schema_training_manifest.json", training_manifest)
    passed_properties = len(qualified_properties)
    servable_classes = sum(row["servable"] for row in by_uri.values())
    print(
        f"named property head: {len(properties)}/{len(contract.properties)} trained; "
        f"{passed_properties} properties validation-qualified; {servable_classes} classes servable\n"
        f"candidate written to {out_dir}\n"
        f"promote with: python -m training.schema_org.promote {out_dir.name}",
        flush=True,
    )


if __name__ == "__main__":
    main()
