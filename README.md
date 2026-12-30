# Prereasoner

Prereasoner answers questions about your spreadsheets and CSV files. It turns each question into a SQL query you
can read, runs it on your data and shows you the query, the rows it used and how likely the answer is to be right.

An LLM stores what it knows in thousands of unnamed dimensions. Nobody can say which of them holds "France".
Prereasoner keeps its knowledge where you can see it: in database tables built from
[Wikidata](https://www.wikidata.org/), the European Central Bank and other public sources. When a question needs a
fact your sheet doesn't have, such as a city's country, the query joins that table. You can open the rows it used.

[Website](https://prereasoner.com/) | [Try it](https://chat.prereasoner.com/)

## How an answer is made

```text
your sheets and your question
        |
        v
sheet compiler        each tab becomes a typed table: its header, data rows, total rows, units and dates
        |
        v
links                 columns are joined to the knowledgebase and to exchange rates
        |
        v
reading               the engine lists what the question could mean and the Decisions API picks
        |
        v
typed candidates      rules build each reading as a typed SQL query, up to 50 of them
        |
        v
verification          each candidate runs and its result is checked against what the question asks for
        |
        v
choice and mark       one more closed question picks the answer and its probability gives the mark
        |
        v
SQL or Python         one plan, run as SQL or as readable Python
        |
        v
the answer with its sheets: the rows it used, the lookups, the rates and the calculation
```

## An example

Your `orders.csv` has a `City`, an `Amount` and a `Currency` column. It has no country column:

| City | Amount | Currency |
|---|---|---|
| Paris | 840 | EUR |
| Lyon | 400 | EUR |
| London | 310 | GBP |

You ask:

> Sales in France in USD?

Prereasoner answers in five steps:

1. **Read the sheet.** Each tab becomes a table. Each column gets a SQL type, such as `TEXT` for `City` and
   `NUMERIC` for `Amount`.
2. **Link the sheet to world data.** The `City` column is typed as a city. Each cell is matched by meaning to a city
   in the knowledgebase. Its cities and countries come from Wikidata, where Paris and Lyon are in France and London
   is in the United Kingdom. The `Currency` column holds currency codes, so each amount gets the European Central
   Bank's exchange rate for the currency in its row.
3. **Read the question.** The engine lists what the question could mean: which column to add up, which rows to keep
   and which currency to show. The Decisions API is a Gemini model that can only choose among the options it is
   given. It returns a probability for each option. Here it picks the SUM of `Amount`, the country France and US
   dollars.
4. **Build and run the query.** Rules turn those picks into a typed SQL query. No model writes it. Shortened, it
   reads:

   ```sql
   SELECT SUM(amount * usd) FROM orders JOIN cities USING (city) JOIN rates USING (currency) WHERE country = 'France'
   ```

   The query runs on a private SQLite database made for this one request.
5. **Show the work.** London is left out, so the orders from France add up to €1,240. At the ECB's rate of
   16 December 2026, €1 = $1.0704, you get $1,327.30 with its SQL. Each step is a sheet you can open: enriched,
   exchange rates, filtered and calculated.

An LLM converts at the euro rate from its training data. At €1 = $1.17 it answers $1,450.80. That rate can be months
old.

If a city can't be matched or a rate is missing for a date, the answer says which rows it left out instead of
guessing.

**Exchange rates.** Each ECB rate covers the days until the next rate is published. A total or an average converts
each row before it adds them up. If you upload your own exchange-rate table, it is used instead of the ECB's.

### Every answer comes with a mark

The answer appears at once with one of four marks: very likely correct, likely correct, likely wrong or very likely
wrong. The mark comes from the engine's own probability for the reading it chose. Click the mark to see why.

An answer marked very likely wrong is retried in the background. Gemini 4 Neon writes one SQLite query over your
tables. The query runs read-only and is shown to you. Its answer then takes the first answer's place. An answer
marked likely wrong has a Retry button that does the same. Prereasoner asks you something only when the sheet
can't answer the question.

The retry is the only place where a model writes SQL.

### Data typed in SQL's terms

Think of colour in CSS. `rgb(165, 42, 42)` describes brown with three dimensions that everyone agreed to name.
Prereasoner names data with the vocabulary SQL already agreed on:

- A cell's type is a SQL type found by a parser: `INTEGER`, `NUMERIC`, `DATE`, `TIMESTAMP`, `BOOLEAN` or `TEXT`.
- A kind of thing, such as a city or a country, is a user-defined type. It is a knowledgebase table and the
  Wikidata items are its rows.
- A cell that holds several values, such as "Adair County, Kentucky", is a row type.
- The links between tables are PRIMARY and FOREIGN KEYs.

The project is open source so this vocabulary can grow the way the periodic table did, one type at a time.

## Open source roadmap

Each step below makes one more part of the reasoning interpretable. Under each step is its accuracy on 500 HiTab
test questions, asked of real report tables from Statistics Canada and the US National Science Foundation.
[Current results](docs/CURRENT_RESULTS.md) gives each figure's revision, date and record.

### 1. Black box on GPU farm

**Claude Fable 5.2: 81.8% right**

Say, you ask for sales in France in USD. Your `orders.csv` has a city column, but no country column. An LLM reads
Paris, Lyon and London, with sales in euros and pounds, picks which ones are in France and converts euros to dollars
at the rate it learned in training. You can't see which rows it counted or which exchange rate it used, so you have
to trust that it knows.

### 2. Interpretable query on CPU

**84.2% right** as served, 85.2% for the first answer (v0.4.1, 2026-12-29)

Prereasoner turns your question into a SQL query you can read. The Decisions API reads your question and your
columns, then picks from the options Prereasoner lists, such as SUM of amount, France and US dollars. Rules
build the query from those picks, so the SQL shows you how your English was understood.

This is Option 1. It runs in production and it is the default: `VECTORS=gemini-embedding-2`. Gemini Embedding 2
supplies the text embeddings, so the engine runs no model of its own and needs no GPU.

### 3. Interpretable datatype on GPU

**84.6% right** as served, 83.2% for the first answer (9c7ad641, 2026-12-21)

The Decisions API still decides what each column holds, so it decides which cities are in France. Our named
dimension model takes that over. It types your city column as a place and looks up each city's country in
Wikidata. Then it joins the exchange rate, keeps the orders from France and converts each amount to US dollars.
Each step is a sheet you can open: enriched, exchange rates, filtered and calculated.

This is Option 2: `VECTORS=bge-m3`. The engine runs the bge-m3 embedding model and our column-typing model on your
own CPU or GPU. Their model files are not published yet.

### 4. Interpretable logic on GPU

Even with readable data types, the Decisions API still picks the SUM, the filter and the join. Next, our named
dimension engine picks them too. Data types, joins, filters and functions like SUM and AVERAGE all become named
dimensions you can inspect. Our own engine replaces the Decisions API completely.

## What is deterministic

The same question gives the same answer when everything else is held fixed: the data, the settings, the database
snapshot, the model files and the recorded model responses. A live call to the Decisions API can return different
probabilities, so a live run can pick a different reading. [Accuracy and limits](#accuracy-and-limits) says what can
still go wrong.

The calculation itself is a program, not a model. For the common query shapes, the engine writes the same plan twice:
as SQL and as readable Python (SQLAlchemy), split into named steps. Inputs up to 10,000 rows run the Python. Larger
inputs run the SQL. To choose, add `?use=sql`, `?use=py` or `?use=both` to the app's URL. `both` runs the two and
compares every step. A shape the Python side doesn't support runs as SQL. Asking for `py` or `both` on such a shape
returns an error instead of quietly running SQL. See [the execution contract](docs/DETERMINISTIC_EMITTERS.md).

A conversation keeps one workbook for each line of analysis. A follow-up such as "in US dollars" adds a revision to
the current workbook. A new question such as "top selling products" starts another workbook. Each revision keeps its
SQL, rows, sources and Python (where the shape has Python), so you can reopen it exactly.

## Start here

**Run a calculation without credentials.** Use Python 3.11 in a virtual environment and install the
[test dependencies](docs/GETTING_STARTED.md#2-install). From the repository root, paste this into Python. It starts
from a calculation that is already typed, so it needs no model and no database server.

```python
from engine.program.catalog import Catalog
from engine.program.execute import run_dual
from engine.program.language import Agg, Col, Equals
from engine.program.lowering import to_query
from engine.program.names import SUM
from engine.program.output import read_as
from engine.program.store import RequestTables
from engine.sheet import compile_workbook, workbook_from_json
from engine.sql_ast import render_query

rows = [["Region", "Passengers"], ["Intl", 5], ["Dom", 50], ["Intl", 6],
        ["Intl", 7], ["Dom", 40]]
book = workbook_from_json({"name": "Flights", "tabs": [{"name": "Traffic", "rows": rows}]})
catalog = Catalog.from_model(compile_workbook(book))
tables = RequestTables(catalog)
table = catalog.tables[0].id
international = Equals(Col(table, 0), "intl")
total = Agg(SUM, Col(table, 1), table, (international,))
print(read_as(total, catalog))
print(render_query(to_query(total, catalog)))
print(run_dual(total, tables).rows)
```

It prints:

```text
the total of Passengers on "Traffic" where Region is "Intl"
SELECT SUM("_t0"."c1_n") AS "value" FROM "_t0" WHERE ("_t0"."_role" = 'record' AND "_t0"."c0_f" = 'intl')
(('18',),)
```

The first line is how the question was read. The second is the SQL. `_t0` is the Traffic tab as the engine stores it:
`c0_f` is the Region column in lowercase for matching, `c1_n` is the Passengers column as a number and
`_role = 'record'` keeps the data rows, not the header or total rows. The third is the result: the international
flights carry 18 passengers. `run_dual` runs the SQL and the Python and checks that they agree. Change the first 5 to
9 and the result is 22. Change the domestic 50 and it stays 18.

**Run the full service.** `python -m engine.fetch_weights` downloads the public runtime files (about 470 MB, no
account or token) and checks each one against its pinned hash. See [runtime artifacts](engine/data/README.md), then
[Install on a local machine](#install-on-a-local-machine).

The [documentation map](docs/README.md) says what runs today, what is opt-in and what is planned. Read these in
order:

1. [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md): install, run the tests and find your way around the code.
2. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): follow a request from upload to answer.
3. [docs/PROMPT_TO_SQL.md](docs/PROMPT_TO_SQL.md): follow one question to its query.
4. [docs/DETERMINISTIC_EMITTERS.md](docs/DETERMINISTIC_EMITTERS.md): how one plan becomes both SQL and Python.
5. [docs/TESTING.md](docs/TESTING.md): which test to run for a change.
6. [CONTRIBUTING.md](CONTRIBUTING.md): how to make a change and what a pull request must show.

## Deploy to Google Cloud

One click deploys Prereasoner into your own Google Cloud project: the engine and chat services on Cloud Run, the
web app on Firebase Hosting and the world database from a versioned seed.

[![Open in Cloud Shell](https://gstatic.com/cloudssh/images/open-btn.svg)](https://shell.cloud.google.com/cloudshell/editor?cloudshell_git_repo=https%3A%2F%2Fgithub.com%2FManiDoraisamy%2Fprereasoner-data&cloudshell_git_branch=v0.4.1&cloudshell_tutorial=deploy%2Fgcp%2Fcloudshell-tutorial.md&cloudshell_workspace=.&show=terminal)

You need a Google login, a project and a billing account. There is nothing to configure afterwards. Sign-in is set
up for you. Chat uses Gemini on Vertex AI through the service account. The deployment creates the engine's Gemini
API key itself and keeps it in Secret Manager.

It takes about 30 minutes. It costs about **$90 a month** while it runs, almost all of it for Cloud SQL.

The button installs `v0.4.1`, the release this README describes. It installs with the same scripts as
`v0.4.0`, which passed the [install test](docs/COMMUNITY_LAUNCH_TEST.md) in a new Google Cloud project on 2026-12-29.

To remove it:

```bash
bash deploy/gcp/deploy.sh --project <PROJECT_ID> --destroy
```

[Deployment details](deploy/gcp/README.md) (cost, removal and sign-in) ·
[Install test](docs/COMMUNITY_LAUNCH_TEST.md) ·
[Local setup](#install-on-a-local-machine) (for contributors: Docker Compose and a Google Cloud project)

## How a request moves through the code

```text
browser, chat service, Sheets add-on or MCP client
        |
        | tables + question (+ conversation)
        v
engine/server.py        sign-in, request checks and the saved reference tables
        |               that connect to the request (engine/master.py)
        v
engine/knowledge.py     the one entry point: links the tables to world data
        |               (engine/knowledge_bridges.py, engine/kb_columns.py)
        v
engine/tables.py        reads each tab (engine/sheet/), lists what the question could
        |               mean, lets the Decisions API pick (engine/program/, engine/llm.py)
        |               and builds the typed SQL (engine/sql_ast.py)
        v
engine/prepared.py      runs it on the request's private SQLite database
        |
        v
response                answer, SQL, step sheets, sources (engine/provenance.py) and mark

an answer marked very likely wrong: engine/retry.py retries it in the background
```

The keys between your tables are found from the data (`engine/relations.py`). A client can't declare its own keys.

## Where data is kept

PostgreSQL holds what lasts between requests:

| Data | Schema |
|---|---|
| The knowledgebase: tables built from Wikidata, ECB exchange rates and other public sources ([docs/SOURCE_DATA.md](docs/SOURCE_DATA.md)) | `knowledgebase` and one schema for each source |
| Conversations, saved analyses and their revisions | `chat` |
| Your private reference tables, such as product to category | `m_<hash of your user id>` |

Each question runs on its own private SQLite database. It holds your tables, the knowledgebase rows they can reach
and the matches between them. It is built when the request starts and closed when it ends, so one question never
waits for another.

- Sign-in is checked on the server. A conversation can only be opened by the person who owns it.
- A saved reference table joins a question only when a key connects it to the request's tables. Its first column
  must be a unique key with no empty cells.
- The browser saves changed reference tables before it sends a query. If that save fails, the query stops.
- Each result column comes with its sources: the columns it was computed from and the release of each public source
  it used.
- Each user can keep 1,000 conversations and 1 GiB of saved data. A browser snapshot can be up to 1 MiB and an
  analysis snapshot up to 32 MiB. A daily job deletes a conversation after 90 days without use.
- [PRIVACY.md](PRIVACY.md) lists what each Gemini call receives.

## Install on a local machine

You run the engine, the chat service and PostgreSQL with Docker Compose. Prereasoner always uses Gemini, so you need
a Google Cloud project:

- Chat and reference generation use Gemini on Vertex AI with your application-default credentials
  (`gcloud auth application-default login`).
- The engine's Decisions API calls use a Gemini API key.

Put `GOOGLE_CLOUD_PROJECT` and `GOOGLE_API_KEY` in your `.env` file. The offline tests need neither.

Requirements:

- Python 3.11, a recent patch release: CI runs 3.11.18. On 3.11.0 two tests fail, because its regular expressions and
  its bundled SQLite read some text differently
- PostgreSQL 16 with `vector` and `pg_trgm` (Docker Compose runs one for you)
- the runtime files in `engine/data/`

**Tests only.** For work on the planner, enrichment, source sync or migrations, the CI dependencies are enough:

```powershell
git clone https://github.com/ManiDoraisamy/prereasoner-data.git
cd prereasoner-data
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install --require-hashes -r requirements-ci-windows.lock.txt
$env:RUN_ENGINE_TESTS = "0"
$env:RUN_ORCHESTRATOR_TESTS = "0"
python -m tests.run_all
```

**Full service.** Fetch the runtime files ([engine/data/README.md](engine/data/README.md)), seed the database, then
start everything:

```powershell
Copy-Item .env.example .env
# Set GOOGLE_CLOUD_PROJECT and GOOGLE_API_KEY in .env. On Windows also set GCLOUD_CONFIG_DIR.
python -m pip install huggingface_hub
python -m engine.fetch_weights
docker compose up -d db
docker compose --profile seed run --rm seed
docker compose up --build
```

Open the app at `http://localhost:8090`. On Windows, before you start Compose, set `GCLOUD_CONFIG_DIR` in `.env` to
the path that `Join-Path $env:APPDATA gcloud` prints in PowerShell.

The engine listens on `http://localhost:8080` and accepts a test-only user, `localdev`. Once it is up, ask it a
question:

```powershell
$body = @{
  tables = @(@{name="sales.csv"; data="product,amount`nHat,20`nCoat,80"})
  question = "total amount"
} | ConvertTo-Json -Depth 5
Invoke-RestMethod http://localhost:8080/api/reason -Method Post `
  -Headers @{Authorization="Bearer dev"} -ContentType application/json -Body $body
```

The answer should be **100**. The response also holds the calculation and the source rows. For native Python, the
Firebase emulator and database seeding, see [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md).

## Tests

These run without model files or PostgreSQL. `PREREASONER_HERMETIC` makes them read the model answers they need
from the repository's records, as `tests.run_all` does:

```powershell
$env:PREREASONER_HERMETIC = "1"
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
npm ci
npx playwright install chromium
npm run test:web
npm run test:browser
python -m ruff check engine db deploy training tests orchestrator mcp_server regress spider world_eval --select F,E9
python -m compileall -q engine db deploy training tests orchestrator mcp_server regress spider world_eval
```

To run everything:

```powershell
python -m tests.run_all
```

It runs the offline suites first, then each live suite whose database or keys are present. A live suite that can't
run is reported as skipped, not as passed.

Each demo workbook in `web/public/dataset/` has a `prompt.txt` and an `eval.txt`: follow-up questions with answers
worked out from the CSV files. `python -m tests.test_datasets` runs them against a live database.

## Repository map

| Path | What it holds |
|---|---|
| `engine/` | The engine: reading sheets, linking world data, building and running queries, sign-in, conversations and reference tables |
| `engine/enrichment/` | Rules for reading public reference sources: which release to use, how to look up keys and what each license allows |
| `web/` | The web app, its demo datasets and its browser tests |
| `orchestrator/` | The optional chat service. It calls the engine and never computes numbers itself. |
| `mcp_server/` | An MCP server over the same engine API |
| `sheets-addon/`, `excel-addon/` | The Google Sheets and Excel add-ons. They call the hosted chat service. |
| `db/` | The PostgreSQL schema, its migrations and the jobs that sync public sources |
| `training/` | Training for our own models, such as the column-typing model (`training/kb_tables/`), the key model (`training/keys/`) and the answer marks (`training/marks/`). Serving never imports it. |
| `tests/` | Offline and live test suites |
| `regress/` | Evaluation sets and benchmark runners |
| `spider/` | Spider benchmark runs through the served path and their recorded results |
| `docs/` | Architecture, guides, testing, research and training |

## Accuracy and limits

A deterministic answer can still be wrong. That happens when:

- the question is ambiguous or the engine reads it wrong;
- the right query has a shape the engine can't build;
- the knowledgebase lacks the fact, such as a city it has no row for;
- a key between your tables is found wrong.

The engine can build these kinds of answers: the values on matching rows; a total, average, minimum, maximum, count,
median or standard deviation; the top row or group; the difference or ratio of two numbers; a yes or no check; and a
figure for each group. A question that needs a many-to-many join or a set operation such as `UNION` goes to the
retry or gets a warning mark. See [the program definitions](engine/program/language.py).

Typing has limits too:

- A column links to world data only when the knowledgebase has a table for what it holds. A column of things it has
  no table for links to nothing.
- A type needs public data. A kind of thing with no public source has no table yet. The sources are listed in
  [docs/SOURCE_DATA.md](docs/SOURCE_DATA.md).

[Current results](docs/CURRENT_RESULTS.md) lists today's figures with their revisions and records. The
[benchmark counts and retry definitions](docs/TESTING.md#reading-the-benchmark-results) explain each evaluation
set. Past results, Spider included, are in [spider/results/RESULTS.md](spider/results/RESULTS.md). Spider results
labelled `gold_tables` were given the right tables up front, so they can't be compared with other Spider systems
(see [docs/SQL_AST.md](docs/SQL_AST.md)). [docs/RESEARCH.md](docs/RESEARCH.md) gives the research position and its
limits. [docs/MODEL_CARD.md](docs/MODEL_CARD.md) lists the exact models, files and metrics.

## License

[GNU AGPL-3.0-only](LICENSE). You may use, change and share Prereasoner if you keep its copyright and license
notices. If you share a changed copy or run one as a service that other people use over a network, you must offer
them its source code under the same license. Models, knowledge data and dependencies keep their own licenses; see
[THIRD_PARTY.md](THIRD_PARTY.md). Citation metadata is in [CITATION.cff](CITATION.cff).
