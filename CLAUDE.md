# Claude Repository Rules

This file is the single source of truth for AI-agent working rules in this
repository. Claude Code reads it automatically from the repository root.

Do not create additional agent rule files, phase-specific rule files, or
competing implementation plans. Amend this file when the working rules need to
change. Do not weaken, bypass, or rewrite these rules to complete another task;
changing this file requires an explicit user request. `AGENTS.md` exists only to
send agents that read it (Codex) here; at the owner's request it also repeats the
add-on privacy rule below, and it holds no other rule.

Architecture facts belong in `docs/ARCHITECTURE.md`, durable structural
decisions belong in `DECISIONS.md`, and measured SQL results belong in
`spider/results/RESULTS.md`. Do not duplicate those documents here.

## Privacy experience rule

- Do not add processor-consent modals, banners, repeated notices, or model-provider choices to the
  user workflow. Publish one durable `/privacy` page and link it unobtrusively from the web app.
- NEVER add a privacy link, privacy notice, or any privacy text to the Google Sheets add-on sidebar
  or the Excel task pane. Google's OAuth consent screen and the Marketplace listing already link
  `/privacy`; an in-sidebar notice damaged the onboarding experience and was removed at the owner's
  order (2026-10-04). This holds for every review, release and redesign: the add-on surfaces show
  starters, the thread, the composer, the status of a sheet being read, and (once a chat exists) a
  header with New chat and the sheet's sync time, which the owner asked for (2026-10-04); nothing else.
- Do not add per-request fields described as user consent for ordinary service processing. External
  processing has no switch: Gemini is always on, in production and in the open-source deploy on GCP, and
  there is one path (owner, 2026-11-20). The code's `EXTERNAL_LLM_ENABLED` is deleted, with everything that
  reads it, in the migration that serves the closed-choice model.
- Choosing processors, maintaining a lawful basis and contracts, minimizing transferred data, and
  replacing external models are operator responsibilities. Do not make users manage architecture.
- Replace external presentation/orchestration with a local model only through the controlled model
  experiment and promotion rules below. Keep SQL construction, calculation semantics, and
  verification deterministic, and make provider migration transparent to users. Own-data selection may
  use an external closed-choice model (owner's decision, 2026-11-20): it answers closed questions whose
  options the engine built, returns probabilities only, and never writes text, SQL, or a program. It is
  called only through `engine/llm.py`. An answer's mark is the engine's own (owner, 2026-11-27): the second judge
  of the choice (2026-11-26) is removed, and no other model is asked about an answer the engine gives.
  The turn's read-as line shows the
  plain reading of the query that ran (never a paragraph in the answer).
- Never ask back for the engine's own uncertainty (owner, 2026-11-21: "never ask back unless the question is
  wrong. You can't push your failure to users"). Every own-data answer is served at once with its mark (the
  response's `check`), from the engine alone: one of four levels of its own probability that the answer is right (a
  formula fitted on the reading's and the choice's probabilities, `engine/program/mark.py`), each its own icon
  (owner, 2026-11-27: "never ever wait for neon to show engine's answer. Always show engine's answer immediately ...
  and show only icons for: Very likely correct, likely Correct, likely Wrong, Very likely Wrong"). Neither the
  answer nor the question box ever waits for another model. A click on the icon shows the reason. An answer very
  likely wrong is retried at once in the background (`engine/retry.py`: Gemini 4 Neon writes one SQLite query over
  the request's tables): its icon loads, and the retry's answer, served with its query and reason, takes its place
  in view. A likely-wrong answer offers the same Retry on a click. The person is asked only when the question is
  wrong: the retry says the sheet cannot answer it.
- Raise accuracy in the engine (owner, 2026-11-27). Never propose a longer wait for Neon, a wider set of answers
  Neon checks or rewrites, or Neon as the route to an accuracy figure.

## Non-negotiable outcome

Every production responsibility has exactly one owner, one active
implementation, and, where applicable, one promoted model bundle.

A change is incomplete if it leaves behind an old implementation, fallback,
wrapper, flag, artifact, route, test, configuration key, or document that
competes with its replacement. "Keep both for now" requires explicit user
approval and a documented removal condition.

The same holds for what is deployed: each Cloud Run service runs exactly one revision. Traffic moves
only through `infra/shift_traffic.sh`, which removes every older revision's tag in the same step; a
tagged old revision is a second live engine that keeps its warm instances running and is paid for.

## Accuracy and forward progress

- Treat the user's stated accuracy objective as an active engineering goal, not a reason to stop
  after producing a plan or listing risks. When a review finds an actionable defect, fix it in the
  current owner, add a regression test, run the relevant evaluation, and continue to the next
  measured bottleneck.
- Keep improving the same integrated engine and serving path. Do not add side-by-side engines,
  temporary production versions, or a second evaluator to make progress appear faster.
- State what a change is expected to affect, then report measured wins, losses, latency, and
  uncertainty. A correctness hardening that does not raise accuracy is still useful, but is not an
  accuracy gain and must not be presented as one.
- Approval gates remain in force: do not incur new paid training/compute spend, promote a model,
  commit, push, publish, or deploy without the user's explicit authorization for that action.

## Current ownership map

Extend these owners. Do not build parallel replacements.

| Responsibility | Production owner |
|---|---|
| Own-data typed SQL AST and rendering | `engine/sql_ast.py` and the focused `engine/sql_*.py` modules |
| Dual SQL/Python source plan, emission, and parity runtime | `engine/deterministic/`; it consumes the typed-AST winner and never becomes a second planner |
| Bounded compound-question proposal validation and typed leaf-plan fusion | `engine/decomposition.py`; the existing AST planner still owns every leaf and `engine/deterministic/` still owns the one executable DAG |
| Own-data reading and choice (the Decisions path): the stock reading, the closed questions and their records, the decoder, the verifier, the choice and the per-answer decision (the four levels of an answer's mark, from the engine's own probabilities: `mark.py`, a fitted formula over the reading's and the choice's, its weights and cuts in `engine/data/mark.json`; never asked back) | `engine/program/` (`answer.py`, `closed.py`, `mark.py`, `stock.py`, `dates.py`, `decoder.py`, `verifier.py`, `lowering.py`, `store.py`, and `connected.py`: the request's links placed on the workbook, what they reach, the columns they add) with the sheet compiler `engine/sheet/`, called only by `engine/tables.py:TableQuery.select_query`; its vectors from the one source the deploy setting `VECTORS` names (`engine/program/stock.py` `stock_reader`: Gemini Embedding 2 at 768 dimensions through `engine/llm.py`, or stock bge-m3 pinned by hash under `base_models` in `engine/data/weights_manifest.json`), the bundle naming its source and the engine refusing another; a source's similarities read on bge-m3's scale (`engine/data/stock_scale.json`) |
| Own-data query selection (the request's grids read as one workbook, the Decisions path's listed candidates as the pool, the length rule) — the ONE selection used by serving, the decomposition probe, decomposition leaves, the Spider evaluator, the dev replay and the offline regression gate | `engine/tables.py:TableQuery.select_query` |
| GPU lease loop shared by training packages | `training/readers/lease.py` (the experiments folder `training/readers/data/experiments/` stays gitignored) |
| The one LLM client: Gemini on Vertex AI for the chat orchestrator, starter questions and reference generation, the Gemini Developer API's Decisions endpoint (`decide`) for the own-data closed questions, and Gemini 4 Neon for the retry (`write_query`) | `engine/llm.py` |
| The own-data retry: an answer very likely wrong (closed.ERRED), which the client that shows it retries in the background at once, or one the person retries, gets one written SQLite query over typed copies of the workbook the Decisions path reads (`TableQuery.workbook`: its compiled tables with the columns the request's links reach), guarded, read-only, served with its query; the answer's mark, its level and its reason (`check`: `engine/tables.py` `answer_check`, `level_of`, `retried_check`) | `engine/retry.py`, called only by `engine/tables.py` (`TableQuery.retry_answer`); the clients draw the mark, start the owed retry and put its answer in the turn's place through `web/public/lib/turn-renderer.js` (`renderCheck`, `owesRetry`, `revisedTurn`) |
| The served entry: every question through the reader over the request's links (its measure refusal, calculation gate, empty-answer mark and conversion freshness) or, for a compound question, its decomposition; the request's column routes and cell grounding | `engine/knowledge.py:KnowledgeReasoner` over `engine/knowledge_query.py:KnowledgeQuery` (`serve`, `_route_table`, `_resolve_world_qids`) |
| The selection record (`PoolSelection`) | `engine/sql_rank.py` |
| Table normalization, canonical planner table names and the request table's grid (`table_grid`) | `engine/tables.py` |
| The keys between a request's tables (the key head, where the bundle holds one, on the values' shares by format and by meaning, the shape of both columns, their names' bge-m3 similarities and its reading of the child's header; the Decisions API deciding every key where it holds none (Gemini Embedding 2's bundle); no key between two tables of one schema; the Decisions API's choice where the head is silent and the parent holds the child's values; a key the values match only by format or meaning is `mapped` and joins through its mapping, `key_mapping`) and declared keys merged with them (`relate`) | `engine/relations.py` (`discover_fks`, `key_mapping`, `relate`) |
| The key head: its features on Spider's and BIRD's training databases in three readings, its fit, its served measurement and its promotion | `training/keys/` — `promote.py` the ONE writer of `engine/data/key_head.json` |
| The mark formula: its fit on the decisions the dev references keep (fresh dev, messy, DataBench dev and the WikiTableQuestions dev sample: each record's `decided`, the facts the mark read of every list the choice was asked on, as serving computed them; nothing is rebuilt from recorded calls) and, beside them, on an engine run of the find sets (`--find`: `regress/run_public.py` `FIND`), never on a set a change is judged on (`GATE`); its out-of-fold scores by workbook, each answer read through the engine's own serving rule; and its promotion, held out of fold to the formula it replaces | `training/marks/` (`fit.py`) — `promote.py` the ONE writer of `engine/data/mark.json` |
| A vector source's similarity scale: the quantile map of its stock-reading similarities onto bge-m3's, on which the decoder's cuts, the key layer's meaning floors and the word floors' default were set | `training/vectors/scale.py` — the ONE writer of `engine/data/stock_scale.json` |
| World-table maintenance catalog (what is maintained, its cadence, when it last refreshed) | `db/sync/schedule.py` — the ONE writer of `knowledgebase.schedule`, read at serving time by `engine/knowledge_tables.py:KnowledgeTableQuery._table_freshness` from the request database's copy |
| The request database every question runs on (one private SQLite database: the request's tables, the own-data path's program tables, its words (`input_words`: each distinct text cell, its vector from the bundle's source once read), each joined column's mapping (one table per column, `<source table>_<column>-<target table>_<column>`, listed in `_mappings`), the knowledgebase rows it reaches), table preparation (routes, cell candidates, reached rows; `chat.prepared_table`), the own-data workbook's preparation (`prepared_workbook`), the request's links (`RequestLinks`, built once per request by the linker the world layer registers) and the connected workbook's preparation (`connected_workbook`), and question-time knowledgebase reads | `engine/prepared.py` — every executor (the own-data path's verification and chosen plan, the deterministic plan, the decomposition) runs on its database; PostgreSQL holds conversations and the shared knowledgebase |
| Private reference validation, persistence, and request selection | `engine/master.py` |
| Runtime model bundle | `engine/data/`, pinned by `engine/data/weights_manifest.json` |
| Which knowledgebase table a request table's column joins, and which knowledgebase word each of its cells is (the typed column head on bge-m3, where the bundle holds one: 54 user-defined types; the Decisions API naming every column's type where it holds none; a column's type the most specific fired one, `engine/type_order.py`; the knowledgebase's word vectors and their calibrated floors; the Decisions API's choice where meaning leaves a cell; both checks, the head and half the column's cells, must pass) | `engine/kb_columns.py`, read at a table's preparation by `engine/knowledge_query.py:_route_table` and the cell resolvers (`engine/entities.py` `_city_matches`, `_name_matches`; `engine/knowledge_query.py` `_resolve_world_qids`); the per-serve typing record `engine/knowledge_typing.py` |
| The typed column head and word vectors: its columns (labelled by their items' Wikidata classes), fit, evaluation, frozen test sets (`regress/sets/kb_types`), vectors, floors and promotion | `training/kb_tables/` — `promote.py` the ONE writer of `engine/data/kb_table_head.{npz,json}` and `engine/data/kb_words/` |
| The SQL datatype readout (`/api/dimension`; no served answer reads it): each column's SQL type and its types' shares, PRIMARY KEY, knowledgebase type and row type, each cell's SQL type; no Postgres; no outside model where the bundle holds the typed column head, the Decisions API naming the column types where it holds none | `engine/dimension.py` over `engine/kb_columns.py` |
| Serving-faithful Spider evaluation | `spider/probe/full_eval.py` |
| Messy-question benchmark on the served path (real-shaped workbooks, gold computed from their rows, right / asked / wrong, frozen split in totals only) | `regress/run_messy.py`, `regress/messy_cases.py`, `regress/messy_workbooks.py` |
| The request's links (each routed column's mapping, entity columns, keys between the request's tables with their mappings, money columns and their rates), registered per served request | `engine/knowledge_bridges.py` (`request_links`, `link_request`), registered by `engine/knowledge.py:KnowledgeReasoner._serve`, over `engine/prepared.py:table_links` (the keys between the request's tables, which the Spider evaluator registers alone, having no knowledgebase); consumed only through `engine/prepared.py:RequestDatabase.links` |
| Dev replay of the Decisions path through the one selection (recorded answers only; exact parity with the committed reference, `regress/sets/dev_decisions/reference`; `--record --keep` for a kept change, which needs `--gate RECORD`, the keep gate's record (`regress/run_public.py --gate`), wherever the engine's files, the graders, the loaders, the importer, the set files or the settings are not the ones the reference was kept on, and which keeps a run that gives answers unmarked that its reference did not, on a set the mark formula is fitted on, only under a formula fitted on that run's decisions; `--upload [web|sidebar] --record` for each workbook as a client sends it, the browser importer's CSV of each worksheet (`regress/upload_sheets.js`; `sidebar`: the tab in view first, eight tabs a read), and `--unstyled --record` for each sheet whole without its row styles; `--served` for the served-entry measurement, each question through `KnowledgeReasoner.serve` and the retry its mark owes, on a live Postgres; the demo gate set with `--sets demo`, live links, or `--demo-maps` on the request databases built for the demo on 2026-11-18, `regress/sets/demo_maps`; the mark's sample, `regress/sets/fresh_mark`, answered only when named, `--sets freshmark`: walled, held to no reference, its run printing counts alone, its questions and records read by programs and opened by no one for development) | `regress/run_dev_decisions.py` |
| The evaluation sets: every set's loader and grader, the one reading every grader takes a result's answer by (which cells of its rows are the answer, and the number each is), the public datasets' pinned fetch, the recorded API answers by body hash (`CallStore`), and our own sets and records, so a clone reproduces every recorded measurement | `regress/eval_sets.py` and `regress/sets/` (its README); the answer's reading, which every grader reads a result through: `regress/answers.py`; the graders the datasets publish, as written: `regress/wtq_evaluator.py`, `regress/databench_compare.py`; the frozen fresh set's read at a launch gate, through the served entry, totals only: `regress/run_frozen.py` (its reports in `regress/sets/frozen_reads/`) |
| The archive: what git cannot hold (experiment data and records, the retired readers' artifacts, Enron-derived workbooks, other checkouts' training data, checkpoints, code no remote held), one private Hugging Face dataset of zstd tar parts pinned by sha256 and Hub commit; `fetch` restores a group, `pack` adds one; code reads archived data through `archived()` | `training/archive.py` and `training/archive.json` |
| The public benchmark: the engine alone, as served, Gemini 4 Neon and Claude Opus 5.5 on DataBench test and committed WikiTableQuestions test samples; the training find set read for diagnosis | `regress/run_public.py` |
| Hermetic own-data planner regression suites | `tests/test_answer.py`, `tests/test_program.py` and `tests/test_connected.py` (the Decisions path with a fake transport and backbone; the connected catalog) and `tests/test_sql_ast.py` (AST, selection plumbing) |
| Workbook and reference-data browser lifecycle | `web/public/lib/workbook.js` |
| Sheets-as-reasoning derivation contract (step grammar, naming, rendering rules) | `docs/SHEETS_AS_REASONING.md` — every view emitter (`engine/deterministic/`) and `web/public/lib/workbook.js` follow it; fix the path, never fork the grammar |
| The Prereasoner API's per-key question count, the billing record (each API key's answered questions by month in `chat.api_usage`, chat migration 13; its first 100 free, the rest billable; one count when a turn delivers an answer) | `engine/api_usage.py` — counted only through the engine's `POST /api/usage/question`, called only by `orchestrator/server.py` `_api_turn`; read by `python -m engine.api_usage` |
| Per-request phase timing (the ONE `[timing]` line per served request) | `engine/request_timing.py` — instrument by calling its `span`/`count`/`mark`; do not add a second timing mechanism, and never log prompts, cells, questions or tokens |
| Dataset-semantics op grammar, validation, replay, application, and transport trust (docs/DATASET_FORMATTER.md) | `engine/dataset_semantics.py` — the closed two-op v1 grammar; `engine/dataset_attestation.py` — authenticated orchestrator-to-engine transport; persistence via `engine/conversations.py:{load,append}_dataset_ops` (chat migration v4); emission ONLY by the existing orchestrator tool round; never a second op grammar or a model-rewritten dataset |

There is no world route (owner, 2026-12-13): every question is the reader's, the one selection
(`engine/tables.py:TableQuery.select_query`) over the workbook the request's links connect, served by
`engine/knowledge.py:KnowledgeReasoner.serve`; a compound question goes through `engine/decomposition.py`.
`spider/probe/full_eval.py` and `regress/run_regression.py` call the same selection. Do not reintroduce a
second route, a routing predicate or a composed-view planner beside the reader.

If this map becomes inaccurate, update it in the same change that moves
ownership. Moving ownership means migrating all callers and deleting the old
owner; it does not mean adding another owner.

## Before editing: write the change contract

Before changing files, state this short contract in the task response:

```text
Goal:
Production owner being changed:
Files to modify:
Files/paths to remove:
Behavioral invariant:
Baseline and acceptance metric:
Tests/evaluation to run:
```

Then inspect before inventing:

1. Run `git status --short` and preserve unrelated user work.
2. Read the relevant owner, its callers, tests, and current documentation.
3. Use `rg` to find every implementation, symbol, route, config key, artifact
   path, and benchmark path for the responsibility.
4. Decide whether the change extends the owner or replaces it.
5. If replacement would leave two paths alive, stop and define the migration
   and deletion in the contract before coding.

Do not begin a new phase while the previous phase has temporary modules,
duplicated logic, stale flags, unregistered tests, or unclassified artifacts.
Consolidation is part of each phase, not a future cleanup phase.

## One implementation rule

- Modify the current owner in place when its abstraction is still correct.
- Extract a shared module only when two legitimate callers need the same
  behavior. Both callers must use it in the same change.
- A replacement must migrate all callers and tests and delete the replaced
  code, flags, artifacts, and documentation in the same coherent change.
- Do not add names such as `v2`, `new`, `old`, `legacy`, `backup`, `final`,
  `fixed`, `experimental`, or phase numbers to production code or artifacts.
- Do not add a second planner, ranker, router, evaluator, training pipeline,
  model loader, endpoint, or model bundle for comparison.
- Experiments belong outside production imports and must have an explicit
  expiry: promote one implementation or delete the experiment.
- Do not preserve dead code in comments or commented-out blocks. Git is the
  archive.
- Do not add broad `try new_path; except: old_path` fallbacks.
- Compatibility shims are allowed only for a real external contract. Record
  the consumer, removal condition, and removal date in `DECISIONS.md`.
- Do not copy constants or routing predicates with a "keep in sync" comment.
  Extract and import the shared definition.
- Existing historical naming or layout debt does not justify adding more, and
  must not be opportunistically rewritten outside the current task.

## SQL planner and routing rules

- No model writes SQL. Encoder-only readers read each question beside its schema as named
  readings, the deterministic builder makes every served query a typed AST from them, and the
  readers' re-scorer and refusal choose among the built candidates that run. Raise accuracy through
  the readers (data, training, decoding) and the builder, never by adding a SQL-generating model, a
  generative model in selection, or a second selection path. An external closed-choice model
  (probabilities over options the engine built, no generated text) may take the readers' place in
  reading a question and choosing among the built candidates; it enters production only by replacing
  them in one migration under the one implementation rule, never as a path beside them. One written query
  is the owner's exception (2026-11-21): the retry (`engine/retry.py`), for an answer the choice holds very
  likely wrong or one the person retries, never for a decided answer and never as a second selection. No model
  judges the choice (owner, 2026-11-27; a second judge set the mark from 2026-11-26 until then). No
  question-specific word lists or
  patches: a rule in the decoder or builder must be generic semantics (dates, a pinned column, list
  marks) that hold across schemas.
- The typed AST is the only own-data SQL representation. New SQL behavior must
  be expressed as typed AST nodes, constraints, expansions, and renderer
  support, with focused tests.
- A dual-emitter operation must be represented once in `AnalysisPlan`, implemented by both
  deterministic emitters, and covered by an execution parity test. Generated Python must expose
  named feed-forward stages and operator calls; it may not hide the computation behind reflection
  or model-authored runtime behavior.
- Serving and evaluation share the one selection. The evaluator may inject
  dependencies, but it may not reimplement it.
- Do not add question-specific lexical patches. Fix a named failure family and
  add positive, same-profile contrastive, and negative regression cases.
- Search and ranking must remain deterministic: stable candidate construction,
  explicit tie-breakers, no hash-order dependence, and fixed seeds wherever a
  seeded component exists.
- Execution success is a validity signal, not proof that the SQL is correct.
  Measure candidate-pool recall separately from top-1 ranking and routing.
- Do not use Spider gold SQL, gold tables, or answer-derived information in a
  serving decision. `whole_db` is the standard headline configuration;
  `gold_tables` is an explicitly labeled oracle ablation.

## Model and training rules

Do not train merely because accuracy regressed. First classify the regression
with serving-faithful ablations as routing, schema selection, candidate recall,
ranking, execution, model signal, or evaluation error.

Training requires an explicit user request in the current task and a written
experiment contract containing:

```text
Hypothesis:
Frozen baseline artifact and hash:
Training data source, version/hash, and split:
Objective and changed variables:
Seed(s):
Offline acceptance gates:
Serving/Spider regression gates:
Candidate output directory:
Promotion and rollback procedure:
```

The following are mandatory:

- Run one controlled experiment per hypothesis. Do not repeatedly retrain while
  also changing code, data, objective, and evaluation.
- Never train into `engine/data/`. Candidate weights go only to
  `training/<package>/data/experiments/<experiment-id>/` (as
  `training/readers/data/experiments/<experiment-id>/`), which are disposable and
  gitignored.
- Never overwrite the promoted runtime bundle during an experiment.
- Never create `backup`, `old`, numbered, or side-by-side production model
  directories. A manifest and immutable hashes identify versions.
- Compare a candidate and baseline with the same code, data split, evaluator,
  configuration, and seeds.
- Record failed experiments as compact metrics and provenance, not duplicate
  checkpoints in the repository.
- Promotion is a separate, explicit action. It requires all gates to pass,
  explicit user approval, an atomic replacement of the one runtime bundle,
  an updated `weights_manifest.json`, and rollback instructions.
- Do not upload weights, publish a model, push, or deploy unless the user
  explicitly requested that action in the current task.

Changing model size is an experiment, not an architectural shortcut. A larger
encoder must beat the current model under the same controlled contract and must
justify its latency, memory, startup, and deployment costs.

## Evaluation and evidence rules

- Capture the baseline before changing behavior.
- Evaluate through the production entry point. Do not maintain a simplified
  evaluator implementation of serving behavior.
- Invalidate cached predictions when any serving code, routing code, model
  artifact, schema input, or evaluator contract changes.
- Every saved result must include the code commit, dirty-worktree state,
  evaluator/configuration, dataset identity, artifact hashes, and key flags.
- Never refresh only the aggregate JSON while leaving per-example results or
  documentation stale.
- Report denominators and absolute counts with percentages.
- For routing changes, report the transition matrix: wins, losses, unchanged
  correct, and unchanged wrong.
- For planner changes, report top-1 accuracy, candidate-pool recall, and useful
  strata such as schema width and failure family.
- Never describe `gold_tables` as standard Spider or compare it directly with
  gold-blind systems.
- Treat committed benchmark results as evidence, not runtime input.

## Test and validation rules

Tests must exercise the production owner. A copied test-only implementation is
not coverage.

Minimum validation:

- Planner/selection change: `python -m tests.test_answer`, `python -m tests.test_program` and `python -m tests.test_sql_ast`, and `python -m regress.run_dev_decisions` (cache-hit parity) when the Decisions path's records change
- Served-entry change (`engine/knowledge*.py`): `python -m tests.test_query_contract` and `python -m tests.test_calculations`
- General Python change: `python -m compileall -q engine db training tests orchestrator mcp_server`
- Repository-wide change: `python -m tests.run_all`
- Spider behavior change: fresh serving-faithful `whole_db` evaluation; add
  `gold_tables` only when the oracle ablation answers a specific question
- MAJOR PRODUCTION RELEASE: every shipped demo dataset, driven in CHROME against
  the deployed site — `prompt.txt` first, then every `eval.txt` follow-up in the
  SAME conversation, checking each answer

## Demo-dataset release gate (prompt.txt + eval.txt)

Every directory under `web/public/dataset/` ships two files, and both are contracts:

- `prompt.txt` — the question the home page prefills.
- `eval.txt` — the ordered follow-ups for that same conversation, one per line as
  `[chat:] <question> => <expected>`. `~` compares within `FX_TOLERANCE` (ECB rates
  move daily). `chat:` marks conversational SHORTHAND ("how about Belgium?") that only
  the orchestrated path can resolve — `tests.test_datasets` skips those and the Chrome
  pass is what verifies them.

Rules:

- A new dataset directory MUST ship `prompt.txt`, `eval.txt`, and an entry in
  `tests/test_datasets.py:EXPECTED`. The suite fails on a dataset missing any of them.
- Expected values are DERIVED FROM THE CSVs independently of the engine. Never paste an
  engine answer in as its own expectation — that proves reproducibility, not correctness.
- `python -m tests.test_datasets` (live Postgres) runs prompt + non-`chat:` follow-ups
  through the production entry point on every repository-wide run.
- A major release additionally runs ALL datasets in Chrome against the deployed site,
  including the `chat:` follow-ups. This is the gate that exercises the orchestrated
  path, conversation state, and the browser — and it must be run against an EXISTING
  conversation as well as a fresh one. A serving-role migration once left older
  per-tenant schemas admin-owned; every fresh-conversation test passed while 78 live
  conversations and all reference-data saves returned 500 (see `DECISIONS.md`).

Run focused tests while developing and the full applicable set before claiming
completion. Report skipped live suites as skipped; do not call a partially
skipped run a full pass.

Every bug fix needs a regression test that fails for the observed reason.
Register tests in the repository's explicit `TESTS` lists where required.

## Definition of done

Before finishing:

1. Run `git diff --check`.
2. Review `git diff` for accidental generated files and unrelated edits.
3. Use `rg` to confirm removed symbols, paths, flags, and artifact names have no
   live callers or stale documentation.
4. Confirm there is exactly one production owner and one promoted artifact for
   each changed responsibility.
5. Delete superseded code, wrappers, configs, tests, checkpoints, and docs.
6. Update `docs/ARCHITECTURE.md`, `DECISIONS.md`, or
   `spider/results/RESULTS.md` only when their facts changed.
7. Run and report the applicable tests and evaluations with exact results.
8. Show the final `git status --short` and distinguish pre-existing files from
   files changed by this task.

Do not claim "clean", "complete", "production-ready", or "no regression"
without satisfying this checklist. If a required item cannot be completed,
state the precise gap and leave the repository in one coherent state.

## Actions requiring confirmation

Ask before:

- introducing a second production path or temporary compatibility path;
- changing the ownership map or public API;
- training or promoting a model;
- committing generated benchmark output;
- deleting user data or unrelated work;
- committing, pushing, publishing, or deploying.

When a request appears to require one of these actions, explain the single-path
design and migration first. Do not silently accumulate another version.
