# training/ — package map

> Supplementary maintainer map. The current model tracks, artifact promotion contract, and
> reproducibility limits are canonical in [../TRAINING.md](../TRAINING.md),
> [../MODEL_CARD.md](../MODEL_CARD.md), and [../DATA_CARD.md](../DATA_CARD.md).

`training/` fits the artifacts the engine serves that are ours: the typed column head and the knowledgebase's
word vectors, the key head, the mark formula and the sheet compiler's line model. Each has one promotion owner,
the only writer of its files in `engine/data/`. Candidates go to the package's gitignored
`data/experiments/<experiment-id>/`. Connection params are env-driven (`KB_PG_HOST` default `localhost`, plus
`_PORT`/`_DB`/`_USER`/`_SSLMODE`; `lib/pg.py` documents the full contract).

## Package map

| package | responsibility |
|---|---|
| `kb_tables/` | The typed column head, the knowledgebase's word vectors and their floors; `promote.py` is the one writer of `engine/data/kb_table_head.{npz,json}` and `engine/data/kb_words/`. |
| `keys/` | The key head between a request's tables: features, fit, served measurement; `promote.py` is the one writer of `engine/data/key_head.json`. |
| `marks/` | The mark formula: its fit on the dev references' answers; `promote.py` is the one writer of `engine/data/mark.json`. |
| `sheet/` | The sheet compiler's line model; `promote.py` is the one writer of `engine/data/sheet_line_model.json`. |
| `factory/` | The training-data factory (offline; see its README). |
| `readers/` | The experiments folder and the one GPU lease loop (`lease.py`); the readers' pipeline went with the readers. |
| `tools/` | `runpod_api.py` (the bounded RunPod lease) and `install_dependencies.py`. |
| `lib/pg.py` | Postgres connection helper, fully env-driven. |
| `archive.py`, `archive.json` | The archive of what git cannot hold, pinned by sha256 (`fetch`, `pack`). |
| `corpus/`, `taxonomy/` | What remains of the gen20 taxonomy discovery (see below). |

### `corpus/` and `taxonomy/`

`corpus/discover_csv_types.py` ranks the entity types a CSV corpus holds (corpus path from env `CSV_CORPUS_DIR`)
as a work-list of candidate knowledgebase tables. `corpus/split_for_rename.py` and
`taxonomy/{organize,reconcile,rollup}_taxonomy.py` (audit: `taxonomy/coverage_list.py`) built the Wikidata P279
taxonomy committed as `db/sync/data/taxonomy.csv` (read by `db/sync/sync_types.py`, `build_wikipedia.py` and
`mirror_schema.py`) and `engine/data/taxonomy.csv`. Their input, the column clusters (`clusters.json`,
`columns.csv`) that `corpus/cluster_columns.py` and `corpus/cluster_coherence.py` made with a retrieval embedder,
went with that embedder on 2026-12-13, as did the encoder's training corpus built from the taxonomy
(`build_review`, `build_corpus`, `build_from_entity`, `fetch_type_instances`, `build_alloc`, `validate_data`); the
chain does not run from this repository.

## Other notes

- **No embedded HF tokens anywhere**; HF auth is env/.env based (`tools/runpod_api.py` reads `HF_TOKEN` from the
  repo-root `.env` and injects it into the pod env).
- Connection params are env-driven everywhere (no hardcoded host/IP): `KB_PG_HOST` defaults to `localhost`,
  with dbname/user/port/sslmode also from env (`lib/pg.py` documents the full contract).
- The pod driver's default GPU priority list starts with the RTX 4090, A5000 and L4 (`RUNPOD_GPUS` overrides it)
  and its image is `RUNPOD_IMAGE` or the pinned RunPod PyTorch image in `tools/runpod_api.py`.
