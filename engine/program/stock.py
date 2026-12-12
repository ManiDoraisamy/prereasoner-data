"""The stock reading: a question read onto the decoder's named coordinates by nothing trained for it.

Two parts, added on each coordinate:
  - the engine's word reader (engine/program/words.py read_question): digits, periods and the sheet's own words;
  - stock bge-m3 (engine/named/backbone.py, the base model's own weights): each workbook target (engine/named/units.py
    targets_of: the table, its columns, the values of its text columns, its printed lines' labels, its bands; a
    workbook's values held to a token bound, bounded_targets) is scored by its best cosine to the question's one- to
    three-word phrases and to the whole question. Of a table's values, lines and bands only the VALUE_TOP most similar
    are kept.
Every closed head offers every class at its uniform share, and each head's classes stand on the reading at 0.0, so the
closed questions (engine/program/closed.py) can read them.

This reading is a shortlist: it decides which options the reading record offers the Decisions API, and keeps its
scores on the slots the API is not asked. The vectors of texts read before are kept (CACHE_MOST, float16), so a
workbook's targets are encoded once per process; a synced sheet's are encoded in the background after the sync and
kept for its conversation (engine/prepared.py keep_sheet_vectors), and a question's process reads them (hold).

Every encoding runs on the process's model worker (engine/compute.py), KEEP_CHUNK texts a job, at its caller's
priority: a question's phrases are encoded before the next chunk of a background encoding, and a question that needs
texts a background job is still to encode raises that job to its own priority rather than encoding them again.
"""
from __future__ import annotations

import threading

import numpy as np
import torch

from engine import request_timing
from engine.compute import priority, worker
from engine.named.backbone import TextBackbone, load_backbone, question_words
from engine.named.names import CLOSED_HEADS, NONE
from engine.named.reader import NamedReading, QuestionRead
from engine.named.units import T_BAND, T_LINE, T_TABLE, T_VALUE, Target, UnitsConfig, bounded_targets
from engine.program.catalog import Catalog
from engine.program.decoder import Decoder, table_reach
from engine.program.names import SIGNED, SLOT_ANSWER_TYPE, SLOT_CONDITIONS, SLOT_SIZE, coarse_type, coordinate
from engine.program.scoring import Reading
from engine.program.words import read_question

STOCK_BACKBONE = "bge-m3"
VALUE_TOP = 64             # a table's values, lines and bands a reading keeps, the most similar first
PHRASE_WORDS = 3           # a question's phrases: every run of one to this many of its words
CACHE_MOST = 400_000       # vectors kept by text; past this the cache is cleared
KEEP_CHUNK = 256           # texts a background encoding reads at a time, so a question's encoding waits for one chunk
TEXT_TOKENS = 32           # tokens of a text or phrase the backbone reads
ENCODE_BATCH = 64
TABLE_COLUMNS_NAMED = 8    # a table with no tab name is read by its first columns' names
SCORE_DIGITS = 4

_READER = None
_READER_LOCK = threading.Lock()


def target_texts(table, targets: list[Target]) -> list[str]:
    """The texts the stock reading encodes for one table's targets: a target's own text, the table by its tab's name or
    its first columns' names."""
    return [target.text if target.kind != T_TABLE else (table.tab or " ".join(c.name for c in table.columns[:TABLE_COLUMNS_NAMED]))
            for target in targets]


def workbook_texts(catalog: Catalog, targets: dict[str, tuple[list[Target], list[tuple[str, ...]]]]) -> list[str]:
    """Every text the stock reading encodes for a workbook's targets (StockReader.read), in its order."""
    texts = []
    for table in catalog.tables:
        held = targets.get(table.id)
        if held is not None and table.lines and held[0]:
            texts.extend(target_texts(table, held[0]))
    return texts


def workbook_targets(catalog: Catalog) -> dict[str, tuple[list[Target], list[tuple[str, ...]]]]:
    """Each table's targets and the coordinates each fills, read once per workbook: the workbook's value targets held
    to engine/named/units.py VALUE_TOKENS as the stock backbone reads them (bounded_targets), so a workbook's first
    question encodes a bounded number of tokens however many values its text columns hold."""
    bounded = bounded_targets(catalog.tables, UnitsConfig(), stock_reader().text_tokens)
    return {table.id: (targets, [target.coordinates() for target in targets]) for table in catalog.tables for targets in (bounded[table.id],)}


class _Chunk:
    """Texts one worker job encodes, the vectors it found, and whether it is done."""

    __slots__ = ("texts", "job", "vectors", "done", "error")

    def __init__(self, texts: list[str]):
        self.texts = texts
        self.job = None
        self.vectors: dict[str, np.ndarray] = {}
        self.done = threading.Event()
        self.error: BaseException | None = None

    def wait(self) -> None:
        self.done.wait()
        if self.error is not None:
            raise self.error


class StockReader:
    """Stock bge-m3 similarity beside the word reader. One per process (stock_reader); questions served at once share
    it: its cache and the texts in flight are read and written under one lock, which no forward pass holds."""

    def __init__(self, backbone: TextBackbone):
        self.backbone = backbone
        self.cache: dict[str, np.ndarray] = {}
        self.generation = 0        # raised each time the cache is cleared, so what was held into it is held again
        self._lock = threading.Lock()
        self._flight: dict[str, _Chunk] = {}       # a text being encoded -> its chunk

    def _encode_chunk(self, chunk: _Chunk) -> None:
        """One job on the model worker: a chunk's texts encoded and kept."""
        try:
            with torch.inference_mode():
                distinct, vectors = self.backbone.encode_texts(chunk.texts, max_tokens=TEXT_TOKENS, batch=ENCODE_BATCH)
            request_timing.count("stock_encoded", len(distinct))
            vectors = torch.nn.functional.normalize(vectors, dim=-1).cpu().numpy().astype(np.float16)
            chunk.vectors = dict(zip(distinct, vectors))
            with self._lock:
                self.cache.update(chunk.vectors)
        except BaseException as error:              # noqa: BLE001 - handed to every waiter
            chunk.error = error
        finally:
            with self._lock:
                for text in chunk.texts:
                    if self._flight.get(text) is chunk:
                        del self._flight[text]
            chunk.done.set()

    def encode(self, texts: list[str]) -> np.ndarray:
        """Unit vectors of texts, [len(texts), dim] float32, read through the cache (stored as float16)."""
        if not texts:
            return np.zeros((0, self.backbone.dim), np.float32)
        at = priority()
        distinct = list(dict.fromkeys(texts))
        with self._lock:
            if len(self.cache) + len(distinct) > CACHE_MOST:
                self.cache.clear()
                self.generation += 1
            found = {text: self.cache[text] for text in distinct if text in self.cache}
            theirs = list({id(chunk): chunk for text in distinct if text not in found
                           for chunk in (self._flight.get(text),) if chunk is not None}.values())
            new = [text for text in distinct if text not in found and text not in self._flight]
            mine = [_Chunk(new[start:start + KEEP_CHUNK]) for start in range(0, len(new), KEEP_CHUNK)]
            for chunk in mine:
                for text in chunk.texts:
                    self._flight[text] = chunk
        for chunk in mine:
            chunk.job = worker().submit(lambda chunk=chunk: self._encode_chunk(chunk), at)
        for chunk in theirs:
            if chunk.job is not None:
                worker().raise_to(chunk.job, at)
        for chunk in (*mine, *theirs):
            chunk.wait()
            found.update((text, chunk.vectors[text]) for text in chunk.texts if text in chunk.vectors)
        return np.stack([found[text] for text in texts]).astype(np.float32)

    def forward(self, texts: list[str], *, max_tokens: int, batch: int) -> tuple[list[str], torch.Tensor]:
        """(the distinct texts sorted as the backbone sorts them, their raw vectors) at another token limit than the
        reading's, read on the model worker ``batch`` texts a job and kept nowhere: what the typed column head reads
        (engine/kb_columns.py)."""
        distinct = sorted(set(texts), key=lambda text: (len(text), text))
        jobs = []
        for start in range(0, len(distinct), batch):
            part = distinct[start:start + batch]

            def run(part=part):
                with torch.inference_mode():
                    return self.backbone.encode_texts(part, max_tokens=max_tokens, batch=batch)[1].cpu()
            jobs.append(worker().submit(run))
        vectors = [job.wait() for job in jobs]
        return distinct, (torch.cat(vectors) if vectors else torch.zeros((0, self.backbone.dim)))

    def text_tokens(self, texts: list[str]) -> list[int]:
        """Each text's tokens as encode reads it."""
        return self.backbone.text_tokens(texts, max_tokens=TEXT_TOKENS)

    def warm(self) -> StockReader:
        """Ready the reader before an instance takes questions: the backbone's weights copied into the process's own
        memory and one encoding of a text at every token length a text can take, read into no cache. A load maps the
        weights file and reads its pages on first use; served on Cloud Run, the first question of an instance spent
        about 8 s on each of its stock readings (24 and 37 s on its first request) and later questions 0.2 s
        (2026-11-25). Returns the reader."""
        with torch.no_grad():
            for module in self.backbone.modules():
                for _name, tensor in list(module.named_parameters(recurse=False)) + list(module.named_buffers(recurse=False)):
                    if tensor is not None:
                        tensor.data = tensor.data.clone()

        def run():
            with torch.inference_mode():
                lengths = [" ".join(["warm"] * words) for words in range(1, TEXT_TOKENS + 1)]
                self.backbone.encode_texts(lengths, max_tokens=TEXT_TOKENS, batch=ENCODE_BATCH)
        worker().run(run)
        return self

    def vectors(self, texts: list[str]) -> tuple[list[str], np.ndarray]:
        """(the distinct texts, their float16 vectors as the cache holds them)."""
        distinct = list(dict.fromkeys(texts))
        if not distinct:
            return [], np.zeros((0, self.backbone.dim), np.float16)
        return distinct, self.encode(distinct).astype(np.float16)

    def hold(self, texts: list[str], vectors: np.ndarray) -> None:
        """Keep stored ``vectors`` (float16, engine/prepared.py) as the vectors of ``texts`` that hold none yet."""
        with self._lock:
            if len(self.cache) + len(texts) > CACHE_MOST:
                self.cache.clear()
                self.generation += 1
            for text, vector in zip(texts, vectors):
                self.cache.setdefault(text, vector)

    def read(self, question: str, catalog: Catalog, decoder: Decoder, targets: dict[str, tuple[list[Target], list[tuple[str, ...]]]]) -> NamedReading:
        """The question's stock reading: the word reader's scores, each target's similarity added on the coordinates its
        link fills, and the closed heads at their uniform shares."""
        floor = read_question(question, catalog, decoder).scores
        scores = dict(floor)
        words = question_words(question)
        phrases = sorted({" ".join(words[at:at + size]) for size in range(1, PHRASE_WORDS + 1) for at in range(len(words) - size + 1)} | {question})
        asked = self.encode(phrases)
        for table in catalog.tables:
            held = targets.get(table.id)
            if held is None or not table.lines or not held[0]:
                continue
            table_targets, filled = held
            texts = target_texts(table, table_targets)
            similarity = (asked @ self.encode(texts).T).max(axis=0)
            value_rows = [at for at, target in enumerate(table_targets) if target.kind in (T_VALUE, T_LINE, T_BAND)]
            kept = set(sorted(value_rows, key=lambda at: (-round(float(similarity[at]), SCORE_DIGITS), texts[at], at))[:VALUE_TOP])
            for at, (target, names) in enumerate(zip(table_targets, filled)):
                if target.kind in (T_VALUE, T_LINE, T_BAND) and at not in kept:
                    continue
                for name in names:
                    scores[name] = round(float(similarity[at]) + floor.get(name, 0.0), SCORE_DIGITS)
        closed = {}
        for head, classes in CLOSED_HEADS.items():
            closed[head] = {c: round(1.0 / len(classes), SCORE_DIGITS) for c in classes}
            if head == SLOT_CONDITIONS:
                continue
            silent = NONE if NONE in classes else SIGNED if head == SLOT_SIZE else None
            for c in classes:
                if c != silent:
                    scores.setdefault(coordinate(head, coarse_type(c) if head == SLOT_ANSWER_TYPE else c), 0.0)
        reading = Reading(scores)
        return NamedReading(QuestionRead(question, closed), reading, table_reach(reading))


def stock_reader() -> StockReader:
    """The process's one stock reader, loaded on first use (a model build touches process-wide torch state: one at a time),
    onto the device every serving model loads onto (engine/config.py serving_device: DEVICE=cuda puts it on the GPU; its
    vectors come back to the host, where the cache and every caller hold them). Until 2026-12-12 it stayed on the CPU
    whatever DEVICE said: on an RTX Pro 6000 the 2 MB childcare file's texts encode in 0.71 s against 35.6 s on 8 vCPU."""
    global _READER
    with _READER_LOCK:
        if _READER is None:
            from engine.config import serving_device
            _READER = StockReader(load_backbone(STOCK_BACKBONE).to(serving_device()))
        return _READER


__all__ = ["STOCK_BACKBONE", "StockReader", "stock_reader", "target_texts", "workbook_targets", "workbook_texts"]
