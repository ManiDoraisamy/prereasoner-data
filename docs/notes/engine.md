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
| `tables.py` | `TableQuery`; the one own-data selection (`select_query`), canonical `table_name`, `csv_table` / `table_from_rows` and the request table's grid (`table_grid`), SQL quoting and table parsing. `TableQuery` holds no model: its schema is read from the cells. |
| `program/` | The Decisions path: `answer.py` (`prepare`, `answer`), `closed.py` (the closed questions and the per-answer decision), `stock.py` (the stock reading, loaded once per process by `stock_reader()`), the program language, decoder, verifier and lowering, and the request's store tables (`store.py`). |
| `knowledge_tables.py` | `load_word_tables` (the world word tables' metadata, `word_*.json`) and `KnowledgeTableQuery` (an answer that reads a knowledgebase table past its declared cadence says so, `_table_freshness`). |
| `pg.py` | `_pg()`: the pooled PostgreSQL connection, fully config-driven (host/port/db/user/sslmode/password). |
| `entities.py` | `EntityQuery`: which knowledgebase entity each cell of a request table names (`_city_matches`, `_name_matches`, through `kb_columns.py` `match`). |
| `knowledge_query.py` | `KnowledgeQuery`: the own-data reader over the workbook the request's links connect; which knowledgebase table each column joins (`_route_table`, through `kb_columns.py`) and the entity each cell names. |
| `kb_columns.py` | The typed column head, the knowledgebase's word vectors, each cell's word of a table (`KbColumns.match`) and the Decisions API's choices where meaning leaves one. |
| `knowledge.py` | `KnowledgeReasoner`: the one serving entry for reason/knowledge (`serve`), a compound question's decomposition, the retry (`retry`), and present-tagging (`_tag_present`, the tone detector `_human_tone`). |
| `dimension.py` | `DimensionModel`: the SQL datatype readout of `/api/dimension` (each column's SQL type, key, knowledgebase type and row type, each cell's SQL type) over `kb_columns.py`. |
| `trace.py` | RTDB streaming. `RTDB_URL` is OPTIONAL — unset ⇒ `emitter()` is a no-op and `ensure_app()` initializes firebase-admin without a databaseURL (auth still works). |
| `relations.py` | `relate`, `discover_fks`, `key_mapping`. |
| `embeddings.py` | `normalize_surface`, `same_name`, `demonym_stems`; no model. |
| `answer_presentation.py` | Shared deterministic factual answer and recovery text. |
| `reference_generation.py` | Separate explicit reference-fill feature. |
| `conversations.py` | the `chat` schema (conversation identity + ownership; IDOR-safe). |
| `master.py` | Per-user reference persistence, validation, and direct/multi-hop request selection through `relations.discover_fks`. |

Tests live in `tests/` (`test_geo.py`, `test_world.py`, `test_nongeo.py`, `test_route_wired.py`);
most need a live seeded PostgreSQL database. See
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
| `DEVICE` | `cpu` | torch device of every serving model (`serving_device()`: `cpu` or `cuda`; `cuda` on a machine with no usable GPU raises). |
| `GOOGLE_CLOUD_PROJECT` | *(unset)* | REQUIRED (Gemini is always on; there is no switch). The Vertex AI project for Gemini (ADC credentials, no key): `/api/master/generate`. Factual presentation does not need Gemini. |
| `GEMINI_MODEL` / `GEMINI_LOCATION` | `gemini-3.8-flash` / `global` | the Vertex AI model and location. |
| `GOOGLE_API_KEY` | *(unset)* | REQUIRED. The Gemini Developer API key for the own-data closed choices (`engine/llm.py:decide`, the Decisions API); a deployment reads it from Secret Manager. Never logged. |
| `DECISIONS_MODEL` | `gemini-decision-2-eap` | the Decisions API model. The mark formula (`engine/data/mark.json`) is fitted on its probabilities, and the engine starts on no other. |
| `GEO_TEST_SUB` | `geotest` | tests only. |

## Data files (engine/data — see its README for the full table)

engine/data/README.md lists every file of the bundle and the module that reads it; `weights_manifest.json` pins
them. The `word_*.json` world-table metadata is read by `engine/knowledge_tables.py` (`load_word_tables`). Option 2's
stock bge-m3 loads from `NAMED_BACKBONE_DIR/bge-m3` or the hub cache at its pinned revision
(`engine/named/backbone.py`), which the image bakes for that option only. The `*.npz` weights and `kb_words/` are
gitignored (a fresh clone has none; `python -m engine.fetch_weights` provisions them).

## Serving contract notes

1. `TableQuery` holds no model: the planner's schema is read from the cells, and the Decisions path
   (`engine/program/answer.py`) reads the question.
2. `_pg()` sslmode is `prefer` by default; set `KB_PG_SSLMODE=require` for Cloud SQL
   public-IP deployments.
3. RTDB streaming is a no-op unless `RTDB_URL` is set.
4. Server host default is `0.0.0.0:8080` (container-friendly).
5. `/api/reason` and `/api/knowledge` share ONE `KnowledgeReasoner`; `/api/dimension` holds no model of its
   own (the process's typed column head on stock bge-m3, or, where the bundle holds none, the type the Decisions
   API names). Questions run in parallel on it: what describes one request (its conversation
   schema, connections, question text, typing evidence, trace stream) is request-local
   (`engine/request_state.py`, `engine/trace.py:request_stream`), and the stock reading's vector cache
   takes a short lock (`engine/program/stock.py`).
6. Every serving model loads onto `engine/config.py` `serving_device()` (`DEVICE`, default cpu).

## Open risks / follow-ups

- **Live-path verification:** the reason/knowledge/dimension paths need Postgres + the
  full dependency set (firebase-admin among it) — run `tests/` against the
  docker-compose DB after `pip install -r requirements.txt` and a `db/sync` run.
- `knowledgebase."types"`, `knowledgebase."words"`,
  the qid-keyed Wikidata tables, etc. must exist in the DB the engine points at — the
  db/ pipeline owns that schema; drift between db/sync and engine SQL is the main
  integration risk.
- The engine initializes firebase-admin via ADC for token verification even when
  `RTDB_URL` is unset; serving `/api/reason`/`/api/knowledge` therefore needs Google
  credentials unless `AUTH_TEST_SUB` is set.
- `tests/test_nongeo.py` reads the seeded projections through the serving role. Source synchronization is a
  separate offline job; request tests do not call WDQS.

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
  answer is human-toned), applied to the reader's answer (a decomposed question's is not tagged), and the
  schema-aware tone detector `_human_tone` (fails CLOSED) with its `_schema_tokens` (a cue word that names a
  column is data, not tone). Lexicons: `_HUMAN_CUE`, `_HUMAN_RE`. No gate stands before the reader (the coverage
  pre-gate, an English word list, was removed on 2026-11-28).
- **`engine/trace.py`** (`stream_final`): streams `present` alongside the existing terminal nodes.
- **`engine/config.py`**: `GOOGLE_CLOUD_PROJECT` (Vertex AI: reference generation) and `GOOGLE_API_KEY`
  (the Decisions API: own-data closed choices) configure the always-on Gemini; there is no switch.
  `/api/converse` renders facts locally.
