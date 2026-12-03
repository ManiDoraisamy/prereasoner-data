# engine/data — runtime model + typing artifacts

Everything the serving engine opens at runtime lives here (override the location with
`PREREASONER_DATA_DIR`). Large binaries are **gitignored** (the repo `.gitignore` excludes `*.pt`, `*.db`,
`*.npz`, `*.previous` and `qwen_lora/`, and keeps the retired `*.gguf` and `sql_proposer/` out of git) and
must be fetched/produced separately; the small CSV/JSON artifacts are committed.

**Provision the encoder weights on a fresh clone:**
```
python -m engine.fetch_weights
```
This downloads every file of `weights_manifest.json`'s `files` map (`encoder.pt`, `encoder_meta.pt`,
`qwen_lora/`, `anchor_assignment.npz`, `primitives.npz`, `kb_table_head.npz` and `kb_words/`) into this
directory (see `engine/fetch_weights.py`). That is the whole runtime bundle: the engine loads no SQL model.
`weights_manifest.json` pins the source revision and SHA-256 of every runtime weight; both existing and downloaded bundles
must validate completely before use. The default source repo is the public
**[`prereasoner/prereasoner-weights`](https://huggingface.co/prereasoner/prereasoner-weights)**;
no account or token is required. Override it with `PREREASONER_WEIGHTS_REPO`; set `HF_TOKEN` only when
the replacement repository requires authentication. After retraining, first run
`python -m training.props.promote --local-only` and complete local gates. Upload exactly the paths
from `weights_manifest.json`'s `files` map (not a separate glob list), then run
`python -m training.props.promote --revision <immutable-hf-commit>` and commit the updated manifest.
A local-only manifest intentionally refuses fresh-clone download. To retrain from scratch, see
`docs/TRAINING.md`.

| File | Size | Purpose | In git? |
|---|---|---|---|
| `qwen_lora/` | ~17 MB | LoRA adapter for the Qwen2.5-0.5B unified encoder (the trained metric space). Loaded by `engine.encoder_overlay`. | no (gitignored) |
| `encoder.pt` | ~72 MB | State_dict of the trained relational readout (`engine.encoder_model.RelationalModel`). Plain `state_dict` — no pickled classes. | no (gitignored) |
| `encoder_meta.pt` | 8 KB | `{"alloc": …, "cfg": …}` — the dim allocation (names/families/ids) + the RelationalModel constructor config. Contains tensors and primitive containers only; loaded with `torch.load(..., weights_only=True)`. | no (gitignored, `*.pt`) |
| `alloc.json` | 10 KB | 83 Schema.org property names: the encoder's 71 trained `taxonomy` dims (`encoder_meta.pt["alloc"]`, whose 9 structural and 10 intent dims it omits) and 12 additions (`training/props/basis_additions_20261112.json`), kept as the encoder's training provenance until a retrain. No `engine/` code reads this file, and no served code reads the `taxonomy` family. | yes |
| `anchor_assignment.npz` | 667 KB | Per-dim Youden-J firing thresholds from the anchor head (`dims`, `thr` arrays). Used by `engine.encoder_overlay.load_encoder`. | no (gitignored, `*.npz`) |
| `families.json` | 6 KB | Wikidata type QID -> Schema.org class map, the encoder's training input, written by `training/props/build_families.py`. No `engine/` module reads it. | yes |
| `props_thr.json` | 2 KB | Calibrated property thresholds for the unified encoder, written by `training/props/calibrate_props.py` and installed by `python -m training.props.promote`. No `engine/` module reads it. | yes |
| `word_exchange_rate.json` | 1 KB | World word-table metadata for the ECB `exchange_rate` table; loaded with the other `word_*.json` files by `engine.knowledge_tables` and `engine.resolve_base`. | yes |
| `taxonomy.csv` | 5 KB | The Wikidata P279 taxonomy (qid, category_1..N root->leaf, status, world_tables). Source of `engine.taxonomy.LEAF_PATH/LEAF_QID/LEAF_TABLES` and the non-geo type map. | yes |
| `primitives.npz` | 72 KB | The learned 10-primitive linear head (`W`, `prims`, `thr`) read by `engine.primitive_head.PrimitiveReader`. | no (gitignored, `*.npz`) |
| `weights_manifest.json` | 1 KB | Pinned weight-repository revision and immutable hashes for the complete runtime bundle, and under `base_models` the hashes of the stock bge-m3 files the image bakes from the hub (the Decisions path's stock reading, `engine/program/stock.py`; its hub id and revision are `engine/named/backbone.py`'s). | yes |
| `word_city.json` | 5 KB | World word-table metadata (key/concepts/filter attrs/links) for the meaning-graph planner, loaded by the `word_*.json` glob in `engine.knowledge_tables` and `engine.resolve_base`. | yes |
| `word_country.json` | 4 KB | ditto | yes |
| `word_state.json` | 1 KB | ditto | yes |
| `word_element.json` | 0.5 KB | ditto | yes |
| `sheet_line_model.json` | 6 KB | The sheet compiler's header decision, one step function per named line coordinate (`engine.sheet.line_model`). Hash-pinned under `committed_artifacts`; installed only by `training/sheet/promote.py`. | yes |
| `kb_table_head.npz` | 97 KB | The typed column head: one sigmoid per user-defined type of the knowledgebase (54), on bge-m3 (`engine.kb_columns`). Installed only by `training/kb_tables/promote.py`. | no (gitignored, `*.npz`; fetched) |
| `kb_table_head.json` | 2 KB | The head's types, thresholds, order between types, each type's table and training provenance. Hash-pinned under `committed_artifacts`. | yes |
| `kb_words/` | 586 MB | Every distinct surface of `knowledgebase."words"` a table: `vectors.npy` (bge-m3, int8), `scale.npy` (a row's scale), `words.json` (each table's rows, surfaces, canonical names and calibrated floor), read by `engine.kb_columns`. Installed only by `training/kb_tables/promote.py`. | no (gitignored; fetched) |
| `sql_proposer/` | — | Retired 0.5B LoRA "d2" SQL adapter. It may still exist in old local copies (and in the weight repository's history before 2026-10-02), but it is not in `weights_manifest.json`, `engine.fetch_weights` does not download it, and no code reads it. | no (gitignored) |

Notes:

- `words.db` (a local SQLite mirror of the world word tables) is the optional SQLite path in
  `engine/knowledge_tables.py` (`WORD_DIR / "words.db"`) but is NOT shipped — the live serving path executes on Postgres
  (`engine.pg`/`engine.entities`) and never opens it. It did not exist in the source deployment either.
- Filter/entity data (`knowledgebase."words"`, Wikidata-backed world tables, and `public.settlement`) lives in PostgreSQL, populated
  by the `db/sync` pipeline — not in this directory.
- Training corpora, embedding caches and intermediate build artifacts intentionally do not ship (see
  docs/notes/engine.md for the dropped-files list).
- A `xiyan_sql_proposer.gguf` (4.68 GB) from the retired SQL selection may remain in an old local copy
  of this directory, since it was gitignored. Nothing reads it; it can be deleted.
