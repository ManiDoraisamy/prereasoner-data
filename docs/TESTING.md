# Testing

Prereasoner has hermetic tests, browser-state tests, live database integrations, a deployment regression gate, and
Spider accuracy evaluation. They answer different questions and should not be collapsed into one green badge.

Model-backed tests need `python -m engine.fetch_weights`. The runner gives live engine and
complex dataset suites 7,200 seconds on CPU; other suites retain 900 seconds.
`TEST_SUITE_TIMEOUT_SECONDS` explicitly overrides either default. A suite exiting zero after
reporting SKIP is not evidence that the skipped integration passed.

## Dual-emitter verification

The emitter suite executes real generated Python and SQL over SQLite fixtures. It covers stage
alignment, composite object relationships, missing multi-hop references, retained calculated fields,
grouped output order, full results versus 50-row previews, identity coercion, source determinism,
date/timestamp source normalization, request context isolation, explicit-mode fallback rejection,
and branch/merge parity for bounded cross and anti-join nodes.
Numeric comparison tests ensure large decimal differences are not rounded away. SQLite's native arithmetic is not a substitute for
PostgreSQL NUMERIC coverage.

`npm run test:browser` exercises the release journey plus `sql`, `py`, and `both` across direct and
orchestrated navigation and follow-up payloads. It also verifies mixed Python/SQL calls within one
orchestrated turn and signed-in conversation access on a mobile viewport. Its API and authentication
are local fixtures. It proves browser transport behavior, not actual backend execution or live authentication.

`tests.test_complex_datasets` is the hermetic semantic gate for the shipped complex fixtures. It
loads the promoted encoder, uses the production AST planner for every decomposition leaf, emits both
programs from the fused DAG, executes verification on one in-memory SQLite snapshot, and compares the
declared output columns with independently authored gold rows. The Chrome fixture separately checks
that the same plan metadata renders as a nested dependency tree and that every materialized node can
switch between its aligned SQL and Python source.

`tests.test_datasets` evaluates the public prompts and `eval.txt` expectations against the seeded
production `ComposedKnowledgeQuery` entry point. It runs `sql,python,verify,default` by default and checks
actual mode, exact stage parity in verify, cross-request answer agreement, and independent expectations.
`EVAL_EXECUTION_MODES` selects modes; `EVAL_DATASETS` narrows datasets for diagnosis, not a full release
claim. `EVAL_REPORT` saves per-case timings, source manifests, answers, and failures as JSON.
`customer-orders` and `orders-tiers` are separate fixtures; `chat:` evaluation lines require the
orchestrator's conversational context.

Before releasing a parity claim, run authenticated requests against a test PostgreSQL deployment
with the same input data and pinned references in each supported mode. Assert `execution.actual`,
`execution.verified`, every stage, and the independent expected answer. Include fractional money,
repeating division, averages, empty/null groups, duplicate facts, composite joins, and unsupported
world/compose cases. Run with the non-superuser serving role. An HTTP 200 page, a health response, or a 401 API rejection does not prove that
Python ran. Record unavailable prerequisites as untested, never as passed.

## Quick Local Checks

Run these before involving models, PostgreSQL, or network services:

```powershell
python -m pip install --upgrade pip
python -m pip install --require-hashes -r requirements-ci-windows.lock.txt
python -m pip_audit -r requirements-ci-windows.lock.txt
python -m deploy.dependency_locks
python -m bandit -q -r engine db deploy training orchestrator mcp_server -x tests -lll
python -m tests.test_sql_ast
python -m tests.test_deterministic_emitters
python -m tests.test_complex_datasets
python -m tests.test_calculations
python -m tests.test_analysis
python -m tests.test_master_ingest
python -m tests.test_enrichment
python -m tests.test_source_sync
python -m tests.test_app_migrations
python -m tests.test_request_limits
python -m tests.test_conversations
python -m tests.test_provenance
python -m tests.test_release
python -m regress.product_templates
python -m regress.source_activation
node --check web/public/lib/workbook.js
node web/tests/home_demo.test.js
node web/tests/workbook_reference.test.js
npm ci
npm run test:browser
python -m ruff check engine db deploy training tests orchestrator mcp_server regress spider world_eval --select F,E9
python -m compileall -q engine db deploy training tests orchestrator mcp_server regress spider world_eval
git diff --check
```

These cover typed AST behavior, deterministic routing, private-reference selection and validation, workbook
reference state, JavaScript syntax, and Python syntax. The platform locks generated from
`requirements-ci.txt` are intentionally independent of the model stack. The remaining locks target Linux
containers. The `python-hermetic` GitHub Actions job audits them on Linux; auditing them from Windows asks
pip to resolve Windows-only transitive dependencies and is not a valid check of the release image. Live engine suites still
require the serving container, model artifacts, and PostgreSQL.
CI additionally scans the complete Git history with the immutable Gitleaks v3 action; a shallow local
working-tree scan is not equivalent to that gate.

`regress.product_templates` runs 35 source-cited public-template development cases, five for
each domain profile. These fixtures measure deterministic recognition but are not customer
held-out evidence. An opted-in held-out corpus stays under ignored `regress/private/` and can
be run with:

```powershell
python -m regress.product_templates --private-corpus regress/private/<corpus>.json
```

The loader accepts only schema version 1, explicit metadata-only consent, table and column
names, expected profile/roles, question, and gold AST shape. It rejects row values, unknown
fields, duplicate columns, unknown roles, and partial profile coverage at evaluation time;
the command prints a canonical SHA-256 replay identity. `regress.source_activation` is the
separate 25-positive/100-negative IANA selection and candidate-pool gate.

## Repository Runner

```powershell
python -m tests.run_all
```

For the CI-equivalent public-checkout run:

```powershell
$env:RUN_ENGINE_TESTS = "0"
$env:RUN_ORCHESTRATOR_TESTS = "0"
python -m tests.run_all
```

The runner executes the canonical suites in this order. The live engine suites from `tests.test_world`
onward run last, after the orchestrator suites, unless `RUN_ENGINE_TESTS=0`:

| Suite | Primary boundary |
|---|---|
| `tests.test_sheet_compile` | The sheet compiler (`engine/sheet/`) on small synthetic grids, one per shape |
| `tests.test_program` | The Decisions path's program language: each fixed semantic, the decoder's k-best, the verifier's evidence; no model, network or Postgres |
| `tests.test_answer` | The Decisions path end to end (`engine/program/answer.py`, `closed.py`, `stock.py`, `dates.py`) with a fake Decisions transport and a fake backbone |
| `tests.test_connected` | The connected catalog (`engine/program/connected.py`) and the request's links that feed it, on a scratch request database; the retry reads what the links reach |
| `tests.test_random_readings` | No question ends in an engine error, whatever its closed questions are answered: a made-up reader that answers at random over invented workbooks (tabs linked in chains and rings, sheets that can be laid out another way, lists in cells, several currencies). `--draws N` for the hunt before a keep gate |
| `tests.test_sql_ast` | Typed planning, ranking, recursion, constraints, extrema, evaluation contract; the one selection's plumbing, an answer's mark (four levels) and the retry of an answer very likely wrong (`engine/retry.py`) |
| `tests.test_llm` | The one Gemini client (`engine/llm.py`): the configuration gate (there is no switch), the Decisions call's one sorted body and per-question probabilities, the retry query's one body (`write_query`), deterministic JSON requests against the real SDK types, failures only as `LLMUnavailable`, one client per process, and the chat facade's thought-signature replay and forced/disabled tool calls; no network |
| `tests.test_calculations` | Typed arithmetic, operand eligibility, complete joins, all-branch proof, abstention, and clarify transport |
| `tests.test_analysis` | Slug/identity validation, effective table/relationship/semantic hashing, bounded unique view names, executed-SQL preservation, and HTTP/live-stream parity |
| `tests.test_deterministic_emitters` | Plan validation, byte-stable source, ORM object relationships, stage alignment, execution policy, and SQL/Python parity |
| `tests.test_decomposition` | Compound-question proposal validation, merge keys, leaf naming, and fused-plan contracts at the decomposition owner and serving boundary |
| `tests.test_complex_datasets` | Promoted-planner leaves, fused complex DAGs, independent gold rows, and SQL/Python stage verification on shipped fixtures |
| `tests.test_converse` | Optional presentation/fill behavior |
| `tests.test_master_ingest` | Private-reference validation, storage, and fixed-point selection |
| `tests.test_relations` | The keys between a request's tables the key head finds (skipped without a key head, Option 1's bundle) |
| `tests.test_enrichment` | M0 profile/role contracts, intent contrastives, value typing, bounded adapters, domain gates, request-local materialization, tuple edges, replay manifests, and serving-shaped benchmarks |
| `tests.test_source_sync` | Hermetic fixtures for every public and credential-gated source parser, including hierarchy, composite-key, rights, and rejection invariants |
| `tests.test_app_migrations` | Application schema migrations, the world-table maintenance catalog, and least-privilege grants |
| `tests.test_request_limits` | Canonical request validation, resource bounds, auth bypass isolation, and paid-request budgets |
| `tests.test_request_timing` | One `[timing]` line per request: no double-counted nested spans, emitted on failure, unchanged results, no user data in the line |
| `tests.test_request_database` | The request's SQLite database holds every value exactly, loads an unchanged table once, ends statements at the deadline, holds a table preparation's entities once, and never lets a question's country choose a cell's city |
| `tests.test_dimension_model` | `/api/dimension`'s SQL datatype readout: each column's SQL type, key, knowledgebase type and row type, and each cell's SQL type |
| `tests.test_concurrent_requests` | Questions served in parallel on the shared engine: each request keeps its own planner state, trace stream and connection; shared caches and warning escalation hold |
| `tests.test_kb_memo` | Request-scoped shared-knowledge memo dedupes identical lookups without changing answers |
| `tests.test_stream_buffer` | Coalescing RTDB stream writer bounds writes and ends authoritatively |
| `tests.test_dataset_semantics` | Dataset-semantics op validation, replay, application, and authenticated transport |
| `tests.test_dataset_gold` | The browser release gate grades with the same gold as `tests.test_datasets` |
| `tests.test_conversations` | Stable pagination, atomic storage accounting including analysis revisions, snapshot limits, and owned deletion |
| `tests.test_sheet_sessions` | Per-Google-Sheet sidebar restoration, ownership, and bounded snapshots |
| `tests.test_provenance` | Typed output lineage, source/release identity, and HTTP/stream parity |
| `tests.test_release` | Public-tree invariants: artifact boundary, secure model pins, privacy route, and canonical owners |
| `tests.test_community_deploy` | Community bootstrap and seed import, world projections, deployer defaults, and release smoke checks |
| `tests.test_mcp` | MCP response shape and engine adapter |
| `tests.test_orchestrator_unit` | Terminal query control, tool-disabled presentation, and fallback preservation with contract fakes |
| `tests.test_orchestrator` | External Vertex AI Gemini tool-use integration and HTTP envelope; requires `GOOGLE_CLOUD_PROJECT` and Application Default Credentials |
| `tests.test_world` | Grounding, geo basics, and aggregate delegation |
| `tests.test_nongeo` | Non-geographic world resolution from pre-synchronized projections |
| `tests.test_route_wired` | A column's knowledgebase route to SQL end to end |
| `tests.test_geo` | Population, conversions through the request's links, and concurrency |
| `tests.test_datasets` | Every example and release-only eval prompt and direct follow-up against the seeded serving path, its files in the home page's order, and each once more beside two saved references that join its workbook and with each other tab first and in view |
| `tests.test_question_families` | Question families over the shipped sheets (output currency vs row filter, codes that live in the upload, place nouns, multi-word places, the sheet's own name, learned rankings); golds from the CSVs and the stored ECB rate, FX to 0.5% |

For a hosted release, set `REQUIRE_ORCHESTRATOR_TESTS=1` before running
`python -m tests.test_orchestrator`. With that flag, a missing `GOOGLE_CLOUD_PROJECT` or missing
Application Default Credentials (`gcloud auth application-default login`) is a failure rather than a skip. The suite checks standalone pass-through, follow-up qualifier carry-over, and the joined
tier-discount regression at the exact question received by the engine; public pull-request CI keeps
this paid external test disabled. `orders-tiers` and `payment-commissions` provide independent
joined-rate fixtures so the calculation gate covers both discount and commission semantics.

The live suites need runtime weights and a seeded PostgreSQL knowledgebase with pre-synchronized source
projections. The orchestrator suite is also external and can be excluded with `RUN_ORCHESTRATOR_TESTS=0`.
Request tests do not fetch Wikidata. The runner reports unavailable suites as skipped so local development can
continue, but a skip is not a passing integration test. Record exact skips and prerequisites in a pull request.

Every directory under `web/public/dataset/` must contain a `prompt.txt` and an `eval.txt`. The URL manifest in
`web/public/dataset/dataset.txt` contains only customer-facing examples. Evaluation-only directories are listed
by name in `web/public/dataset/eval.txt`; they are intentionally absent from the home-page picker and example
links. The release gate evaluates the union of both manifests. Numeric and clarification cases in each dataset's
`eval.txt` are run by `tests.test_datasets` against the direct engine. Lines prefixed with
`chat:` are conversational shorthand; they are intentionally excluded from that direct gate and belong to the
orchestrator/browser path. The `orders-tiers` fixture includes the joined `tier.csv` discount schedule and its
exact tier follow-up is covered by `tests.test_orchestrator`.

The candidate upload UI limits CSV/text files to 30 MiB, workbooks to 16 MiB and worksheets to 1,000
columns. A workbook's 1,000,000 cells and one request's body (30 MiB, `MAX_REQUEST_BYTES`, the tables' characters
since 2026-12-17) bound a worksheet's rows and a table's characters (no limit of their own since 2026-12-16). These are independent of execution routing and the 500-row display
preview. `web/public/lib/upload-limits.js` is the limits' one definition, read by the reader and worker, the Excel task
pane, the engine and the chat service, and given by the Sheets sidebar to the add-on's script. A failed upload leaves the
previous inputs intact but blocks Ask until a successful retry; partial batches are never submitted.

Binary eval fixtures pass through `tests/workbook_fixture.js`, which executes the same worker as Chrome.
Do not substitute a custom XML reader: omitted cells, multiple sheets and formatted headers must follow
the production importer. `workbook-import.js` identifies complete headers after bounded metadata, removes
blank separators and explicit separated footer notes, preserves numeric values and dates/timestamps, and
records source header/row counts and warnings. Merged parent headings are flattened; merged data
cells retain stored values and blanks. Duplicate and blank headers get stable positional names.
Explicit numeric summary rows are retained in a separate summaries table. Cached formula values are
read without execution; unavailable/error values remain text, blocking arithmetic on the affected
column without blocking counts or unrelated fields. Unreliable headers use neutral column letters. What a number format
shows beside its number ("$85.00") stands in the import record, not in the value. A file of text under a workbook's
name is told by its bytes and read as text (`web/tests/file_reader.test.js`).
Neither Gemini nor the engine invents missing cell values or repairs arbitrary layouts.
The original .xls/.xlsx files remain unchanged in evaluation-only directories with publisher attribution.

The Google Sheets picker reads the selected file once via Drive `files.export` (XLSX), using the existing
`drive.file` scope. It passes those bytes to the identical worker; it does not edit or continuously sync
the source Sheet. This preserves the layout/date information that the former `values:batchGet` path
discarded. The same 16 MiB, sheet, row, and expanded-text limits apply; failed exports or ambiguous layouts
attach nothing. Chrome tests cover the complete picker round-trip with a mocked Google export containing
the original formatted supplier workbook, plus rate-limit and layout failures. That is adapter/UI
evidence, not a claim that a real user's Google OAuth grant has been verified.

Run `npm run test:web` and `$env:PLAYWRIGHT_CHANNEL='chrome'; npm run test:browser` for hermetic UI
regressions. These use mocked backend responses and are NOT live model accuracy evidence.

For unmocked Chrome evaluation, run `node regress/browser_matrix.js` against `EVAL_BASE_URL` (default
`http://127.0.0.1:8091`). Start the real engine and orchestrator on loopback with the same isolated
test principal, `APP_ENV=test`, `RTDB_URL` empty, and Gemini configured as in a deployment
(`GOOGLE_CLOUD_PROJECT` with Application Default Credentials, and `GOOGLE_API_KEY` for the engine's
Decisions calls). PostgreSQL should use the IAM proxy and serving role. No database
firewall changes or production auth bypasses are required. For a deployed origin, supply an authorized
Playwright `EVAL_STORAGE_STATE`; the harness does not mint credentials or automate Google login.
For customer-facing examples listed in `dataset.txt`, the runner opens the exact `?load=<dataset>` URL,
verifies its `prompt.txt` prefill, and sends the prompt followed by every ordered `eval.txt` follow-up
in the SAME conversation. Evaluation-only datasets are uploaded because they are intentionally not
registered as public demos. The runner sends conversational follow-ups without `decomposition.json`,
checks `py,sql,both`, and uses the shared `tests.test_datasets.grade_answer` golds. It records source
revision/dirty state, requested/actual mode, full responses and browser failures in
`regress/private/browser-matrix.json` (`EVAL_BROWSER_REPORT` overrides). `EVAL_DATASETS` and
`EVAL_BROWSER_MODES` narrow a diagnostic run; report such runs as partial. Only conversations created
by the harness are deleted after their evidence is recorded. Never commit authentication state or reports.
FX golds require both an in-tolerance result and typed engine evidence that the output currency was
realized by a supported conversion or identity mapping; a numerically plausible raw mixed-currency
sum or source-currency filter is not a pass.

The RTDB wire format wraps arrays in `{__pr_wire__: "array/v1", json: "[...]"}` to preserve nulls,
empty arrays and exact row positions. HTTP and saved snapshots retain ordinary JSON; `result-wire.js`
decodes and validates before rendering. Test both encoded arrays and malformed legacy streams. Partial
streams reconcile by engine-call identity with authoritative HTTP results. Legacy snapshots that cannot
be decoded recover their saved analysis instead of rerunning the model. A failed recovery is an explicit
error, not a successful empty result. Deploy the compatible web decoder before the backend encoder.

For a release claim, leave `EVAL_DATASETS` unset: `python -m tests.test_datasets` then evaluates the union of
`dataset.txt` and the evaluation-only `eval.txt`. Set `EVAL_DATASETS` only for a focused diagnosis, and report it
as a partial gate.

Run live suites sequentially. They create and replace shared test fixtures; concurrently launching two aggregate
runs against one database can make one suite observe the other's fixture state.

## Deployment Regression Gate

After a serving, routing, world, or database change, run:

```powershell
python -m regress.run_regression --require-world
```

`--require-world` makes missing live prerequisites fail rather than silently reducing the gate to offline tests.
The gate covers core FK invariants, representative own-data SQL, canonical world answers, world-table joins, route
wiring, and non-geographic grounding. Its own-data tier calls the one served selection (`TableQuery.select_query`,
the Decisions path); the gate must not execute a candidate through a parallel policy path.

## Browser Tests

The workbook reference tests run in a Node VM with a minimal browser/Firebase harness:

```powershell
node web/tests/workbook_reference.test.js
```

They cover dirty-state autosave, failed-save blocking, delete behavior, zero values, named-analysis identity,
per-call execution provenance, bounded snapshot compaction, and snapshot restoration. Run
`node --check` on every changed JavaScript file as well.

The release journey uses Playwright and a local deterministic API fixture:

```powershell
npm ci
npx playwright install chromium
npm run test:browser
```

`web/tests/browser/release-flow.spec.js` signs in through the local client contract, creates and uploads a real
XLSX workbook through the production Web Worker parser, waits for an answer, checks source and calculation
provenance, opens the source trace, distinguishes mixed per-call backends, exercises the mobile conversation
drawer, modifies one named workbook, creates a second workbook, restores two historical revisions from rail
links while retaining the input tab, renders a complex dependency tree with stage-level Python/SQL badges,
switches the final anti-join between readable Python and SQL, and deletes the conversation. The API response is a fixture so the browser
test is deterministic; Python integration suites separately cover the real engine and database.

Specs that load pages from the fixture server (`web/tests/browser/server.js`) import `test` from
`web/tests/browser/fixtures.js`. It gives each test's browser context its own state cookie, and the
server keeps the request count, the deleted conversation and the stored analysis revisions per cookie
(`/__state` reports that test's state). Tests are therefore independent of order and of workers sharing
the one server, and `npx playwright test --repeat-each=3` runs the whole suite. A state request without
the cookie gets HTTP 400, and `mock-server.spec.js` checks this isolation.

For a manual browser pass, start Firebase Hosting from `web/`:

```powershell
npm install --global firebase-tools
firebase serve --only hosting --project <firebase-project> --port 5057
```

Point the browser at a local engine only for development:

```js
localStorage.setItem('pr_api_base', 'http://localhost:8080');
sessionStorage.setItem('pr_test_auth', '1');
```

Check reference edits and deletion, a direct own-data answer, a world-dependent answer, clarification, trace
rendering, and reload restoration. Never enable the test-auth bypass in a production deployment.

## Start A Local Engine

See [GETTING_STARTED.md](GETTING_STARTED.md) for full setup. The Docker path is:

```powershell
Copy-Item .env.example .env
docker compose up --build
docker compose --profile seed run --rm seed
```

The seed operation is required once for world tests. Native execution requires PostgreSQL 16 with `vector` and
`pg_trgm`, `db/init.sql`, the synchronized knowledge data, runtime weights, and:

```powershell
$env:AUTH_TEST_SUB = "localdev"
python -m engine.server
```

`AUTH_TEST_SUB` is a local test bypass and must not exist in production configuration.

## Measuring the Decisions Path

### Reading the benchmark results

The archived Option 1 run at [9c7ad641](https://github.com/ManiDoraisamy/prereasoner-data/commit/9c7ad6419fc28dd91abd6a0d70ba8950ae0ace4e)
used Gemini Embedding 2. The public run was `k-9c7ad641-o1` and the Fresh run was
`k-9c7ad641-o1-judge`. Counts include all questions, including the 72 DataBench refusals.
Neither run reported infrastructure errors. These measurements apply to that commit.

| Set | Questions | First correct | Default correct | With optional retries |
| --- | ---: | ---: | ---: | ---: |
| DataBench | 522 | 359 | 376 (72.0%) | 392 |
| HiTab | 500 | 420 | 424 (84.8%) | 411 |
| WikiTableQuestions | 1,000 | 795 | 831 (83.1%) | 844 |
| Fresh judge | 296 | 221 | 241 (81.4%) | 256 |

Default includes automatic retries. The last column also takes every offered retry, even
when it replaces a correct answer. Use the same dataset pins, model configuration and
knowledgebase snapshot when comparing runs. Keep development scores separate.

For a new measurement, use `python -m regress.run_public --system prereasoner --run NAME --set SET`
with `databench-test`, `hitab-test` or `wtq-test`. Fresh judge runs through the served entry
with `python -m regress.run_frozen --set judge --upload sidebar --tag NAME` and a seeded database.
These commands can incur API charges. Use a unique name and retain the commit and input metadata.

### Replaying development cases

For the public checkout, start with the [offline example](../README.md#start-here) and
`python -m tests.test_answer` in the hermetic environment described in [Getting started](GETTING_STARTED.md).
These verify the calculation path and the recorded Decision coverage of each reference.

A full replay needs more inputs. Provision the [runtime bundle](../engine/data/README.md) and
use `python -m regress.eval_sets fetch` to fetch the public datasets. The Gemini vector cache
`regress/sets/vectors/gemini-embedding-2-768.sqlite` is separate from the knowledgebase vectors.
It is excluded from Git. Without a matching cache an offline replay reports missing embeddings.
The JSONL recordings supply Decision and retry responses only. Never use `--record` for a free check.

The full development loaders also use `openpyxl` for Excel workbooks, `pandas` for normalization
and `pyarrow` for DataBench. Install these in a separate evaluation environment and preserve
the NumPy version used for the recordings. The lightweight CI locks do not supply these extras.

The replay key is the SHA-256 of the exact request. Even with the same vectors, two environments
can order nearly tied options differently. A missing hash does not establish that the original
request was never recorded. Compare the body saved in the run's `misses/` directory and the
`environment` field before rerunning. Never transfer an answer by option index to a reordered list.

In a plain replay, `n` includes attempts, `measured` excludes missing responses and errors, and
`gate.paired` counts questions measured in both runs. Only paired questions contribute wins
and losses. A genuine answer marked very likely wrong still counts as `asked`. A missing call
has no answer label. An incomplete run fails parity and cannot replace a reference.

The six development sets contain 1,819 questions. Another 91 exercise the demos. The `tabs` set (134 questions,
`regress/tab_cases.py`) asks each question with one tab of several open, as the Sheets sidebar does, in every run. The
`dated` set (343, `regress/dated_cases.py`) asks questions that say what day they are asked on ("last month? Today is
Saturday, 2026-12-26."), as a caller of the API ends them.
Use separate processes for the following commands. Each run compares against the last committed
reference. A changed answer, missing call and infrastructure error have different meanings.
Only report parity when all three counts are zero.

```powershell
python -m regress.run_dev_decisions --sets wtq --tag parity_wtq
python -m regress.run_dev_decisions --sets messy,freshdev --tag parity_mf
python -m regress.run_dev_decisions --sets databench --tag parity_fd
python -m regress.run_dev_decisions --sets tabs --tag parity_tabs
python -m regress.run_dev_decisions --sets dated --tag parity_dated
python -m regress.run_dev_decisions --sets demo --demo-maps --tag parity_demo
```

A request body depends on how the runtime writes and adds numbers, so a replay matches the recordings only on their
runtime. They were read with Python 3.14.3 and SQLite 3.50.4, the locks' numpy 1.26.4, and pandas 3.0.3, pyarrow
24.0.0 and openpyxl 3.1.5. The replay needs those three packages, which the CI locks do not hold:

```powershell
python -m pip install pandas==3.0.3 pyarrow==24.0.0 openpyxl==3.1.5 numpy==1.26.4
```

The runner refuses a SQLite older than 3.43. Such a SQLite adds `SUM`, `TOTAL` and `AVG` without compensation, so a
sum's last digits differ. Production's image runs SQLite 3.46.1. Python 3.11.0's Windows installer bundles 3.38.4.
Before 3.12, Python's own `sum()` also adds floats without compensation, as production's Python 3.11 does. A replay
with 3.11's `sum()` misses three fresh dev questions: the readings of FD-0192, FD-0530 and FD-0611 are listed in
another order than recorded.
The demo's reference is kept on live links. On its maps, built on 2026-11-18, the demo has no misses but 20 changed
answers, all on formesign-hospital-transfers: today's knowledgebase links its hospitals differently.

A kept change re-measures them with `--record --keep` (new Decisions bodies are sent and kept), then
`python -m regress.eval_sets pack`, and commits the references and calls with the change.

The mark's sample (`freshmark`, 246 questions on 46 public workbooks no rule was written from,
`regress/sets/fresh_mark`) is no parity set. It is answered only when named, and held to no reference, so no change
has a difference on it to explain:

```powershell
python -m regress.run_dev_decisions --sets freshmark --tag mark_sample
```

The run prints counts alone (right, each mark's answers and how many of them are right) and no line for a question.
Its questions and the run's records are read by programs only, never opened. A build whose Decisions bodies are not
the recorded ones answers it with `--record`; `--keep`, `--ids`, `--stages` and `--served` are refused.

Before a keep gate is started, run on the very commit it will read:

1. every hermetic suite (`python -m tests.run_all`);
2. the practice sets and the find sets, without an error row;
3. the hunt: `python -m tests.test_random_readings --draws 12`, without an engine error. It needs no key, and measures no
   accuracy.

A gate is judged only where the engine answered every question, and no question of its sets is looked at. A crash it meets
costs the whole reading, and mending it makes another engine, which has to be read again: this happened to two builds of
2026-12-29, for one crash each that no suite had shown.

`--stages` (with `--taught RUN`, the taught readings that class an unbuilt question) takes each question at the first
stage that loses it, its first answer and the answer it holds by default (`regress/run_dev_decisions.py` `STAGES`:
right, ambiguous gold, reading, language, builder, pruned, executed wrong, listed not picked, wrong program, retry
lost, not built, unmeasured), with its evidence in the record: on fresh dev the edit pair (the workbook with each
column's figures moved by its own amount, the gold program and the engine's program run on it: program identity, not
the answer's number, decides a right program) and the emitted formula recalculated by LibreOffice (`soffice` on PATH
or `PREREASONER_SOFFICE`; said absent where it is not installed); where no listed answer is right, the reading decoded
500 deep. The replay's parity is untouched; `--stages-against TAG` gives the paired stage transitions and wins and
losses. `regress/run_public.py --deep` records the same deep decode on the engine's runs, and its `--summary` counts
the stages and the served retry's transitions, owed and offered apart, in totals. It is the one stage map: the
wtq-train map (`--stages RUN`) names its stages the same way.

The public benchmark (`regress/run_public.py`) runs the engine alone, the engine as served (an erred answer retried),
Gemini 4 Neon, Claude Opus 5.5 and Claude Fable 5.2 on DataBench test and the committed WikiTableQuestions test
samples, and the engine on the training find set read for diagnosis; `--compare`, `--summary` and `--census` read the
committed records.

## Spider Accuracy

Planner behavior changes require a fresh serving-faithful `whole_db` run. The evaluator loads the
runtime bundle from `engine/data` and calls the served selection (`TableQuery.select_query`); it has
no model flags. The calibration split RESULTS.md reports is named in `spider/calibration/databases.json` and written
from the official Spider release by `fetch_data --calibration` (its README):

```powershell
python -m spider.probe.fetch_data --calibration
python -m spider.probe.full_eval `
  --data spider/calibration `
  --dbs spider/data/dbs `
  --config whole_db `
  --tag <unique-tag> `
  --out spider/results/<unique-tag>/whole_db/full_eval_whole_db
```

The evaluator runs the production selection (`engine.tables.TableQuery.select_query`). Recorded run times are in
[RESULTS.md](../spider/results/RESULTS.md). Runs recorded before 2026-11-20 measured the trained readers,
whose training sources included Spider's dev questions, so those DEV runs are not held-out measurements.
Every question makes live Decisions calls (a `GOOGLE_API_KEY`, and their cost) unless
`engine.llm.DECISIONS_TRANSPORT` replays recorded ones.

To exercise the production backend policy on the clean scalar-gold subset, keep the same runner and
comparison contract:

```powershell
python -m spider.probe.full_eval `
  --dbs spider/data/dbs `
  --config whole_db `
  --backend auto `
  --python-row-limit 10000 `
  --scalar-only `
  --tag <unique-tag>
```

`--backend python` measures generated-Python coverage without fallback. Evaluator `auto` also records
strict selected-SQL/Python equality for every Python-executed example but returns the Python result,
matching production output selection. `--backend verify` requires those denotations to agree. In every
mode, gold execution and scalar correctness continue to use the existing
`spider.probe.spider_eval.compare` functions. Do not compare only Python-lowerable examples and call the
result whole-suite accuracy; report lowering coverage, accuracy on executed Python, and accuracy over
all scalar gold examples.

`whole_db` is the gold-blind headline. `gold_tables` is an oracle table-selection ablation and must not be reported
as standard Spider accuracy. Compare per-example records as well as aggregate strict, lenient, and scalar metrics;
an aggregate gain can hide regressions in an important query class.

The result JSON records source and artifact provenance. Do not reuse a checkpoint after planner, evaluator, or model
artifacts change. Canonical accepted measurements belong in [../spider/results/RESULTS.md](../spider/results/RESULTS.md),
not in source comments or duplicate result documents.

## Infrastructure Validation

When deployment files change, also run these where the CLIs are installed:

```powershell
docker compose config
docker build -t prereasoner-engine:test .
docker build -f Dockerfile.orchestrator -t prereasoner-orchestrator:test .
terraform -chdir=infra fmt -check
terraform -chdir=infra init -backend=false -input=false
terraform -chdir=infra validate
```

The engine image entrypoint lets `python -m engine.retention_cleanup` run without loading model artifacts. Execute
that command only against a disposable or explicitly selected database. CI asserts the entrypoint contract without
connecting to customer storage; the live database suite covers cleanup behavior with isolated fixtures.

CI also runs credential-free, no-refresh plans to prove that Gemini has no switch: the default
creates no chat resources, grants the engine Vertex AI access, passes no switch to the engine, and
gives it `GOOGLE_API_KEY` from the `prereasoner-api-gemini-api-key` Secret Manager secret; and that
`enable_orchestrator=true` creates the chat resources, grants both service accounts Vertex AI access,
and gives the chat service no API key. Both image inputs are dummy immutable digests in this
structural plan; no image is pulled.

If Docker or Terraform is unavailable, say so explicitly. Static parsing and unit tests do not replace an image
build or Terraform validation. On a fresh checkout, `terraform init -backend=false` is credential-free; an existing
working directory with a configured GCS backend must be isolated or initialized with its intended backend first.

## Pull Request Evidence

Report:

1. focused tests and counts;
2. repository runner suites and skips;
3. deployment-gate status when applicable;
4. browser checks for frontend changes;
5. Spider aggregate and per-example deltas for planner changes;
6. infrastructure checks or unavailable tools.

Do not describe a flaky external lookup as a product regression without rerunning against stable fixtures. Do not
describe an execution-successful SQL candidate as semantically correct unless its expected result or structure was
asserted.
