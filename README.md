# Prereasoner

Prereasoner answers questions about your tables, and shows how it got each answer.

Large language models store what they know in thousands of unnamed dimensions. Nobody can say which
of them holds "France". Prereasoner works the other way: its data is typed in SQL's own terms. A cell's
type is an SQL type, a thing a column names is a row of a knowledgebase table (a user-defined type such
as `city` or `country`), and a key is a PRIMARY or FOREIGN KEY. Facts come from
[Wikidata](https://www.wikidata.org/) and other publisher releases stored in a database, not from model
weights. The engine turns a question into a typed SQL query the
database runs, so each step of an answer can be checked.

[Website](https://prereasoner.com/) | [Try it](https://chat.prereasoner.com/)

## A Question The Sheet Cannot Answer On Its Own

The home-page workbook is an `orders.csv` file with a `city` column and an amount in each order's own
currency. It has no `country` column. The question is:

> total amount in France in US dollars

Plain SQL cannot filter by country, because the sheet has no country column. An LLM could guess that
Paris is in France, but it reads that from unnamed dimensions you cannot inspect. Prereasoner does
it as a join:

1. Each `city` cell is resolved to a Wikidata entity (Paris → `Q90`) by exact lookup, with an
   embedding search as a fallback. The matches are stored in a bridge table for the conversation.
2. The bridge joins the `knowledgebase."city"` table on that ID, and the query keeps the rows whose
   city is in France.
3. Each amount joins the European Central Bank's published rate for its `(currency, date)` pair.
4. The database computes `SUM(amount * rate_to_usd)`.

The answer comes with the SQL, the resolved entities, every intermediate table, and the source
release the rates came from. If a city does not resolve, or a rate is missing for a date, the answer
says so instead of guessing.

## Datatypes In SQL's Terms

Think of colour in CSS. `rgb(165, 42, 42)` describes brown with three dimensions that everyone has
agreed to name. Prereasoner names data with the vocabulary SQL already agreed on. A cell's base type is
an SQL type read by a parser (`INTEGER`, `NUMERIC`, `DATE`, `TIMESTAMP`, `BOOLEAN`, `TEXT`). A
knowledgebase table such as `city` or `country` is a user-defined type, and Wikidata items are its rows.
A cell that writes several values together ("Adair County, Kentucky") is a row type, and the keys between
tables are PRIMARY and FOREIGN KEYs.

What runs today:

| Component | What it is | What it decides |
|---|---|---|
| Text vectors | Option 1 (the default): Gemini Embedding 2 via Vertex AI. Option 2: stock bge-m3 in the engine's process. See [Two Options](#two-options). | Which workbook terms resemble the question |
| Column typing | The parser determines SQL types. Option 1: the Decisions API names each column's knowledgebase type. Option 2: the typed column head names it. | Which knowledgebase tables can join a column after the engine checks the values (`engine/kb_columns.py`) |
| Decisions path (own data) | The compiler reads each sheet. The engine builds closed questions and runs candidate programs. The Decisions API assigns probabilities to the options. | Which reading and result to show. The engine computes the answer's confidence mark. |
| Retry (own data) | Gemini 4 Neon writes one SQLite query over the workbook, in the background, for an answer the choice holds very likely wrong or one the person retries; guarded, read-only, shown with its SQL | The answer to a question the decoder's programs did not read |
| Program decoder and typed SQL | A deterministic decoder that builds the most probable programs of the reading, each lowered to a typed syntax tree over one table | The candidate queries themselves |
| Execution | PostgreSQL, plus a generated Python program that mirrors the SQL for supported shapes | The numbers |

The decoder builds every own-data program from the reading, each candidate runs on your tables, and the
choice weighs the ones that returned rows, per answer; no model writes those queries. The answer shows the
query and how the question was read. Every answer appears at once with one of four marks, from the engine alone:
very likely correct, likely correct, likely wrong or very likely wrong, by the choice's own probability of it. A
click on the mark shows the reason. One marked very likely wrong is retried in the background while the question
box stays open: Gemini 4 Neon writes one SQLite query over the workbook, and its answer, shown with its SQL, takes
the first one's place in view.

The optional chat service uses Gemini to make follow-up wording explicit and request engine operations.
It sends schema metadata, bounded recent user questions and saved analysis questions. It sends no source
rows, computed answer values or earlier assistant replies. One deterministic renderer presents engine
results on both chat and direct-query surfaces. Explicit reference-table generation is a separate Gemini action.

### The Cost Of Naming

Named dimensions give up some of what a model could represent with unnamed ones. The current
version pays that cost in three visible ways:

- **A closed set of types.** A column is one of six SQL types, or holds one of the knowledgebase's
  entity tables. Much less is named than an LLM represents; a column whose values name a kind of thing
  the knowledgebase has no table for joins nothing.
- **A type needs data.** A user-defined type is a knowledgebase table, so a kind of thing with no public
  data source yet has no type. Facts come from Wikidata, the ECB, GeoNames, IANA, CLDR, CDC, NLM and the
  other releases listed in [docs/SOURCE_DATA.md](docs/SOURCE_DATA.md).
- **Supported questions.** The program language represents operations over structured data,
  including filters, aggregates, groups and ranks. See [the program definitions](engine/program/language.py).

The project is open source so that this vocabulary can grow the way the periodic table did, one
type at a time. [docs/RESEARCH.md](docs/RESEARCH.md) gives the research position and its
limits. [docs/MODEL_CARD.md](docs/MODEL_CARD.md) gives the exact models, artifacts, and metrics.

## Two Options

You choose where the engine reads meaning from with one deploy setting, `VECTORS`
([engine/config.py](engine/config.py)). Everything else is the same in both: the sheet compiler, the
decoder, the typed SQL, the four marks and the Gemini 4 Neon retry.

| | Option 1 | Option 2 |
|---|---|---|
| `VECTORS` | `gemini-embedding-2` (the default) | `bge-m3` |
| Text vectors | Gemini Embedding 2 on Vertex AI | Stock bge-m3, run by the engine on a CPU or a GPU |
| A column's type and the keys between tables | The Decisions API names them | Our typed column head and key head name them. The Decisions API is asked only about a column the head leans to but does not name. |
| Models of our own | None. The image installs no torch. | The typed column head (54 named types) and the key head |
| Dependency lock | `requirements.lock.txt` | `requirements-bge-m3.lock.txt` (CPU) or `requirements-gpu.lock.txt` (CUDA) |
| Runtime bundle | `python -m engine.fetch_weights` installs it | Its own bundle: the two heads and the knowledgebase's word vectors on bge-m3, written by `training/kb_tables/promote.py` |
| Roadmap step | [Interpretable query](#2-interpretable-query-option-1) | [Interpretable data type](#3-interpretable-data-type-option-2) |

Production runs Option 1. The bundle records which vectors it was built on. The engine refuses to
start when `VECTORS` names other vectors.

## Open Source Roadmap

Each step below makes one more part of the reasoning interpretable. Under each step is its accuracy on
500 HiTab test questions, asked of real report tables from Statistics Canada and the US National Science
Foundation.

Every step answers the same question: sales in France in US dollars. Your `orders.csv` has a `city`
column but no `country` column. Its orders are Paris €840, Strasbourg €400 and Kehl €310. Kehl is a
German town across the Rhine from Strasbourg. The right answer counts Paris and Strasbourg: €1,240, or
$1,327.30 at the ECB's rate of €1 = $1.0704.

| Step | Who decides what the columns hold | Who picks the SUM, the filter and the join | HiTab test |
|---|---|---|---|
| 1. LLM black box | The LLM, out of sight | The LLM, out of sight | Claude Opus 5.5: 78.0% right |
| 2. Interpretable query (Option 1) | The Decisions API | The Decisions API, from options the engine lists | 84.2% right |
| 3. Interpretable data type (Option 2) | Our named dimension model | The Decisions API, from options the engine lists | 84.2% right |
| 4. Interpretable logic | Our named dimension model | Our named dimension engine | Planned |

### 1. LLM black box

An LLM reads Paris, Strasbourg and Kehl and picks which ones are in France from what it knows. You
can't see how it counted Kehl or which exchange rate it used, so you have to trust that it knows. Only
the answer comes out.

### 2. Interpretable query (Option 1)

Prereasoner turns your question into a SQL query you can read. The engine lists the options, such as
SUM of `amount`, the country France and US dollars. The Decisions API reads your question and your
columns and gives each option a probability. It writes no text and no SQL. Rules build the query from
its picks, so the SQL shows you how your English was understood: "Sales" becomes `SUM(amount)`, "in
France" becomes `country = 'France'` and "in US dollars" multiplies each amount by its USD rate.

### 3. Interpretable data type (Option 2)

In Option 1 the Decisions API still decides what each column holds, so it decides which cities are in
France. In Option 2 our named dimension model takes that over. The typed column head types the `city`
column as a place. The engine then looks up each city's country in the Wikidata-derived knowledgebase,
where Kehl is in Germany. It joins the exchange rate, keeps the orders from France and converts each
amount to US dollars. Each step is a sheet you can open: enriched, exchange rates, filtered and
calculated.

### 4. Interpretable logic (planned)

Even with readable data types, the Decisions API still picks the SUM, the filter and the join. Next, our
named dimension engine picks them too. Data types, joins, filters and functions such as SUM and AVERAGE
all become named dimensions you can inspect: `city` becomes Country, then France; `amount` becomes USD,
then SUM. Our own engine replaces the Decisions API completely.

## What Is Deterministic

With the same inputs, configuration, database snapshot and recorded model responses, the engine
can replay the same calculation. Live responses can change the interpretation or ranking.
[Accuracy Boundary](#accuracy-boundary) describes the limits.

The answer is computed by a deterministic program. The supported subset of query shapes compiles one
immutable plan into both SQL and readable SQLAlchemy/Python, made of named `View` stages and operator
calls. Small inputs run the Python; larger inputs run the SQL; a verification mode runs both and
compares every stage. The workbook URL can choose with `?use=sql`, `?use=py`, or `?use=both`. The
default `auto` policy uses Python up to 10,000 estimated input rows and SQL above that. Shapes outside
the subset run as SQL; an explicit `py` or `both` request for them returns an error rather than a
silent fallback. See [the execution contract](docs/DETERMINISTIC_EMITTERS.md).

A conversation can keep several named analysis workbooks over the same tables. A refinement such as
"in US dollars" adds a revision to the current workbook; a different question such as "top selling
products" starts another. A follow-up that drops a filter ("now for Lyon" after "orders in Paris")
also drops that word from the workbook's name. Each saved revision restores its exact SQL, rows,
sources, and, where the shape is supported, the generated Python and its hashes.

## Start Here

**Run a calculation without credentials.** Use Python 3.11 in a virtual environment and install
the [test dependencies](docs/GETTING_STARTED.md#2-install). Paste the following into Python from
the repository root. This example starts at the typed calculation, so it needs no model or database
server. The workbook compiler reads the sheet and the engine checks the SQL and Python results.

```python
from engine.program.catalog import Catalog
from engine.program.execute import run_dual
from engine.program.language import Agg, Col, Equals
from engine.program.names import SUM
from engine.program.output import formula, read_as
from engine.program.store import RequestTables
from engine.sheet import compile_workbook, workbook_from_json

rows = [["Region", "Passengers"], ["Intl", 5], ["Dom", 50], ["Intl", 6],
        ["Intl", 7], ["Dom", 40]]
book = workbook_from_json({"name": "Flights", "tabs": [{"name": "Traffic", "rows": rows}]})
catalog = Catalog.from_model(compile_workbook(book))
tables = RequestTables(catalog)
table = catalog.tables[0].id
international = Equals(Col(table, 0), "intl")
total = Agg(SUM, Col(table, 1), table, (international,))
print(read_as(total, catalog))
print(formula(total, tables))
print(run_dual(total, tables).rows)
```

The international flights carry **18** passengers. Changing the first 5 to 9 should give 22.
Changing the domestic 50 should leave the total unchanged.

**Full service setup.** `python -m engine.fetch_weights` downloads the public runtime bundle
(about 470 MB, no account or token) and checks every file against the pinned hashes. See
[runtime artifacts](engine/data/README.md), then [Install On A Local Machine](#install-on-a-local-machine).

The [documentation map](docs/README.md) shows what runs today, what is opt-in, and what is planned.
The core path for a new contributor:

1. [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) - install, run the public-checkout tests, find the code.
2. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) - follow a request from upload to result.
3. [docs/PROMPT_TO_SQL.md](docs/PROMPT_TO_SQL.md) - follow one question to its typed query.
4. [docs/DETERMINISTIC_EMITTERS.md](docs/DETERMINISTIC_EMITTERS.md) - the matching SQL and Python programs.
5. [docs/TESTING.md](docs/TESTING.md) - choose the right test for a change.
6. [CONTRIBUTING.md](CONTRIBUTING.md) - change discipline and pull-request evidence.

## Deploy To Google Cloud

One click, into your own Google Cloud project. It deploys the engine and chat services to Cloud Run,
publishes the UI to Firebase Hosting, and loads the world database from a versioned seed.

[![Open in Cloud Shell](https://gstatic.com/cloudssh/images/open-btn.svg)](https://shell.cloud.google.com/cloudshell/editor?cloudshell_git_repo=https%3A%2F%2Fgithub.com%2FManiDoraisamy%2Fprereasoner-data&cloudshell_git_branch=v0.2.23&cloudshell_tutorial=deploy%2Fgcp%2Fcloudshell-tutorial.md&cloudshell_workspace=.&show=terminal)

**Nothing to configure afterwards.** Sign-in is set up for you, chat runs on Vertex AI Gemini
through the service account, and the deployment creates the engine's Gemini API key in Secret Manager
itself: no keys to enter, no console steps. You supply a Google login, a project, and a billing account.

It takes about 30 minutes and costs roughly **$90/month** while it runs, almost all of it Cloud SQL.

The button installs the last release whose guided install passed its launch test
([docs/COMMUNITY_LAUNCH_TEST.md](docs/COMMUNITY_LAUNCH_TEST.md)), `v0.2.23`. That release predates the
design this README describes: its own README at the tag says what it runs. The button moves to the
current release once that release passes the same test.

To remove it:

```bash
bash deploy/gcp/deploy.sh --project <PROJECT_ID> --destroy
```

[Deployment contract](deploy/gcp/README.md) (cost, teardown, how sign-in works) ·
[Release gate](docs/COMMUNITY_LAUNCH_TEST.md) ·
[Local dev setup](#install-on-a-local-machine) (contributors; Docker Compose and a Google Cloud project)

## How A Request Works

```text
browser, chat service, or MCP client
        |
        | tables + question + authenticated conversation
        v
engine/server.py                 HTTP/auth/request adapter
        |
        +--> engine/request_validation.py
        |                       canonical table names and bounded request shapes
        |
        +--> engine/master.py    validates and selects relevant private references
        |
        v
engine/knowledge.py              one serving entry point
        |
        +--> own-data path: the Decisions API answers closed questions over options
        |       the engine built, the decoder builds programs (typed ASTs), the verifier
        |       runs them, one choice per answer: served at once with one of four marks;
        |       one very likely wrong is retried in the background by a written query
        |       (engine/retry.py, Gemini 4 Neon)
        |       engine/tables.py (select_query), engine/program/, engine/sheet/,
        |       engine/sql_ast.py, over the workbook the request's links connect
        |       (a place's country, a city's population, an amount in another currency:
        |       engine/knowledge_bridges.py, engine/knowledge_query.py)
        v
supported shared-plan subset: bounded Python/SQL execution and optional parity
other shapes: SQL execution; explicit Python/verification rejects the fallback
        |
        v
engine/provenance.py + inspectable trace
```

The planner sees uploaded tables and selected reference tables in the same typed format.
`engine.relations` owns the relationship graph: `discover_fks` infers edges from request data, and
`relate(..., explicit_fks=...)` validates trusted edges from reference enrichment. Client payloads
cannot declare trusted edges. Public world joins are separate because they need entity-to-QID
grounding.

## Data And Isolation

One PostgreSQL database contains:

| Scope | Schema | Purpose |
|---|---|---|
| Curated shared serving projections | `knowledgebase`; `public.settlement` | Resolver index, taxonomy, Wikidata-derived entity and place tables, and the release-labelled ECB daily exchange-rate projection. These are derived runtime schemas, not source owners |
| Synchronized reference sources | `iana`, `cldr`, `google_libphonenumber`, `geonames`, `ecb`, `ec_tedb`, `nager_date`, `cdc`, `nlm_cde` | Immutable or bounded source snapshots. See `docs/SOURCE_DATA.md` |
| Conversation | `c_<32hex>` | Uploaded tables and world-resolution bridges for one authorized conversation |
| Application | `chat` | Conversation ownership, working-table manifests, named analyses, and immutable workbook revisions |
| User | `m_<md5(sub)>` | Private reference tables such as product-to-category or SKU-to-region |

The Google subject is verified server-side, and a conversation id is ownership-checked before it can
name a schema. A saved reference is never placed blindly on `search_path`: `engine.master.relevant_tables`
loads only references connected to the request by the foreign-key graph, and copies those bounded
rows into the planner's table set.

A reference table's first column is a non-empty, unique key; the other columns are attributes. The
browser saves changed references before a query, and the query stops if that save fails.

Storage is bounded and expires by inactivity: by default 1,000 conversations and 1 GiB of saved
state per user, 1 MiB per browser snapshot, 32 MiB per analysis snapshot, and 90 days of inactivity. A daily job
removes expired conversation schemas and traces.

The browser does not guess provenance from column names. The server returns one
`column_provenance` record per result column, with its operands and the publisher release IDs used.

## Install On A Local Machine

The full local installation runs the engine, the chat service, and PostgreSQL through Docker
Compose. Gemini is always on: chat and reference generation use Vertex AI in a Google Cloud project with
your application-default credentials (`gcloud auth application-default login`), and the engine's own-data
closed choices use the Gemini Developer API's Decisions endpoint with an API key. Set
`GOOGLE_CLOUD_PROJECT` and `GOOGLE_API_KEY` in the local `.env` file. The hermetic tests need neither.

Requirements:

- Python 3.11 (the supported local, CI, and container runtime)
- PostgreSQL 16 with `vector` and `pg_trgm`, or Docker
- runtime model artifacts in `engine/data/`

For planner, routing, enrichment, sync-parser, and migration work, the public CI dependencies are
enough:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install --require-hashes -r requirements-ci-windows.lock.txt
$env:RUN_ENGINE_TESTS = "0"
$env:RUN_ORCHESTRATOR_TESTS = "0"
python -m tests.run_all
```

The full service needs the runtime bundle ([engine/data/README.md](engine/data/README.md)) and
Docker Compose. Fetch the bundle, then seed the database before asking a question that needs
world facts:

```powershell
Copy-Item .env.example .env
# Set GOOGLE_CLOUD_PROJECT and GOOGLE_API_KEY in .env. On Windows also set GCLOUD_CONFIG_DIR.
python -m pip install huggingface_hub
python -m engine.fetch_weights
docker compose up -d db
docker compose --profile seed run --rm seed
docker compose up --build
```

Open the local UI at `http://localhost:8090`.

The default image uses Gemini Embedding 2. On Windows, set `GCLOUD_CONFIG_DIR` in `.env` to
the absolute path printed by `Join-Path $env:APPDATA gcloud` in PowerShell before starting Compose.

The guided Google Cloud deployment uses Vertex AI Gemini through its service account, and Terraform
creates the engine's Gemini Developer API key and keeps it in Secret Manager; it does not ask for a key.

Currency conversion uses the synchronized ECB release through the daily
`knowledgebase.exchange_rate` projection. Each published rate covers the following calendar days
until the next one, keeps its true ECB business date, joins each dated row on `(currency, date)`, and
reports the source release. A total or an average is converted row by row
(`SUM` or `AVG` of `amount * rate_to_target`). An uploaded rate table takes precedence, as the
user's own data.

Docker Compose exposes the engine on `http://localhost:8080` with the test-only principal
`localdev`. Once it is healthy:

```powershell
$body = @{
  tables = @(@{name="sales.csv"; data="product,amount`nHat,20`nCoat,80"})
  question = "total amount"
} | ConvertTo-Json -Depth 5
Invoke-RestMethod http://localhost:8080/api/reason -Method Post `
  -Headers @{Authorization="Bearer dev"} -ContentType application/json -Body $body
```

The expected total is **100**. Inspect the returned calculation and source rows.
For native Python, the Firebase emulator, and database seeding, see
[docs/GETTING_STARTED.md](docs/GETTING_STARTED.md).

## Tests

Fast checks that need neither weights nor Postgres:

```powershell
python -m tests.test_answer
python -m tests.test_sql_ast
python -m tests.test_deterministic_emitters
python -m tests.test_calculations
python -m tests.test_analysis
python -m tests.test_master_ingest
python -m tests.test_enrichment
python -m tests.test_source_sync
python -m tests.test_app_migrations
python -m tests.test_request_limits
python -m tests.test_conversations
python -m tests.test_provenance
node web/tests/workbook_reference.test.js
npm ci
npm run test:browser
python -m ruff check engine db deploy training tests orchestrator mcp_server regress spider world_eval --select F,E9
python -m compileall -q engine db deploy training tests orchestrator mcp_server regress spider world_eval
```

The repository-wide runner runs the hermetic suites, then the live suites whose prerequisites are
present:

```powershell
python -m tests.run_all
```

A skipped live suite is reported as a skip, not as a pass. Every demo workbook under
`web/public/dataset/` ships a `prompt.txt` and an `eval.txt` of follow-up questions with expected
answers derived from the CSV files; `python -m tests.test_datasets` runs them against a live database.

## Repository Map

| Path | Owner |
|---|---|
| `engine/` | Runtime typing, planning, grounding, execution, auth, conversations, and references |
| `engine/enrichment/` | Deterministic intent, source policy, request-local reference materialization, and replay manifests |
| `web/` | Workbook UI, Firebase Hosting configuration, demo datasets, and browser tests |
| `orchestrator/` | Optional chat service; it presents engine results and does not write numbers |
| `mcp_server/` | MCP adapter over the same engine API |
| `sheets-addon/`, `excel-addon/` | Google Sheets and Excel add-ons; they call the hosted chat service |
| `db/` | PostgreSQL schema, source synchronization, migrations, and grants |
| `training/` | Model training and calibration (the encoder, the typed column head, the key head, the sheet compiler) and the training-data factory; never imported by serving |
| `tests/` | Hermetic and live integration suites |
| `spider/` | Serving-faithful Spider evaluation and recorded results |
| `docs/` | Architecture, developer guides, testing, research, and training |

## Accuracy Boundary

Determinism does not remove ambiguity, misread questions, shapes the readings form cannot hold,
ranking errors, missing world data, or wrong relationship inference. Accuracy work is split into
measured stages: routing, table selection, candidate-pool recall, top-1 ranking, refusal, execution,
and evaluation.

Every answer the engine decides is a program its decoder built; no model writes that SQL. The engine never asks
back for its own uncertainty. An answer it is unsure of is served with a warning mark, and one it holds most likely
wrong is retried: Gemini 4 Neon writes one SQLite query over the workbook (`engine/retry.py`), guarded, run
read-only and shown with its SQL. A click on a mark shows the reason and a Retry. The person is asked only when the
retry finds the sheet does not hold what the question asks. See the [benchmark counts and
retry definitions](docs/TESTING.md#reading-the-benchmark-results) for each evaluation set.
Historical results, including Spider, are in
[spider/results/RESULTS.md](spider/results/RESULTS.md); the program language reads a table and the columns its
keys and knowledgebase links reach, so a Spider question that needs a many-to-many join or a set operation is
answered by the retry or marked.
`gold_tables` results are an oracle ablation, not a Spider comparison. See
[docs/SQL_AST.md](docs/SQL_AST.md).

## License

[GNU AGPL-3.0-only](LICENSE). You may use, change and share Prereasoner, keeping its copyright and license
notices. If you share a changed copy, or run one as a service that other people use over a network, you must offer
them its source code under the same license. Models, knowledge data, and dependencies keep their upstream terms; see
[THIRD_PARTY.md](THIRD_PARTY.md). Citation metadata is in [CITATION.cff](CITATION.cff).
