"""The vector of every distinct surface of knowledgebase."words" (an export of it, words.jsonl.gz) from the deployment's
vector source (engine/config.py VECTORS), computed as serving computes a cell's (engine/program/stock.py): Gemini
Embedding 2 through engine/llm.py ``embed`` (each text read once into the evaluation's VectorStore, so a stopped run
goes on where it stopped), or the served bge-m3 backbone (32 tokens, mean-pooled, unit length, single precision);
stored as int8 with one float32 scale a row (a unit vector's largest component / 127). words.json names the source
(``vectors``), and the engine reads the words of its own source only (engine/kb_columns.py).

``encode`` (gemini-embedding-2: anywhere; bge-m3: a GPU pod, else the CPU): one part, the place tables' surfaces (city, country, state, continent, element) or every other
type's: PART.npz (q, int8 rows; scale) and PART_words.json (surfaces in order, each one's types).
``assemble``: the parts as engine/kb_columns.py reads them, a block of rows a table (a surface of two tables is a row of
each): kb_words/vectors.npy (int8), kb_words/scale.npy (float32) and kb_words/words.json (each table's [start, end)
rows, the surfaces in row order (every surface the parts encoded; an export taken later may hold words a sync added
since, which are counted and reach a cell by meaning at the next encoding), each row's canonical name in its table (the first by name where the surface names two
entities), each row's stored keys (``norm``: the key its knowledgebase rows are read by, space-separated where the
surface's rows hold two), the words export's hash, the vector source (``vectors``), the types a column is named as
(``types``: table_types) and the order between them (``under``: a type -> the types under it, the knowledgebase's own,
written beside the words by training/kb_tables/export.py; ``type_order``)).

``grow``: both parts of a later export from the promoted vectors, encoding only the surfaces they lack.

usage: python -m training.kb_tables.vectors encode WORDS.jsonl.gz OUT_DIR places|others
       python -m training.kb_tables.vectors grow PRIOR_KB_WORDS_DIR WORDS.jsonl.gz OUT_DIR
       python -m training.kb_tables.vectors assemble WORDS.jsonl.gz PARTS_DIR... OUT_DIR"""
from __future__ import annotations

import gzip
import hashlib
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

PLACES = {"city", "country", "state", "continent", "element"}
PARTS = ("places", "others")
TOKENS = 32
CHUNK = 5_000             # surfaces read from the embedding endpoint between two progress lines


def vector_source() -> str:
    """The source the vectors are built on, as words.json names it and the engine checks it (engine/kb_columns.py)."""
    from engine import config
    return config.VECTORS if config.VECTORS == "bge-m3" else f"{config.VECTORS}/{config.VECTORS_DIMENSIONS}"


def table_types() -> dict[str, str]:
    """Each type a column can be named as, with the knowledgebase table of its words: the installed typed head's types
    that have a table (engine/data/kb_table_head.json ``tables``), else the installed words' (kb_words/words.json
    ``types``), which a bundle without a head asks the Decisions API to choose among (engine/kb_columns.py
    decide_types)."""
    from engine.config import DATA_DIR
    head = Path(DATA_DIR) / "kb_table_head.json"
    if head.is_file():
        return dict(json.loads(head.read_text(encoding="utf-8"))["tables"])
    return dict(json.loads((Path(DATA_DIR) / "kb_words" / "words.json").read_text(encoding="utf-8")).get("types", {}))


def type_order(words_path: Path, types: dict[str, str]) -> dict[str, list[str]]:
    """The order between the types a column is named as (``types``): each type -> the types under it, as the export
    read it off the knowledgebase (training/kb_tables/export.py ``order_path``, ``type_order``), kept among ``types``
    alone. A bundle without a head lists a column the tables of the types under the type the Decisions API names
    (engine/kb_columns.py ``KbColumns.listed``). An export with no order beside it is refused: its bundle would list a
    column its named type's table alone, as bundles did before 2026-12-22."""
    from training.kb_tables.export import order_path
    held = order_path(words_path)
    if not held.is_file():
        raise SystemExit(f"{held} is missing: the export writes the knowledgebase's type order beside the words "
                         "(python -m training.kb_tables.export)")
    under = json.loads(held.read_text(encoding="utf-8"))["under"]
    return {kind: lower for kind in sorted(types) for lower in ([u for u in under.get(kind, ()) if u in types],) if lower}


def surface_types(words_path: Path) -> dict[str, set[str]]:
    """Every distinct surface of the export and the types of its rows."""
    types = defaultdict(set)
    for word in map(json.loads, gzip.open(words_path, "rt", encoding="utf-8")):
        if word["surface"]:
            types[word["surface"]].add(word["type"])
    return types


def part_surfaces(types: dict[str, set[str]], part: str) -> list[str]:
    chosen = (lambda kinds: bool(kinds & PLACES)) if part == "places" else (lambda kinds: not (kinds & PLACES))
    return sorted(surface for surface, kinds in types.items() if chosen(kinds))


def _gemini(surfaces: list[str]) -> np.ndarray:
    """Unit float32 rows of ``surfaces`` from Gemini Embedding 2 (engine/llm.py ``embed``), read through the
    evaluation's VectorStore, CHUNK texts at a time with the progress printed."""
    from engine import llm
    from regress.eval_sets import VectorStore
    VectorStore().install()
    rows, start = [], time.time()
    for at in range(0, len(surfaces), CHUNK):
        rows.append(llm.embed(surfaces[at:at + CHUNK]))
        done = min(at + CHUNK, len(surfaces))
        print(f"  {done}/{len(surfaces)} in {time.time() - start:.0f} s", flush=True)
    return np.concatenate(rows) if rows else np.zeros((0, 0), dtype=np.float32)


def _encoded(surfaces: list[str], backbone=None):
    """(int8 rows, float32 scales, the matrix, the backbone) of ``surfaces`` from the deployment's source: Gemini
    Embedding 2, or bge-m3 on CUDA when present, else the CPU, as serving computes a cell's (single precision, unit
    length)."""
    from engine import config
    if config.VECTORS != "bge-m3":
        matrix = _gemini(surfaces) if surfaces else np.zeros((0, config.VECTORS_DIMENSIONS), dtype=np.float32)
        scale = np.abs(matrix).max(axis=1) / 127.0 if len(matrix) else np.zeros(0, dtype=np.float32)
        q = np.round(matrix / scale[:, None]).astype(np.int8) if len(matrix) else np.zeros(matrix.shape, dtype=np.int8)
        return q, scale.astype(np.float32), matrix, None
    import torch

    from engine.named.backbone import load_backbone
    if backbone is None:
        backbone = load_backbone("bge-m3").to("cuda" if torch.cuda.is_available() else "cpu")
    rows = []
    with torch.inference_mode():
        for at in range(0, len(surfaces), 16384):
            chunk = surfaces[at:at + 16384]
            distinct, vectors = backbone.encode_texts(chunk, max_tokens=TOKENS, batch=512)
            vectors = torch.nn.functional.normalize(vectors.float(), dim=-1).cpu().numpy()
            index = {text: i for i, text in enumerate(distinct)}
            rows.append(np.stack([vectors[index[text]] for text in chunk]))
    matrix = np.concatenate(rows).astype(np.float32) if rows else np.zeros((0, 1024), dtype=np.float32)
    scale = np.abs(matrix).max(axis=1) / 127.0 if len(matrix) else np.zeros(0, dtype=np.float32)
    q = np.round(matrix / scale[:, None]).astype(np.int8) if len(matrix) else np.zeros((0, 1024), dtype=np.int8)
    return q, scale.astype(np.float32), matrix, backbone


def encode(words_path: Path, out: Path, part: str) -> None:
    out.mkdir(parents=True, exist_ok=True)
    types = surface_types(words_path)
    surfaces = part_surfaces(types, part)
    start = time.time()
    q, scale, matrix, _backbone = _encoded(surfaces)
    error = float(np.abs((q.astype(np.float32) * scale[:, None] * matrix).sum(axis=1) - 1.0).max())
    np.savez(out / f"{part}.npz", q=q, scale=scale.astype(np.float32))
    (out / f"{part}_words.json").write_text(json.dumps({"surfaces": surfaces, "types": [sorted(types[s]) for s in surfaces]},
                                                       ensure_ascii=False), encoding="utf-8")
    print(f"{part}: {len(surfaces)} surfaces in {time.time() - start:.0f} s; int8 cosine error at most {error:.5f}", flush=True)


def grow(prior: Path, words_path: Path, out: Path) -> None:
    """Both parts for a later export of knowledgebase."words", from the promoted word vectors ``prior`` (a kb_words
    folder): each surface's row as promoted where it holds one, and the surfaces a sync added since encoded here
    (``_encoded``), so a word the knowledgebase gains reaches a cell by meaning without the whole export encoded again.
    The parts ``assemble`` reads, at out/PART.npz and out/PART_words.json."""
    out.mkdir(parents=True, exist_ok=True)
    held = json.loads((prior / "words.json").read_text(encoding="utf-8"))
    vectors = np.load(prior / "vectors.npy", allow_pickle=False)
    scales = np.load(prior / "scale.npy", allow_pickle=False).astype(np.float32)
    row_of = {}
    for start_end in held["tables"].values():
        for row in range(start_end[0], start_end[1]):
            row_of.setdefault(held["surfaces"][row], row)
    types = surface_types(words_path)
    backbone = None
    for part in PARTS:
        surfaces = part_surfaces(types, part)
        missing = [surface for surface in surfaces if surface not in row_of]
        start = time.time()
        q_new, scale_new, _matrix, backbone = _encoded(missing, backbone) if missing else (None, None, None, backbone)
        added = {surface: k for k, surface in enumerate(missing)}
        q = np.stack([vectors[row_of[s]] if s in row_of else q_new[added[s]] for s in surfaces]) if surfaces else vectors[:0]
        scale = np.array([scales[row_of[s]] if s in row_of else scale_new[added[s]] for s in surfaces], dtype=np.float32)
        np.savez(out / f"{part}.npz", q=q, scale=scale)
        (out / f"{part}_words.json").write_text(json.dumps({"surfaces": surfaces, "types": [sorted(types[s]) for s in surfaces]},
                                                           ensure_ascii=False), encoding="utf-8")
        print(f"{part}: {len(surfaces)} surfaces, {len(missing)} encoded in {time.time() - start:.0f} s", flush=True)


def assemble(words_path: Path, part_dirs: list[Path], out: Path) -> None:
    """The parts in engine/data's layout, at out/kb_words/."""
    target = out / "kb_words"
    target.mkdir(parents=True, exist_ok=True)
    loaded = []
    for part in PARTS:
        folder = next(d for d in part_dirs if (d / f"{part}.npz").is_file())
        words = json.loads((folder / f"{part}_words.json").read_text(encoding="utf-8"))
        vectors = np.load(folder / f"{part}.npz", allow_pickle=False)
        loaded.append((words, vectors["q"], vectors["scale"].astype(np.float32)))
    expected = surface_types(words_path)
    canonical, norms = {}, defaultdict(set)
    for word in map(json.loads, gzip.open(words_path, "rt", encoding="utf-8")):
        if word["surface"] and word.get("canonical"):
            key = (word["type"], word["surface"])
            canonical[key] = min(canonical.get(key, word["canonical"]), word["canonical"])
        if word["surface"] and word.get("norm"):
            norms[(word["type"], word["surface"])].add(word["norm"])
    seen = {s for words, _q, _s in loaded for s in words["surfaces"]}
    if not seen <= set(expected):
        raise SystemExit("the parts hold surfaces the export does not: they were encoded from another knowledgebase")
    unencoded = len(set(expected) - seen)              # words a later sync added: reached by meaning at the next build
    by_table = defaultdict(list)
    for index, (words, _q, _scale) in enumerate(loaded):
        for at, kinds in enumerate(words["types"]):
            for kind in kinds:
                by_table[kind].append((index, at))
    width = loaded[0][1].shape[1]
    total = sum(len(rows) for rows in by_table.values())
    q = np.empty((total, width), dtype=np.int8)
    scale = np.empty(total, dtype=np.float32)
    surfaces, canonicals, keys, tables, row = [], [], [], {}, 0
    for kind in sorted(by_table):
        start = row
        for index, at in by_table[kind]:
            words, part_q, part_scale = loaded[index]
            q[row], scale[row] = part_q[at], part_scale[at]
            surfaces.append(words["surfaces"][at])
            canonicals.append(canonical.get((kind, words["surfaces"][at]), words["surfaces"][at]))
            keys.append(" ".join(sorted(norms.get((kind, words["surfaces"][at]), ()))))
            row += 1
        tables[kind] = [start, row]
    np.save(target / "vectors.npy", q)
    np.save(target / "scale.npy", scale)
    export = hashlib.sha256(words_path.read_bytes()).hexdigest()
    types = {kind: table for kind, table in table_types().items() if table in tables}
    (target / "words.json").write_text(json.dumps({"tables": tables, "surfaces": surfaces, "canonicals": canonicals, "norms": keys,
                                                   "words_export_sha256": export, "unencoded_surfaces": unencoded,
                                                   "vectors": vector_source(), "tokens": TOKENS, "types": types,
                                                   "under": type_order(words_path, types)},
                                                  ensure_ascii=False),
                                       encoding="utf-8")
    print(f"{total} rows over {len(tables)} tables ({len(seen)} distinct surfaces; {unencoded} of the export's not yet "
          f"encoded) at {target}", flush=True)


def main(argv: list[str]) -> int:
    if argv[0] == "encode":
        encode(Path(argv[1]), Path(argv[2]), argv[3])
    elif argv[0] == "assemble":
        assemble(Path(argv[1]), [Path(a) for a in argv[2:-1]], Path(argv[-1]))
    elif argv[0] == "grow":
        grow(Path(argv[1]), Path(argv[2]), Path(argv[3]))
    else:
        raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
