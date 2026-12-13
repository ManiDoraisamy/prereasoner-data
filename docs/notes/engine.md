# engine/ — module map and serving contract

> Supplementary maintainer map. The current request and service boundaries are canonical in
> [../ARCHITECTURE.md](../ARCHITECTURE.md), configuration defaults in
> [../../.env.example](../../.env.example), and validation commands in
> [../TESTING.md](../TESTING.md). Update this note when module history changes, but do not use it
> to override those contracts.

The engine is ONE server, ONE package (`engine/`), run as `python -m engine.server`. It exposes
`POST /api/reason`, `POST /api/knowledge`, `POST /api/dimension`, `POST /api/converse`, and
`GET /healthz` (see docs/ARCHITECTURE.md for the full design). This note is the maintainer's map of
the modules, the env-var contract, and the data files the serving path opens.

## Module map (what each file does)

| module | classes / responsibility |
|---|---|
| `server.py` | ONE ThreadingHTTPServer. `POST /api/reason`, `POST /api/knowledge` (Firebase auth + RTDB streaming, shared `KnowledgeReasoner`), `POST /api/dimension` (authenticated stateless SQL datatype readout, `dimension.py`), `POST /api/converse` (deterministic answer rendering), `GET /healthz`. Exact-origin CORS, body/rate/row limits. Requests run in parallel; Cloud Run bounds how many an instance serves. |
| `auth.py` | `_verify_principal`, `_bearer` (security-critical). Test bypass via `AUTH_TEST_SUB`. |
| `config.py` | the ONE env-var reader (see contract below). |
| `tables.py` | `TableQuery`; the one own-data selection (`select_query`), canonical `table_name`, `csv_table` / `table_from_rows` and the request table's grid (`table_grid`), SQL quoting and table parsing. `TableQuery.__init__` defers encoder loading (the encoder overlay supplies the model at serve time). |
| `program/` | The Decisions path: `answer.py` (`prepare`, `answer`), `closed.py` (the closed questions and the per-answer decision), `stock.py` (the stock reading, loaded once per process by `stock_reader()`), the program language, decoder, verifier and lowering, and the request's store tables (`store.py`). |
| `knowledge_tables.py` | `KnowledgeTableQuery` (implicit world `word_*` tables, meaning graph, freshness). |
| `pg.py` | `PgQuery`, `_TableQueryPg`; `_pg()` is fully config-driven (host/port/db/user/sslmode/password). |
| `resolve_base.py` | `RoutedQuery` (the States/Elements world-table configs; a column's table is `kb_columns.py`'s typed head, `KnowledgeQuery.route`). |
| `entities.py` | `EntityQuery` (bge embedding NN entity resolution, pgvector `words`, and cell bridges). |
| `encoder_overlay.py` | `EncoderQuery`; `load_encoder` — the single loader for `encoder_meta.pt`/`encoder.pt`/`qwen_lora`. |
| `compose.py` | `ComposeEngine`. |
| `knowledge_query.py` | `KnowledgeQuery`; which knowledgebase table each column joins (`_route_table`, through `kb_columns.py`) and non-geo world joins over pre-synchronized facts. |
| `kb_columns.py` | The typed column head, the knowledgebase's word vectors, each cell's word of a table (`KbColumns.match`) and the Decisions API's choices where meaning leaves one. |
| `knowledge_compose.py` | `ComposedKnowledgeQuery`; also the tone detector (`_human_tone`). |
| `knowledge.py` | `KnowledgeReasoner` (geo NEARBY wrapper; the shared serving entry point for reason/knowledge; present-tagging). |
| `dimension.py` | `DimensionModel`: the SQL datatype readout of `/api/dimension` (each column's SQL type, key, knowledgebase type and row type, each cell's SQL type) over `kb_columns.py`. |
| `encoder.py` | `LiveQwen`; base model id from `BASE_MODEL_ID`. |
| `trace.py` | RTDB streaming. `RTDB_URL` is OPTIONAL — unset ⇒ `emitter()` is a no-op and `ensure_app()` initializes firebase-admin without a databaseURL (auth still works). |
| `fk_edges.py` | `edges()`; `N_EDGE`, `fam_dims_map`. |
| `encoder_model.py` | `RelationalModel` (the relational-content readout; state_dict-loaded). |
| `relations.py` | `relate`, `discover_fks`, `dedup`. |
| `embeddings.py` | `Embedder` (bge-small), `normalize_surface`, `pgvector_literal`. |
| `primitives.py` | pure SQL view builders. |
| `primitive_head.py` | `PrimitiveReader` (head at `DATA_DIR/primitives.npz`; default encoder = `EncoderQuery`). |
| `joins.py` | compose's join assembly: `join_plan` (fact selection + flatten-safe keep-lists). FK discovery delegates to `relations.discover_fks` (one shared detector). |
| `taxonomy.py` | `snake`, `name_like`, and the taxonomy constants (`TAX`/`LEAF_PATH`/`LEAF_QID`/`LEAF_TABLES`) loaded from `taxonomy.csv`. |
| `answer_presentation.py` | Shared deterministic factual answer and recovery text. |
| `reference_generation.py` | Separate explicit reference-fill feature. |
| `conversations.py` | the `chat` schema (conversation identity + ownership; IDOR-safe). |
| `master.py` | Per-user reference persistence, validation, and direct/multi-hop request selection through `relations.discover_fks`. |

Tests live in `tests/` (`test_geo.py`, `test_world.py`, `test_nongeo.py`, `test_world_joins.py`,
`test_route_wired.py`); most need a live seeded PostgreSQL database. See
[../TESTING.md](../TESTING.md).

The engine is a proper package run from the repo root (no `sys.path` hacks).

## Env-var contract (all read in `engine/config.py`)

| var | default | notes |
|---|---|---|
| `HOST` | `0.0.0.0` | HTTP bind address |
| `PORT` | `8080` | HTTP port |
| `KB_PG_HOST` | `localhost` | Postgres host, or a unix-socket dir path (Cloud Run) |
| `KB_PG_PORT` | `5432` | |
| `KB_PG_DB` | `world` | |
| `KB_PG_USER` | `postgres` | |
| `KB_PG_PASSWORD` | *(none)* | REQUIRED at connect time; clear RuntimeError if missing |
| `KB_PG_SSLMODE` | `prefer` | `prefer` works with both local docker Postgres and Cloud SQL. Set `require` in production. |
| `RTDB_URL` | *(unset)* | OPTIONAL. Unset ⇒ trace streaming cleanly no-ops (frontend falls back to full-JSON responses). |
| `AUTH_TEST_SUB` | *(unset)* | TEST-ONLY auth bypass (also names the per-request test schema). |
| `PREREASONER_DATA_DIR` | `engine/data` (package-relative) | where the model weights + data files live. |
| `DEVICE` | `cpu` | torch device for the encoders (`cuda` honored only if available). |
| `BASE_MODEL_ID` | `Qwen/Qwen2.5-0.5B` | the Qwen base the LoRA adapter attaches to; matches the training/ package. |
| `GOOGLE_CLOUD_PROJECT` | *(unset)* | REQUIRED (Gemini is always on; there is no switch). The Vertex AI project for Gemini (ADC credentials, no key): `/api/master/generate`. Factual presentation does not need Gemini. |
| `GEMINI_MODEL` / `GEMINI_LOCATION` | `gemini-3.8-flash` / `global` | the Vertex AI model and location. |
| `GOOGLE_API_KEY` | *(unset)* | REQUIRED. The Gemini Developer API key for the own-data closed choices (`engine/llm.py:decide`, the Decisions API); a deployment reads it from Secret Manager. Never logged. |
| `DECISIONS_MODEL` | `gemini-decision-2-eap` | the Decisions API model. The mark formula (`engine/data/mark.json`) is fitted on its probabilities, and the engine starts on no other. |
| `GEO_TEST_SUB` | `geotest` | tests only. |

## Data files (engine/data — see its README for the full table)

The serving path opens: `qwen_lora/` (PEFT adapter for the Qwen base), `encoder.pt`
(the relational-content readout state_dict) + `encoder_meta.pt` (`{"alloc", "cfg"}`),
`taxonomy.csv`, `anchor_assignment.npz`, `primitives.npz`, and the
`word_*.json` world-table metadata. The own-data path's stock bge-m3 loads from `NAMED_BACKBONE_DIR/bge-m3` or the
hub cache at its pinned revision (`engine/named/backbone.py`), which the image bakes. `alloc.json`, `families.json`, and `props_thr.json` are training
outputs kept beside the bundle; no `engine/` module reads them (see engine/data/README.md). The `*.pt`, `*.npz`, and `qwen_lora/` weights are gitignored (a fresh clone
has none) — the entrypoint gate reports missing weights at startup (see
`infra/README.md`).

## Model-loading format

`encoder_meta.pt` = `{"alloc": dict, "cfg": dict}` (tensors and primitive containers, loaded with
`weights_only=True`); `encoder.pt` = a bare `state_dict` (172 tensors, `proj.*` +
`blocks.*`) loaded into `RelationalModel(**cfg)`. `qwen_lora/` is a standard PEFT
adapter (`base_model_name_or_path: Qwen/Qwen2.5-0.5B`). The `.pt` files carry no
class references (only dicts / state_dicts), so they load independent of module
layout.

## Serving contract notes

1. `TableQuery.__init__` defers encoder loading; the encoder overlay supplies the
   model at serve time. A clear RuntimeError fires if `TableQuery` is used standalone
   without the overlay.
2. `EncoderQuery()` standalone loads the shipped unified model
   (`encoder_meta.pt`/`encoder.pt`). The serving paths (`KnowledgeQuery`,
   `DimensionModel`) use the same loads.
3. `_pg()` sslmode is `prefer` by default; set `KB_PG_SSLMODE=require` for Cloud SQL
   public-IP deployments.
4. RTDB streaming is a no-op unless `RTDB_URL` is set.
5. Server host default is `0.0.0.0:8080` (container-friendly).
6. `/api/reason` and `/api/knowledge` share ONE `KnowledgeReasoner`; `/api/dimension` reads no encoder
   of its own (the typed column head on the process's stock bge-m3). Questions run in parallel on it: what describes one request (its conversation
   schema, connections, question text, typing evidence, trace stream) is request-local
   (`engine/request_state.py`, `engine/trace.py:request_stream`), and the shared tokenizer and
   encode cache take short locks.
7. `Router._load` device comes from `DEVICE` (default cpu).

## Open risks / follow-ups

- **Live-path verification:** the world/reason/dimension paths need Postgres + the
  full dependency set (peft, firebase-admin, spacy) — run `tests/` against the
  docker-compose DB after `pip install -r requirements.txt` and a `db/sync` run.
- **The training router:** `training/lib/router.py` is the router the calibration tools read the 71-dimension
  readout through; serving routes no column with it (engine/kb_columns.py decides joins).
- `knowledgebase."types"`, `public.settlement`,
  the qid-keyed Wikidata tables, etc. must exist in the DB the engine points at — the
  db/ pipeline owns that schema; drift between db/sync and engine SQL is the main
  integration risk.
- `resolve_base.RoutedQuery.__init__` re-globs the same `word_*.json` dir as
  `knowledge_tables.load_word_tables` (harmless idempotent re-registration; worth
  simplifying someday).
- The engine initializes firebase-admin via ADC for token verification even when
  `RTDB_URL` is unset; serving `/api/reason`/`/api/knowledge` therefore needs Google
  credentials unless `AUTH_TEST_SUB` is set.
- `tests/test_nongeo.py` and `tests/test_world_joins.py` read the seeded projections through the
  serving role. Source synchronization is a separate offline job; request tests do not call WDQS.

## Behavior note: clarify never surfaces a raw QID

- `knowledge_query._clarify` never surfaces a raw Wikidata QID as the proposed entity
  in the human-facing rephrase (the "cities in Q734" bug). Some live
  `knowledgebase."words"` rows carry a bare QID as `canonical`; the rephrase drops the
  entity instead (the degenerate-query fallback applies). The words-table data gap
  itself is a db/sync concern (see docs/notes/db.md).

## Conversational layer

The engine side of factual answer presentation. Full design in docs/ARCHITECTURE.md §10; this note
records the engine surface for maintainers.

- **`engine/answer_presentation.py`**: the shared deterministic renderer for engine and orchestrator
  answers. Structured values, nulls, currency and percentage evidence determine factual text;
  clarification and retry messages come from the engine envelope. No computed results are sent to Gemini.
- **`engine/server.py`**: `POST /api/converse` (`_post_converse`) — Firebase-auth'd like the reason
  routes; uses the shared deterministic renderer, which calls no model.
- **`engine/reference_generation.py`**: the explicit reference-fill feature, the engine's Vertex AI
  Gemini path. It uses the single `engine/llm.py` client. Own-data questions use the same client's
  `decide` (the Decisions API: probabilities over the engine's built options); how the question was
  read is the response's `read_as`, shown as the turn's "read as" line.
- **`engine/knowledge.py`** (`KnowledgeReasoner.serve`): `_tag_present` (apply the `present` flag when a real
  answer is human-toned), applied across both the geo and composed paths. `KnowledgeReasoner` also lives here.
  No gate stands before the reader (the coverage pre-gate, an English word list, was removed on 2026-11-28).
- **`engine/knowledge_compose.py`**: the schema-aware tone detector `_human_tone` (fails CLOSED) and its
  `_schema_tokens` (a cue word that names a column is data, not tone). Lexicons: `_HUMAN_CUE`, `_HUMAN_RE`.
- **`engine/trace.py`** (`stream_final`): streams `present` alongside the existing terminal nodes.
- **`engine/config.py`**: `GOOGLE_CLOUD_PROJECT` (Vertex AI: reference generation) and `GOOGLE_API_KEY`
  (the Decisions API: own-data closed choices) configure the always-on Gemini; there is no switch.
  `/api/converse` renders facts locally.
