"""Recorded model outputs for the hermetic suites: the deployment's vectors of the texts they read (engine/config.py
VECTORS: Gemini Embedding 2, or stock bge-m3) and the Decisions API's answers to the questions they send.

engine/relations.py reads the names and the text cells of a request's tables by their vectors, through
engine/prepared.py WORD_ENCODER (the stock reader's), and asks the Decisions API (engine/llm.py DECISIONS_TRANSPORT) for a
key its head leaves undecided. The public CI's hermetic job installs no model stack and holds no key, so a hermetic suite
reads both from this record instead (``install``, by tests/__init__.py under PREREASONER_HERMETIC, which tests/run_all.py
sets for every hermetic suite): tests/data/recorded_vectors.<source>.npz (int8 rows with a scale each) with
tests/data/recorded_vectors.<source>.json (the texts), one pair a vector source, and tests/data/recorded_decisions.jsonl (each answer by its request body's
hash, as regress/eval_sets.py CallStore keeps an evaluation's). The outputs are the served ones, so the suites test the
key detector as it serves. A suite that sets its own fake transport (tests/test_answer.py FakeTransport) is answered by
it. A text or a body the record lacks is an error naming the command that adds it.

record: PREREASONER_RECORD=1 python -m tests.run_all   (the stock reader encodes each text the record lacks and the API
        answers each body it lacks; each suite adds what it read when it ends)"""
from __future__ import annotations

import atexit
import contextlib
import json
import os
import threading
from pathlib import Path

import numpy as np

import engine.llm as llm
import engine.prepared as prepared

FOLDER = Path(__file__).resolve().parent / "data"
DECISIONS = FOLDER / "recorded_decisions.jsonl"
RECORDING = "PREREASONER_RECORD"
RECORD_COMMAND = "PREREASONER_RECORD=1 python -m tests.run_all"


def _recording() -> bool:
    return os.environ.get(RECORDING) == "1"


_STOCK = None


def _source() -> str:
    """The configured vector source as the record's file names spell it."""
    from engine.program.stock import vector_name
    return vector_name().replace("/", "-")


def _files() -> tuple[Path, Path]:
    return FOLDER / f"recorded_vectors.{_source()}.npz", FOLDER / f"recorded_vectors.{_source()}.json"


def _width() -> int:
    from engine import config
    from engine.program.stock import STOCK_BACKBONE
    return 1024 if config.VECTORS == STOCK_BACKBONE else config.VECTORS_DIMENSIONS


def _stock_vectors(texts):
    """The configured source's own vectors of ``texts``, whatever stand-in reader the suite installed for its own
    readings (tests/test_answer.py FakeBackbone)."""
    global _STOCK
    if _STOCK is None:
        from engine.program.stock import StockReader, vector_source
        _STOCK = StockReader(vector_source())
    return _STOCK.encode(list(texts))


def _quantized(rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    scale = np.maximum(np.abs(rows).max(axis=1), 1e-9) / 127.0
    return np.round(rows / scale[:, None]).astype(np.int8), scale.astype(np.float32)


def _read(vectors: np.ndarray, scale: np.ndarray) -> np.ndarray:
    rows = vectors.astype(np.float32) * scale[:, None]
    return rows / np.maximum(np.linalg.norm(rows, axis=1, keepdims=True), 1e-9)


def _as_recorded(rows) -> np.ndarray:
    """``rows`` as the record holds them and gives them back (int8 with a scale a row), so a suite reads the same
    vectors while it records as when it replays."""
    return _read(*_quantized(np.asarray(rows, dtype=np.float32)))


class Vectors:
    def __init__(self):
        self.vectors: dict[str, np.ndarray] = {}
        vectors, texts_file = _files()
        if texts_file.exists():
            texts = json.loads(texts_file.read_text(encoding="utf-8"))
            held = np.load(vectors)
            self.vectors = dict(zip(texts, _read(held["vectors"], held["scale"])))
        self.added = False

    def __call__(self, texts):
        texts = [str(text) for text in texts]
        missing = [text for text in dict.fromkeys(texts) if text not in self.vectors]
        if missing:
            if not _recording():
                raise RuntimeError(f"tests/data/{_files()[1].name} holds no vector of {missing[:3]!r}: record it with "
                                   f"{RECORD_COMMAND}")
            self.vectors.update(zip(missing, _as_recorded(_stock_vectors(missing))))
            self.added = True
        if not texts:
            return np.zeros((0, _width()), np.float32)
        return np.stack([self.vectors[text] for text in texts]).astype(np.float32)

    def save(self):
        if not self.added:
            return
        held = Vectors()                       # another suite may have added texts since this one loaded the record
        held.vectors.update(self.vectors)
        texts = sorted(held.vectors)
        vectors, scale = _quantized(np.stack([held.vectors[text] for text in texts]).astype(np.float32))
        FOLDER.mkdir(parents=True, exist_ok=True)
        vectors_file, texts_file = _files()
        np.savez_compressed(vectors_file, vectors=vectors, scale=scale)
        texts_file.write_text(json.dumps(texts, ensure_ascii=False, indent=0) + "\n", encoding="utf-8", newline="\n")


# One append at a time: a suite's request asks its closed questions from several threads, and on Windows a file opened
# for appending seeks to its end and then writes, so two threads' lines landed at one offset and the later overwrote the
# start of the earlier (a record made from empty on 2026-12-15 held a line beginning mid-answer, and every suite after it
# failed to read the record).
_APPEND = threading.Lock()


class Decisions:
    """The Decisions transport of a hermetic suite: each body answered from the record by its hash."""

    def __init__(self):
        self.answers: dict[str, dict] = {}
        if DECISIONS.exists():
            for line in DECISIONS.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    record = json.loads(line)
                    self.answers[record.pop("hash")] = record
        self.live = llm.DECISIONS_TRANSPORT

    def __call__(self, payload: bytes) -> dict:
        digest = llm.decision_hash(payload)
        if digest not in self.answers:
            if not _recording():
                raise llm.LLMUnavailable(f"tests/data/recorded_decisions.jsonl holds no answer of body {digest[:12]}: "
                                         f"record it with {RECORD_COMMAND}")
            answer = self.live(payload)
            with _APPEND:
                if digest not in self.answers:
                    self.answers[digest] = answer
                    FOLDER.mkdir(parents=True, exist_ok=True)
                    with open(DECISIONS, "a", encoding="utf-8", newline="\n") as sink:
                        sink.write(json.dumps({"hash": digest, **answer}, ensure_ascii=False, sort_keys=True) + "\n")
        return self.answers[digest]


_VECTORS = None
_LIVE = None          # the transport the record stands in for


def install() -> None:
    """Read the request's words and the Decisions API's answers from the record in this process."""
    global _VECTORS, _LIVE
    if _VECTORS is None:
        _VECTORS = Vectors()
        atexit.register(_VECTORS.save)
        _LIVE = llm.DECISIONS_TRANSPORT
    prepared.WORD_ENCODER = _VECTORS
    llm.DECISIONS_TRANSPORT = Decisions()


@contextlib.contextmanager
def live_decisions():
    """The live Decisions API for a test a hermetic suite runs on the live knowledgebase when it can reach it
    (tests/test_complex_datasets.py LIVE_BACKED): its questions depend on what the knowledgebase holds that day."""
    held = llm.DECISIONS_TRANSPORT
    if _LIVE is not None:
        llm.DECISIONS_TRANSPORT = _LIVE
    try:
        yield
    finally:
        llm.DECISIONS_TRANSPORT = held
