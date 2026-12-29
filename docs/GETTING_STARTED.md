# Developer getting started

Use this guide to get a clean checkout running. The first path needs neither model files nor
PostgreSQL. Add the larger runtime only when the part you are changing needs it. The
[documentation map](README.md) labels current, opt-in, external, and planned behavior.

Read [ARCHITECTURE.md](ARCHITECTURE.md) after the first successful test run. Contributors changing
shared source data should use [SOURCE_DATA.md](SOURCE_DATA.md) for the exact publisher-owned schema
inventory and then consult [KNOWLEDGE_ENRICHMENT_ROADMAP.md](KNOWLEDGE_ENRICHMENT_ROADMAP.md) for
implemented and planned activation work. Never infer a data owner from a domain label such as
healthcare, tax, or retail.

## 1. Choose a development level

You do not need the entire production stack for every change. Start with the smallest environment
that can exercise the code you are touching.

| Work | Required |
|---|---|
| Typed AST, routing, reference selection | `requirements-ci-windows.lock.txt`; no model weights or Postgres |
| Source parser or synchronizer | `db/sync/requirements.lock.txt` on Linux; PostgreSQL only for an actual load |
| Browser state and static UI | Node 20 and a static/Firebase server |
| Full engine request | Runtime weights, PostgreSQL, and Gemini: `GOOGLE_CLOUD_PROJECT` with the Vertex AI API enabled and Application Default Credentials, and a Gemini Developer API key in `GOOGLE_API_KEY` for the own-data closed choices (the Decisions API) |
| World grounding | Runtime weights and a seeded knowledgebase with the required offline projections |
| Conversational presentation and chat | Everything above; chat uses the same Vertex AI project and credentials |

Start with hermetic tests. Add infrastructure only when the owner you are changing needs it.

## 2. Install

Use Python 3.11, which is the shared development, CI, and container target. Newer
interpreters are not a substitute for the 3.11 compatibility gate. Use a recent 3.11 patch release (CI runs
3.11.18): on 3.11.0 two tests fail, because its regular expressions and its bundled SQLite read some text
differently.

```powershell
git clone https://github.com/ManiDoraisamy/prereasoner-data.git
Set-Location prereasoner-data
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
Copy-Item .env.example .env
```

On Linux, use `python3.11 -m venv .venv`, `source .venv/bin/activate` and `cp .env.example .env`
after cloning and entering the repository. Use `requirements-ci.lock.txt` in the install command below.

Install the hash-locked Windows test environment for deterministic development (upgrade pip first: the pip
that ships with Python 3.11.0 refuses a hash-locked file whose packages name extras). GitHub Actions uses
the corresponding Linux lock. The matching `.txt` file without `.lock` is the maintained input used
to regenerate both locks:

```powershell
python -m pip install --upgrade pip
python -m pip install --require-hashes -r requirements-ci-windows.lock.txt
npm ci
```

`requirements.lock.txt` is the Linux serving-image lock of Option 1 (Gemini Embedding 2, no torch) and is installed
by `Dockerfile`; `requirements-bge-m3.lock.txt` (CPU) and `requirements-gpu.lock.txt` (CUDA) are Option 2's, with stock
bge-m3 in the process (`ENGINE_LOCK`, `cloudbuild.yaml`). Use the container for the full runtime; do not install a
Linux lock into a Windows virtual environment.

For a first run, try the [offline calculation](../README.md#start-here). The source checks
below run without service credentials, a knowledgebase or model downloads.

## 3. Run fast tests first

Install the browser once. The environment variable selects recorded responses for direct
test module invocations. On Linux use `export PREREASONER_HERMETIC=1` instead.

```powershell
npx playwright install chromium
$env:PREREASONER_HERMETIC = "1"
python -m tests.test_answer
python -m tests.test_sql_ast
python -m tests.test_deterministic_emitters
python -m tests.test_calculations
python -m tests.test_master_ingest
python -m tests.test_enrichment
python -m tests.test_source_sync
python -m tests.test_app_migrations
python -m tests.test_request_limits
python -m tests.test_conversations
python -m tests.test_provenance
npm run test:web
npm run test:browser
python -m ruff check engine db deploy training tests orchestrator mcp_server regress spider world_eval --select F,E9
python -m compileall -q engine db deploy training tests orchestrator mcp_server regress spider world_eval
```

These establish the planner, routing, reference-data, frontend-state, and syntax baseline without a
live database.

## 4. Start PostgreSQL and the engine

Use a new shell for the service and activate your virtual environment. The default engine uses
Gemini Embedding 2 through Vertex AI. The Decisions API and Gemini 4 Neon retries use
`GOOGLE_API_KEY`. These calls can incur charges. The optional bge-m3 runtime requires its own bundle.

Fetch the runtime bundle ([runtime artifact setup](../engine/data/README.md)), start PostgreSQL,
run the one-time seed, and start the engine:

```powershell
python -m pip install huggingface_hub
python -m engine.fetch_weights
docker compose up -d db
docker compose --profile seed run --rm seed
docker compose up --build
```

Gemini is always on, so before the last command set `GOOGLE_CLOUD_PROJECT` in `.env` (a project with the
Vertex AI API enabled), set `GOOGLE_API_KEY` to a Gemini Developer API key (the engine's Decisions calls), and
run `gcloud auth application-default login` once. Compose passes the project to its engine and chat services,
the key to the engine alone, and mounts your gcloud configuration directory read-only; on Windows set
`GCLOUD_CONFIG_DIR` to `%APPDATA%\gcloud`. Compose also mounts the canonical `web/public` directory into the chat
service, so local development and Firebase Hosting use one static-file source. Without them the stack still
starts, but chat answers 503 and the engine's Gemini calls fail; the hermetic tests need neither.

The seed is a one-time operation. It builds the resolution index, taxonomy, and world tables described in
[../db/README.md](../db/README.md). The engine listens on `http://localhost:8080` and Compose sets the development-
only `AUTH_TEST_SUB=localdev` identity. The full local UI listens on `http://localhost:8090`.

For native execution, point the `KB_PG_*` variables in `.env` at a PostgreSQL 16 instance, apply `db/init.sql`, seed
it, then run:

```powershell
$env:AUTH_TEST_SUB = "localdev"
python -m engine.server
```

Never set `AUTH_TEST_SUB` in production.

Reference enrichment is off unless both code and deployment approve a dataset. For a local
IANA country-name exercise, sync IANA, grant only the registered tables to the existing
non-superuser serving role, then enable the dataset:

```powershell
$env:SYNC_PG_USER = "postgres"
$env:SYNC_PG_PASSWORD = "<admin password>"
python -m db.sync.sources.iana.sync
python -m db.reference_grants --role prereasoner_runtime --datasets iana_country
$env:ENRICHMENT_ACTIVE_DATASETS = "iana_country"
```

Do not use the sync role to run `engine.server`. Roll a source back only to a validated
retired release with `python -m db.sync.releases --schema iana --release-id <release-id>`.

## 5. Make a first request

```powershell
$request = @{
  tables = @(
    @{name="customers.csv"; data="customer_id,name,city`n1,Ada,Paris`n2,Lin,Lyon"},
    @{name="orders.csv"; data="order_id,customer_id,amount`n101,1,50`n102,2,80"}
  )
  question = "total amount"
} | ConvertTo-Json -Depth 6

Invoke-RestMethod http://localhost:8080/api/reason -Method Post `
  -Headers @{Authorization="Bearer dev"} -ContentType application/json -Body $request
```

Response fields vary by planner path. A successful data query contains a result and inspectable SQL;
it also carries the conversation id and can include route evidence, typing, intermediate views,
calculation evidence, provenance, or warnings when those mechanisms participated. Treat absent
optional evidence as path-specific, not as a different API version.

To select a backend for the example, add `use = "sql"`, `use = "py"`, or `use = "both"` to the
request hashtable before converting it to JSON. `both` requires matching SQL/Python stages; check
`execution.actual` and `execution.verified` in the response. Unsupported explicit Python/verification
requests return an error. Browser URLs carry the same preference, for example
`/?load=customer-orders&use=sql` and `/reason?use=both`. A saved conversation URL restores its
snapshot without rerunning it. See [DETERMINISTIC_EMITTERS.md](DETERMINISTIC_EMITTERS.md).

If `use` is omitted, the default `auto` policy applies to both direct questions and named analyses:
Python at or below 10,000 estimated input rows and SQL above it. The Python materialization limit is
hard; an underestimated expansion or runtime failure records an emitted-SQL fallback. Set
`DETERMINISTIC_EXECUTION_MODE` and `DETERMINISTIC_PYTHON_ROW_LIMIT` to change the deployment policy.

The optional chat orchestrator adds named workbook intent to data calls. `create` allocates a distinct analysis;
`modify` appends an immutable revision to an existing analysis; and `inspect` reopens one exact revision without
running the planner. Uploaded tables keep their canonical file stems throughout the conversation (`orders.csv`
becomes `orders`). Derived wire names use `<slug>_<step>`, while their `logical_name` and SQL preserve the actual
relations and statement that ran. For a compound question the engine can request one bounded decomposition retry;
the orchestrator supplies only natural-language leaf questions and a closed merge topology, while the engine binds
and executes one shared SQL/Python DAG. See `docs/SHEETS_AS_REASONING.md` for the workbook contract.

## 6. Understand private references

A reference table is a user-owned dimension whose first column is its unique join key. For example:

```text
product             category
Deerstalker Cap     Apparel
Calabash Pipe       Detective Accessory
```

The lifecycle is:

1. A saved table whose keys occur in the uploaded data opens as a sheet, where it can be edited, autofilled or replaced
   by an upload. Since 2026-12-16 the app no longer offers to start a table from a column of the sheet: a first one is
   saved through `POST /api/master`.
2. `POST /api/master` validates and atomically replaces the authenticated user's saved table.
3. Before each query, the browser auto-saves dirty references. Failure stops the query.
4. `engine.master.relevant_tables` loads saved references through one database connection.
5. The production FK detector selects direct and multi-hop references connected to the upload.
6. Selected rows become typed planner tables; the own-data selection reads them like any other table, and
   the builder joins them along the same foreign keys.

Reference selection does not scan question words, use gold SQL, or create a second planner. It uses the same
relationship graph that the planner's builder joins along.

## 7. Preview Firebase Hosting files directly (optional)

```powershell
npm install --global firebase-tools
Set-Location web
firebase serve --only hosting --project <firebase-project> --port 5057
```

The full local UI does not need the Firebase CLI: open `http://localhost:8090` after starting the
normal Compose stack. Use the Hosting emulator only when testing Firebase Hosting behavior itself.
Open `http://localhost:5057`. For localhost-only engine testing, set these once in browser developer tools:

```js
localStorage.setItem('pr_api_base', 'http://localhost:8080');
sessionStorage.setItem('pr_test_auth', '1');
```

The frontend has no production build step. `reason.html` loads the classic script
`web/public/lib/workbook.js`. Excel files are parsed by `web/public/lib/xlsx-worker.js` using the vendored,
version-pinned SheetJS build; its compressed, expanded, row, column, worksheet, and time limits are covered by the
release browser test.

## 8. Find the right owner

| Change | Start here | Primary test |
|---|---|---|
| AST nodes/rendering | `engine/sql_ast.py` | `tests.test_sql_ast` |
| Dual SQL/Python analysis emission | `engine/deterministic/` | `tests.test_deterministic_emitters` |
| The Decisions path: closed questions, decoding, verification, the per-answer decision | `engine/program/` | `tests.test_answer`, `tests.test_program`, `regress.run_dev_decisions` |
| Own-data selection: the request's grids, the pool, answered, warned or most likely wrong | `engine/tables.py` (`select_query`), `engine/prepared.py`, `engine/sql_rank.py` | `tests.test_sql_ast` |
| The retry of an answer most likely wrong (Gemini 4 Neon's one guarded, read-only query) | `engine/retry.py`, `engine/llm.py` (`write_query`) | `tests.test_sql_ast`, `tests.test_connected`, `tests.test_llm` |
| FK inference | `engine/relations.py` | `tests.test_sql_ast`, `tests.test_master_ingest` |
| Saved references | `engine/master.py` | `tests.test_master_ingest` |
| Shared enrichment policy | `engine/enrichment/registry.py` | `tests.test_enrichment` |
| Typed calculation registry, plans, and verification | `engine/calculations/` | `tests.test_calculations`, `tests.test_sql_ast` |
| Currency syntax and rate-column convention | `engine/currency_intent.py` | `tests.test_calculations`, `tests.test_enrichment` |
| Requested enrichment attributes | `engine/enrichment/intents.py` | `tests.test_enrichment` |
| Source lookup policy and ambiguity | `engine/enrichment/adapters.py` | `tests.test_enrichment` |
| Domain profiles and role evidence | `engine/domain_profiles.py`, `engine/domain_typing.py` | `tests.test_enrichment` |
| Public and opted-in metadata evaluation | `regress/product_templates.py` | `tests.test_enrichment` |
| Request-local enrichment and manifests | `engine/enrichment/runtime.py` | `tests.test_enrichment` |
| Source activation, grants, and rollback | `engine/enrichment/registry.py`, `db/reference_grants.py`, `db/sync/releases.py` | `tests.test_enrichment`, `tests.test_source_sync` |
| IANA/CLDR source ingestion | `db/sync/sources/<source>/sync.py` | `tests.test_source_sync` |
| World grounding | `engine/knowledge_query.py` | live world suites |
| HTTP/auth adaptation | `engine/server.py` | focused suite plus live request |
| Canonical request names and limits | `engine/request_validation.py` | `tests.test_request_limits` |
| Result and trace provenance | `engine/provenance.py` | `tests.test_provenance` |
| Conversation retention and quotas | `engine/conversations.py`, `engine/retention_cleanup.py` | `tests.test_app_migrations`, live database suite |
| Named analysis identity and view naming | `engine/analysis.py`, `engine/conversations.py` | `tests.test_analysis`, `tests.test_conversations`, `npm run test:browser` |
| Workbook lifecycle | `web/public/lib/workbook.js` | `web/tests/workbook_reference.test.js` |
| XLSX ingestion | `web/public/lib/xlsx-reader.js`, `web/public/lib/xlsx-worker.js` | `npm run test:browser` |

`CLAUDE.md` is the repository's machine-agent change discipline and ownership map. Human contributors should follow
the same principle: extend the current owner, migrate every caller, and delete the displaced implementation.

## 9. Validate before a pull request

```powershell
$env:RUN_ENGINE_TESTS = "0"
$env:RUN_ORCHESTRATOR_TESTS = "0"
python -m tests.run_all
node web/tests/workbook_reference.test.js
npm run test:browser
python -m ruff check engine db deploy training tests orchestrator mcp_server regress spider world_eval --select F,E9
python -m compileall -q engine db deploy training tests orchestrator mcp_server regress spider world_eval
git diff --check
git status --short
```

Read the `tests.run_all` summary carefully. Suites that lack weights, database access, or network may skip; list
those skips in the pull request. Planner behavior changes also require a fresh serving-faithful Spider evaluation,
while frontend or reference plumbing changes do not unless they alter planner inputs used by Spider.

## 10. Common failure modes

- **Engine does not start:** run `python -m engine.fetch_weights`, then verify
  `engine/data/weights_manifest.json`.
- **World tests skip:** set `KB_PG_PASSWORD` and seed the knowledgebase.
- **Reference is saved but not joined:** verify a unique first-column key, at least 90% FK inclusion, compatible
  column names, and exact text case; SQL equality joins are case-sensitive.
- **Query stops before running:** inspect the reference save error. The browser intentionally refuses to use a stale
  saved copy.
- **A benchmark appears better with `gold_tables`:** that is an oracle table-selection ablation, not the standard
  gold-blind Spider result.
