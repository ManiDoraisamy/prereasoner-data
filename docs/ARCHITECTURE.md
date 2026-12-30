# Architecture

Status: **current runtime architecture**. Future changes are marked as targets or pending work;
they are not shipped features. See the [documentation map](README.md) for the difference between
current, opt-in, external, and planned behavior.

Prereasoner represents a question, its data, and its source evidence as named dimensions. The current
runtime composes those dimensions into a checked query plan, runs it, and returns the result with its
rows and trace. For the supported own-data subset, one immutable plan emits both a SQL view
stack and readable SQLAlchemy/Python source; see
[DETERMINISTIC_EMITTERS.md](DETERMINISTIC_EMITTERS.md). Every question takes the Decisions path, over the workbook
the request's links connect (no world route: the composed-view planner, its router and the Qwen encoder that read
the question for them were removed on 2026-12-13). The stock reading's vectors come from one source the deployment
sets (`engine/config.py` `VECTORS`): Gemini Embedding 2 on Vertex AI (Option 1, the default: the engine runs no model
of its own and installs no torch, `requirements.txt`), or stock bge-m3 with the typed column and key heads in the
process (Option 2, `requirements-bge-m3.txt`, on the CPU or a GPU); a source's similarities are read on bge-m3's
scale (`engine/data/stock_scale.json`, `training/vectors/scale.py`), on which the decoder's cuts and the key layer's
meaning floors were set, and under Option 1 the Decisions API names every column's type and decides every key. On the Decisions path an external closed-choice model answers closed questions
whose options the engine built, the engine's decoder builds every program as a typed AST, and one more closed
question chooses among the programs that run (see [Own-Data SQL Planner](#own-data-sql-planner)); no model writes
those queries. The one written query is the retry (`engine/retry.py`): an answer the choice holds very likely wrong,
or one the person retries, is answered by a SQLite query Gemini 4 Neon writes, shown with its SQL. That retry runs in
the background, after the engine's answer and its mark are on screen.
The engine computes results from the data. A retry runs through the read-only SQLite guard.
To replay a selection, hold the input, configuration, database snapshot, model files, numerical
environment and recorded model responses fixed. An option order change creates a distinct request.

Read [GETTING_STARTED.md](GETTING_STARTED.md) first when setting up the repository. Read
[SQL_AST.md](SQL_AST.md) for planner internals, [SOURCE_DATA.md](SOURCE_DATA.md) for
publisher-owned references, and [../db/README.md](../db/README.md) for the database contract.

## System Boundaries

```text
browser, Google Sheets add-on, or MCP client
        |
        | authenticated request: tables, question, optional conversation and analysis intent
        v
engine/server.py
        |  bounded JSON parsing, canonical request validation, auth
        |  conversation/analysis ownership and private-reference selection
        |  private-reference adapter
        v
engine/knowledge.py
        |  one serving entry point: registers the request's links (engine/knowledge_bridges.py), then
        |  every question goes to the reader: the one own-data selection reads it over the upload and what
        |  the request's links reach ("city → country", "city → population", "amount → USD"); its trail
        |  (engine/program/lowering.py trail) shows the upload's columns, the lookup of each column it takes,
        |  the exchange rates and the calculated amounts it reads. A compound question goes through its decomposition
        |  (engine/decomposition.py). An answer the choice holds very likely wrong (an aggregate over no
        |  row among them) is owed the retry (engine/retry.py). No word of the question decides a route
        v
guarded execution on the request's SQLite database (engine/prepared.py)
        |  supported shared plan: bounded Python/SQL, or both for parity
        |  other plans: SQL; explicit Python/verification rejects the fallback
        |
        +-- engine/provenance.py: typed expression and source lineage
        +-- response: rows, SQL, evidence, provenance, and source releases
        +-- optional Firebase RTDB progress events
```

The optional `orchestrator/` service wraps this API in a conversational tool loop. `mcp_server/` exposes the same
engine operation to MCP clients. Neither component owns data reasoning or may invent a numeric result. A chat turn
is normally one Gemini call at LOW thinking, whose tool call carries the question, the analysis action and its
slug; a second call follows only when the engine asks for a split or cannot read a follow-up. Each call waits at
most 20 s and is sent once more after a timeout, a 429 or a 5xx (`engine/llm.py`): Vertex's shared pool holds a
single request for a minute or two now and then while its median stays under 2 s.

The same service answers OpenAI-compatible chat completions for an API key (`POST /v1/chat/completions`,
`GET /v1/models`; `orchestrator/openai_api.py`), the shape a model router such as OpenRouter calls. A request becomes
the web chat's own turn: its attached CSV or TSV tables (a `file` part, an inlined file, or a fenced block; a
spreadsheet, PDF or image is refused with how to attach it) are uploaded to the conversation its chat names, and the
question runs through `run_chat` by their snapshot's hash. The router resends the whole chat on every turn, so the
chat's key is its `session_id`, or else its first user message with its tables and the router's end-user id
(`engine/conversations.py` `keyed_conversation_id`): every turn lands on one conversation, its unchanged tables are not
stored again, and a changed upload encodes only the texts new to it (`engine/prepared.py` `keep_sheet_vectors`). The
reply is the answer with its mark in words and the whole SQL query that computed it (every step it ran in, shown on a
sheet or not, as one WITH query: `engine/deterministic/emitter/sql` `GeneratedSQL.query`); a streamed reply sends the
retry's answer after the answer when the answer was served very likely wrong. The key verifies in both services as the
principal `api:<name>` (`engine/auth.py`, `PREREASONER_API_KEYS` holding only the keys' hashes); its conversations
lapse thirty days after their last turn, under their own limits.

A chat that names its `session_id` keeps its tables between requests, so a caller with a table of its own (a form's
responses) sends each table whole once and then only what changed: a file whose data URL names its key column
(`data:text/csv;key=<column>;base64,...`) holds the rows that changed, and a request with no file is asked over the
tables held. `engine/changed_rows.py` applies the files to the stored tables inside the one sync route, all of them or
none; the table it makes is, byte for byte, the table sent whole, and it is stored only over the tables it was made
from, so requests of one session that arrive together each keep their rows. A last message with files and no text is a
sync: its files are stored and their preparation begins ahead of the question, and nothing is asked, counted or kept as
a turn. Every reply names the tables held with their data rows (`tables`). A refusal its caller acts on has a code of
its own: 409 `table_not_held` and `columns_differ` (send every table whole), 400 `key_missing`, 400 `table_required`
where the chat holds no table and the request attaches none, and 503 `busy` with a Retry-After where the engine was busy
or failed, which a stream already begun carries as its error event. An answer the chat resends is history as it stands:
the query it carries is never read as a table. The session goes on as long as its caller
keeps it: past the most analyses or revisions a conversation holds it gives up the ones asked longest ago, where a
person's chat is refused (`engine/conversations.py` `begin_analysis`).

A key's caller can also show a session in its own site, as the web app shows a chat: its sheets, the steps of each answer
and the chat, not a copy of them drawn from replies. Its server asks for the link with its key (`POST /v1/pages
{session_id}` → `{path, expires_at}`; 404 `session_not_found` until the session holds a table) and puts it in a frame:
`/embed/<conversation id>#<page token>` on the web app's address, the one page of the app any site may frame
(`web/firebase.json`). The token (`engine/page_token.py`) is signed by the engine under the secret both services share,
names the key's principal, that one conversation and the second it ends (12 hours), and verifies only on a request that
names the same conversation while the key that asked for it stands: a handler takes a page by passing the conversation to
`engine/auth.py`, and every other route refuses it. A page reads its chat from the engine and asks through the chat
service alone, whose word the engine wants beside the token (`X-Prereasoner-Page`), so every question is counted. The page (`web/public/lib/embedded.js`) loads no sign-in, shows the sheets read-only, since the site
sends them, and starts at three questions to ask. A new address with a new token renews it in place, and the page then
shows the sheets sent since. It has no live trace, so an answer that outlasts its request is read from the turns the
server keeps. Each question answered on it counts once for the key.

Each question a key is answered counts once for it (the reply that stands once its retry has run is an answer), by
month, in `chat.api_usage` (`engine/api_usage.py`, through the engine's `POST /api/usage/question`, since the chat
service has no database): the count the API is billed by, each key's first 100 questions free, kept when its
conversations lapse. `GET /v1/models` lists the price per request the deployment sets (`OPENAI_PRICE_REQUEST`).

## Execution backend boundary

`engine/deterministic/plan.py` owns the shared topologically ordered stage DAG, table identity, scalar attribute names, and
join-edge selection. The emitters own only source generation. `service.py` chooses the backend and
owns a shared database snapshot when given an engine; `runtime.py` loads generated modules, executes
temporary SQL views, and compares materialized stage rows. Production uses the existing PostgreSQL
conversation and knowledgebase schemas in either mode.

The request's `use` preference flows from the browser through `/chat` or `/api/reason` without changing
process environment. `context.py` creates a transient `query` context for every direct request, or uses
the named analysis slug and revision. The server checks the final response before saving an
analysis: explicit Python/verification requests cannot accept a legacy SQL fallback. Successful
responses identify the requested and actual mode; the MCP adapter preserves that evidence.
The knowledge-query adapter also preserves the own-data reader's generated program and stages.

The own-data `TableQuery._serve_ast` winner has its lowering adapter under `engine/deterministic/`; it feeds the
shared plan, emitters, and runtime, and is no other planner. Unsupported shapes still fail closed for explicit
Python/verification.

`engine/decomposition.py` is the only compound-question fusion boundary. A normal request always tries
the ordinary planner first. If its selected AST is compound, the engine returns a non-terminal
`decompose` status without answer rows. The orchestrator may make one engine-triggered retry with a
closed natural-language proposal: two to four leaf questions, one to four `cross`/`anti_join` merge
nodes, one output, and a stated grain. Runtime guards require the exact original question and analysis
request identity, reject proactive or repeated decomposition, reject dead nodes, and bound Cartesian products
by explicit leaf limits. A leaf may keep only a row cutoff the decomposed question states, so a proposal
cannot meet that bound by inventing one. The existing AST planner independently binds every leaf, each on the one form of the
workbook the whole question needs (what another tab's rows come to, the currency it wants its amounts in); a leaf whose amounts
stand in another currency is refused. Common dimension keys
for an anti-join come from those typed relations, and the evidence relation must preserve every physical
dimension in the left input's grain: an evidence leaf serves the first of its contract-compatible
readings, in ranked order, that does. The result is one `AnalysisPlan`, not independently
generated SQL and Python and not a model-executed chain of partial answers.

Temporary SQL views are evaluated when read, whereas Python stages retain tuples. Current trace
collection materializes every stage in either mode, so SQL mode is not a bounded-memory streaming
executor. `auto` prefers Python for an estimated total of at most 10,000 input rows and SQL above it.
The Python combined query and every materialized stage enforce that cap; underestimated expansion or
another Python failure rolls back a savepoint and records an emitted-SQL fallback. The threshold is a
deployment policy and must continue to be checked against production-shaped benchmarks.

## Data Scopes

The PostgreSQL deployment uses five distinct scopes:

| Scope | Schema | Contents |
|---|---|---|
| Wikidata shared data (legacy names) | `knowledgebase`, `public` | Current resolution index, taxonomy, Wikidata-backed entity tables, and staging/geo data; target migration is described below |
| Synchronized reference sources | See `SOURCE_DATA.md` | Nine publisher-owned schemas with active physical releases; logical datasets remain separately deployment-gated |
| Application metadata | `chat` | Admin-migrated conversations, named analyses and immutable revisions, source manifests, ownership, quota, activity, and expiry tables; serving receives DML only |
| Prepared tables | `chat.prepared_table` | Each conversation table's preparation: its routes, every cell's candidate entities, and the knowledgebase rows they reach (see The Request Database) |
| User | `m_<md5(subject)>` | Reusable private reference tables |

The verified Firebase subject determines the user scope. A client-supplied conversation id is accepted only after
an ownership check. Client input never selects a user schema directly. A page asks in the name of the account it opened
under: one sign-in is shared by a browser's tabs, so a token is given only while that account is the one signed in
(`web/public/lib/firebase-init.js` `ensureToken`, `hostIdToken`), and a tab opened again under another account forgets the
chat it held (`workbook-conversations.js` `ownChat`). Conversation schemas (`c_<32hex>`) from
releases before the request database hold nothing a question reads; they are dropped once that release has soaked.

## The Request Database

Every question runs on one private SQLite database (`engine/prepared.py:RequestDatabase`), built when the request
starts and closed when it ends. `main` holds the request's tables as the planner types them (a REAL column as
canonical decimal text ordered by the `decimal` collation, an INTEGER column as integers), the request's words
(`input_words`: every distinct text cell, its vector once the key head reads it, of the one source `input_words_source`
names, `engine/program/stock.py:vector_identity`; a database kept under another source has its vectors encoded again), each joined column's mapping
(one table per column and kind, `"<source table>_<column>-<target table>_<column>"`, listed in `_mappings`: a column mapped into
the knowledgebase holds each cell's entity, a key into another request table each cell's parent cell);
`knowledgebase` holds the part of the knowledgebase the request can reach. The own-data path's program tables (`_t0`, ... over the request's workbook: `program_tables`), its
verification of every candidate, the decomposition probe, the deterministic plan, the conversion's freshness check
and the resolution slides all read it. Nothing else writes it, so no question waits for another, on one conversation or across them.

The knowledgebase part starts from the instance's base image: the small tables whole (`country`, `Countries`,
`States`, `u_s_state`, `Elements`, `Continents`, `schedule`, `types`), the column catalog of every knowledgebase
table, and the labels of every country, continent, state and element, rebuilt when the knowledgebase refreshes.
Each request table then adds its preparation: the rows of the cities and other entities its cells can name, and
their labels. A conversion adds the exchange rates of the days its fact table names, read once per instance.

A table is prepared once per version of its content (the synthesized currency column a dataset op adds does not
count): its routes and typing evidence, every candidate entity of each distinct cell of a routed column (a cell
can name several Parises; the country a question names chooses among them), the dominant entity type of every
other column, the entity each of that column's cells names, and the knowledgebase rows and
labels those reach. Preparation reads PostgreSQL and the models; it starts in the background when a client syncs
its sheets (`/api/conversation/sync`, which the web app sends the moment a file is picked), else beside the first
question, and a question that arrives meanwhile waits for it instead of preparing again. It is kept in `chat.prepared_table` for the
conversation (the newest 64 records per conversation, deleted with it, not counted against the user's storage), found
there by any conversation of the same owner with the same tables, and cached in the process; a
preparation computed while a Decisions call went unanswered (`engine.llm.unanswered`: the cells it asked about match
no word) serves its own request alone and is prepared again by the next. The
same background step first encodes the stock reading's vectors of each table's targets (`keep_sheet_vectors`: bge-m3
over its cells, column names and labels, about 18 texts a second on 8 threads and 7.5 on 4) and keeps them there under
their own key, by the table's content and the stock model alone, so a knowledgebase refresh keeps them; a question on
any instance holds them before its reading (`hold_sheet_vectors`), and a question that finds none kept at this version
(a sheet opened again without a sync, a record of an older format) keeps them beside its reading, in the background
(`keep_vectors_in_background`). A preparation's version is its format and what it reads: the knowledgebase's entity
refresh, and the pins of bge-m3, the typed column head and the word vectors in
`weights_manifest.json` (`PREPARATION_ARTIFACTS`), not the whole manifest, so a promoted mark formula or key head keeps
every stored preparation. Measured 2026-11-20 on a 10,000-line sheet of 2,024
targets: the first question's reading took 124.6 s when it encoded them, 0.4 s after the background step. The vectors
come before the tables' preparations (`prepare_sheets`): they need none, so a question that lands on another instance
during the upload prepares the tables there while they are encoded (2026-12-01: with the tables first, the 12,165-row
childcare file's question read the stored preparation and encoded the 1,327 texts itself, 54.5 of its 104.6 s).
A record one instance is computing (a table's preparation, a workbook's vectors) is claimed across the instances
(`claim`: a PostgreSQL session advisory lock held until the record is stored, released with its connection), and a
question on another instance waits for it and reads it rather than computing it beside it: at the release gate of
29b597f5 the childcare file was prepared on two instances at once, 70.5 s and 83.5 s. Kept by the question's own
process, the vectors are encoded beside it, sharing the texts in flight. A served request's prepared workbook
(`prepared_workbook`: the sheet compiler's catalog, the decoder and the targets) of `WORKBOOK_STORED_CELLS` cells or
more is a record too, under the same claim: the browser's sync and the chat's question reach the engine by different
routes that no affinity cookie joins, and the childcare file's first question compiled and prepared it on its own
instance (12.8 s and 3.7 s) while the sync's held it. The record is the preparation pickled (6.5 MB compressed for
that file, read back in about half a second), read back only into the classes of `engine/sheet/`, `engine/program/`
and `engine/named/` (`_WorkbookUnpickler`; a record naming anything else is prepared again), and only by the code
that wrote it: its version hashes every engine source file and the runtime manifest (`workbook_version`), so a
release prepares its conversations' workbooks afresh. The record is stored after the block that computed it, its
claim held until it is written (`Claim.then`), so the computing request does not wait for the store.

At question time PostgreSQL answers only what the request cannot hold: conversation records and saved
references, the exact-name lookup of the question's words (each name cached per instance), the exchange rates of a
conversion (cached), and labels missing from the image. A country, continent or state word is matched against every name of its type exactly, in memory;
a fuzzy city word only against the cities the request's tables name, since a city they do not mention matches none
of their rows.

SQLite has no exact decimal type, so the database registers the decimal functions (`engine/numeric.py`): the SQL
program computes arithmetic, SUM/AVG/MIN/MAX/MEDIAN/STDEV/PERCENTILE/CORREL, comparisons and ordering through them and returns numbers as
decimal text, which the runtime reads back as Decimals; the Python program's columns read the same text through
`ExactDecimal`. Both programs agree exactly at every stage. `lower()` and `upper()` fold every alphabet, text sorts
by code point in both programs, empty values sort last in both directions, and a statement ends at the request's
deadline (a progress handler).

Private references are not added wholesale to a SQL `search_path`. `engine.master.relevant_tables()` reads every
saved key, applies the production foreign-key detector to uploaded and saved tables, and selects only references
connected to the request. Selection runs to a fixed point, so a valid multi-hop chain can be included. A selected
reference larger than the request's row budget (`engine.server.MAX_REFERENCE_ROWS`) keeps every row whose key the
working tables name, fills the budget with the others in key order, and says in a warning what it left out; one
naming more rows than the budget is not used, and a warning says so. Selected references then become ordinary typed
planner tables; there is no reference-specific SQL generator. The detector compares keys as the executed join does
(`engine.relations.join_keys`: a column of numbers by exact magnitude, any other column by each cell's exact text),
so a reference the uploads match only when case is ignored is not joined; the same detector over case-folded copies
names it in a warning.

## Semantic Contract: Vocabulary, Observations, And Facts

Keep these three layers separate:

1. **SQL is the type system.** A cell's base type is an SQL type read by a parser (`INTEGER`, `NUMERIC`,
   `DATE`, `TIMESTAMP`, `BOOLEAN`, `TEXT`); each knowledgebase entity table (`city`, `country`, `state`, ...)
   is a user-defined type; a cell that writes several values together is an SQL row type; keys are PRIMARY
   and FOREIGN KEYs (see [Datatypes In SQL's Terms](#datatypes-in-sqls-terms)).
2. **Source-owned datasets supply observations.** Publisher relations are exposed through explicit
   source mappings. Wikidata is the main public entity-identity bridge; it is not the authority for facts owned by IANA, CLDR,
   GeoNames, ECB, CDC, NLM, or another publisher.
3. **Versioned source releases supply answer facts.** Models learn how a question and a column fit
   together, not mutable values. A model may recognize an exchange-rate relation, but the dated rate
   still comes from a pinned ECB release and must pass temporal and calculation checks.

`engine/kb_columns.py` selects candidate knowledgebase tables. The default configuration uses the
Decisions API for typing. The bge-m3 configuration includes a trained column classifier. Both
check candidate joins against column values. See [the model card](MODEL_CARD.md).

## Domain Semantics And Enrichment

Market-led domain profiles and deterministic shared-reference enrichment are specified in
[KNOWLEDGE_ENRICHMENT_ROADMAP.md](KNOWLEDGE_ENRICHMENT_ROADMAP.md). The active publisher
inventory is recorded in [SOURCE_DATA.md](SOURCE_DATA.md). A physical source release being
active does not make it planner-visible. `iana_country` is the first code-approved logical
dataset in the generic enrichment registry. Raw Terraform still requires
`ENRICHMENT_ACTIVE_DATASETS=iana_country`; the guided Community deployment sets it after the
database grant step. The raw Terraform default remains empty.
The production request flow now contains the guarded integration boundary: explicit intent,
domain-role recognition, database-backed registry selection, request-local materialization,
trusted-edge propagation, and serving provenance. Currency conversion is a deliberately
bounded exception to the still-disabled generic temporal registry: the ECB sync is transformed
offline into a release-labelled daily `knowledgebase.exchange_rate` projection, and the world
planner joins dated facts on the exact `(currency, date)` pair. It carries the prior published
business-day value only during projection construction, never through request-time network or
latest-prior SQL. The calculation verifier proves direction and aggregate arithmetic; missing
coverage fails closed. Each row is converted before the rows are combined, so a conversion is a SUM
(`total_<ccy>`) or an AVG (`average_<ccy>`) as the question asks; either is computed per the uploaded
column or world attribute the question groups or ranks by, and its evidence records that grain. No embedded or demo FX fixture is a production fact source.

The target source-materialization design makes the database boundary explicit: physical shared
schemas are source-owned (`wikidata` after its pending migration and the publisher schemas in
`SOURCE_DATA.md`), while domain roles describe request-private operational tables and classify
source datasets in the planner registry. Each new publisher source owns a versioned `release`
table. The target `public` schema contains no application data, but the current runtime still uses
legacy `public` Wikidata staging and geo tables declared by `db/init.sql`. `engine.relations` remains the
relationship-graph owner, and the existing typed AST remains the only SQL planner. Enrichment does not add a router,
planner, or request-time network path.

Existing Wikidata country, currency, timezone, city, and administrative-area tables migrate from legacy
`knowledgebase` and `public` into source-owned `wikidata`. IANA and CLDR facts remain in `iana` and `cldr`; they are
linked to Wikidata by explicit registry edges and are not copied into domain schemas. Each source fact has one
writable owner and each exposed relation has one planner role.
The measured baseline found incomplete/mixed Wikidata code data and empty timezone staging, so M1 uses pinned IANA
and CLDR snapshots. Each implemented refresh inserts a complete immutable release and activates it atomically;
upserting into active reference rows is prohibited because it retains upstream deletions and breaks deterministic
replay. The legacy Wikidata schema migration is still pending.

## Request Flow

1. `db/init.sql` plus the privileged application migration command prepare shared `chat` metadata before deployment.
2. `engine.request_validation` validates both engine and orchestrator request shapes. It bounds questions, history,
   table count, per-table size, and aggregate size, then gives each display name a canonical table identifier
   of at most 34 bytes (`canonical_table_names`). Names that come out alike take the next free number and a name with no
   Latin letter or digit is `t0`, `t1`..., by the names alone, so the order the tabs are sent in changes no table's name.
   The person's own name travels beside the identifier (`display_name`): the engine reads, links and asks its models by
   the identifier, and an answer (its read-as line, steps, lineage, reason and retry) calls the sheet by the name on its
   tab (`engine/program/catalog.py` `Catalog.titled`, `engine/tables.py` `tab_names`, `engine/provenance.py`).
3. A client uploads a conversation's sheets once per change: `POST /api/conversation/sync` stores them (starting the
   conversation when there is none) and returns their `source_hash`; the web app sends it the moment a signed-in
   person picks a file, so the tables are prepared while the question is typed. A question then names them by
   `conversation_id` and `source_hash` instead of carrying them; `/chat` reads the stored copy for its own checks and
   names it on each engine call, and the engine answers 409 with the stored hash when the sheets were replaced since:
   the chat's turn ends there with that 409 and keeps nothing (`mcp_server/engine_client.py` `call_query` raises it;
   the turn's catalog read, `/api/analyses` with the hash, refuses a snapshot the chat holds from its own cache), and
   the client acts on the stored copy. The web page asks again, once, on the store's sheets, which it then shows
   (`workbook-conversations.js` `storeSource`), unless the turn carries the person's own edit, which it uploads; the
   add-ons read the live sheet and upload it. The web page's upload names the stored snapshot its copy came from
   (`base_hash`), and a store another tab, device or the sidebar has synced since stores nothing and answers 409 with
   its hash (`engine/conversations.py` `sync_conversation_source`): the page merges the person's edited cells into the
   stored sheets, names what came from the other copy and sends the merge, or, where both changed a cell or the other
   copy changed a sheet's columns or rows, draws the person's cells over the stored sheets, says what they would replace
   and sends them on Recalculate (`workbook.js` `mergeMovedSheets`). A row the person edited is merged only where the
   sheet proves it the same record there (a column naming every row once, in place, or the row's other cells the same
   there); rows added, removed or reordered there hold the person's sheet whole (`workbook-conversations.js`
   `mergeSheet`), and a moved row is never looked for by its values. The add-ons name no base: their sheet is the
   source. A page reloaded in the tab that held the chat reads the store's hash
   with its turns and opens the stored sheets when another tab, device or the sidebar synced newer ones, and an input
   edit not yet recalculated is kept, one record for each account's conversation in the tab, across a reload, another
   conversation's opening and an upload that fails, until the store has taken it (`workbook.js` `restoreInputEdits`,
   `acceptedInputs`).
   The upload's limits have one definition, `web/public/lib/upload-limits.js`: the engine and the chat service read
   its JSON (`engine/request_validation.py`), the page and the Excel task pane load it, and the Sheets sidebar gives it
   to each call into the add-on's script (`sheets-addon/Code.js` `limits_`), which loads no page file. A sheets upload
   alone travels gzip-compressed where the client compresses (`syncBody`); the chat service passes it on as it came,
   and the engine expands it in pieces no further than `MAX_SYNC_BYTES` (`engine/request_limits.py`), refusing an
   encoded body on any other route (415). Its answer names each sheet as it is stored (`names`), the name the page
   finds its own sheets under (`workbook-conversations.js` `storedName`). A refusal made before a body was read reads
   the rest of it first, in both services (`request_limits.RequestBody`): closed with bytes unread, a connection is
   reset and the caller gets a gateway's empty 502 in place of the reason. Each sheet's CSV is read once: its cells and columns are counted on that
   reading before any row is built (`engine/server.py` `_sheet_readings`, 413 past them), and its rows and grid are
   built from it (`engine/tables.py` `read_csv`).
   `engine.server` verifies the Firebase principal and ownership on every call and
   parses each stored snapshot once per instance (an inline upload in the request is stored the same way). A request
   repeated with
   the jobId of one the same principal already sent is answered with that request's response, waiting while it
   still runs (`engine.request_replay.DurableResponseReplay`: one `chat.request_job` record shared by every engine
   instance, kept ten minutes after its response and removed when the user deletes a conversation); the chat's
   engine client repeats a request once, with its jobId, only when the response is lost in transport. Browser XLSX
   parsing is isolated in `web/public/lib/xlsx-worker.js`, which uses a vendored SheetJS build with compressed, expanded,
   row, column, worksheet, and time limits. Host grids (the Excel add-in's and the Google Sheets add-on's cells)
   are written as the workbook those cells would export to and take the same worker, limits and layout rule, so a
   sheet reads exactly as an upload of it would. `sheets-addon/` is a read-only Apps Script add-on. Its sidebar is
   the panel the Excel task pane shares (`web/public/lib/side-panel.js`: the chat, the sheet read, stored and asked about,
   the header, the starters and the question box), given its own reading and service calls
   (`web/public/office/sheets/sidebar.js`; `web/public/office/excel/taskpane.js`), and draws turns with the web rail's
   shared component (`web/public/lib/turn-renderer.js`).
   Live steps come from the web's subscriptions (`web/public/lib/firebase-init.js`), and the sidebar reads the cells
   with the upload importer (`WORKBOOK_IMPORT.convert`). Its Apps Script server returns the visible, non-empty tabs'
   cells and calls `/chat` and the conversation APIs server to server with the user's Firebase identity. It does not
   implement reasoning and never writes to the spreadsheet.
4. `engine.master` validates or selects private references. `engine.relations.discover_fks()` is the canonical
   relationship detector used here and by planning, a learned key head (Option 2's bundle; under Option 1, with none,
   the Decisions API decides every candidate holding 90% of the child's values, shown the parent's rows that hold the
   child's shown values first) and no word list: every column of one table
   is weighed against every column of another whose cells are all filled and distinct and that holds half its values
   by format (a number by its value, a day by its date, a text by its letters and digits without case) or by meaning
   (each cell's nearest parent value on bge-m3); gradient-boosted trees (`engine/data/key_head.json`, fitted by
   `training/keys` on Spider's and BIRD's training databases) read the shares, the shape of both columns, the bge-m3
   similarities of their names and what the child's header says of itself (the head's own linear reading of the
   header's bge-m3 vector: does a column so headed refer to another table's rows; it tells a quantity whose few
   values fall inside an id range from a reference), and decide a key alone at 0.95 or more; for a child column they leave undecided, one
   closed Decisions question among its candidates holding 90% of its values, taken at 0.65, which its likeliest candidate
   reaches together with those that list the same things (`_chosen_parent`). No candidate between two
   tables of one schema is taken or asked about, nor one that pairs every row of both tables one to one where a column
   standing before it in its table already pairs them so (`_side_by_side`: tabs that list the same states, each with
   its total, are not keyed by the totals). A key whose values equal
   the parent's only once their format or meaning is read is `mapped`: the equi-joins (planning, saved
   references) do not take it, and the request's links join it through its mapping (`key_mapping`). `relate` merges
   declared keys with it: a discovered parent never stands beside a declaration the head weighs. `engine.relations.join_keys`
   is how a join compares a column's keys.
   Discovery, the planner's schema and the schema graph are each derived once for equal cells
   (`engine.relations.memoized`), and each process keeps the latest across requests, bounded by cells and by time
   since use, except a result derived while a Decisions call went unanswered (a key left unasked): it stands for its
   own request alone. A derivation another request of the process is running (the chat's read-ahead beside its
   query) is waited for, not run again. The saved references' selection (`engine.master.relevant_tables`, before
   the request's own memo opens) derives inside one too.
5. `engine.server` resolves the conversation id and verifies ownership before selecting its working schema.
   Uploaded data changes advance a monotonic dataset version and mark prior analyses stale. `engine.pg` hashes
   each materialized working table and leaves unchanged uploaded, private-reference, and enrichment tables in place.
6. For named requests, `engine.analysis` validates the create/modify/inspect intent and
   `engine.conversations` reserves the engine-owned analysis id and revision. An inspect request loads an exact
   completed revision without invoking the planner.
7. `engine.knowledge.KnowledgeReasoner` receives the complete working table set, the question and the tab the
   client has in view (`active_sheet`, the tab's name, found among the request's tables by its own name,
   `request_validation.table_in_view`), which the request database carries to the own-data
   path's records. The sheet compiler reads tabs that are copies of one layout (an export kept per product or month)
   as one family, and the read-as line names the tabs it read. A request with `describe: true` (the chat's
   `prereasoner_sheets`, for a message about the sheets themselves) ends before this step: `engine/tables.py`
   `sheets_held` says what each uploaded tab holds in that same workbook, and no question is served.
8. Every question is the reader's: the one selection over the workbook the request's links connect (there is no
    world route).
9. The selected planner emits a typed query. Supported shapes lower to one shared plan and deterministic SQL/Python
   programs; the request policy executes bounded Python, SQL, or both on the request's database, which holds the
   request's tables and the knowledgebase rows they reach. A selected compound own-data AST may request the one bounded
   decomposition retry described above; all leaf planning and merge binding remains inside the engine. Other
   unsupported shapes remain on guarded, quoted, read-only SQL.
10. Cross-route calculation verifiers inspect typed planner evidence before a result is released. Without changing
   scores, the shared registry selects the best-ranked candidate that realizes every detected calculation. An
   unmet or ambiguous calculation replaces the numeric result with a structured clarification.
11. `engine.provenance` maps typed output expressions to their exact table/column operands and propagates source
    identity through emitted views. Publisher adapters provide release IDs. The browser renders this contract and
    never classifies a column by its name.
12. A successful named request prefixes every derived view with the canonical analysis slug, stores the exact
    response in an immutable revision, and returns the engine-owned descriptor. A failed or clarified request does
    not replace the last completed revision.
13. The engine returns rows, SQL, route evidence, intermediate views, and provenance. Trace writes are best effort
    and do not determine the answer. Every emitted view stack follows the one derivation-trail contract in
    `docs/SHEETS_AS_REASONING.md` (step grammar, no forward references, executed program only); emitters extend that
    grammar in place rather than inventing per-path sheet shapes.

## Request And Provenance Contracts

There is one request validator, `engine.request_validation`; the orchestrator imports it directly. A table
display name never reaches SQL directly: `engine.request_validation.canonical_table_name()` removes known file
extensions, normalizes to ASCII, reserves space for runtime bridge suffixes, and hashes overlong names. The engine
revalidates orchestrator calls at its own trust boundary.

Both services read a request's body through `engine/request_limits.py` `read_json_object`: one JSON object, nested no
deeper than `MAX_JSON_DEPTH`, and no text of it holding half of a surrogate pair (an emoji cut in two), which no UTF-8
text can carry on to a model, a store or the other service. What a chat, a turn, a sidebar or an upload keeps as JSON is
encoded by `request_validation.stored_json`, and a question and its sheets pass it: a NaN, an infinity or a NUL, which
PostgreSQL keeps in no `jsonb` column, is the request's error (400), not the store's.

Provenance has two inputs. Source records describe uploaded tables, selected private references, and activated
publisher snapshots. Computation records come from the selected typed AST and name each output expression,
operator, and qualified operand. Intermediate view records propagate those origins through the emitted operation
stack. `column_provenance` is aligned positionally with `columns`; an absent or malformed record is not inferred by
the browser. A quantity the engine computed (an aggregate or arithmetic output) carries `measure: true`; the reply
renderer (`engine/answer_presentation.py`) formats only those numbers and writes a value taken from the data, such
as a year or an ID, as it is. Provenance explains the computation that ran. It does not certify that the selected query was the
correct interpretation of the question.

## Own-Data SQL Planner

The own-data path is the Decisions path (2026-11-20; it replaced the trained readers, `DECISIONS.md`). The one
selection is `engine/tables.py:TableQuery.select_query`: the request's tables are read as one workbook, the question is
answered by `engine/program/answer.py`, and every candidate is a typed SQL AST the engine built. An external
closed-choice model, the Decisions API (Gemini's Developer API, called only through `engine/llm.py:decide`), answers
closed questions whose options the engine built and returns probabilities only; it never writes text, SQL or a
program. No other model is asked about an answer the engine gives: its mark is the choice's own probability (step 5).
Only the retry (step 8 below) runs a query a model wrote.

| Owner | Responsibility |
|---|---|
| `engine/tables.py` | The request table's grid (`table_grid`, given to every table by `normalize_tables`), the one selection (`select_query`), its run (`_serve_ast`), the response (`serve`), the SQL guard and the one executor (`execute`, `_execute_deterministic`, on the request's database) |
| `engine/prepared.py` | The workbook's preparation, once per content (`prepared_workbook`), and once per what a request's links reach (`connected_workbook`); the request's links (`RequestLinks`, built by the linker the world layer registers, `RequestDatabase.link_with` and `links`); the request database's program tables (`RequestDatabase.program_tables`), the request's answer to a question, once (`RequestDatabase.answered`) and the tab in view (`RequestDatabase.active_sheet`) |
| `engine/program/connected.py` | The connected catalog: the request's links placed on the workbook (`links_on`), what each reaches on the request's database (`reach`) and the columns it adds (`connect`) |
| `engine/program/rolled.py` | The form of the workbook one question needs: what a tab's rows come to for each line of another tab they name, a column of that tab (`rolled`), and the table gathered from several tabs, a line for each thing or period they name (`gathered`) |
| `engine/knowledge_bridges.py` | The request's links (`request_links`: routes and their mappings, entity columns, keys and their mappings, each table's columns of numbers with its lines' currency codes, days and rate columns) and their registration per served request (`link_request`) |
| `engine/sheet/` | The sheet compiler: tabs to tables (lists set side by side that end apart, each read as a tab of its own: `beside.py`; a list broken into blocks side by side, read as one: `wrapped.py`; the lines set apart as totals on little arithmetic: `tied.py`; which columns list several things in a cell: `lists.py`, hold one kind of thing under several headings: `peers.py`, or a first and a last name: `full_names.py`, or one amount of each line between them, "Money out" and "Money in", which is then a column more: `split_amounts.py`; how a column's labels are written: `patterns.py`; what a column's cells and the workbook's other columns show of how it writes its numbers: `grid.py`; a small table laid out the other ways a person reads it, its changes along the steps its lines or headings name: `arranged.py`; headers, the importer's line of column letters, "Column A | Column B", standing for one only over a list that shows none (`Grid.letters`), sections, printed lines, a label indented under another as the level it stands under, families of copies, a text column's figures as number columns of their own: `Score #1`, `Score #2`; what the notes around a table say of its cells as text columns, read by `footnotes.py`: `Country note` where the cells carry the signs of notes, `Gender in words` where a legend spells out their codes), the wire form a host sends (`payload.py`: a tab's rows, and how far each line's first cell is indented, `rowIndents`) |
| `engine/program/answer.py` | `prepare` and `answer`: the stock reading, the closed-question calls, the decoder, the verifier, the choice and the per-answer decision, over three lists: the stock list; the late list (the late forms and their evidence); and the kinds list (the late list's programs with the forms the kinds call and the calls beside it read among them, at most `KIND_PLACES` of the places, first of them the title or note that the note call names, where one says what the question asks or is said of the one row or column it asks for). Of the lists whose choice decided the likeliest answer is served, an earlier list's among equals (`serving`); before the marks two facts are read of each (`standing`): an answer that keeps lines by a period the question alone does not state stands aside (`Decided.unstated`), and one gives way (`Decided.over`) to its own figure in the unit, the size or the order the question asks for, and to the kinds list's where that list's choice had it beside its own and passed it over for what the kinds list alone reads. Where no choice decided the stock list's is served with its warning, unless a later one is likelier and not very likely wrong itself. Where the lists choose two answers, the decided one served is marked by its probability among them, as it is among the answers of the sheet laid out other ways (`_likeliest`), and carries a warning where that falls below the cut |
| `engine/program/closed.py` | The sheet's description, the closed questions per slot and the added ones, the fused reading, the choice record and the per-answer decision (`choose_answer`: the likeliest answer and its mark's level) |
| `engine/program/mark.py` | The mark: the fitted formula's features over the reading call's and the choice call's probabilities, and its loader (`engine/data/mark.json`, the facts it names among them, its weights and three cuts; written only by `training/marks/promote.py`) |
| `engine/program/stock.py` | The stock reading: the word reader plus the vector source's similarity, read on bge-m3's scale (the shortlist of options) |
| `engine/program/dates.py` | Text dates typed by one Decisions call when a workbook is prepared (those of a column that writes no year stand in a year no answer names, `Column.no_year`; a stretch of days is the day it begins), the order of days in digits where no cell of the workbook shows whether the month or the day comes first, and the month words of lines under a heading that names a year (the compiler gives each its heading's year) |
| `engine/program/catalog.py`, `language.py`, `decoder.py`, `verifier.py` | The workbook's tables, what each tab's titles and notes state (`Catalog.said`: a table a tab, read by its id alone, by no reading call, link or target), the program language, the typed k-best decoder (50 programs) and the verifier's named evidence |
| `engine/program/naming.py`, `units.py` | What is done to a listed program before it runs: a thing answered by its key given the name beside it, and a day its time (`naming.py`); a figure of two units worked out in full, and one asked in a size ("in millions") taken from the unit its sheet writes (`units.py`) |
| `engine/program/lowering.py`, `store.py`, `execute.py`, `output.py` | A program as a typed AST and one plan (`to_query`, `to_plan`) over the request's store tables (`_t0`, ... on the request database); its rows as the sheet spells them (`displayed`); its read-as line, answer column names and sheet formula |
| `engine/named/` | The stock reading's backbone (`backbone.py`: bge-m3 by pinned revision), a table's targets (`units.py`), the closed heads (`names.py`), the reading the program path carries (`reader.py`) and the engine's prior candidate order (`chooser.py`) |
| `engine/sql_ast.py` | Immutable query nodes, type/visibility validation, rendering |
| `engine/sql_rank.py` | The selection record (`PoolSelection`); `analyze_question` for the calculations |
| `engine/decomposition.py` | The length rule (`ONE_QUERY_WORDS`), closed proposal validation and fusion of the leaves' programs into one shared DAG |

1. Each request table carries its grid: an uploaded sheet's CSV as plain rows (the blank rows between them kept, cells typed as the
   planner types them, trailing blank columns trimmed), else its header and rows. Each line's indent goes with the
   grid (`tables._line_indents`: the spaces its first cell's text begins with, and three characters for each level of
   the cell indent an uploaded file's import record carries, `indentLevels`, which the browser's importer reads from
   an .xlsx cell's alignment or from the indents the Excel task pane sends with a live grid): the sheet's own statement of which line stands under which. The compiler reads a lone
   label the next line is indented under as a band over those lines, and a band indented under another as standing
   under it (`line_roles._over_indented`); under one band a line stands under the nearest line above it that begins
   two characters or more to its left, which names the lines under it as a subtotal names the lines it adds, and is
   their subtotal, printed and never added with them, where its figures are their sums (`compiler._levels_by_indent`). What a
   number format shows beside a number that the number does not hold ("$" of a cell of 85 shown as "$85.00") goes with the grid too
   (`besideNumbers`, from the import record's, which the importer reads off the format of a file's cell or of a live
   host's): the cell holds it (`sheet/model.py` `Cell.beside`), and what reads a currency the cells write, and that
   alone, reads it there. A currency a conversation states is
   the grid's unit for its column (`dataset_semantics.apply`; the compiler gives the column that unit), never a column
   the grid gains. The workbook is one tab per table, named as the
   table is, in the request's order.
2. `prepared_workbook` compiles it and asks what its cells do not show by themselves, each in a call of its own beside the
   others and only of a workbook that gives a reason (`engine/program/answer.py` `prepare`). First, for every other call
   reads the columns it makes numbers, what a column's numbers write where neither its cells nor the workbook's other
   columns show it (`marks_of`, `closed.column_records`): whether "1.234" is over a thousand or a little over one, and
   whether whole numbers with a mark between them ("101,102", "3,1") are one number, several, or one thing they tell
   together. Then which texts are dates
   (`dates.typed_dates`); the unit of magnitude each table, and each of its number columns, writes its figures in
   (`closed.scale_record`, with 万, lakh, crore, 億 and thousands of millions in a second request beside it,
   `other_scale_questions`; `unit_record`; "Fiscal Years 2020 to 2024 ($000)" counts thousands); what the times of a column
   say where neither the clock's mark nor the cells' format tells (a time of day, or a length in hours or in minutes:
   `Column.times`, `time_records`); which values of a column stand for several of its others (`group_records`,
   `group_line_records`); which columns list several things in a cell (`listing_records`), write a unit beside their numbers
   (`suffix_records`) or hold one kind of thing under several headings (`peer_records`); which column names a table's lines
   and which two hold a person's name (`names_record`); which lines are totals on little arithmetic, which lone labels
   are headings and which lines of marks beside a number are lines of the list (`tied_record`, then `heading_record`); which texts say that there is none (`none_record`), and which lines
   are for what is left over beside the things a column names (`left_record`, `left_text_record`); and, where the cells of
   one column of numbers write several currencies, what each mark stands for (`money_records`: each line's currency is then a
   column more beside its amounts, `engine/sheet/currencies.py`, and a figure of them is one for each); and, where a column
   of currency codes names each line's, which columns beside it hold no money (`tally_records`: one figure whatever
   currency the lines name); and, where each line fills just one of several columns of numbers side by side, whether they
   hold one amount of it between them (`split_record`: "Money out" and "Money in"). The tabs an answer
   touches are compiled again, once, but one told only in which column the times another column ends at began: the lengths
   between the two are a column more (`compiler.add_lengths`). Each small table is laid out the other ways a person reads it as well
   (`engine/sheet/arranged.py`, a preparation a way: `Prepared.arranged`), a way when a question first reads it
   (`answer.ArrangedWays`); only the cells of columns of one kind are laid out with the loading, since every question of
   such a workbook asks beside its reading whether it is about them (`closed.cells_record`). It warms the decoder and
   lists each table's targets, once per
   content, kept in the process (`WORKBOOK_CACHE_CELLS`, twice the cells an upload may hold: a workbook is kept with its
   connected forms and let go with them, the least recently read first, never the one a request is reading; a workbook
   past `LARGE_WORKBOOK_CELLS` is prepared while no other such one is); requests that find its preparation in progress
   read its result, kept or not, and a request reads its workbook once (`RequestDatabase` holds it); in a served request the stock
   reading's vectors its conversation keeps for its tables are held before the reading (`hold_sheet_vectors`).
3. In a served request the world layer's links connect it (`engine/program/connected.py`). `KnowledgeReasoner._serve`
   registers `link_request` on the request's database; the own-data path's first read of the workbook builds the
   request's links once (`request_links`): each routed place column's mapping (production's own pairing), each column
   of named entities its preparation types (on a table with no place column) with the mapping of its cells' matches,
   the keys between the request's tables with theirs (each cell's parent cell), of one column or, between tables no one
   column relates, of two (`engine.relations.paired_keys`: a customer standing once a region it buys in), and each table's columns
   of numbers with the column of its lines' currency codes (any column whose cells are ISO 4217 codes, whatever its header), its
   first column of days and the rate columns an amount can be read through. Each place or entity column whose mapping holds at least three of its
   distinct cells (a place column only where most of its cells route) gains the knowledgebase columns it reaches, read
   as joins on the request's database ("city → country", "city → country → continent", "city → population", "state →
   population", "element → mass", "bank → country"); each key whose values are unique in the other table gains that
   table's columns ("customer → tier", "customer → city → country"). A reached column is not added where the table
   already states it (its own Country, `_restates`) or, a number from the knowledgebase by a link or through a key,
   measures it in a number column of its own (its own population, `_measures`). Where a currency may be meant (the
   question names one, the lines give theirs, or the sheet's amounts are written in one: `TableQuery.currencies`), one closed
   question asks which currency the question wants amounts of money in: the amount it asks for, those it ranks, or a limit it
   sets (`convert_said`; the likeliest is offered from 0.1, `convert_target`). A question that wants one asks the sheet, once a
   workbook, which currency each of its columns of numbers is in and which of its days its amounts are of (`currencies_of`):
   one currency for the whole column ("Price (EUR)", "$1,240.00"), each line's own, another, none the sheet names, or no
   money at all. Amounts whose own cells write several ("£840.00", "€910.00") are each in what their cell writes. The rates of those days are read then, and the converted columns join
   ("amount → USD", the rate of the line's currency on the line's day, today's where its amounts are of no day or of one still to
   come), stating the currency as their unit. The connected workbook is prepared once per what its links reach (`connected_workbook`),
   and a value a key and its column both hold is read as one value in the value sets. A database with no linker (an
   evaluator's scratch database) reads its workbook unconnected. In the served chain the reader answers every
   question on the connected workbook; a place filter, a world column and a stated currency are columns of it.
4. The sheet is read as it lies first; where that reading is not decided, every other layout of its small tables is read
   too, at once, and the likeliest answer is served (`answer._in_any_layout`; a question about the change from line to
   line, a list's items or cells of one kind asks its layout in any case; a layout whose answer names things of another
   column than the one the question asks for is left out, `answer._of_another_column`). A sheet of changes runs along its
   steps: the days, months and years its lines or headings write, and steps written as text or as numbers (quarters,
   seasons, weeks, matchdays, the grades of a ladder), which one call a table reads, and which way they run
   (`answer.steps_of`, `closed.step_records`), once a workbook and only for a question about the change from step to step
   that the sheet as it lies has not decided; its reading is told which way that question's figure moves
   (`closed.changes_told`). Beside the reading one call reads whether the sheet
   holds what is asked at all (`closed.held_record`). Before everything a number the question writes that its words alone
   tell how to read ("1.500") is asked about (`closed.numbers_record`), and every later call and reading goes by the one
   plain form of the question's numbers (`words.WrittenNumbers`); and
   a question that writes a day in digits, over a workbook that holds days or years, is asked whether that day is
   the one it is asked on ("Today is Saturday, 2026-12-26."), and which days it counts from it: a calendar unit or a
   weekend, a number of units up to today or from it, a day of the week, and which side of them it keeps
   (`closed.asked_on_record`, one Decisions call beside the encoding of the question's phrases). The engine works out
   their dates (`closed.asked_on`, `counted_period`), the reading holds them as periods, and the day itself is no
   condition on the rows (`words.without_day`). In such a question a month, a quarter or a day written without its year
   is offered as the last of its name up to that day and the first after it, the one that day stands in also as far as
   it and from it on, or as the one of a year it counts ("in November last year"; `AskedOn.months`, `days_of`), and the
   same day of another year is no cell it names (`closed.without_other_years`). No other question makes this call.
   Where a tab's rows name those of another under a key, one question a key asks whether the question needs what they
   come to for each of those, beside a figure of theirs or to keep them by, and then which of them count
   (`closed.rolled_record`, `rolled_only_record`) and, in a call of its own beside that one, which figure the key brings
   every single row is worked out with, a rate or a limit: that one stays on the rows and the others are read on the other
   tab alone (`rolled_line_record`, `Rolled.lines`). Beside the first question,
   where two tabs or more name the same things, or hold dates, and none lists them once, one question asks whether it
   needs a line for each of them, or for each month or other period, and what of each tab's rows beside it
   (`closed.gathered_record`). The figures needed are worked out for every line (`rolled.py`), and the question is read
   over the workbook with those columns (`answer.totals_asked`, `engine/tables.py` `workbook`, `engine/prepared.py`
   `worked_workbook`): one form a request, the one its whole question needs (`RequestDatabase.whole`).
   The stock reading scores the program language's coordinates; the reading record offers each slot its options and
   one Decisions call answers it. The columns, printed lines and headings a question has no room for, past the eighty
   most similar, are asked in a request beside it, and the two answers are joined by what each gives to none of its own
   (`closed.FurtherQuestion`, `with_further_options`). A second call answers the value sets, and a third, beside them, reads which of the
   question's own words name a comparison's two outcomes; a fourth, beside them too, whether the question takes lines
   by where they stand in a table, the first ones or the last, whether it counts the most lines in a row, whether it
   asks for a median or a standard deviation, whether it keeps rows whose number lies between two numbers it
   states, whether it writes a number under a magnitude ("one million", "40k"; read in the unit each table writes
   its figures in, "100 million dollars" as 100,000 in a table of thousands), whether it names a fall and asks how
   large it is ("by what percentage did the number of clerks decline": a cell, a total or a difference the sheet
   writes below zero is stated by its size, `Show.magnitude` beside `Agg.magnitude` and `Calc.magnitude`: where the
   reading holds it, every program of one number is stated so in place of the figure as written, `_by_its_size`), and whether it asks how many times one figure is another (one over the other):
   what the reading call's questions do not offer. Of a workbook that holds days or times, one call more beside them
   reads what the question says of time (`closed.clock_record`): a half, a quarter or a run of months, a part of the day,
   how long the dates of one line or of two lie apart, the unit it asks a length of time in, what each number it states
   says as a time, which time it writes in words ("longer than a year", `closed.time_in_words`), and a length it states
   in two parts ("5 and a half minutes"), which is one number (`closed.length_in_parts`). Other calls beside it, or after it
   where its answer gives the reason, read one more thing each, for the late and the kinds lists alone: what each stated
   number says there (`compared_record`), a text's part (`part_record`), days of the week (`weekday_record`), the kinds of
   question (`kinds_record`), a list's items, a column's marks and joined figures (`lists_record`, `marks_record`,
   `figures_record`), whether a whole list is asked in order, several figures side by side or several under one limit
   (`sorted_record`) and which columns those are (`limited_record`, `several_record`, `together_record`), what it writes
   that the reading call leaves unread (`written_record`: a month without its year, an amount's magnitude, a blank, the
   number a rate is given per), the numbers and ranges it writes in words, their units and the unit its answer is asked in,
   and a figure for each week, quarter, half year, decade or range (`units_record`, then `held_units_record`), whether an
   amount is one the sheet writes with a minus (`signed_record`), what it makes of a line's own figures (`lines_record`:
   two of them held against each other, one against its average, a line against the one before it, and whether it is about a
   figure several columns make), what that figure is worked out from and how it stands to what it is held against
   (`amount_record`, `worked_record`, `formula_record`, `stands_record`), how two cells of a line stand to each other
   (`line_cells_record`), which of a column's values it keeps (`among_record`), the column whose entry its lines share with
   a line it names, by which the entry is looked up in the sheet (`shared_record`, `shared_scores`), things that have no line
   elsewhere (`absence_record`), a whole or its parts (`whole_record`), what is left over (`leftover_record`), and the title
   or note that says it (`note_record`, `stated_record`). A call of these that fails leaves its list without it, no
   more (`answer._heard`). The size a question asks its answer in ("in thousands", "in crore") is one small request over the
   question alone (`asked_size_record`), for asked beside other questions it moved their answers: the kinds list holds
   each figure a size is said of (`units.sized_figures`) as it stands and in that size, one figure or each of a list's
   (`Stated.power`, `Rank.power`, `Breakdown.power`). So is the part of its day an answer that is a date is asked as ("what
   year was it released"), wherever a column holds days (`asked_part_record`): that list holds each program that shows a
   line's day, or the first or the last of them, as the day and as that part of it (`Show.parts`, `Rank.parts`,
   `language.end_of_days`). After the choice a yes or no is read once more: what a Yes to the question says (`yes_record`).
   Where the reading call holds a day, a month or a year the question names both kept and left out, each likelier
   than none ("since December 14": from it on, or after it), one call more, over the question alone, asks which of
   the two it means (`closed.side_record`), and its answer shares out what the two held (`sided_fields`); no other
   question makes this call.
   The shown and key questions offer a table's section among its columns where its lines
   stand under sections, and the fused reading names the peer sets the measure answer's columns stand for (the
   columns a row total adds up; three or more listed one by one; two or more that one cell of their header paths
   tells apart, "women" and "men" under one age group, `TableIndex.header_sets`: a rank across them answers with that
   cell, `execute.told_apart`, and no figure is taken across a pair only its headers make, `header_pairs`; the columns
   between two ends the question states, "from 2020 through 2024" or "family sizes 1 through 4", on the first ordered
   set of number columns whose headers hold both ends, `closed.stated_ends`, `_stated_runs`). A peer set the reading names is also shown whole on the line the conditions keep
   (`Show.across`: "the percentages of those aged 55 to 64, 65 to 74 and 75 and over, respectively"), where columns
   shown one by one combine three at most. The fused reading feeds the
   decoder's 50 most probable
   programs, each run by the verifier on the request's store tables. Lines taken by where they stand answer with
   their cells (a rank by `LineOrder`) or, where the question states how many and the reading holds a figure, with
   a total, an average, a lowest, a highest or a count of them (`Agg.taken`, "the average age of the first three").
   A column whose every figure is one column's over another's on its line (`TableIndex.quotients`) is also taken over
   several lines as the total of the one over the total of the other (`names.RATIO`).
5. The programs that returned rows are listed. One Decisions call weighs them (each its read-as line and a preview
   of its answer, and "none of these"); per answer, a candidate's probability is summed over the candidates returning
   the same answer, and the likeliest answer is served: without a printed line that its other conditions keep alone
   already and that the reading call holds no likelier than no line (`_as_asked`: "came in today", one order that day,
   had read "... and on the line 'b10 ...'"), its rows the same. Its mark is one of four levels (owner, 2026-11-27: "show only
   icons for: Very likely correct, likely Correct, likely Wrong, Very likely Wrong") of one fitted formula's
   probability that it is right (`engine/program/mark.py`, `engine/data/mark.json`, fitted by `training/marks/` on
   the decisions the dev references and a run of the find sets keep, each list asked of the sheet as it lies, whichever
   layout serves, with the facts read of it): a logistic over how firmly the reading call held each slot (its likeliest
   option's and none's probability) and over the choice's own (its likeliest reading, the next, none, its spread, the
   answer's summed probability and the next answer's), and over whether the answer is a later list's and another list's choice gives another. Its three cuts give very likely correct from `sure`, likely
   correct from `flag`, likely wrong below it (or when another answer's reading reads word for word like it), and very
   likely wrong (`ERRED`) below `erred`; a refit's hold, out of its folds, the share of answers the formula before it was
   fitted to give each mark, so it moves which answers carry a mark, not how many, and no answer its list holds likelier
   right than wrong is retried for that mark. The answer's level is of its mark once its lists have decided: set against
   what the sheet's other layouts answer and what its own lists chose instead, times the probability that the sheet
   holds what is asked (`answer.mark_stood`). What that step reads warns of an answer and sends none its lists hold
   likelier right to its retry (`_warned_at_most`), but where the holding call is sure, at 0.9, that the sheet lacks
   what is asked (`MISSING_SURE`). The answer keeps what that step read (`Answer.stood`), its records keep it,
   and the fit and the keep gate count every answer as it is served. It is never asked back for (owner, 2026-11-21). No other model is asked about the answer: the mark is known the moment the answer
   is. From 2026-11-26 to 2026-11-27 a second judge (Gemini 4 Neon) also set the mark, after the answer, and the
   question box waited for it (a median 4.8 s, up to 15 s, at release b47c950e's gate); the owner removed it
   ("never ever wait for neon to show engine's answer"). How often each level is right is in
   `spider/results/RESULTS.md` (2026-11-27, four marks).
6. `select_query` records it as a `PoolSelection`: the listed candidates (each its typed AST, SQL, answer probability
   and read-as line), ranked by that probability; `selected` (answered or warned), `warned` and `uncertain` (the
   coordinates the runner-up answer reads differently), `sure` (very likely correct), `confidence` (the mark's
   probability), or `erred` (the likeliest, when
   it is very likely wrong: nothing is decided, and the retry is owed). A question longer than
   `decomposition.ONE_QUERY_WORDS` (30) words whose answer is very likely wrong asks, in an analysis, for the
   decomposition proposal (`decomposition.declined_compound`); one it answers is answered. One that revises an
   analysis a decomposition built asks for its decomposition again, and nothing is read for it
   (`decomposition.revises_decomposition`).
8. Any other erred answer is owed its retry (`engine/retry.py`): Gemini 4 Neon (`engine/llm.py:write_query`, the
   Developer API, low thinking) reads the workbook the Decisions path reads (`TableQuery.workbook`: each compiled
   table with the columns the request's links reach, `retry.workbook_tables`; columns typed by their cells, row
   counts, first lines, a text column's few values, the tab in view) and writes one SQLite SELECT with the answer in
   its first column (`retry.ANSWER_FIRST`), which the one guard checks and the request's database runs read-only
   over TEMP typed copies, the only tables SQLite lets it read (`retry._reads_only`; a failed query goes back once with
   its error). Its rows are the answer; its word that the
   tables cannot answer the question is the one question back (its `check` says the retry ran: `answerable` false,
   no mark drawn); a retry that cannot answer, or whose query finds no value (no row, or only blank cells), leaves
   the likeliest reading served, marked very likely wrong. It is one request (`retry: true` on `/chat` and `/api/reason`,
   `TableQuery.retry_answer`), the same for the person's Retry.
9. **The answer at once, the retry in the background** (owner, 2026-11-27: "never ever wait for neon to show
   engine's answer ... the icon can change into retry loading"). `TableQuery.serve` asks no model but the Decisions
   API: it serves the decided answer, or the likeliest reading of an erred one, with its whole `check`, and nothing
   in the response is pending. The chat turn ends there (`orchestrator._run_turn`): the reply, then done, so the
   question box opens with the answer. The client that shows an answer served very likely wrong starts its retry by
   itself (`web/public/lib/turn-renderer.js` `owesRetry`; `retryTurn` in the web page, `workbook.js`, and in the
   add-ons' panel, `side-panel.js`): the turn's question asked again with `retry: true` and the transcript before the turn, while the
   turn's icon loads. When it comes back, the retry's answer takes the turn's place in view and in the transcript
   the assistant reads, and its mark keeps what the first answer was (`revisedTurn`); its word that the sheet cannot
   answer the question takes the turn's place; anything else leaves the turn, with a note of why: a retry that did
   not answer, and a reply with no check at all (the chat's sentence for a failed engine call). The
   person's Retry on a likely-wrong or retried answer runs the same way, in place. A caller that returns one answer
   and cannot revise it retries first: the MCP tool (`mcp_server/engine_client.py` `settled_query`) and the live
   suites (`KnowledgeReasoner.settled`).
7. In an analysis, as every served request is, the chosen program's one plan runs through both deterministic
   emitters on the request's database (`TableQuery._execute_deterministic`), in exact decimals, and its rows are
   shown as the sheet spells them. Outside one (an evaluator), the answer is the rows the choice read. Either way
   the answer is given in the sheet's terms (`engine/program/execute.py` `answered`, `PoolSelection.answer`), though
   the choice read True or False and stored values: a verdict says Yes or No, and a cell taken from a column of
   numbers or days reads as the sheet writes it ("£3.00", "April 27, 1966").

The served response carries `read_as`, the chosen program's plain reading, which the thread shows as the turn's
"read as" line, and a `coverage` record certifying the reading. Every own-data answer carries its mark, `check` (`engine/tables.py:answer_check`,
`level_of`, `retried_check`): its `state` (`answered`, `warned` with `coordinates` and `also_read_as`, `erred`, or
`retried` with the retry's query, model and reason), its `level` (`very_likely_correct`, `likely_correct`,
`likely_wrong`, `very_likely_wrong`; a retried answer is `likely_correct`), the choice's `confidence`, and the reason
its icon opens on. Each level has its own icon (`web/public/lib/turn-renderer.js` `renderCheck`, in the web rail, the
Sheets sidebar and the Excel pane); a likely-wrong, very-likely-wrong or retried answer offers the Retry; the reply
is the answer alone. A total or average of a named column some of whose cells hold a figure the sheet compiler reads as no
number ("118 (accounting says 11800)") is refused naming those cells before the reader reads it (`KnowledgeQuery._measure_refusal`;
`engine/query_contract.unreadable_operand` finds the column a question names). That nobody or nothing is so, and that a cell is blank, are answers like any other: a reading no line meets
returns no row and one whose cells are blank a row of blanks (`engine/program/execute.py` `_displayed`, `blank_cell_shown`), the late
lists hold the three likeliest of them, worded so for the choice (`engine/program/closed.py` `NOTHING_SO`, `CELL_BLANK`), and the reply
says "None: no row matches." or "Not recorded" (`engine/answer_presentation.py` `terminal_reply`). The lines an answer leaves out because the cell its link reads matched nothing are named in its reply
(`engine/program/connected.py` `unmatched`).

The response's `planner.selection` records the pool's size, the served member and its rank, the likeliest answer's
probability, whether it is warned or sure, and the likeliest member when its answer is very likely wrong.

A request answers a question once (`RequestDatabase.answered`) although the decomposition probe and the reader each
select. The program language reads one table at a time; what a served request's links
reach (step 3) is a column of that table, so a question over a place's country, a key's other table or an amount in
another currency reads one table. Two tables no key of one or two columns with unique values links are not joined, nor is a
Spider schema read through its foreign keys (the Spider evaluator registers no linker). A request answers on one
connected workbook: a decomposition whose leaves want different currencies cannot share its database. A decomposition's leaves are programs over one workbook; an
anti-join binds the leaves' keys by the column each reads holds (`_bind_merge_keys` with `store.column_lineage`): a key
the request's links find, and each column a key reaches, hold the values of the column at the end of their chain
(`Catalog.identities`), so leaves over different tabs bind where the request's keys connect them. A fused answer's
folded key shows the sheet's spelling (`decomposition.shown_output`). A leaf that lists several columns of each record
("customer name and product name for each purchase") has no program yet: a listing shows one column.

The Spider evaluator (`spider/probe/full_eval.py`) and the dev replay (`regress/run_dev_decisions.py`) call the same
`select_query`. The Spider evaluator can partition its questions by input position and merge only exhaustive,
disjoint checkpoints with identical code, model, data and configuration fingerprints; sharding changes scheduling
only. The offline importer (`regress/sql_import.py`) turns test fixtures' SQL into typed ASTs; serving never uses it.

## Shared Property Binding Migration (withdrawn)

An earlier target of the owner's, written against the trained readers the Decisions path replaced on 2026-11-20,
had nouns, columns and values share one selected property basis, bound by named property contributions. It is
withdrawn: datatypes are standardized on SQL (owner, 2026-12-01/02; see
[Semantic Contract](#semantic-contract-vocabulary-observations-and-facts)), and the modules it extended are deleted.
Git history holds the target's text.

### Source-row provenance and DISTINCT lowering

The shared workbook importer now records compact output-row-to-original-sheet-row ranges and source
column letters, including skipped blank rows and separate summary rows. Request validation, snapshot
persistence, server parse caches and browser fingerprints preserve/bind this metadata. Embedded
newlines in summary cells do not inflate summary row counts. `ProvenanceContext.input_lineage`
captures an immutable parsed-input snapshot lazily. `InputLineage` provides original source addresses,
explicit section-label anchors/scopes and executor-supplied contributor occurrences, preserving
duplicates. It never guesses physical rows for older imports or infers blank-fill scopes from questions.
The existing Python execution operators now propagate source-row identities through projection,
filtering, sorting, fan-out, joins and grouping. The runtime shares one source-key pool across stages
and records output-row digests in Python execution order. `RequestDatabase.load` attests the exact
inserted snapshot/order; `ProvenanceContext.execution_lineage` resolves those keys against the
immutable request inputs and their importer address maps. Equal-valued duplicate rows keep separate
identities. Unknown origins remain unknown. SQL-only execution reports unavailable provenance.
This is positive source-row provenance, not minimal per-cell influence or negative-condition evidence.

The same deterministic lowering owner implements projected-tuple DISTINCT with a grouping-only
`ReducedView`, preserving every duplicate contributor before ordering/limiting. A distinct query
cannot rank by an unprojected expression. Integer literals compared with text/date columns receive
SQLite's text affinity in the Python lowering, including reversed operands; numeric columns retain
numeric comparison semantics.

## World Grounding And Composition

World grounding handles facts absent from uploaded data. For example, a table may contain cities while the question
filters by country. The path is:

1. name the knowledgebase table a column joins, by meaning (prepared with the table; below);
2. match each cell to its word of that table, and the word to its QIDs (prepared);
3. read the required rows from the pinned, offline-built Wikidata projection (prepared);
4. pick each cell's entity into the column's mapping (a country column in the sheet separates namesakes; a
   question's country only filters);
5. join through QID foreign keys and execute the requested operation.

`engine/knowledge_query.py` owns ordinary world lookup. A non-geographic entity column (a bank, a restaurant, a
hospital) grounds through its mapping to its Wikidata table, whose country answers a filter, a grouped or
ranked dimension ("which country has the most deposits"), and through `country.continent` a continent filter; an
uploaded column ranks inside such a filter. A quantity superlative ranks totals of the column it names ("the most
deposits") or counts the rows it names ("the most banks"), and a count of a noun a numeric column already counts is
that column's total ("how many transfers"; `engine/sql_expansion.py:ranked_measure_columns`, `ranked_row_tables`,
`counted_measure_columns`). A sheet with its own place column answers places through that column. A place's
neighbours by distance ("cities near Paris") are not answered: no column the links add holds a distance.

World lookup does not contact Wikidata at request time. Missing rows or ambiguous keys are an explicit
coverage/abstention outcome; synchronization and release activation are offline operational responsibilities.

### Which knowledgebase table a column joins, and which word each cell is

`engine/kb_columns.py` decides both, by meaning, through the bundle's vector source (`engine/program/stock.py`:
Gemini Embedding 2 under Option 1, bge-m3 under Option 2); no key, word list or exact lookup decides a join. Option 1's
bundle holds no typed column head: each column that can name entities is typed by one closed Decisions question a
table (`KbColumns.named`) and listed the named type's table, then those of the types under it in the knowledgebase's
own order (`KbColumns.listed`; `kb_words/words.json` `under`: a State column of 'VIC' is an administrative territorial
entity to the API, and the states' table lies under that type), and the cell check below is the same. The head described next is Option 2's. A column joins knowledgebase table T
only when two checks pass:

1. **Named dimensions.** The typed column head (`engine/data/kb_table_head.npz`, its types, thresholds, order and
   tables in `kb_table_head.json`) is one sigmoid per user-defined type of the knowledgebase (54: city, country,
   U.S. state, human, politician, business, sports team ...), a linear layer on bge-m3's vector of the column's header
   and twelve of its cells, a composite cell read by its head field ("Rock Island County, Illinois" is a county). A
   type fires at or over its threshold, one half at least (`engine/type_order.py` `fires_at`: the head in production
   was fitted with 24 of its 54 cuts under one half, element's at 4e-13, and such a type fired on every column); the
   column's type is the most specific fired type (politician, not human: `engine/type_order.py`). The tables T may be are listed the likeliest first (`KbColumns.candidates`): the most
   specific fired type's that has one, then those of the types under a fired type whatever their own sigmoid, then the
   other fired types'; the column joins the first whose words pass check 2 (`join_columns`). For a table under a fired
   type the head's check is the fired type over it: a misspelled or headerless column of cities fires administrative
   territorial entity alone, and a column of counties joins the cities so. The head decides first and the Decisions
   API is its fallback: a column no such type fires on but which the head leans to (a type with a table at 0.5 or
   more, under its cut: `KbColumns.leans`) is asked of the API, every such column of a request table in one closed
   question among the types with a table and none (`decide_types`), and is listed the type it names when the head
   leans to that type; a column the head neither lists nor leans on joins nothing, and no model is asked. On SemTab's
   Tough Tables the head names 158 of 300 columns right and 59 wrong where the Decisions API's column question named
   156 and 67 (spider/results/RESULTS.md, 2026-12-03); with the fallback, 5 more columns are named (3 exactly) and 165
   more cells served right at the same precision, and on fresh dev's 604 columns the head names 597 and the API 7
   (2026-12-08).
2. **Words.** Half or more of the column's distinct cells have a word of T, read on 32 cells of a seeded draw and
   on 128 when those leave it between a fifth and four fifths (`shares`, the draws of all a table's columns encoded
   at once); a composite cell by its field of T where it has one, else by its head field.

A cell's word of T is its nearest word by meaning among T's words (`engine/data/kb_words/`: every distinct surface of
`knowledgebase."words"`, bge-m3 vectors stored int8 with a scale a row, held in memory), taken when it is the cell's
own name spelled the same once normalized, or when it stands at T's floor (calibrated per table so that what meaning
adds is right 95% of the time, `training/kb_tables/calibrate.py`). A cell that meaning leaves unmatched is asked of
the Decisions API: a closed choice among its five nearest entities of T (by canonical name) and none, taken at a
probability of 0.8 or more (`decide_columns`, every column of a stage at once). It asks whether the cell IS one of
them, beside a draw of twelve of the column's values: asked which state 'Middlesex County, Massachusetts' was, it named the state the county lies in. The word's own surface then names the knowledgebase rows
(`engine/entities.py`, `engine/knowledge_query.py`), so "Inde" reaches India and "Pariss" Paris. A (table, cell)'s
nearest words are computed once a process; the API's choice for a cell is kept for the column's values it was shown
beside (`column_context`, one draw a column) and shared by a column of those values alone, so no sheet decides
another's cell ('WA' among VIC, NSW and QLD is Western Australia, among CA, TX and NY Washington). The typing record of every column read (named by the head or by the Decisions API, the
share of its cells matched, whether it joined) reaches the response's `typing`.

**Datatypes, in SQL's terms.** A cell's primitive type is an SQL type (`sql_type`: INTEGER, NUMERIC, DATE,
TIMESTAMP, BOOLEAN, TEXT); a number, a date or a boolean names no entity, so a column whose distinct cells are under
half TEXT, which could never have half of them be words of T, is read by neither the head nor the knowledgebase
(`names_entities`: a report's columns of figures under its title line). Each knowledgebase
table is a user-defined type (city, country, state, political party ...), its item-valued columns keys to the
entities they name (`city.country`, `city.located_in_the_administrative_territorial_entity`, `political party.country`:
`db/sync`). A surrogate key (`key_role`: distinct codes, PRIMARY KEY) is no knowledgebase type. A column whose cells
write several values together, and that the head or the Decisions API names a table for, is an SQL row type
(`read_split`). A cell's written form is read from its own characters
(`cell_parts`, by Unicode class, no pattern list): punctuation that does not stand between two letters or digits
separates fields, a currency symbol is a field of its own, and spaces never separate fields ("Adair County, Kentucky"
is `P,P`, "$1,004,000" is `SP`, "Peugeot 107" one field). A form that three or more distinct cells share holds when a
field other than its head (its first TEXT field) is a currency or a knowledgebase type in half or more of its values,
each field typed on its own values (`field_types`: the head reads a column's fields in one batch, and its head field,
whose entity is the column's own table's, by its SQL type alone); it does not hold when half a draw of its cells are themselves words of
the table the head names for the whole column ("Washington, DC" among cities is a name). In preparation
(`engine/knowledge_query.py` `prepare_table`) a composite cell is the entity its head field names among those whose
knowledgebase row names the entities its other fields name (`_references`, `_qualifiers`: "Plymouth, Massachusetts" is
the Plymouth whose row names Massachusetts); a cell whose head names no entity of the column's table joins it through a
field of that table ("Adair County, Kentucky" joins the state table as Kentucky) and is itself none of its entities
(`identity`). A city column is tied the same way to the country and state columns of its rows where the knowledgebase's
keys hold between them (`_row_context`): every such key narrows a cell's candidates in its row, and each (city, row
cell) pair of the finest key, the one naming the most entities, keeps its city for the row-by-row join
(`engine/entities.py` `_city_disamb_pairs`, `context_column`); the city cell takes its pick in most of its rows. A
city's state key is its located-in entity (`db/sync/sync_wikidata.py --regions`, projected by
`db/sync/build_qid_world.py`). A city is a
name's primary city only under its own name (`_city_matches`), and a name two entities share names the entity whose own
name it is first (`_name_matches`, `_resolve_world_qids`). The typing record adds `composite`, `row_type` (each form and
its fields' types) and `key`.

## Datatypes In SQL's Terms

Datatypes are standardized on SQL (owner, 2026-12-01/02). A cell's base type is an SQL type read by a parser
(`engine/kb_columns.py` `sql_type`: `INTEGER`, `NUMERIC`, `DATE`, `TIMESTAMP`, `BOOLEAN`, `TEXT`). Each knowledgebase
entity table (`city`, `country`, `state`, ...) is a user-defined type, named for a column by the knowledgebase-table
head (previous section). A column whose cells write several values together is an SQL row type (`read_split`), and
keys are a PRIMARY KEY (`key_role`: a surrogate key) and FOREIGN KEYs (`engine/relations.py`).

`/api/dimension` is the readout of these types for one posted table (`engine/dimension.py` over
`engine/kb_columns.py`): deterministic, with no Postgres and no outside model. For each column it returns `sql_type`
(the majority SQL type of its filled cells), `sql_types` (the share of each), `key` (`PRIMARY KEY` or null),
`knowledgebase_type` (the table the typed column head names for a column that can name entities and is no
key, else null) and `row_type` (`read_split`'s forms for such a column, else null); for each cell of the first 24
rows, its `sql_type` (null when empty). The readout reads by meaning alone: where serving asks the Decisions API about
a cell meaning leaves unmatched, the readout does not, so a share it reads is the meaning-only floor of the served
one. No served answer reads it.

Mutable facts stay outside model weights: the rate for a date comes from the pinned `ecb.exchange_rate` release.
The knowledgebase-table evidence of each column is captured through the typing buffer in
`engine/knowledge_query.py` and attached to the answer by `engine/knowledge.py`.

## Deterministic Reference Enrichment

Publisher-owned reference facts remain in publisher-named schemas. `engine/enrichment/registry.py` is the single
policy owner and describes each logical dataset with a `DatasetDefinition`: qualified relations, identity and lookup
keys, lookup cardinality, ambiguity behavior, temporal selection, licensing, row-level restrictions, and activation.
Registration never grants planner visibility.

`engine/enrichment/store.py` resolves exactly one active source release and returns a typed `SnapshotPin` containing
the source schema, release ID, schema version, and definition hash. Reads are key-bounded, release-qualified, ordered,
and network-free. Replays may read a retired pinned release; ordinary requests resolve the active release once at the
start of enrichment.

Source capabilities are intentionally different: exact dimensions, ambiguous relations, numbering-pattern metadata,
temporal series, temporal rule sets, bounded calendars, terminology hierarchies, and rights-bearing document graphs.
`engine/enrichment/intents.py` extracts only explicit requested attributes. `engine/calculations/` owns
typed arithmetic intent, calculation plans, and the proof that a selected query realizes them. Its registered
specifications currently cover currency filter/conversion, ratios including per-capita measures, and flat tax,
commission, and explicit annual one-year simple-interest amounts. Typed columns, unit rules, complete join keys,
and all-branch evidence determine admissibility. A planner route without typed computation evidence fails closed;
a Decisions-path answer's reading certifies its own calculation, and the currency a question wants is held against what
the sheet says of the amounts the answer read (`engine/program/connected.py:amounts_read`, `assess_currency`).
`engine/currency_intent.py` remains the currency specification's ISO syntax and `rate_to_<code>` convention, not a second
verifier.
Ordinary own-data grouping does not activate enrichment.
`engine/enrichment/adapters.py` returns typed match, absence, ambiguity, policy-denial, and ineligibility
outcomes while retaining snapshot and license provenance. Temporal capabilities still abstain
because row-level temporal AST semantics are not implemented in the generic enrichment planner.
The ECB daily projection above avoids that unsupported operation by materializing exact-date rows
offline; VAT rules, holidays, and other temporal source definitions remain disabled until their
own semantics and evaluation gates are complete.

Trusted composite edges pass separately to `TableQuery.ingest`; they are not accepted from a client table payload.
`SchemaGraph` stores their ordered column pairs as one foreign key, and `sql_ast.Join` validates and renders them as one
atomic `ON a.x = b.x AND a.y = b.y` clause. Legacy scalar fields remain available to existing planner components.
Source activation has two keys: the registry definition must be code-approved and the deployment allowlist must
name it. `db/reference_grants.py` derives read-only relation grants from that same registry; a deployment must use
a non-superuser serving role. Snapshot rollback uses `db/sync/releases.py` and accepts only a previously validated
retired release.

`engine/domain_profiles.py` owns seven versioned market profiles;
`engine/domain_typing.py` emits conservative request-local role evidence. Dataset definitions may declare
`compatible_roles`, which is a mandatory runtime gate for domain-sensitive references. `engine/enrichment/runtime.py`
then combines role evidence with explicit request intent, value type, activation, snapshot, exact row coverage, and
policy outcomes. A match becomes an ordinary bounded planner tab plus a trusted edge. The server attaches
`provenance.enrichment` only when a dataset was actually used, so disabled/no-intent requests retain their prior
response shape.

## Private Reference Lifecycle

Reference tables have a narrow contract: the first column is a non-empty unique key and remaining columns are
attributes.

1. The browser marks an edited reference dirty.
2. Before querying, it saves dirty references through `POST /api/master`.
3. `engine.master.save_master()` validates and normalizes the shape, rejecting unsafe identifiers or keys before
   opening its write transaction.
4. The same operation atomically replaces the saved table.
5. A save failure stops the query instead of silently using an older version.
6. Deletion removes both browser state and the server-side table.

`engine/master.py` owns this behavior and its database transactions. `engine/server.py` only translates HTTP
requests and responses.

## Conversation Lifecycle

`engine/conversations.py` is the storage owner. The server mints identifiers in the fixed
`c_<32 lowercase hex>` shape, checks ownership on every reopen, update, and delete, and enforces the same shape with
a PostgreSQL constraint before an identifier can name a schema. Conversation lists use a stable
`(created_at, conversation_id)` cursor so equal timestamps do not skip rows.

The source tables in a conversation are kept under their identifiers (`orders.csv` becomes `orders`), each with the name
its person gave it where its import record does not already say it (`conversations._store_tables`, `display_names`). A
question loads them into its own database (see The Request Database); their preparations persist per table
version, so a follow-up turn neither types nor matches unchanged data again. Derived sheets are not views: they are the
executed SQL, rows, and provenance returned by the one planner and stored as an immutable analysis revision. Their
workbook identities use the analysis-prefixed name; `logical_name` and `sql` retain the exact ephemeral relation
names and statement that were executed, so naming a workbook never rewrites its evidence.

Each revision records both the conversation's monotonic dataset version and a hash of every effective planning
table, trusted relationship, and dataset-semantic declaration used for that request. Uploaded data or a new declaration advances the dataset
version and marks older revisions stale. The effective-input hash is immutable audit/replay evidence; it is not a
conversation-global freshness flag, because two valid workbooks may select different publisher datasets.

The orchestrator sees a compact, engine-owned catalog and proposes one action: `create` for a distinct result,
`modify` for a refinement of an existing result, or `inspect` to reopen it. It cannot assign IDs, claim another
conversation's analysis, or overwrite a revision. A `modify` may carry the stored name less some of its words: a
follow-up drops the filter words its question no longer asks about (`orchestrator._without_dropped_filters`), and the
engine renames the analysis in place, keeping its id, links and revision history (`conversations._renamed_analysis`). The browser link includes both analysis id and revision, so a
historical turn always restores the workbook that produced that answer. Shared input and private-reference tabs
remain visible while only the derived stack is switched.

A chat's turns are the server's (`engine.conversations.TurnStore`, chat migration 14, `chat.conversation_turn`): the
chat service keeps each turn of a client's chat as it settles, before its reply leaves (`orchestrator/server.py`
`_keep_turn`), under the key the client made once for the question (`turnKey`, the same for a request sent again after
a 409 and for the turn's retry): its question, how it ended (answered, clarified, failed, or chat), its reply, the
analysis revision it answered with (only one the conversation holds complete), its mark and the version of the
conversation's sheets its answer read (chat migration 15, `dataset_version`: the engine's response carries the version
`begin_analysis` read, also when the workbook could not be saved), and its engine calls, which its read-as line is drawn
from (chat migration 16, `calls`; an answer kept before it took its line from the workbook it saved); a retry's outcome is kept beside the answer it
retried (only one naming a workbook the conversation holds complete, or none), with the version it read. Whether the
answer shown is stale is decided on the last turn that answered (`conversations._answer_stale`). A client's
snapshot (`conversation.state`, a sheet session's sidebar state) keeps how it drew each turn; every client opens a chat
with the server's turns merged into its snapshot (`turn-renderer.js mergedTurns`), in the server's order, a turn its
retry answered as answered, and a snapshot that lacks a kept turn, holds them in another order or lacks a turn's
workbook opens with every turn, the transcript rebuilt from them, and the latest answer's workbook rather than as
saved. The chat's reply says how keeping its turn ended (`kept`: kept, conflict with the retry the engine keeps, or not
kept), and a retry the server holds a newer answer for shows that answer (`keptRetry`). API completions keep no turns:
the router resends the whole chat each time.

Defaults are 1,000 active durable conversations and 1,000 spreadsheet-session bindings per user, 1 GiB of
serialized source and workbook state per user, 1 MiB per browser snapshot, 32 MiB per analysis revision, at most 50
analyses and 100 revisions per analysis, and deletion after 90 days of inactivity. Expired records stop consuming
conversation and spreadsheet-session slots immediately; the daily cleanup removes their stored data. Configuration
is bounded in `engine.config`; the per-analysis and spreadsheet-session limits are constants in
`engine.conversations` and `engine.sheet_sessions`. Creation, revision reservation, and source replacement use
PostgreSQL advisory transaction locks. Failed revisions are retained as zero-payload tombstones so a revision
number is never reused; an abandoned pending revision becomes a tombstone after one hour. Reopening, querying, or
saving refreshes the conversation expiry.

`python -m engine.retention_cleanup` is the single scheduled cleanup owner. It deletes expired conversation
metadata (their prepared tables go with them) and any conversation schema an earlier release left, in bounded
batches, then removes expired RTDB traces when RTDB is enabled.
Terraform runs it daily with the non-superuser serving role; the engine container entrypoint exempts only this
maintenance command from loading model artifacts.

## Services

| Package | Role | Must not own |
|---|---|---|
| `engine/` | Authenticated reasoning, planning, grounding, execution | Presentation-only chat policy |
| `web/` | Workbook state, uploads, references, trace rendering; the rail component and importer the Sheets add-on loads | SQL semantics |
| `sheets-addon/` | Read-only Sheets sidebar and its server: cells, sign-in, server-to-server Prereasoner calls | Step presentation, import rules, reasoning, or sheet mutation |
| `mcp_server/` | Typed adapter over the engine HTTP API | A second planner or result synthesis |
| `orchestrator/` | Optional conversation and tool invocation; the OpenAI-compatible chat completions over it | Arithmetic or factual answers without engine evidence |
| `db/` | Reproducible schema and knowledge synchronization | Request routing |
| `training/` | Offline datasets, fitting, and calibration | A competing serving implementation |
| `spider/` | Serving-faithful evaluation and research artifacts | Production selection shortcuts |

The engine container includes the complete runtime. The orchestrator is opt-in in Docker Compose and Terraform.
Gemini is always on; there is no switch. The engine calls it on Vertex AI (`GOOGLE_CLOUD_PROJECT`, Application
Default Credentials) for reference generation, and on the Gemini Developer API's Decisions endpoint
(`GOOGLE_API_KEY`, from Secret Manager in a deployment) for its own-data closed choices, which return probabilities
over the engine's built options and never text, SQL, or a program. The orchestrator container copies only the auth, trace, request
validation, currency-intent, configuration, and adapter modules it imports; it does not contain planner weights or
planner implementation modules.

## Concurrency And Failure Behavior

- Model instances are loaded once per service process and shared by the serving stack. Questions run in parallel
  on them: what belongs to one request (its database, connections, question text, typing evidence and trace stream)
  is request-local (`engine/prepared.py`, `engine/request_state.py`, `engine/trace.py:request_stream`), and the
  preparation cache takes short locks. Under Option 2 every forward pass of bge-m3 and the heads runs on
  one model worker per process (`engine/compute.py`) with the instance's CPU quota as its threads, a question's
  passes before any background preparation's; a text a question needs that a preparation is already encoding is
  raised to the question's priority (`engine/program/stock.py`). Texts are batched by length and a batch holds only
  the texts it reads: the rows of a batch change no vector, and its cost grows with them.
- A served reading is kept by the process for its workbook, question and tab in view (`kept_reading`), so a second
  request for it reads the first's, or waits for it while it runs. A chat turn sends the person's question of three
  words or more as a prefetch when it begins, and a message that asks an analysis of the conversation again that
  analysis's own question, the one its query sends (`orchestrator/orchestrator.py`, `engine/server.py` `start_prefetch`): the
  engine answers 202 at once and reads the question in the background as the request's probe will
  (`KnowledgeReasoner.prefetch`), so the model's query in the same words finds the reading made where the two ran one
  after the other (1.9 s and 2.3 s at the median, 2026-12-01 to 12-07). The engine service keeps session affinity, and
  the turn's one client sends both to one instance where it can. A prefetch records nothing and needs a conversation.
- Cloud Run sends an engine instance at most two requests at once and runs two to four instances
  (`infra/main.tf`). When none can take a request it answers 429 "no available instance", and the chat's
  engine client asks again with backoff for about a minute (`mcp_server/engine_client.py:_send`). A connection to the
  engine that died without a word is noticed within about a minute (TCP keepalive, which Cloud Run leaves off unless a
  socket asks for it: `engine_client.engine_transport`), and the question is asked once more under its jobId.
- Requests on one conversation run in parallel: each builds its mappings in its own database. Two requests that
  need one table's preparation share it; the second waits for the first's.
- Database operations use bounded inputs and explicit transaction ownership.
- Cross-instance conversation quotas use a per-user PostgreSQL advisory transaction lock.
- Cross-instance source replacement and analysis revision assignment use conversation-scoped advisory locks.
- SQL is read-only, identifiers are quoted, and conversations are ownership checked.
- Reference writes are atomic and failures are visible to callers.
- Optional trace or presentation failures do not fabricate a successful answer.
- A failed Gemini call yields nothing for its fallback step; selection never serves an unchecked query in its place.
- External lookups use bounded retry behavior; live integration tests can therefore be slower than hermetic tests.

## Artifacts And Configuration

`engine/config.py` is the owner for runtime environment variables. `.env.example` documents deployable defaults.
The [manifest](../engine/data/weights_manifest.json) determines the files in a checkout.
The default Gemini Embedding 2 bundle downloads the knowledgebase word vectors, scales
and vocabulary. Git contains the similarity calibration, confidence formula and sheet line model.
The default bundle needs neither `key_head.json` nor `kb_table_head.npz`. The separate bge-m3
bundle supplies the typed column and key heads and pins its backbone under `base_models`.
See [training and promotion](TRAINING.md).

The default [weight repository](https://huggingface.co/prereasoner/prereasoner-weights) is public. The
source manifest pins an immutable revision and every runtime-file hash, so a fresh clone can provision and
verify the compatible bundle without credentials. Reproducing the full hosted application still requires a
locally built knowledge database; hermetic planner, reference, MCP, and browser tests require neither.

## Change Rules

The repository has one owner per decision:

- the served entry (every question to the reader, or its decomposition): `engine.knowledge.KnowledgeReasoner`;
- relationship discovery: `engine.relations.discover_fks()`, and `paired_keys()` for a key of two columns, which the
  own-data path's links alone read;
- own-data SQL representation: the typed AST;
- own-data query selection (the Decisions path's candidates and its per-answer decision):
  `engine.tables.TableQuery.select_query`;
- the Decisions path (the stock reading, the closed questions, the decoder, the verifier and the choice):
  `engine.program`, with the sheet compiler `engine.sheet`; the workbook's preparation, its connected preparation and
  its program tables on the request database: `engine.prepared`; the connected catalog: `engine.program.connected`; the
  request's links: `engine.knowledge_bridges` (`request_links`), registered per served request by `engine.knowledge`;
- the one external model client (Gemini on Vertex AI and the Gemini Developer API's Decisions endpoint): `engine.llm`;
- dual SQL/Python plan, source emission, and parity: `engine.deterministic`;
- bounded compound-question proposal validation and typed-plan fusion: `engine.decomposition`;
- private-reference behavior: `engine.master`;
- runtime configuration: `engine.config`;
- request validation and canonical table names: `engine.request_validation`;
- response and trace lineage: `engine.provenance`;
- conversation storage and expiry: `engine.conversations` plus `engine.retention_cleanup`;
- measured Spider claims: `spider/results/RESULTS.md`.

When replacing behavior, migrate every caller and remove the displaced path. Do not add another planner, router,
evaluation contract, or model bundle. See [../CONTRIBUTING.md](../CONTRIBUTING.md) and [../CLAUDE.md](../CLAUDE.md)
for the required validation and change discipline.
