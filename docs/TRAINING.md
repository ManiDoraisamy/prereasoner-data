# Training and model promotion

> **Status (2026-11-22).** The trained own-data readers (`engine/readers`, their weights in `engine/data/readers`, their training in `training/readers`) were replaced by the Decisions path (`engine/program`, `DECISIONS.md` 2026-11-20); they remain in git history before that change, and `training/readers/` keeps only the GPU lease loop. The Decisions path trains no question reader: it reads with stock bge-m3 and the engine's word reader, and Gemini's Decisions API (external) makes its closed choices; an answer most likely wrong is retried by one query Gemini 4 Neon writes (`engine/retry.py`). The current own-data path is in [PROMPT_TO_SQL.md](PROMPT_TO_SQL.md) and [ARCHITECTURE.md](ARCHITECTURE.md#own-data-sql-planner); what this document says of the readers is historical.

This page explains which model code runs today, how its data is built, and how one candidate becomes
the runtime bundle. Historical experiments live in `training/props/pipeline.md`; they are background,
not another serving path.

## What the model learns

Datatypes are standardized on SQL (owner, 2026-12-01/02). A cell's base type is an SQL type read by a parser,
never learned. What is learned is which knowledgebase table (a user-defined type) a column holds, which word of
that table each of its cells is, and which columns are keys between a request's tables. Wikidata and
publisher-owned source releases provide the observations.

The models learn relation and column shapes. Mutable answer facts remain in versioned PostgreSQL
source releases. The models do not invent a join, arithmetic rule, or factual value.

## Runtime Architecture

```text
a column (header + cells)
    |
    +-> each cell's SQL type (parser; no model)
    |
    v
stock bge-m3 -> typed column head -> the column's user-defined type and the knowledgebase table it may join, or none
    v
each cell's nearest word of that table, at the table's calibrated floor (kb_words)
    |
    v
the column's mapping -> typed planner/join/calculation -> SQL execution

pinned Qwen 0.5B + LoRA shared representation -> structural intent signals (composition, world routes)
```

The table proposal and every cell's match are inspectable. A column joins the table the head names only when
half or more of its distinct cells are words of that table (`engine/kb_columns.py`). Typed code owns SQL and
calculation semantics.

## The Model Tracks

### Shared encoder (`training/props/`)

This track produced the Qwen LoRA and relational readout loaded by serving. It supplies structural
intent for composition and the world routes. The own-data path (the Decisions path) does not use it.

Its allocation (`encoder_meta.pt["alloc"]`) retains a historical 90-content-dimension layout: 9
structural, 71 property-named, and 10 intent dimensions. No served code reads the 71 property-named
dimensions; they stay in the checkpoint until a retrain. `engine/data/alloc.json` does not mirror the
allocation: it lists 83 property names (the 71 and 12 additions, their evidence in
`training/props/basis_additions_20261112.json`), the basis of the retired named reader, and no engine module
reads it.

The exact runtime bytes are hash-pinned, but the original encoder training run predates the current
corpus manifest and does not have complete source/split provenance. Treat
`training/props/pipeline.md` as a historical reproduction contract, not proof that the original run
can be independently recreated byte for byte.

### Typed column head, word vectors and key head (`training/kb_tables/`, `training/keys/`)

`training/kb_tables/` builds columns labelled by their items' Wikidata classes, fits the typed column head on stock bge-m3, and
builds the knowledgebase's word vectors and their calibrated floors; `training/kb_tables/promote.py` is the one
writer of `engine/data/kb_table_head.{npz,json}` and `engine/data/kb_words/`. `training/keys/` computes the key
head's features on Spider's and BIRD's training databases in three readings, fits it (its reading of a child header
first, then the trees) and measures it served. A key is true when its database declares it or two judges both call it
real (`training/keys/data/inputs/judge/`, the archive groups `keys-20261203` and `keys-20261204`); its corpora hold real
workbooks too (`training/keys/sheets.py`), of which only a judged pair is a label; `training/keys/audit.py` must pass on the labels a
head was fitted on (no fitted candidate the fit itself holds a key is left labelled none unjudged) before
`training/keys/promote.py`, the one writer of `engine/data/key_head.json`, installs it.

### Own-data readers (`training/readers/`, removed 2026-11-20)

History. Until 2026-11-20 the own-data SQL planner (`engine/tables.py:TableQuery.select_query`) was
read by four learned parts: a stage-1 schema-item model (XLM-R base), stage-2 reading models (XLM-R
large), a re-scorer (XLM-R base), and a logistic choice fitted on held-out calibration databases that
ranked the candidates and refused below its threshold. They classified readings of a question; the
deterministic builder in `engine/readers/readings.py` made each reading a typed AST. `training/readers/`
trained them from Spider, BIRD and Spider-Syn questions whose gold SQL was converted to readings, plus
questions Gemini (`engine/llm.py`) wrote on the training databases: rewordings of training questions
(`rewordings.py`), questions over lookup tables built from them (`lookups.py`), and questions for
queries built in the structures the readers misread (`structures.py`); each kept the gold readings of
its query, and none touched a calibration or test database. `python -m training.readers.promote`
installed a bundle into `engine/data/readers/`. That pipeline is in git history before the change;
[`training/readers/README.md`](../training/readers/README.md) says what remains. The Decisions path
that replaced the readers trains no question reader (see the status note above).

History: earlier designs trained a 0.5B LoRA SQL proposer (`training/proposer/`) and fit a linear
arbiter on its pools (`training/rank/`). Both pipelines were removed with the models they served;
their Spider runs remain in `spider/results/RESULTS.md` as measurements of those designs.

## Build, Train, Promote

Each runtime artifact has one promotion owner, the only writer of its files in `engine/data/`:
`training/props/promote.py` (the encoder: `encoder.pt`, `encoder_meta.pt`, `qwen_lora/`, `props_thr.json`),
`training/kb_tables/promote.py`, `training/keys/promote.py` and `training/sheet/promote.py` (the sheet compiler's
`sheet_line_model.json`). Candidates stay in ignored experiment directories; training never writes runtime files.
Promotion verifies the candidate by hash and updates `weights_manifest.json` atomically. After promoting an
encoder, run `python -m tests.test_world`, `tests.test_geo` and `tests.test_route_wired`
(`training/props/README.md`).

## Compute And GPU Leases

GPU runs lease a pod through `training/tools/runpod_api.py`; `training/readers/lease.py` is the one lease loop
over it that a training package's job builds on (`training/kb_tables/job.sh` is one lease of
`training/kb_tables`).

```powershell
python -m training.tools.runpod_api lease --help
```

The wrapper creates a bounded lease from a digest-pinned image and terminates the pod on success,
failure, timeout, interruption, and process exit. The runner verifies its CUDA-enabled Torch before
installing the rest of the hash-locked training closure. `--keep` is the explicit exceptional
behavior, and a command that succeeded but whose download did not finish keeps its pod until its
provider deadline (exit 5), because the pod holds the only copy. Never use an ad hoc pod-creation
command for repository training.

## Runtime Artifacts

| Artifact | Purpose |
|---|---|
| `engine/data/qwen_lora/` | shared encoder adapter |
| `engine/data/encoder.pt` | relational readout |
| `engine/data/encoder_meta.pt` | readout constructor and allocation metadata |
| `engine/data/kb_table_head.npz`, `kb_table_head.json` | typed column head and its types, thresholds, order and tables (`training/kb_tables`) |
| `engine/data/kb_words/` | the knowledgebase's word vectors and each table's floor (`training/kb_tables`) |
| `engine/data/key_head.json` | the key head between a request's tables (`training/keys`) |
| `engine/data/sheet_line_model.json` | the sheet compiler's header decision (installed only by `training/sheet/promote.py`) |
| `engine/data/weights_manifest.json` | public weight revision and every runtime SHA-256; under `base_models`, the hashes of the stock bge-m3 files the image bakes from the hub (not trained here) |

The public bundle is `prereasoner/prereasoner-weights` at immutable revision
`67b224d882544806d9cfdbe0002da55c64270a4a`. `python -m engine.fetch_weights` downloads and verifies
it without requiring a token. That revision also holds the retired readers' files (`readers/`); the
manifest does not list them and the fetcher does not download them.

## Changing The Model

Do not train directly into `engine/data/`, edit thresholds by hand, or leave multiple active
checkpoints. A model change is complete only when the candidate is promoted atomically, the old
runtime path is removed or explicitly retained for a documented compatibility responsibility, the
model/data cards match the manifest, and serving-faithful regression tests pass.
