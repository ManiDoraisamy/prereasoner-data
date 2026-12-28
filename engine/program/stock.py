"""The stock reading: a question read onto the decoder's named coordinates by nothing trained for it.

Two parts, added on each coordinate:
  - the engine's word reader (engine/program/words.py read_question): digits, periods and the sheet's own words;
  - the deployment's text vectors (engine/config.py VECTORS): Gemini Embedding 2 through engine/llm.py ``embed``
    (GeminiVectors: no model in the process), or stock bge-m3, the base model's own weights (BackboneVectors,
    engine/named/backbone.py). Each workbook target (engine/named/units.py targets_of: the table, its columns, the
    values of its text columns, its printed lines' labels, its bands; a workbook's values held to a token bound,
    bounded_targets) is scored by its best cosine to the question's one- to three-word phrases and to the whole
    question. Of a table's values, lines and bands only the VALUE_TOP most similar are kept.
Every closed head offers every class at its uniform share, and each head's classes stand on the reading at 0.0, so the
closed questions (engine/program/closed.py) can read them.

This reading is a shortlist: it decides which options the reading record offers the Decisions API, and keeps its
scores on the slots the API is not asked. The vectors of texts read before are kept (CACHE_MOST, float16), so a
workbook's targets are encoded once per process; a synced sheet's are encoded in the background after the sync and
kept for its conversation (engine/prepared.py keep_sheet_vectors), and a question's process reads them (hold). Every
other reader of text vectors reads them here (stock_reader().encode): the knowledgebase's words by a cell's meaning
(engine/kb_columns.py) and the keys between a request's tables (engine/relations.py through engine/prepared.py).

A local model's encoding runs on the process's model worker (engine/compute.py), KEEP_CHUNK texts a job, at its
caller's priority: a question's phrases are encoded before the next chunk of a background encoding, and a question
that needs texts a background job is still to encode raises that job to its own priority rather than encoding them
again. The endpoint's background chunks are sent REMOTE_CHUNKS at once, each its calls side by side (engine/llm.py
EMBED_CONCURRENT); a question's texts are sent from its own thread on the endpoint's urgent lane (engine/llm.py
``embed(urgent=True)``), and a background chunk not yet sent that holds texts a question needs is taken back and sent
with them.
"""
from __future__ import annotations

import contextvars
import math
import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from engine import config, request_timing
from engine.compute import QUESTION, priority, worker
from engine.named.names import CLOSED_HEADS, NONE
from engine.named.reader import NamedReading, QuestionRead
from engine.named.units import T_BAND, T_LINE, T_TABLE, T_VALUE, Target, UnitsConfig, bounded_targets, lists_values
from engine.program.catalog import Catalog
from engine.program.decoder import Decoder, table_reach
from engine.program.index import question_words
from engine.program.language import Col
from engine.program.names import SIGNED, SLOT_ANSWER_TYPE, SLOT_CONDITIONS, SLOT_SIZE, SLOT_VALUE, coarse_type, coordinate
from engine.program.scoring import Reading
from engine.program.words import WRITTEN_WHOLE, read_question

STOCK_BACKBONE = "bge-m3"   # the local source's backbone (engine/named/backbone.py BACKBONES)
VALUE_TOP = 64             # a table's values, lines and bands a reading keeps, the most similar first
PHRASE_WORDS = 3           # a question's phrases: every run of one to this many of its words
CACHE_MOST = 400_000       # vectors kept by text; past this the cache is cleared
KEEP_CHUNK = 256           # texts a background encoding reads at a time, so a question's encoding waits for one chunk
TEXT_TOKENS = 32           # tokens of a text or phrase the backbone reads, and the most a text counts (text_tokens)
ENCODE_BATCH = 64
TOKEN_BYTES = 4            # a text's UTF-8 bytes a token stands for where no tokenizer counts them (GeminiVectors)
REMOTE_CHUNKS = 4          # the endpoint's background chunks a process encodes at once
TABLE_COLUMNS_NAMED = 8    # a table with no tab name is read by its first columns' names
SCORE_DIGITS = 4

_READER = None
_READER_LOCK = threading.Lock()




def question_phrases(question: str) -> list[str]:
    """The texts of a question the reader embeds: every run of one to PHRASE_WORDS of its words, and the whole of it."""
    words = question_words(question)
    return sorted({" ".join(words[at:at + size]) for size in range(1, PHRASE_WORDS + 1) for at in range(len(words) - size + 1)} | {question})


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


def stated_values(catalog: Catalog, floor: Mapping[str, float], targets: dict[str, tuple[list[Target], list[tuple[str, ...]]]]) -> dict[str, list[Target]]:
    """The values a question writes whole, as the word reader finds them (``floor``), that are none of the workbook's
    targets: by table, in the order of their columns and texts. A large workbook's values are held to a number of tokens
    in an order that reads no word (bounded_targets), so one a question names outright can fall outside it, and scored by
    the word reader alone it stood below values merely like it: of 2,000 films, "USA" stood behind longer lists of
    countries and was never offered in "ratio of USA-only movies to UK-only movies", which was answered with the UK's
    share of all films (the generated sweep, 2026-12-25)."""
    columns = {Col(table.id, column.position).name: (table.id, column.position)
               for table in catalog.tables if table.id in targets for column in table.columns if lists_values(table, column)}
    held: dict[str, set[Target]] = {}
    for name, score in floor.items():
        slot, _, of = name.partition(":")
        column, _, text = of.partition("=")
        if slot == SLOT_VALUE and score >= WRITTEN_WHOLE and column in columns:
            table, position = columns[column]
            held.setdefault(table, set()).add(Target(table, T_VALUE, position, text))
    return {table: more for table, stated in held.items() if (more := sorted(stated - set(targets[table][0]), key=lambda target: (target.position, target.text)))}


STOCK_SCALE = "stock_scale.json"     # a source's similarity scale onto bge-m3's, in the bundle (training/vectors/scale.py)


def read_scale(path, name: str) -> tuple[np.ndarray, np.ndarray]:
    """(the source's similarities, bge-m3's at the same quantiles) of the scale at ``path``, fitted for source ``name``
    (training/vectors/scale.py); refused when it was fitted for another source or its points do not rise."""
    import json
    held = json.loads(open(path, encoding="utf-8").read())
    if held.get("source") != name or held.get("onto") != STOCK_BACKBONE:
        raise RuntimeError(f"{path} maps {held.get('source')} onto {held.get('onto')}, and this engine reads {name}")
    xs = np.array([x for x, _y in held["points"]], dtype=np.float64)
    ys = np.array([y for _x, y in held["points"]], dtype=np.float64)
    if len(xs) < 2 or np.any(np.diff(xs) <= 0) or np.any(np.diff(ys) <= 0):
        raise RuntimeError(f"{path}'s points do not rise")
    return xs, ys


class GeminiVectors:
    """Gemini Embedding 2 (engine/llm.py ``embed``): unit vectors of config.VECTORS_DIMENSIONS, no model in the process.
    A text's tokens, which bound a workbook's value targets (bounded_targets), are counted without a tokenizer: two
    for its ends and one for each TOKEN_BYTES of its UTF-8 bytes, TEXT_TOKENS at most. Its similarities are read on
    bge-m3's scale (``scaled``), where the decoder's cuts were set."""

    local = False

    def __init__(self, scale: tuple[np.ndarray, np.ndarray] | None = None):
        """``scale``: the map onto bge-m3's similarities, the bundle's (STOCK_SCALE) when None; training/vectors/scale.py
        reads the source unscaled to fit it."""
        self.dim = config.VECTORS_DIMENSIONS
        self.name = f"{config.VECTORS}/{config.VECTORS_DIMENSIONS}"
        self.scale = scale if scale is not None else read_scale(config.DATA_DIR / STOCK_SCALE, self.name)

    def scaled(self, similarity: np.ndarray) -> np.ndarray:
        """``similarity`` on bge-m3's scale: the bundle's quantile map (STOCK_SCALE), monotone, so the targets keep
        their order."""
        return np.interp(similarity, *self.scale)

    def unscaled(self, similarity):
        """A similarity on bge-m3's scale read on this source's: the map's inverse (a floor set on bge-m3)."""
        return np.interp(similarity, self.scale[1], self.scale[0])

    def encode(self, texts: list[str], *, urgent: bool = False) -> np.ndarray:
        from engine import llm
        return llm.embed(texts, urgent=urgent)

    def text_tokens(self, texts: list[str]) -> list[int]:
        return [min(TEXT_TOKENS, 2 + math.ceil(len(text.encode("utf-8")) / TOKEN_BYTES)) for text in texts]

    def warm(self) -> None:
        """Nothing to load."""


class BackboneVectors:
    """Stock bge-m3 (engine/named/backbone.py) on the process's device: unit vectors of its mean-pooled last hidden
    states, TEXT_TOKENS tokens a text."""

    local = True

    def __init__(self, backbone):
        self.backbone = backbone
        self.dim = backbone.dim
        self.name = STOCK_BACKBONE

    def encode(self, texts: list[str]) -> np.ndarray:
        import torch
        with torch.inference_mode():
            distinct, vectors = self.backbone.encode_texts(texts, max_tokens=TEXT_TOKENS, batch=ENCODE_BATCH)
            vectors = torch.nn.functional.normalize(vectors, dim=-1).cpu().numpy()
        row = {text: at for at, text in enumerate(distinct)}
        return vectors[[row[text] for text in texts]]

    def text_tokens(self, texts: list[str]) -> list[int]:
        return self.backbone.text_tokens(texts, max_tokens=TEXT_TOKENS)

    def scaled(self, similarity: np.ndarray) -> np.ndarray:
        """bge-m3's similarities are the scale itself."""
        return similarity

    def unscaled(self, similarity):
        return similarity

    def forward(self, texts: list[str], *, max_tokens: int, batch: int):
        """(the distinct texts sorted as the backbone sorts them, their raw vectors) at another token limit than the
        reading's, read on the model worker ``batch`` texts a job and kept nowhere: what the typed column head reads
        (engine/kb_columns.py)."""
        import torch
        distinct = sorted(set(texts), key=lambda text: (len(text), text))
        jobs = []
        for start in range(0, len(distinct), batch):
            part = distinct[start:start + batch]

            def run(part=part):
                with torch.inference_mode():
                    return self.backbone.encode_texts(part, max_tokens=max_tokens, batch=batch)[1].cpu()
            jobs.append(worker().submit(run))
        vectors = [job.wait() for job in jobs]
        return distinct, (torch.cat(vectors) if vectors else torch.zeros((0, self.dim)))

    def warm(self) -> None:
        """The backbone's weights copied into the process's own memory and one encoding of a text at every token length
        a text can take, read into no cache. A load maps the weights file and reads its pages on first use; served on
        Cloud Run, the first question of an instance spent about 8 s on each of its stock readings (24 and 37 s on its
        first request) and later questions 0.2 s (2026-11-25)."""
        import torch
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


class _Chunk:
    """Texts one encoding job reads, the vectors it found, and whether it is done."""

    __slots__ = ("texts", "job", "taken", "vectors", "done", "error")

    def __init__(self, texts: list[str]):
        self.texts = texts
        self.job = None
        self.taken = False         # a remote chunk a question took back from the background queue, to send itself
        self.vectors: dict[str, np.ndarray] = {}
        self.done = threading.Event()
        self.error: BaseException | None = None

    def wait(self) -> None:
        self.done.wait()
        if self.error is not None:
            raise self.error


class StockReader:
    """The deployment's text vectors beside the word reader. One per process (stock_reader); questions served at once
    share it: its cache and the texts in flight are read and written under one lock, which no encoding holds."""

    def __init__(self, source):
        self.source = source
        self.dim = source.dim
        self.cache: dict[str, np.ndarray] = {}
        self.generation = 0        # raised each time the cache is cleared, so what was held into it is held again
        self._lock = threading.Lock()
        self._flight: dict[str, _Chunk] = {}       # a text being encoded -> its chunk
        self._remote = None if source.local else ThreadPoolExecutor(max_workers=REMOTE_CHUNKS, thread_name_prefix="stock")

    def _encode_chunk(self, chunk: _Chunk) -> None:
        """One job: a chunk's texts encoded and kept."""
        self._encode_chunks([chunk])

    def _encode_chunks(self, chunks: list[_Chunk], urgent: bool = False) -> None:
        """Chunks' texts encoded in one call of the source (a question's on the endpoint's urgent lane) and kept."""
        texts = [text for chunk in chunks for text in chunk.texts]
        try:
            vectors = (self.source.encode(texts, urgent=True) if urgent else self.source.encode(texts)).astype(np.float16)
            request_timing.count("stock_encoded", len(texts))
            found = dict(zip(texts, vectors))
            for chunk in chunks:
                chunk.vectors = {text: found[text] for text in chunk.texts}
            with self._lock:
                self.cache.update(found)
        except BaseException as error:              # noqa: BLE001 - handed to every waiter
            for chunk in chunks:
                chunk.error = error
        finally:
            with self._lock:
                for chunk in chunks:
                    for text in chunk.texts:
                        if self._flight.get(text) is chunk:
                            del self._flight[text]
            for chunk in chunks:
                chunk.done.set()

    def encode(self, texts: list[str]) -> np.ndarray:
        """Unit vectors of texts, [len(texts), dim] float32, read through the cache (stored as float16)."""
        if not texts:
            return np.zeros((0, self.dim), np.float32)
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
        if self._remote is not None and at == QUESTION:
            # a question's texts never wait behind a background encoding: its own are sent from this thread on the
            # endpoint's urgent lane, with any background chunk holding texts it needs that is not yet sent
            with self._lock:
                taken = [chunk for chunk in theirs if not chunk.taken and chunk.job is not None and chunk.job.cancel()]
                for chunk in taken:
                    chunk.taken = True
            if mine or taken:
                self._encode_chunks([*mine, *taken], urgent=True)
        else:
            for chunk in mine:
                if self._remote is not None:
                    chunk.job = self._remote.submit(contextvars.copy_context().run, self._encode_chunk, chunk)   # the request's deadline
                else:
                    chunk.job = worker().submit(lambda chunk=chunk: self._encode_chunk(chunk), at)
            for chunk in theirs:
                if chunk.job is not None and self._remote is None:
                    worker().raise_to(chunk.job, at)
        for chunk in (*mine, *theirs):
            chunk.wait()
            found.update((text, chunk.vectors[text]) for text in chunk.texts if text in chunk.vectors)
        return np.stack([found[text] for text in texts]).astype(np.float32)

    def forward(self, texts: list[str], *, max_tokens: int, batch: int):
        """The local backbone's raw vectors (BackboneVectors.forward): what the typed column head reads."""
        return self.source.forward(texts, max_tokens=max_tokens, batch=batch)

    def text_tokens(self, texts: list[str]) -> list[int]:
        """Each text's tokens as the source counts them."""
        return self.source.text_tokens(texts)

    def warm(self) -> StockReader:
        """Ready the source before an instance takes questions (BackboneVectors.warm; the endpoint loads nothing).
        Returns the reader."""
        self.source.warm()
        return self

    def vectors(self, texts: list[str]) -> tuple[list[str], np.ndarray]:
        """(the distinct texts, their float16 vectors as the cache holds them)."""
        distinct = list(dict.fromkeys(texts))
        if not distinct:
            return [], np.zeros((0, self.dim), np.float16)
        return distinct, self.encode(distinct).astype(np.float16)

    def hold(self, texts: list[str], vectors: np.ndarray) -> None:
        """Keep stored ``vectors`` (float16, engine/prepared.py) as the vectors of ``texts`` that hold none yet."""
        with self._lock:
            if len(self.cache) + len(texts) > CACHE_MOST:
                self.cache.clear()
                self.generation += 1
            for text, vector in zip(texts, vectors):
                self.cache.setdefault(text, vector)

    def read(self, question: str, catalog: Catalog, decoder: Decoder, targets: dict[str, tuple[list[Target], list[tuple[str, ...]]]], late: bool = False, digits: str | None = None) -> NamedReading:
        """The question's stock reading: the word reader's scores, each target's similarity (on bge-m3's scale: the
        source's ``scaled``) added on the coordinates its link fills, and the closed heads at their uniform shares. The
        targets are the workbook's and the values the question writes whole (stated_values). digits: the question with
        its numbers in plain digits (words.read_question)."""
        read = read_question(question, catalog, decoder, late, digits)
        floor = read.scores
        scores = dict(floor)
        phrases = question_phrases(question)
        stated = stated_values(catalog, floor, targets)
        asked = self.encode(phrases + [target.text for more in stated.values() for target in more])[:len(phrases)]
        for table in catalog.tables:
            held = targets.get(table.id)
            if held is None or not table.lines or not held[0]:
                continue
            table_targets, filled = held
            if table.id in stated:
                table_targets, filled = table_targets + stated[table.id], filled + [target.coordinates() for target in stated[table.id]]
            texts = target_texts(table, table_targets)
            similarity = self.source.scaled((asked @ self.encode(texts).T).max(axis=0))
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
        reading = Reading(scores, question, read.digits)
        return NamedReading(QuestionRead(question, closed), reading, table_reach(reading))


def vector_source():
    """The deployment's vector source (engine/config.py VECTORS): GeminiVectors, or bge-m3 loaded onto the device every
    serving model loads onto (engine/config.py serving_device: DEVICE=cuda puts it on the GPU; its vectors come back to
    the host, where the cache and every caller hold them)."""
    if config.VECTORS == STOCK_BACKBONE:
        from engine.named.backbone import load_backbone
        return BackboneVectors(load_backbone(STOCK_BACKBONE).to(config.serving_device()))
    if config.VECTORS != "gemini-embedding-2":
        raise ValueError(f"VECTORS must be gemini-embedding-2 or {STOCK_BACKBONE}, not {config.VECTORS!r}")
    return GeminiVectors()


def vector_name() -> str:
    """The name of the deployment's vector source, as the word vectors it reads name theirs (kb_words/words.json
    ``vectors``) and the stored vectors of a sheet are versioned by (engine/prepared.py vectors_version)."""
    return STOCK_BACKBONE if config.VECTORS == STOCK_BACKBONE else f"{config.VECTORS}/{config.VECTORS_DIMENSIONS}"


def vector_identity() -> str:
    """The deployment's vector source as every held vector is keyed by (engine/prepared.py vectors_version, a request's
    input_words): vector_name, and for an outside source how a text is sent to it (engine/llm.py embed_identity). A
    vector held under another identity is encoded again; one held under the same model and width but another task or
    cut was served as this source's."""
    name = vector_name()
    if config.VECTORS == STOCK_BACKBONE:
        return name
    from engine import llm
    return f"{name}|{llm.embed_identity()}"


def stock_reader() -> StockReader:
    """The process's one stock reader, on the deployment's vector source (vector_source), made on first use (a model
    build touches process-wide torch state: one at a time)."""
    global _READER
    with _READER_LOCK:
        if _READER is None:
            _READER = StockReader(vector_source())
        return _READER


__all__ = ["STOCK_BACKBONE", "STOCK_SCALE", "BackboneVectors", "GeminiVectors", "StockReader", "question_phrases", "read_scale", "stock_reader",
           "target_texts", "vector_identity", "vector_name",
           "vector_source", "workbook_targets", "workbook_texts"]
