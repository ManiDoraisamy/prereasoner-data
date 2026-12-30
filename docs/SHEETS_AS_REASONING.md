# Sheets as reasoning — the derivation-trail contract

The workbook is not a query debugger: **the sheet stack IS the reasoning**. Each sheet is one
materialized step a careful spreadsheet user would have built by hand, ending in the declared
Result relation. If a user reads the tabs in their topological order they must be able to re-derive the answer with
no hidden inputs. Every emitter of views (the deterministic plan's, `engine/deterministic/`, and
any future path) and the renderer (`web/public/lib/workbook.js`)
follow this contract. Do not restate these rules elsewhere; change them here.

An uploaded table belongs to the conversation and is shown under the name on its tab ("Sales (US)"), wherever a sheet, a
step, a column or a read-as line names it; its identifier (`sales_us`) stays in the SQL and in the engine's own evidence. A
conversation may contain several named analyses over those shared inputs. Each completed analysis revision stores
the exact returned SQL, rows, and provenance. The UI shows short logical tab labels, while the wire-level derived
view names are prefixed by the analysis slug: `total_sales_combined`, `total_sales_filtered`, and
`total_sales_total`. This makes traces unambiguous without turning the tabs into long machine names.
Supported own-data analyses also expose these stages as readable Python under the deployment or request-local policy; the
dual-source contract is defined in [DETERMINISTIC_EMITTERS.md](DETERMINISTIC_EMITTERS.md).

## The step grammar

A linear trail is a subset of these steps, always in this order, each one a real sheet. A complex
trail contains two to four such branches and then one or more explicit merge sheets; it does not
pretend that unrelated branches form one linear pipeline.

| # | op | sheet name (UI label) | appears when | must show |
|---|----|----|----|----|
| 1 | (upload) | the user's sheet names | always | the uploaded rows, untouched (green: the AI never writes here) |
| 1a | `arrange` | `rearranged` | the program reads an uploaded table the engine laid out another way (its columns as lines, its headings beside their lines, each change from one step to the next, be they years, days, quarters, seasons or the grades of a ladder, each item a cell lists a line of its own, each cell under headings of one kind a line: `engine/sheet/arranged.py`), or a table it gathers from several tabs, a line for each thing they name or for each month or other period their days fall in (`engine/program/rolled.py` `gathered`) | that table whole: every line and column, each cell the upload's, a computed change beside the two figures it is the difference of; the step label says what was done ("each column of Table 20 a line") |
| 2 | `join` | `combined` | **two or more uploaded sheets are actually joined**, or one to itself by a key into its own lines ("Reports to"), or sheets of one layout are read as one, or the items of a list column are counted apart | the joined row set with the columns of every participating sheet, a sheet reached twice headed by the key each side is reached through; of sheets alike, every line of each, one sheet under another, the tab it came from before its cells ("join Aston + Bexley"); of a list, each item its cells write on a line of its own beside the line it is of ("item of Languages"), the step's label "each item of Languages a line" |
| 3 | `world_join` | `knowledgebase_lookup` (renders as "enriched") | a knowledgebase reference table is joined | the base rows **plus every reference column any later step uses** (e.g. `country`), badged with the reference source |
| 4 | `filter` / `world_filter` / `time_filter` / `having` | `filtered` | rows are dropped | the kept rows; the step label names the human-readable condition |
| 5 | `convert` | `calculated` | per-row arithmetic (e.g. currency), or a column the engine reads out of the upload's own cells (the 60 of "45 kW (60 hp)", a person's first and last name as one, a line's one amount out of the columns it stands in one of, what a footnote says of a cell: `engine/sheet/model.py` `Column.of`), which stands before any lookup; or what another tab's rows come to for each line, or for the month it is (SR23); or lines are grouped by what no column lists: ranges the question states ("under 18, 18-30 or over 30"), a quarter, half year, week or decade of a date | each input value beside the exact factor used (rate + its publication date) and the derived column, so the Result is visibly that column aggregated; a column read out of cells beside those cells, badged as read from them, never as looked up; the range each line's number is in beside that number ("range of Age", blank where it is in none), the ranges in the step's label |
| 6 | `select` / `group_agg` / `topn` / `sort` / `yoy` / `running` / `divide` / `share` / `run` | `selected columns` / `total` / `top_results` / `run` / … | the final shaping | the aggregate the Result overlays, or the kept columns of each row; a top 1 keeps every row tied with the first; a run counts the most rows in a row its condition keeps |
| 7 | `cross` | `candidate_pairs` | two independently bounded result sets form every candidate combination | both input rows flattened into one row; each input keeps a cutoff the question states, and their product is at most 10,000 |
| 8 | `anti_join` | `not_yet_purchased` / … | candidates already present in an evidence branch must be removed | left rows with no SQL-equal key pair in the right branch, implemented as `NOT EXISTS` / `anti_join` |

The rail renders complex sections recursively from the declared output. For example:

```text
Promotion gaps
├─ Candidate pairs
│  ├─ Top buying customers
│  └─ Top selling products
└─ Existing purchases
```

Each section contains its real materialized sheet buttons. Each button carries `PY ran`, `SQL ran`,
or `PY = SQL`; selecting it opens that exact stage and its SQL/Python source picker. The bottom tab
strip remains a flat topological list because it is a workbook navigator, not a second tree.

## The rules

1. **Executed program only.** A sheet's rows come from the named stage that actually ran. In SQL
   mode that is the exact emitted statement and its cursor rows. In Python mode it is the exact
   generated `View` transition and its materialized objects; the recorded SQL is the deterministic,
   stage-aligned counterpart, not a claim that an SQL view produced those rows. Verification mode
   executes both and releases the SQL rows only after every named stage agrees. Never substitute a
   prettified or reconstructed program for either emitted source.
2. **No forward references.** Any table, relation, or column a step joins, filters, or projects must
   already be visible to the user: on an earlier dependency sheet, or browsable in the **Reference** tab
   (the knowledgebase table the lookup used). The reference-lookup sheet exists precisely so a
   later `WHERE "city"."country" = …` filters a column the user has already seen.
3. **No no-op sheets.** A step that neither adds a visible column nor changes the row set is not
   shown. Concretely: `combined` requires ≥2 uploaded sheets in a real join or read as one, or a key of one into its own lines — a world lookup is
   NOT a combine; a single-sheet trail starts at the reference lookup (or at `filtered` when no
   reference is needed). `rearranged` is shown only where the program reads the table laid out so, for
   its columns stand on no sheet before it; a reading of the sheet as it lies has none.
4. **Projection may narrow, usage may not widen.** A later sheet may drop columns it no longer
   needs (`calculated` need not re-show `country`), but it may never *use* a column that no
   earlier sheet displayed (rule 2). A sort may rank by a value the previous sheet shows and keep
   only the question's columns ("the 2 customers by total spend": `total` shows each customer's
   spend, `top_results` the two names).
5. **Entity values display as human labels.** Reference columns store QIDs (`Q142`); displayed
   rows and step labels resolve them (`France`) via `knowledgebase."words"`. Both emitted programs
   keep the storage literal—the executed source is the proof, the label is the explanation, and
   the step label bridges them (`where country = 'France'`). The own-data path's store holds each
   reached column's labels and compares text by its folds (`france`); its sheets and step labels
   name each store column as the request does (`city → country`, never `c3_f`) and spell each fold
   as the sheet writes it (`where city → country = 'France'`), while both programs keep the
   store's names and folds (`engine/tables.py` `StoreNames`).
6. **Result overlays the declared output sheet.** The output is normally the final topological stage,
   but result identity comes from the plan manifest rather than array position. A final aggregate is
   its own sheet (`total`) so a per-row `calculated` grid is never replaced by a single number.
7. **Provenance on every column.** Each sheet's columns carry their source badge — SRC (user
   upload), KB (knowledgebase reference), FX/AI (derived) — from the server-authored
   `column_provenance`; the UI never guesses. A currency the conversation stated for a measure is a
   private engine column (`__currency_for_<hash>`); its header reads `<measure> currency` from that
   provenance (`asserted`, operation `measure currency`), never the private name, and no lookup
   step is shown for it.
8. **One grammar for every path.** The own-data DAG, compose engine, and world-grounded conversion trail
   any future emitter produce the same ops, names, and ordering above. If a path cannot express
   its work in this grammar, fix the path, not the grammar.
9. **Named revisions are immutable.** `modify` creates the next revision under the same analysis id; it does not
   overwrite the prior response. `create` receives a distinct engine-owned id and a collision-free slug. A
   `modify` may shorten the analysis name by dropping filter words its question no longer asks about; the id and
   revision history are kept, and the next revision's sheets carry the new name.
10. **A workbook link is exact.** “Reasoning steps for total sales” links to both the analysis id and revision.
    Selecting it retains the source and private-reference tabs and replaces only the derived stack. The chat lists
    the open workbook's steps under the answer that owns it and nowhere else; every other answer shows its name. A
    link from outside opens the whole chat at that answer. Stale analyses are marked when a source table changes
    and must be recomputed before their old values are treated as current.
11. **Dual emitters stay stage-aligned.** When an analysis is in the dual-emitter subset, every
    SQL view and Python `View` has the same slug-prefixed name and consumes the same named dependencies.
    Linear stages normally consume the immediately prior stage; `cross` and `anti_join` name both inputs.
    Operators are visible in the generated function at that transition. Grouping is one
    named `group_reduce` stage even though its implementation maintains an in-memory group map.
12. **Decomposition does not author computation.** A model may propose only bounded natural-language
    leaf questions and a closed merge topology after the engine requests it. The one own-data
    selection binds every leaf to schema, and one typed DAG supplies both emitters. No text of the
    decomposition proposal becomes SQL, Python, a table name, a column name, or a join key. A leaf with
    no reading the leaf contract accepts rejects the proposal, and the model restates that leaf
    ([ARCHITECTURE.md](ARCHITECTURE.md#own-data-sql-planner)).

## Verification checklist: the register

Each line has an id and the test that holds it; a line no test holds is checked by the release's Chrome gate alone and
says so. A release record lists what the release takes away against the one before (`python -m regress.release_record
BASE`: tests deleted, assertions removed or changed, demo expectations changed, capabilities retired, skips with their
reasons). A check is kept only with the damage it refuses: each test below fails on a trail broken its way.

- SR1. Tabs read in topological order; each linear branch reads uploads → (rearranged) → (combined) → (reference lookup)
  → (filtered) → (calculated) → shaping, and Result overlays the declared output. Held by `tests/test_datasets.py`
  `sheet_contract` (every demo prompt and standalone follow-up, served) and the trail tests of `tests/test_connected.py`.
- SR2. A complex analysis shows one nested dependency tree in the rail; every branch/merge node opens a real sheet and
  displays its actual Python/SQL execution badge. Chrome gate only.
- SR3. No `combined` tab when only one sheet was uploaded and no key of it reaches its own lines. `tests/test_geo.py`
  (live: "fx+world single sheet"); `tests/test_connected.py` `test_a_key_into_its_own_tab_heads_its_lines_by_the_key`.
  An answer over several sheets of one layout starts with one `combined` sheet that holds every line of each, and no
  later sheet reads a tab past it: "the total of Amount on Aston and Bexley together" showed one sheet, 125, said to be
  made from Aston, whose own amounts total 80, until 2026-12-25.
  `test_an_answer_over_sheets_alike_starts_with_the_sheet_that_combines_them`.
- SR4. Every column used by an emitted filter/join/projection is visible on an earlier sheet or in the Reference tab.
  `sheet_contract` (a filter's label reads only columns shown earlier).
- SR5. Step labels are human-readable (no bare QIDs). Chrome gate only.
- SR6. The Result equals the declared output sheet, row for row; for conversions, the `calculated` column recomputes
  (amount × rate, exactly). `sheet_contract`.
- SR7. Provenance badges name the true source (SRC/KB/FX), not a generic AI. `tests/test_connected.py`
  `test_a_decided_readings_trail_names_and_badges_what_it_reads`.
- SR8. A modify follow-up keeps the analysis id and increments its revision; a distinct question creates a new id.
  `tests/test_conversations.py` (live: the modify tests).
- SR9. A modify that drops a filter drops that filter's words from the analysis name, never adds words.
  `tests/test_conversations.py` `test_modify_renames_the_analysis_in_place_without_its_dropped_filter` (live).
- SR10. A top-1 question whose top value is tied shows every tied row. `tests/test_program.py`
  `test_ties_keep_every_tied_line`.
- SR11. Each historical rail link restores its exact result while the input-table tabs remain present. Chrome gate only.
- SR12. A decided reading shows every sheet it owes, declared from its program and the request's links, not from the
  views emitted: a lookup for a column the links reach, rates and calculated sheets for a converted amount, a calculated
  sheet for a column read out of the upload's cells, each cell of it held to those it is read from
  (`test_a_column_read_out_of_cells_stands_beside_them_and_is_no_lookup`), a combined sheet reading each table a key
  reaches (`engine/program/lowering.py` `owed`), a rearranged sheet for each table read
  laid out another way, by its label (`owed` `arranged`, empty for a reading of the sheets as they lie: SR22), and a
  filtered sheet for each
  condition the program keeps lines by (`owed` `filters`), a line picked by its label, section or place among them
  (only the guard that a line is a record is the store's), or, where the condition keeps every line, the record of it
  (`kept_whole`), held against every line it read. `sheet_contract`; `tests/test_connected.py`
  `test_the_sheet_contract_rejects_a_trail_broken_each_way` (eleven damaged trails, and the trail 5294ce14 served,
  refused for the lookup, rates and calculated sheets it left out),
  `test_a_line_picked_by_its_label_is_a_filtered_sheet_the_total_reads`,
  `test_a_row_label_or_position_is_a_real_filter_even_on_an_all_record_sheet` and
  `test_each_condition_a_reading_states_is_a_filtered_sheet_or_kept_whole`.
- SR13. A rate is drawn as the European Central Bank writes it, and each converted line recomputes from the amount and
  rate as drawn. A cross rate through the euro, which the ECB does not publish, is drawn at the fewest significant
  digits, six at least, at which each line's amount times it is the product drawn, one precision on every sheet of the
  answer, the exact factor in its tooltip and the record. `web/tests/workbook_reference.test.js` (`asTyped`,
  `rateDigits`); the Chrome gate reads the drawn cells.
- SR14. A reopened conversation names its steps as they were served, and a step saved with fewer rows than it has
  reopens from the complete analysis. `web/tests/workbook_reference.test.js`.
- SR15. Every release record lists what the release takes away, a change to this checklist or to `sheet_contract`
  or any helper it calls, a check emptied over several lines, and each browser or node test case and check a
  surviving test file loses (taken out, turned to `test.skip`, or a Python test left out of `TESTS`) among it.
  `tests/test_release_record.py` (613664d8 and 1f4021e5 each flagged for the lookup sheet).
- SR16. Every sheet is its step recomputed from the sheet it reads: a lookup, rates or calculated sheet holds exactly
  its input's lines, the columns both show cell for cell; a combined sheet each table's lines; a filter its input's
  lines that meet its label's conditions, those it drops not, and it drops one; a total its function over the column
  it names, group by group; a selection or ordering its input's lines, an ordering's lines in the order its record
  states (`order`: each term the input sheet's column it ranks by and its direction, or the line's own order; its limit,
  offset and ties), a top results sheet exactly the lines that order puts first, every tied one kept; a sheet of cells
  each beside its whole line (a figure read across columns on the lines a condition keeps) holds each filled cell of the
  sheet it reads once (`_cells_beside_lines`), and a served verdict's word is its sheet's figure, Yes its 1 and No its 0
  (`_said`: until 2026-12-25 the contract refused every served yes and no, their trails right). Each rate is
  the knowledgebase's for its line's code and day, each reached country the one its city's entity holds in the
  request's own database, one reached value for each source cell, and every column badged by its source. Each sheet
  shows its first 50 lines of the count it holds and says so where it holds more ("showing the first 50 of 120
  rows", `web/tests/browser/release-flow.spec.js`), and an answer's sheets come with the record of the run that made
  them. `sheet_contract` (`_recomputed`, `_ordered`, `_looked_up`, `RequestTruth`; the served suite carries every line
  of each sheet in its own process, tallies the checks it made and could not make, and lists each total whose column
  it cannot name; it also holds each answer against the same run's execution as it was before presentation,
  `observe_execution`, `_check_execution`, which shows presentation changed nothing and never replaces the
  recomputation from the upload); `tests/test_connected.py` `test_the_sheet_contract_rejects_a_trail_broken_each_way`
  (32 damaged trails, among them the Accuracy review's fifteen, and two only the database can tell) and
  `test_the_returned_workbook_still_matches_the_execution`.
- SR17. No column is headed by a plan's own name (`value`, `value_1`, `top_categories_value`): a figure is headed by
  its formula, a figure a cross or anti-join sheet holds as the sheet it comes from heads it, two that would read
  alike by the conditions each was kept by or else the part of the analysis it comes from, or a group's own by what its
  groups are of ("where [SUM(Score) for each Name] > (0.2 * [SUM(Score)])", the names with over a fifth of the total;
  the names above the overall average read "where [AVERAGE(Score)] > [AVERAGE(Score)]" until 2026-12-25), and a
  calculation names
  each figure it reads by that header in brackets ("[SUM(Amount) where City = 'Paris'] / [SUM(Amount)]"). Where the
  answer gives its columns in another order than its sheets, the figure asked of the top group before the group ("how
  many goals did the top scorer score": 15, Ann Lee), each sheet still heads and badges a column as what it holds
  (`engine/program/execute.py` `answer_order`; read by place, each player's total stood under "Player" and the 15 was
  badged the upload's until 2026-12-25: `tests/test_connected.py`
  `test_the_top_groups_figure_stands_before_it_on_the_result_alone`); a
  key a grouping computes from a date column is headed by what it computes in words ("month of order_date", "year
  of Date", "calendar month of Date", "day of the week of Date": `engine/deterministic/service.py` `DATE_KEYS`; "week
  (from Monday) of Date", its groups by their Mondays, "2026-08-03", "quarter of Date" "2026-Q3", "half-year of Date"
  "2026-H2", "decade of Date" "2020-2029", "range of Age" by the ranges the question states:
  `engine/program/output.py` `grouped_name`; it
  showed `key_0`, then the plan's `year_month(order_date)`) and each total and the groups' order are recomputed from
  the days the sheet below holds; a day of the week is its name on every sheet (Monday, never 1:
  `ExecutionResult.displayed`, `engine/sql_ast.py` `weekday_name`), and its sheets are ordered as a week reads,
  Monday first, and so is a month of any year (August, never 8, as the column writes its months where it names them:
  `engine/tables.py` `StoreNames.value`), in the year's order; a
  decomposed answer's columns are its output sheet's. A count of groups is headed by the key it counts
  ("COUNT(DISTINCT Currency)", `engine/program/lowering.py` `_groups_counted`), apart from each group's own "number
  of lines" beside it: counted as lines, the Result's name for the one ("rank", "number of different Currency")
  headed the other too. The place a named line or group holds is the count of the lines or groups that stand before
  it and its own, kept by one filtered sheet whose label says so ("where Score > [Score where Name = 'Bob'] or Name
  = 'Bob'"), and the Result heads that count "rank". A formula calls no function the plan only stores or reads a
  value by (`engine/deterministic/service.py` `STORAGE_FUNCTIONS`): a difference is "Amount → USD - Amount", as a
  spreadsheet's - reads a blank as 0, never "blank_zero(Amount → USD) - ..." (orders-tiers on 00552-yej).
  `tests/test_connected.py` `test_a_difference_and_a_total_across_columns_are_headed_as_a_spreadsheet_writes_them`,
  `tests/test_connected.py`
  `test_a_shares_two_totals_are_headed_apart_and_its_ratio_names_them`,
  `test_a_total_by_month_heads_its_month_by_what_it_computes`,
  `test_a_count_of_groups_and_a_day_of_the_week_read_alike_on_every_sheet_once_served`, `tests/test_complex_datasets.py`
  `test_a_decomposed_answer_heads_each_figure_by_what_it_computes`, `sheet_contract`'s plan-name rule.
  A figure of the few highest or lowest numbers of a column keeps its lines by one filtered sheet at the last number
  taken ("where transfers >= 11"; where lines tie at it and one is left out, "where (transfers > 9 or (transfers = 9
  and row position <= 3))"), and its formula is a spreadsheet's `=SUM(LARGE(range,{1,2,3}))`, the conditions a FILTER
  inside it: `tests/test_connected.py` `test_the_few_highest_numbers_a_figure_takes_are_one_filter_in_the_sheets_words`.
  A figure of the few lines with another column's highest or latest values keeps them so too, by one filtered sheet
  at the last value taken ("where Day >= 2026-01-09"; a tie left out, "where (Day > 2026-01-09 or (Day = 2026-01-09
  and row position <= 2))"; in a column of times, the lines of the last day taken each by its place, "where (Pickup >
  2023-01-07 or (Pickup = 2023-01-07 and (row position = 1 or row position = 3)))"), and its formula is
  `=AVERAGE(TAKE(SORTBY(FILTER(...),FILTER(order,...),-1),10))`:
  `tests/test_connected.py` `test_the_few_lines_another_columns_values_take_are_one_filter_in_the_sheets_words`.
  The hour of the day a column of times groups by (2026-12-23) is headed so too, "hour of the day of Submitted At"
  (`engine/tables.py` `StoreNames.column`), its groups 0 to 23 in the day's order; `sheet_contract` recomputes each
  hour's total where the sheet below shows its cells' times, and counts the check not made where it shows only their
  days, as a sheet prints a date.
  A rounded figure says its place on its sheet, "round([SUM(Score)], -1)" over 30 where the total is 28 (the census of the
  program forms). Two figures from two tables are each headed by the table they are of where they would read alike
  ("members: number of lines" beside "bookings: number of lines": `tests/test_connected.py`
  `test_figures_of_two_tabs_named_alike_are_headed_by_their_tabs`).
  A list told in a size the question names ("total likes in thousands for each channel") heads each figure by it ("total
  Likes (in thousands)"), its rows and their order those of the plain list and every other cell as it was: a rate beside
  the total it is made of stays the rate of the two totals. The sheet that works it out says so ("each Score / 1000 once"), no
  label holds a plan's own name for a branch ("anchor 1"), and a column computed only to order the lines by is not shown
  beside the one it orders: `test_every_figure_told_in_a_size_is_the_plain_one_over_it` (each ranking, breakdown and
  figure of the census) and `test_the_sheets_of_a_figure_in_a_size_say_what_they_hold`.
  The average of a line's cells in several columns is one formula over them, "average(Maths, Physics, Art)", the cells
  beside it and a blank none of them; the contract recomputes it by those words:
  `test_a_lines_average_is_recomputed_from_the_sheet_that_shows_it`.
  A date cell that writes a time of day shows it on every sheet of lines, and an order that ranks by such moments says so
  in its record (`timed`): of three trips on one day the first is the first by the clock (`_ordered`).
- SR18. No tab is named by the store: a sheet's tab is its stage's name, or for a step the client names by its label
  that label, so a second sheet of one step in one analysis is numbered ("rearranged", "rearranged 2"), never named by a
  table's id ("t0 calculated" showed on orders-tiers from 94eb71a6 until the Chrome gate on U1a, 2026-12-16). The numbers follow the tabs: where
  the trail's conversion comes before the question's own calculated sheet, the conversion's is "calculated" and the
  question's "calculated 2" (U1a.1 numbered them the other way). `tests/test_connected.py`
  `test_a_second_sheet_of_one_step_is_numbered_never_named_by_its_table_id`, `sheet_contract`'s stage-name and
  numbering rules.
- SR19. A key's table is shown whole and its amounts are converted as the sheet's own: the combined sheet carries every
  own column of the other table, a column that restates one of the sheet's ("Currency" beside the orders' Currency,
  which the catalog holds no copy of) among them, by that table's name; an amount the key reaches that the request's
  links convert is read on the rates and calculated sheets at its line's rate, beside its amount and the currency it is
  in, never as a lookup. On production's link builder both were missing (the Accuracy review of U1a.1, F4). A column
  of the other table that restates one of the sheet's is that table's column, its cells and badge the upload's, on that
  table's side only, and never stands in for the column it restates: a customers' Points equal to the orders'
  converted amount took that amount's product off the calculated sheet (the Accuracy review of U1a.2, finding 1). A
  column the other table's side holds already (its key, or a column its key reaches) is restated by none of that
  table's columns: customers' Level equal to the Tier their key reaches took Tier's place there and "where Tier =
  Gold" served no answer, and reps' Grade or Client restating the customers' Tier or key took them off the customers'
  side (the Accuracy review of 40f606bb, finding 1). Such a twin is on no sheet yet (U1b). A table reached on through
  another's key, where that key is the very column the other is reached by (the sales' Product, the stock's, the
  prices'), shows its key too, told as reached by the other's: no column of the sheet's own table stands for it, and the
  prices stood there without their Product (2026-12-29).
  `tests/test_connected.py` `test_an_amount_a_key_reaches_is_converted_on_the_sheets_and_its_table_shown_whole`,
  `test_the_key_of_a_tab_two_keys_away_over_one_column_stands_on_the_combined_sheet`,
  `test_a_keyed_tables_own_column_that_restates_a_converted_amount_leaves_the_amounts_product_on_the_sheet`,
  `test_a_column_a_keyed_table_holds_twice_or_another_keyed_table_restates_stands_only_on_its_own_tables_side`,
  `sheet_contract`'s upload-columns and owed-sheet rules.
- SR20. A reading compared with another line's value or with the keys another table holds (an anchored reading, "a
  larger amount than Bob's"; an absence, "customers with no Paris order") shows its lines with every column of the
  upload, as a filtered sheet does, and no sheet that repeats the one it reads: a selection of columns its sheet shows,
  each as it is, or an ordering of one line, that keeps every line is no sheet (`engine/deterministic/service.py`
  `_repeats`, rule 4's no-op filter; "1 value", a total's figure selected alone, among them), and a subquery's join of
  the query's own tables is the query's one combined sheet
  (`engine/deterministic/lower.py` `shared_entries`). The value crossed onto each line is headed by the condition it
  was kept by (SR17 for a column the cross carries as it is: "Amount where Customer = 'Bob'" beside each line's
  Amount), badged as computed, and the cross is named by what it puts beside each line ("beside Amount where Customer =
  'Bob'"; the client's tab "compared", never "candidate pairs"); an absence is named by the lines it keeps ("whose
  Customer is on no line where City = 'Paris'"), and a yes/no comparing two lines' cells heads each by its condition
  ("[Amount where Customer = 'Ann'] > [Amount where Customer = 'Bob']", where it read `value_1 > value_2`). A filter's
  label reads each column a sheet carries as
  the request names it, a line's own column left out and a fold spelled as the sheet writes it, and such a figure in
  brackets: "where Amount > [Amount where Customer = 'Bob'] and (Customer is empty or Customer != 'Bob')". The sheets
  showed "anchor 1 result", "anchor 1 top results", "anchor 1 value", the one join twice, the lines without City and
  Currency, two columns headed "Amount" and "where t0___role = 'record' and (t0__c2_n > anchor_1 and ...)" until
  2026-12-16. Of several figures crossed onto each line, one after another, each is headed by the conditions its own
  lines were kept by, and the line's own by none of theirs ("Amount" beside "Amount where Customer = 'Bob'" and "Amount
  where Customer = 'Ann'"); a condition named inside another reads in these words at every depth. Every reading has its
  sheets, whatever its lines are held against (DECISIONS.md, 2026-12-29). `tests/test_connected.py`
  `test_an_anchored_reading_and_an_absence_keep_the_uploads_columns_in_the_requests_words`,
  `test_an_answer_held_against_other_lines_comes_with_its_sheets`,
  `test_every_form_can_be_laid_out_beside_every_condition`,
  `web/tests/workbook_reference.test.js`.
- SR21. Every program form reads in the request's words, on its sheets and in its labels. A line's place is its "row
  position", counted from 1 ("where row position > [row position where Name = 'Bob']" for the line after Bob's, or a
  line order), and a stage that shows no column (the place of the first line a reading names) or a cross that puts
  only such a figure beside each line is no sheet; a sheet whose only figures are lines' places shows them. Where a
  cross's two figures would head alike and were kept by the same conditions, each is headed by what it was ranked by
  ("[Name with the highest SUM(Score)] = [Name with the highest SUM(Bonus)]"; an ordering by a line's own place is the
  sheet's order, not a ranking). A calculation names a store column it carries as it is by its name and spells a text
  compared with it as the column writes it ("Name = 'Cy'"). A table's cells read across its columns (a peer rank, a
  figure across columns cell by cell) show "column" and "cell" (`engine/tables.py` `StoreNames.PEERS`), their condition
  "where (column = 'Score' or column = 'Bonus') and cell is a number", and `sheet_contract` checks each shown cell is a
  cell of the column it names. A prose column's count of words is "number of words of Notes" and a text column's
  length "number of characters of Name", each counted from the upload's cells and badged as derived, a branch's step is
  labelled by its step ("top results"), and a computed figure keeps its own badge, never another branch's of the same
  plan name. A longest run is labelled "longest run" and its figure headed by the condition each line of the run meets ("most
  lines in a row where Score > 3", `engine/deterministic/service.py` `RUN`); its condition keeps no line, so it owes no
  filtered sheet (`engine/program/lowering.py` `_selections`), and `sheet_contract` recomputes the run from the sheet
  it reads, as it recomputes a median and a sample standard deviation. A figure of two arguments is headed with both, as
  a spreadsheet writes it ("PERCENTILE(Score, 0.9)" for the 90th percentile, "CORREL(Score, Bonus)":
  `engine/deterministic/service.py` `_formulas`), its step labelled "percentile" or "correlation", and the Result heads
  it by the answer's words ("90th percentile Score", "correlation Score and Bonus"); `sheet_contract` recomputes each
  from the sheet it reads (the percentile by its position among the column's numbers in their order, the correlation
  over the lines holding both numbers) and refuses a Result headed by another percent or by another figure's word. An
  ordering's record marks as the line's own
  order only its place or row id: a label's length, which puts the shortest label a reading names first, is no line
  order, and no sheet shows it, so that ordering is counted not checked. The census of the program forms' sheets
  found 12 of 60 forms broken on 2026-12-16 (an empty "anchor 1 total" sheet, "where line > anchor_1",
  `year_month(Day)`, `_t0_peers_`, "value_1 = 'cy'", "1 top results", a count of words headed "Notes", SUM(Bonus)
  badged SUM(Score)), and 4 more of 104 once widened to every form of the language (a run headed "value", a median and
  a deviation the contract could not recompute, a total line's ordering recorded as line order).
  `tests/test_connected.py` `test_every_program_form_reads_in_the_requests_words` (804 forms, each as run and as served; it
  fails when a form of `engine/program/language.py`, or a kind of one, has no case, and refuses a trail damaged each way) and
  `test_a_percentile_and_a_correlation_are_headed_by_the_answers_words_once_served`, `web/tests/workbook_reference.test.js`.
- SR22. A table the engine laid out another way before it computed is a sheet of the trail, the first of the sheets that
  read it. "In which fiscal year did total clinical trials R&D expenditures first exceed 3 billion dollars?" is answered
  over the sheet with each of its columns a line, and its filtered sheet read "Year" and "All clinical trials R&D",
  which stood on no sheet a person had seen (2026-12-25). It is a stage both programs run, over the table as the
  request's database holds it. Its label is one wording a way, kept in one place (`engine/sheet/arranged.py` `SAID`):
  "each column of Table 20 a line" (the levels of a header of several, "men" over "university degree", each in a column
  beside its name), "each group of columns of Table 20 a line" where every group holds the same ones, "each heading of
  Table 20 a line", "the headings of Table 20 beside their lines",
  "only the main lines of Table 20", "each period of Table 20 a column" (and "of Sales" after it where the one figure's
  cells stand under the periods alone), "each figure of Table 20 less the one before it", "each item of Officers in
  Cases a line" and "each pair of items of Officers in Cases a line" for a column whose cells list several, "each cell of
  Rota a line", "each item of the cells of Rota a line" and "each pair of items of the cells of Rota a line" where the
  columns are headings of one kind (days, cities, posts); the table is
  named by its tab, "table 2 of Table 20" where the tab holds several, "the main lines of Table 20" where those were
  laid out again. The sheet shows the table whole, headed in the words of the read-as line, each cell badged the
  upload's and written as every derived sheet writes one (a number by its digits alone, "$1,234" as 1234,
  "US$57,500.00" as 57500), "€110.5M" in full, 110500000, by what the workbook's loading read its letters to say (the
  contract, which reads no letters, holds it to that number times a power of a thousand), but a percent as the upload
  writes it, "21.9%" there and on each sheet after it (`engine/tables.py` `StoreNames.value`), where the store holds
  the fraction. By item the number in the
  brackets after an item stands beside it ("Scorers: number in brackets"), and 1 beside an item with none where the
  numbers written start at 2, as a tally leaves the single one unwritten: with such a 1 among them the column is badged
  computed (operation `tally`), and else the upload's. By period and by change a column that says something of whose the
  figures are ("Domicile State" of an insurer) stands beside its name, the latest of it where a few changed theirs. The
  steps of a sheet by change are its days, months and years, or quarters, seasons, weeks, month names, matchdays and grades
  written as text or as numbers, in a column or over the figures, a larger step beside the smaller; they run in the order
  of time whichever way the upload lists them, for a sheet that lists its latest line first had each rise as a fall
  (2026-12-27). Each cell of a step is the upload's, and the contract holds each change to that step and the one before
  it: `test_a_sheet_of_the_changes_between_named_steps_is_held_to_its_upload`. A
  change is badged computed (operation `change`), and stands
  beside the figure it is of and the one before it. Every later sheet reads this one, never the upload past it, and the
  Result heads its columns with this sheet's badges, not with another upload's of the same name (`engine/provenance.py`
  `_laid_out`). The reading declares each such sheet (SR12), two are numbered in the order of their tabs (SR18), and a
  reading of the sheet as it lies has none. `sheet_contract` finds each cell shown on the upload at the place its line
  and its header name (`_rearranged`, which reads the upload's own rows and takes nothing from the engine but the
  label), recomputes each change from the two figures beside it, and refuses what is left out where the way itself
  leaves nothing out: a line or a column by column, by group and with the headings, a column between two of the main lines', a
  year between two others by change, an item, a pair or a line that lists one by item and by pair (`_items_as_lines`:
  any word a cell holds past the items shown, but the one that joins the last to the others). Which lines, headings and
  periods the other ways keep the upload does not say, so one missing there is counted as a check not made, and a blank
  in a heading's column passes. A table gathered from several tabs ("What was our profit each month?" over sales and
  expenses, "How many bags of each material are left?" over what came in and what went out) is such a sheet too, "each month
  in Sales and Expenses a line": it reads each of those tabs, holds the one column that says what each line is, a period in
  time and a thing where the tabs first name it, badged as gathered (operation `gathered`) from them, and what a line's rows
  of each tab come to follows on the calculated sheet (SR23). The contract makes it anew from the tabs' own rows
  (`_gathered_out`): no line twice, none of nothing a row holds, none left out.
  `tests/test_connected.py` `test_a_sheet_laid_out_another_way_is_the_trails_first_sheet`
  (each way, its lines written by hand), `test_the_sheet_contract_rejects_a_rearranged_sheet_broken_each_way` (59
  damaged sheets, each refused for its damage),
  `test_the_sheet_contract_reads_the_items_of_a_cell_however_it_writes_them` (12 sheets, 26 damaged),
  `test_a_number_with_letters_after_it_stands_in_full_on_a_rearranged_sheet`,
  `test_a_heading_named_by_a_figure_is_no_line_left_out`,
  `test_a_name_that_changed_over_the_periods_shows_the_latest_of_it`,
  `test_every_program_form_reads_a_rearranged_sheet` (569 forms),
  `test_a_reading_of_the_sheet_as_it_lies_shows_no_rearranged_sheet`,
  `test_each_table_laid_out_anew_stands_on_a_sheet_of_its_own`,
  `test_a_compound_questions_part_keeps_its_rearranged_sheet`,
  `test_a_percent_reads_alike_from_the_rearranged_sheet_to_the_answer`,
  `test_a_workbook_kept_for_its_conversation_keeps_how_its_tables_are_laid_out` and
  `test_an_answer_over_a_table_laid_out_anew_is_served_with_its_sheet`; `tests/test_provenance.py`
  `test_a_sheet_over_a_rearranged_one_keeps_what_its_columns_are_of`; `web/tests/workbook_reference.test.js`.
- SR23. What another tab's rows come to for each line of a sheet, which a question needs and no cell holds, is a column of the
  calculated sheet, badged with how it is worked out: "total of Amount in Expenses" says which tab, over which rows (those
  whose Category is the line's own, or whose Date falls in the month it is), and under what condition. The sheet names that
  tab after the sheet whose lines it shows, or, where the column adds up no cell of the upload but an amount in the currency
  its question wants, the other tab's own calculated sheet, which shows each amount beside its rate and stands before it
  (`engine/deterministic/plan.py` `EnrichedView.beside`). A line no row names has 0, and the sheet's own total line none.
  `sheet_contract` adds each up anew off the upload that holds the rows or the sheet that shows them (`_rolled_out`), and
  refuses a sheet that names neither. `tests/test_connected.py` `test_the_contract_adds_a_tabs_rows_up_anew`,
  `test_the_contract_makes_a_table_gathered_from_several_tabs_anew`,
  `test_what_another_tabs_rows_come_to_is_added_up_in_the_currency_a_question_wants`,
  `test_what_a_tabs_rows_come_to_stands_beside_the_figure_another_tab_holds`.

Registered in `CLAUDE.md`'s ownership map. Demo datasets under `web/public/dataset/` are the
standing fixtures for this checklist.
