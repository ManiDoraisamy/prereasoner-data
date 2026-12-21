# engine/data — runtime model + typing artifacts

Everything the serving engine opens at runtime lives here (override the location with
`PREREASONER_DATA_DIR`). Large binaries are **gitignored** (the repo `.gitignore` excludes `*.pt`, `*.db`,
`*.npz` and `*.previous`, and keeps the retired `qwen_lora/`, `*.gguf` and `sql_proposer/` out of git) and
must be fetched/produced separately; the small CSV/JSON artifacts are committed.

## Provision the runtime bundle

```
python -m engine.fetch_weights
```

This downloads the three files of [weights_manifest.json](weights_manifest.json)'s `files` map
(`kb_words/words.json`, `scale.npy` and `vectors.npy`, about 470 MB) from the public
[weight repository](https://huggingface.co/prereasoner/prereasoner-weights) at the revision the
manifest pins, checks each against its SHA-256 and installs them only when every file matches.
No account or token is needed. The [offline example](../../README.md#start-here) and the hermetic
suites run without these files.

The download needs the `huggingface_hub` package. The Linux service lock
(`deploy/gcp/requirements.lock.txt`, which CI and the deployment install) includes it; in a Windows
test environment run `python -m pip install huggingface_hub` first. A bundle already in place is
verified without the package, so the same command checks a copy you placed by hand. The repository and revision must match the manifest even when supplied as overrides.
Set `HF_TOKEN` only for a private bundle.

Only authorized maintainers publish through `training.kb_tables.promote`. The `--publish`
step uploads changed files and prints a revision. The separate `--revision` step verifies
that revision and updates the manifest. The default Gemini bundle has no typed head.
For training instructions see [the training guide](../../docs/TRAINING.md).

| File | Size | Purpose | In git? |
|---|---|---|---|
| `word_exchange_rate.json` | 1 KB | World word-table metadata for the ECB `exchange_rate` table; loaded with the other `word_*.json` files by `engine.knowledge_tables`. | yes |
| `weights_manifest.json` | 1 KB | Pinned weight-repository revision and immutable hashes for the complete runtime bundle (one bundle a checkout: Gemini Embedding 2's, Option 1, holds `kb_words/` and `stock_scale.json` and no model of ours; bge-m3's, Option 2, adds the typed column head and the key head), and in bge-m3's under `base_models` the hashes of the stock bge-m3 files the image bakes from the hub (the Decisions path's stock reading, `engine/program/stock.py`; its hub id and revision are `engine/named/backbone.py`'s). | yes |
| `word_city.json` | 5 KB | World word-table metadata (key/concepts/filter attrs/links) the request's links and column routes read, loaded by the `word_*.json` glob in `engine.knowledge_tables`. | yes |
| `word_country.json` | 4 KB | ditto | yes |
| `word_state.json` | 1 KB | ditto | yes |
| `word_element.json` | 0.5 KB | ditto | yes |
| `sheet_line_model.json` | 6 KB | The sheet compiler's header decision, one step function per named line coordinate (`engine.sheet.line_model`). Hash-pinned under `committed_artifacts`; installed only by `training/sheet/promote.py`. | yes |
| `kb_table_head.npz` | 97 KB | bge-m3's bundle only. The typed column head: one sigmoid per user-defined type of the knowledgebase (54), on bge-m3 (`engine.kb_columns`), loaded with `np.load(..., allow_pickle=False)`. Installed only by `training/kb_tables/promote.py`. | no (gitignored, `*.npz`; fetched) |
| `kb_table_head.json` | 2 KB | bge-m3's bundle only. The head's types, thresholds, order between types, each type's table and training provenance. Hash-pinned under `committed_artifacts`. | yes |
| `stock_scale.json` | 4 KB | The vector source's similarity scale: a quantile map of its stock-reading similarities onto bge-m3's, on which the decoder's cuts and the key layer's meaning floors were set (`engine.program.stock`). Installed only by `training/vectors/scale.py`. | yes |
| `kb_words/` | 430-586 MB | Every distinct surface of `knowledgebase."words"` a table: `vectors.npy` (the bundle's vector source, `words.json` `vectors`: Gemini Embedding 2 at 768 dimensions or bge-m3; int8), `scale.npy` (a row's scale), `words.json` (each table's rows, surfaces, canonical names and calibrated floor), read by `engine.kb_columns`. Installed only by `training/kb_tables/promote.py`. | no (gitignored; fetched) |
| `sql_proposer/` | — | Retired 0.5B LoRA "d2" SQL adapter. It may still exist in old local copies (and in the weight repository's history before 2026-10-02), but it is not in `weights_manifest.json`, `engine.fetch_weights` does not download it, and no code reads it. | no (gitignored) |

Notes:

- Filter/entity data (`knowledgebase."words"`, Wikidata-backed world tables, and `public.settlement`) lives in PostgreSQL, populated
  by the `db/sync` pipeline — not in this directory.
- Training corpora, embedding caches and intermediate build artifacts intentionally do not ship (see
  docs/notes/engine.md for the dropped-files list).
- A `xiyan_sql_proposer.gguf` (4.68 GB) from the retired SQL selection may remain in an old local copy
  of this directory, since it was gitignored. Nothing reads it; it can be deleted.
