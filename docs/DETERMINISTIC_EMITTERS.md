# Deterministic SQL and Python execution

The own-data AST, grounded world bindings, and selected composition primitives lower into one
shared plan. Both emitters generate readable programs from that plan. This document describes
the source tree; deployment and evaluation evidence must identify the tested revision separately.

## One planner, two readable programs

The engine's decoder builds typed SQL AST programs from the Decisions path's reading, and one closed
choice selects one ([ARCHITECTURE.md](ARCHITECTURE.md#own-data-sql-planner)). For a supported winner,
`lower_select_query()` (or `lower_calculation()` for a calculation; `engine/program/lowering.py:to_plan`)
constructs one immutable `AnalysisPlan`. SQL and Python emitters independently consume that plan. No
model writes the SQL or Python source these emitters produce, and neither emitter translates the other's
source. The one query a model writes, the retry of an answer most likely wrong (`engine/retry.py`), runs
as guarded, read-only SQL outside the shared plan.

The chat orchestrator's model proposes a named analysis action and slug. It does not normally split a
question. If the engine's selected typed AST is compound and cannot be represented as one shared-plan
branch, the engine returns `decompose`; the orchestrator may then make exactly one retry containing two to four
natural-language subquestions and a closed `cross`/`anti_join` dependency graph. Each merge has exactly
two inputs. A malformed proposal gets one model-facing correction round before a plain-language
clarification; only one validated proposal may execute. The retry must keep
the exact question and analysis request identity. It cannot name tables, columns, keys, SQL, or Python, and
every proposed node must contribute to the output. The engine independently plans each leaf and
fuses only planner-bound typed relations. It owns revision allocation, code generation, and execution.
Node identifiers are lowercase ASCII identifiers of at most 40 characters; proposal size is bounded
in UTF-8 bytes. Branch views use the root analysis slug and the shared PostgreSQL-safe naming function.
A failed compound probe does not authorize a partial composed answer.

A slug such as `total_amount` is every SQL
view's prefix and normally the Python method name. Durable slugs that are Python keywords stay
unchanged in the workbook and SQL; the emitter records a safe entrypoint such as `analysis_yield`.
A `modify` may shorten the slug by dropping filter words its question no longer asks about; the engine
renames the analysis in place, keeping its id and revision history (`conversations._renamed_analysis`),
and the next revision's views and method take the new slug.
Each revision regenerates its program. A generated package currently contains one analysis method,
not all conversation methods in one accumulating module.

## The view DAG is the Python data flow

The plan is a topologically ordered DAG of named, materialized relations. A simple question remains a
linear feed-forward pipeline; each stage consumes its predecessor. A decomposed question has multiple
ordinary root pipelines followed by explicit merge stages. Both forms use the same `AnalysisPlan` and
the same emitters.

A simple generated wrapper follows this structure (arguments abbreviated):

```python
class OrdersCustomers:
    def total_amount(self) -> AnalysisResult:
        total_amount_combined = View.from_orm(...)
        total_amount_enriched = total_amount_combined.for_each(...)
        total_amount_filtered = total_amount_enriched.filter(...)
        total_amount_calculated = total_amount_filtered.for_each(...)
        total_amount_total = total_amount_calculated.reduce(...)
        return AnalysisResult(result=total_amount_total, views=(...))
```

A promotion-gap analysis remains equally explicit:

```python
class OrdersCustomersProducts:
    def promotion_gaps(self) -> AnalysisResult:
        top_products_combined = View.from_orm(...)
        top_products_total = top_products_combined.group_reduce(...)
        top_products_top = top_products_total.sort(...).take(3)

        top_customers_combined = View.from_orm(...)
        top_customers_total = top_customers_combined.group_reduce(...)
        top_customers_top = top_customers_total.sort(...).take(2)

        purchased_pairs_combined = View.from_orm(...)
        purchased_pairs = purchased_pairs_combined.for_each(...)

        candidate_pairs = top_customers_top.cross(top_products_top)
        recommendations = candidate_pairs.anti_join(
            purchased_pairs,
            keys=(("customer_name", "customer_name"),
                  ("product_name", "product_name")),
        )
        return AnalysisResult(result=recommendations, views=(...))
```

| Stage | SQL form | Python operation |
|---|---|---|
| Rearranged | `SELECT` of the columns of one table laid out another way, joined to the figures its changes are computed from | `View.from_orm` over one ORM query |
| Combined | Joins of two or more input tables | `View.from_orm` over one ORM query |
| Enriched | Reference inner joins | `previous.for_each`, traversing object relationships |
| Filtered | `WHERE` | `previous.filter`, with an explicit predicate |
| Calculated | Retained columns plus expressions | `previous.for_each`, retaining objects and earlier values |
| Projected | Selected outputs | `previous.for_each`, producing result rows |
| Reduced | Aggregates and optional grouping | `previous.reduce` or `previous.group_reduce` |
| Ordered | `ORDER BY ... NULLS LAST`, optional `LIMIT`; with `ties_on`, `RANK() OVER` the leading terms, keeping `__rank <= n` | `previous.sort`, with explicit tie keys; with `ties_on`, the cut extends while the leading keys equal the last kept row |
| Correlated | Share, running total, or previous-period join | `previous.for_each`, with visible reduction/join expressions |
| Cross | Bounded `CROSS JOIN` | `left.cross(right)` |
| Anti-join | `WHERE NOT EXISTS` over every physical dimension in the left grain | `left.anti_join(right, keys=...)` |

Every plan enters the ORM through a combined view, but one table is not a combined stage
([SHEETS_AS_REASONING.md](SHEETS_AS_REASONING.md) rule 3). `AnalysisPlan.inlined_entries()` marks such an
entry when it has one consumer, and both emitters read it inside that consumer: the SQL stage selects from
the entry's `SELECT` as an inline subquery, and the Python stage opens with the table's ORM load. Neither
program materializes the entry, so both declare the same stages, and the consumer names the uploaded table
as its input. An entry over a table the engine laid out another way (`CombinedView.arranged`) is never
inlined: no upload shows it, so it is the `rearranged` stage of its own.

The actual source includes the ORM query, row classes, transformation bodies, predicates, initial
aggregate state, and operator calls. SQL `SUM(gross_amount)` corresponds to
`SUM(result.total_amount, row.gross_amount)` in the reduction callback. `operators.py` contains
ordinary Python functions and loops, not an expression interpreter. `group_reduce` makes one pass
over input rows and finalizes the groups afterward.

Anti-join keys follow physical column lineage through group dimensions, projections, sorting, and
merges. Different aliases can denote the same dimension; matching aliases alone never prove identity.
Aggregate measures and computed expressions are not implicit equality keys. Ambiguous bindings are
rejected. Cross-table FK-equivalent keys require an additional composite-key proof and are not inferred
by this adapter. A validated plan still does not prove that the proposal captures every part of the question.

Python stages materialize tuples. SQL creates temporary **views**, not PostgreSQL materialized views.
Reading each SQL stage can recompute its predecessors. Both backends retain stage rows for inspection;
that has memory and database costs, including in SQL mode.

## ORM objects and storage

Generated table classes are SQLAlchemy declarative mappings. Stage dataclasses contain ORM objects
and calculated values; they are not the table mappings. For example, a generated `Order` exposes
`customer_id: Mapped["Customer"]` and `city: Mapped["City"]` as relationships. The physical customer
key is stored in a private `_customer_id_value` attribute used for joins and trace flattening.
Composite relationships retain every key pair and have explicit ORM join conditions. A double precision
reference column (element masses, coordinates) is read as NUMERIC by both programs, `CAST(... AS NUMERIC)` in
the SQL lookup and a `NumericFloat` ORM column, so every later stage computes exact decimals on identical values.

Enrichment follows declared scalar paths such as `order.city.country`. Required references drop
missing objects (inner joins); optional references preserve them (left joins). Collection-valued enrichment is rejected until both
emitters implement its multiplicity. The combined query also requires scalar relationships. It assigns
the joined ORM objects directly (`order.customer_id` is the selected `Customer`), so exposing the object
graph does not issue a redundant customer query. Enrichment paths are declared as maximal SQLAlchemy
`selectinload` options; a multi-hop path can issue one bounded query per relationship level. Mappings use
`lazy="raise"`, so an undeclared traversal fails instead of silently producing an N+1 query. If an
enrichment path crosses an object already selected by `combined`, loading re-roots from that object.

Production reads the existing PostgreSQL conversation and knowledgebase schemas. A schema translation
maps logical `conversation` to the already authorized `c_<32hex>` namespace. Python execution does
not eliminate conversation schemas or copy PostgreSQL data into in-memory SQLite.
Generated date columns use native PostgreSQL `DATE`. The hermetic SQLite adapter preserves ISO date
or timestamp text exactly; typed comparison operators compare Python date literals against that ISO
text without discarding the timestamp.

Uploaded tables lack declared primary keys. Automatic lowering proves identity from actual column
values after numeric upload coercion, preferring a unique reference key or identifier and then a
non-null unique composite row. When an uploaded PostgreSQL table has identical duplicate facts,
its snapshot-local `ctid` supplies ORM identity without changing the upload. It is not a durable
business key and must not be retained as identity across snapshots. `"01"` and `1` cannot be distinct
integer identities. Joins still require a proven scalar target. Hand-authored plans must supply valid keys.

World resolution persists an `entity_qid` beside each connected cell. Generated secondary
relationships use that association to expose the actual `knowledgebase.city`, country, hospital,
restaurant, or bank object directly on the input model. Same-name cities can include the uploaded
country as a composite association key. Currency conversion uses the actual exchange-rate object
joined on currency and date, not a precomputed converted amount.

## Request selection

Use one value per URL:

```text
/?load=customer-orders&use=sql
/?load=orders-tiers&use=both
/reason?use=py
/reason/c_6852132aa60a4260a1af3ecced605b4d?use=both
```

`load` selects the home dataset; `use` selects execution for subsequent questions. The browser
preserves it through reason/conversation navigation, example selection, and the Sheets picker.
It includes `use` in direct `/api/reason` and `/chat` bodies. The orchestrator forwards it on every
engine call independently of the model's tool arguments. Unknown values are rejected by request validation.

| Public value | Internal mode | Supported shared plan | Unsupported shape |
|---|---|---|---|
| `sql` | `sql` | Emitted SQL | Existing SQL executor |
| `py` or `python` | `python` | Generated Python | Error; no accepted answer |
| `both` or `verify` | `verify` | Both, comparing every stage | Error; no accepted answer |
| `auto` | `auto` | Row-threshold selection | Existing SQL executor |
| Omitted | Deployment default | Configured policy for every supported shared plan | Existing SQL executor |

Every direct request receives a transient `query` slug, enabling the lowering hook without creating a
named workbook catalog entry. Named analyses retain their persisted slug and revision. Both use
`DETERMINISTIC_EXECUTION_MODE=auto|python|sql|verify`, default `auto`. This environment setting applies
within the supported subset; it does not force unsupported planners to emit Python.

`auto` selects Python at or below `DETERMINISTIC_PYTHON_ROW_LIMIT`, default `10000`, using the total
input row estimate, and SQL above it. The ORM query fetches at most `limit + 1` combined rows and every
Python stage enforces the same materialization cap, so an underestimated join cannot bypass the bound.
If the cap or another generated-Python runtime check fails in `auto`, a database savepoint is rolled
back and emitted SQL runs against the same outer snapshot; the response reports the SQL fallback and
reason, the request's one `[timing]` line carries `py_fallback=<ExceptionClass>`, and
`deterministic_python_fallback` is counted — so a silent retreat from the Python default is visible
in logs, not only in the response body. Only the exception class is logged; the rest of the reason
can quote user data and stays in the envelope. Explicit `python` and `verify` requests are also bounded but fail closed rather than changing
backend. The threshold is a measured deployment policy, not a proof that Python wins for every shape;
input width, reference loading, join expansion, and correlated operations still affect cost.

Successful responses identify the actual execution, for example:

```json
{"execution":{"requested":"verify","actual":"verify","verified":true,"implementation":"shared_plan"}}
```

`actual` uses internal names; `implementation` is `shared_plan` or `sql_executor`, and
`fallback_reason` is populated when `auto` attempted Python before using emitted SQL. Shared-plan responses
also include `deterministic`: actual mode, both sources, manifests, hashes, and optional debug path.
The MCP/chat adapter preserves this evidence. On an unsupported explicit Python request, the error
may report `actual: "sql"`: the current guard checks the completed route result before accepting or
saving it. It does not preflight every planner, and provisional progress can precede the final error.

Opening an existing conversation or inspecting a revision restores saved results. Changing `use`
does not rerun history; submit a question to use the new mode. Conversation snapshot version 3 stores
execution provenance on each derivation sheet because one orchestrated turn may contain several
engine calls with different `auto` choices. Realtime and HTTP transports both bind execution by call
job ID, independent of event arrival order. Before the 1 MiB persistence limit is reached, the client
compacts reproducible preview rows while retaining workbook structure, exact source, and the scalar
result; unsaved user-authored reference rows are never truncated.

Each stage record carries both `sql` and `python`, the latter being the exact slice of the emitted
wrapper that produced that stage (`view_sources` in the emitter's internal manifest). The public
package manifest omits that duplicate index because each served stage already carries its slice.
A stage record shows its rows as the user reads them ([SHEETS_AS_REASONING.md](SHEETS_AS_REASONING.md)
rule 5): a reference column's stored QID displays as its label, a filter stage's label names its condition
in those labels (`where country = 'France'`), and every cell follows the response's wire contract (an exact
JSON scalar for a decimal, ISO text for a date). The executed programs and their parity keep the stored values.
The workbook's per-sheet
badge names the backend that actually ran: `Python` shows the generated loops, `SQL` shows the view's
query. When `verify` ran both, the badge becomes a Python/SQL picker defaulting to Python; switching
re-renders the pair already returned and never triggers a second execution, because verification
already proved the two stage sets equal.

## Execution and comparison

`DeterministicAnalysis.run()` accepts a SQLAlchemy engine or connection. With an engine it opens one
transaction for the entire run and uses PostgreSQL `REPEATABLE READ`, so both backends and all stage
reads share a snapshot. Callers supplying a connection own its transaction and isolation level and
must arrange equivalent snapshot consistency.

Python loads uniquely named in-memory modules, calls the manifest's safe entrypoint method, and
removes those module registrations on exit, including failures. SQL creates temporary views, reads them, and drops them
in reverse order. The service returns complete rows; only trace previews are limited to 50 rows.
The serving API separately retains its existing 50-row answer preview.

Automatic Python execution is wrapped in a database savepoint. A Python failure rolls back that
savepoint before SQL fallback, while both remain inside the engine-owned `REPEATABLE READ` transaction.
Explicit Python and verification surface the error and never accept an unverified SQL answer.

Operators propagate SQL nulls, ignore null aggregate operands, return zero for empty counts, and
return null for empty sums/averages/minima/maxima. Division by zero returns null. Python execution
uses a local 128-digit Decimal context; division and averages round to 20 decimal places with ties
away from zero, matching the emitted PostgreSQL `ROUND(..., 20)` policy. `LIKE` matches `%` (any run) and
`_` (one character) over the whole text as both SQL engines do; a `Lower` operand compares `LOWER(column)`
with a lower-case pattern, so case never decides it.

Verification compares each ordinary stage as an unordered multiset, preserving duplicates and column names.
Explicit sorted stages are also checked in order; top-N adds deterministic tie keys, and a stage with
`ties_on` keeps every row tied with its last kept row on the leading keys.
Decimal values, integers, and decimal representations of floats normalize without rounding significant
digits. A mismatch raises `VerificationMismatch` with the failing view in an exception note.
Agreement does not prove that the shared planner correctly understood the question.

The Spider runner extends the existing denotation evaluator with
`--backend sql|python|auto|verify`, `--python-row-limit`, and `--scalar-only`. Candidate planning and
ranking are unchanged. Generated Python executes the selected typed AST on a separate in-memory
SQLite database; gold SQL still executes independently and correctness still uses
`spider.probe.spider_eval.compare`. Evaluator `auto` grades the successful Python result that AUTO
serving would return, even if the original SQL candidate differs. It executes the original candidate
separately to record discrepancies, never to replace a successful Python answer solely in evaluation.
SQL fallback remains limited to unsupported lowering, row limits, or execution failure. A served
top-1 ranking keeps every tied row in both the SQL candidate and the shared plan
(`SelectQuery.with_ties`, lowered as `SortedView.ties_on`). Only a tied `ORDER BY ... LIMIT n` cutoff with
`n > 1` can differ, because the shared plan adds stable tie keys; report that change in scalar-gold
results rather than hiding it behind an evaluator-only fallback. `verify` still
fails on inequality against the original candidate. Shared-plan stage parity is a separate check
against the SQL emitter, whose tie policy matches the Python emitter. Thus
Python coverage and scalar-gold accuracy are additional fields in the same evaluation artifact, not a
separate correctness definition.

SQLite is a hermetic test backend. Its native numeric storage and arithmetic are not PostgreSQL
NUMERIC. Passing simple SQLite fixtures does not validate arbitrary fractional PostgreSQL arithmetic;
production parity needs PostgreSQL tests with representative values.

## Source layout and lifetime

```text
engine/deterministic/
  plan.py                 shared stages, expressions, tables, and relationships
  lower.py                supported typed AST -> AnalysisPlan
  world.py                resolved world slots -> AnalysisPlan
  compose.py              selected composition primitives -> AnalysisPlan
  context.py              request context and final mode reporting
  operators.py            Python loops and SQL-semantic operators
  runtime.py              package loading, SQL execution, normalization
  service.py              policy, records, snapshot ownership
  emitter/sql/__init__.py SQL source emitter
  emitter/py/__init__.py  Python source emitter and debug writer
  _gen/py/<conversationId>/<slug>/
    base.py
    orders.py
    customers.py
    city.py
    country.py
    orders_customers.py
    manifest.json

engine/decomposition.py       closed proposal grammar and typed-plan fusion
```

Source is emitted in memory in every shared-plan mode, including SQL. Python source is syntax-checked;
Python and verification modes compile and execute it in process. Source comes from the closed emitter.
The loader is not a sandbox for arbitrary client-supplied Python.

`APP_ENV=development` also writes identical source bytes to `_gen`. Before writing, the writer validates
the conversation/slug path and replaces only that directory to remove stale modules. Files remain for
debugging; `_gen` is Git-ignored. Production writes no generated files unless
`DETERMINISTIC_PERSIST_GENERATED=true`. Execution always uses in-memory source, even with a debug copy.
Responses and saved analysis snapshots can retain source: memory-only execution does not mean source
is never persisted.

Records include source and per-file hashes, emitter versions, relationship edges, stages, the declared
output, per-stage dependencies, and human-readable branch/merge sections, plus dataset
version, and knowledgebase release when supplied. World and composition hooks supply the knowledgebase
refresh/model version. Own-data programs have no knowledgebase dependency. A null release is not a
pinned knowledgebase snapshot. Request timing exposes separate emission, Python, and SQL durations
through the existing timing collector; backend durations include stage materialization and ORM loading.

## Coverage and extension

Own-data AST lowering supports unaliased inner joins, Boolean comparison filters (including `LIKE` over
`LOWER(column)`), projections and arithmetic,
`COUNT/SUM/AVG/MIN/MAX`, a median and a sample standard deviation (`MEDIAN`, `STDEV`: both programs take them from
`engine/numeric.py` `decimal_median` and `decimal_deviation`, so they agree to the last place), the two aggregates of
two arguments (`PERCENTILE(column, level)`, a spreadsheet's interpolated percentile at a level above 0 and below 1,
and `CORREL(column, column)`, Pearson's correlation over the rows holding both numbers: `sql_ast.Aggregate.second`
and `AggregateValue.second`, both programs from `decimal_percentile` and `decimal_correlation`; the Python program
gathers a `SeriesState` or a `PairSeriesState` and finalizes it, `FINALIZE_PERCENTILE` with the level), grouped aggregates
whose projected group columns precede aggregates, a column's different values counted, in all or of each group, beside
the query's other figures and in its order, the month of a
date column (`DatePart('month')`, lowered as `FunctionValue` `MONTH`), a grouping by its year-month
(`DatePart('year_month')`, lowered as `FunctionValue` `YEAR_MONTH`, the text '2026-08'), a grouping by week, quarter,
half year or decade, or by the ranges of a figure a question states, whose groups are a stored column of the request's
database (`engine/program/store.py` `group_column`), so that both programs group by a plain column, the average of a
line's own cells in several columns, its blanks left out (`sql_ast.RowAverage`, lowered as `AverageValue`, written
`AVERAGE(a, b, c)`), arithmetic over the outputs of a grouped or ranked query's own row (each total in thousands), a
share of the whole for a
non-distinct column or `COUNT(*)` aggregate (`sql_ast.share_of`, a reduction crossed with the whole's
reduction and divided), and deterministic ordering/limits over selected outputs, including a top 1 that keeps
its ties. `FunctionValue` covers `LOWER`, `TEXT`, `MONTH`, and `YEAR_MONTH`. Unordered non-scalar limits, aliases,
self-joins, DISTINCT, HAVING, subqueries, and set queries remain outside that AST adapter. This is distinct
from the composition adapter's supported ordering and correlated operators.

The world adapter consumes the existing planner's grounded relationship chain, filters, selected
measure, registered calculation, and currency binding. It does not parse rendered SQL. Geographic
and non-geographic world queries, including the default customer-orders FX question, use it. They are
scalar, grouped, or ranked: a total or row count per world attribute value, the top group with its ties,
or the number of distinct non-empty values. A currency conversion converts each row and then lowers as a
`SUM` or `AVG` (`total_<ccy>` or `average_<ccy>`). A non-geographic entity filters by its country or,
through `country.continent`, its continent, and ranks by its country or by an uploaded column inside the
filter.

The composition adapter consumes the existing ComposeEngine's selected primitive records for both necessary
world compositions and selected local analytical compositions. It supports
filters, grouped reductions, HAVING thresholds, divide, share, running total, previous-year joins,
sorting, and top-N. Its ORM reference graph points to the existing knowledgebase relations, not a
model over the flattened `knowledgebase facts` preview. The current compose planner still materializes
its candidate in SQLite to bind and route; the selected answer is executed by the shared plan.
Candidate planning time is not part of the backend-only timing comparison.

Extend coverage by adding typed plan semantics, implementing both emitters, adding stage parity
fixtures, and connecting the relevant planner. Reusable Python and SQL functions are future extension
points, not a current plugin registry. They need explicit types, null/numeric semantics, versions,
dependency records, and tests against independent expected results.

See [TESTING.md](TESTING.md) for verification boundaries and
[the review record](notes/2026-09-10-deterministic-review.md) for findings and remaining work.
