# Review of the evaluation and training data in use (2026-11-28)

Every verdict here is a proposal. The owner confirms or overrides it in the `Owner's verdict` column of each CSV; no
key, expectation, grader or loader was changed. The standard public benchmarks (WikiTableQuestions, DataBench, Spider)
were not re-derived: their questions and graders are their publishers'. Only their use is listed.

## What was reviewed, and how

| Data | Used for | Method | Record |
|---|---|---|---|
| Fresh dev: 176 questions on 44 government workbooks, keys written by Gemini and checked by a second Gemini pass | development measurement | 8 reviewers answered every question from the cells without the key | `fresh_dev_review.csv`, `.json` |
| Messy dev: 120 questions on 10 seeded workbooks, keys computed by `regress/messy_cases.py` | development measurement | 2 reviewers answered every question without the key and named every other reading they would not call wrong | `messy_dev_review.csv`, `.json` |
| Demo gate: 24 prompts and 81 follow-ups with shipped expectations | release gate | 2 reviewers answered every turn in order without the expectations, at the ECB rates of 2026-11-18 | `demo_gate_review.csv`, `.json` |
| The three graders | every figure above | read, and probed with right and wrong answer forms | this file |
| Enron header labels: 2,077 tabs | `engine/data/sheet_line_model.json` | provenance from the labelling scripts and journal; a local, model-free shape check of 100 tabs | `training_data_review.json`, `enron_header_labels_shape_check.json` |
| Schema.org corpus: 48,507 instances | `engine/data/schema_property_head.pt` | hash, split isolation, value overlap, three instances of every source read, coverage of each source | `training_data_review.json` |
| Shared encoder (Qwen2.5-0.5B with a LoRA adapter) | world routes, column typing | what is and is not known of its training data | `training_data_review.json` |
| Public sets and the two frozen sets | benchmark and launch figures | ledger of what has been read | `training_data_review.json` |

A reviewer is Claude Fable 5.2 working as a separate agent: given the data files and the questions, told not to open
anything that holds a key, writing its own code over the cells and returning an answer, how it was derived, and any
second reading. Its answers are in `fresh/`, `messy/` and `demo/`. Each was compared with the key by that set's own
grader (`scripts/compare_*.py`); every disagreement and every named second reading was then judged against the sheet.
The engine's own answers (`engine_*.json`) are replays through the one selection on the recorded API answers at commit
5309cbd9, on the questions it misses and the questions a reviewer flagged; no new API call was made.

## Findings

**Fresh dev.** The independent answer agrees with the key on 175 of 176 questions. The one mismatch is the key's text:
FD-0040 holds "California5", the cell with its footnote mark. Twenty more questions have a second reading a reviewer
named; three of them are as good as the key's (FD-0058, FD-0077, FD-0173) and the proposal accepts both; the other
seventeen keys stand. Of the engine's misses, two are right answers the grader rejects: FD-0188 answers "Sep-23", the
sheet's own heading for September 2023, which the grader reads as 23 September of this year; FD-0112 answers "From
state sources [H]", the sheet's column, where the key writes "State sources". None of the engine's other misses is
caused by the key's choice of reading.

The grader also counts wrong answers right on yes/no questions. Of the 21, the engine's first answer on the sidebar's
payload matches the key on 14, and on 7 of those 14 its reading is not the question's comparison (FD-0016, FD-0052,
FD-0076, FD-0092, FD-0099, FD-0111, FD-0190: four compare a figure with the year's number instead of the asked
threshold or the other party; one compares a total with itself). The word matches by chance and the read-as line
shows it. Five of the seven carried the mark "likely correct", one "likely wrong", and one was very likely wrong and
retried. That is 6 of 176 answers (3.4 points) left in fresh dev's "right" that a person reading the answer's
explanation would not call right. The same misreading makes wrong answers too: a year taken for the threshold in
FD-0064 and FD-0084, "one million" read as 1 in FD-0128.

**Messy dev.** The key agrees outright on 31 of 120, agrees while other readings exist on 71, takes the reading the
reviewer ranked second on 16, and differs on 2. The keys are computed correctly; what is in question is which reading
they take, and they are not consistent about it:
- 11 roster questions are in the present tense ("how many women work here") and the key counts the people who left
  (Status T). The same key reads "how many people left the company" as Status T.
- The key takes both lines and people for "how many people cancelled" and "how many flunked", and lines alone for
  "how many people opted in to our emails", "how many returning patients", "how many skipped the exam" and three more.
- "Pipeline by rep" adds won and lost deals; "likely to close" counts deals already won; "need reordering" counts
  discontinued items.
- Two keys take an answer the reviewer would not accept, and the engine gives exactly that answer and is graded
  right: "which payer covers the most visits" takes "None", the visits with no insurer (messy191); "how many will
  drop off at the end of their billing cycle" counts every flagged subscription, 4,309 of 4,821 already canceled
  (messy19).
- "Churn by year" (messy14) can never be graded right: the grader takes a row's label from its first cell that is no
  number, so a row of a year and a count has no label.

The proposal accepts another reading beside the key on 26 questions, another form of the same answer on one
(messy17), and replaces the key on the two above, each computed from the workbook's rows in
`scripts/build_messy_review.py`. Seven of the engine's twelve as-served misses on the whole workbook become right:
distinct people where the key counts lines (messy40, messy194), active staff (messy87), paid orders (messy41), all four
keyword tabs for "across everything" (messy36), the customer named by e-mail (messy17), and the ungradeable messy14.
Two answers now graded right become wrong (messy19, messy191). The roster is the owner's ruling to make: if only the
people still here count, ten more answers now graded right become wrong.

**Demo gate.** 101 of 105 expectations match the independent answer.
- `formesign-hospital-transfers`, the prompt: the expectation is 32. The file's four United States hospitals report
  46. The 14 left out are Mayo Clinic's, which the knowledgebase does not hold as a hospital: the expectation is what
  the engine reaches, not what the file says. The same request matched the file's "Toronto General Hospital" to
  another hospital, "Toronto East General Hospital" (`regress/sets/demo_maps/formesign-hospital-transfers.kb.sqlite`):
  the follow-up on Canada is right only because both are in Canada.
- `neartail-orders`, two follow-ups: the expectations are fractions (0.6232, 0.3) for a share and a percentage; a
  person answers 62.3% and 30%.
- All 18 currency expectations are stored numbers computed at older rates: 0.45% to 5.45% from the answer at the rates
  of 2026-11-18, and two datasets expect 365.63 and 374.23 for the same 322 euros. The tolerance is 15%. For the euro
  questions an answer with no conversion at all falls inside it (970 against 1126.66; 62,000 against 72,056.40). The
  typed currency record that `tests/test_datasets.py` and `regress/browser_gold.py` also require still catches that;
  the dev replay's `demo_grade` checks the number alone.
- The one follow-up every gate's existing-conversation pass fails ("in GBP for the whole of Europe?") is right as
  written, after the prompt. That pass asks it in a conversation that ended on an average, where the product's own
  rule keeps the average.

**Graders.**
- Fresh dev (`regress/eval_sets.py`): a month written "Sep-23" is rejected; a year written "FY 2023" or "2023-24" is
  rejected (17 of the 21 date keys are years); a fraction is rejected where the key holds the percentage; a name with
  the sheet's fuller label is rejected. A yes/no key is matched by a word: an answer whose reading is wrong is right
  half the time, and the grader cannot tell (above).
- Messy (`regress/messy_cases.py`): the 0.5% tolerance applies to counts, so 48 whole-number key values of 200 or more
  accept a count that is off by one or more (213 takes 212 and 214); a one-row answer is right if any number in it is the key;
  a list of as many rows as a count is right whatever the rows hold; a breakdown by year cannot be right.
- Demo: the 15% currency tolerance, above.

**Training data.** See `training_data_review.json`. In short: the 1,939 Enron header labels are one model's reading
(Gemini, 2026-11-02, from screened cell text sent to Vertex AI), measured only against 44 tabs labelled by Claude, and
never checked by a person; a local shape check finds 93% to 98% of the labelled header lines shaped like headers. The
Schema.org corpus is cleanly split by group and its label mappings read right, but every source is drawn from the head
of its key order (postal codes of two countries, currency names in 11 locales beginning with "a", holidays of
countries A to M, exchange rates of 1999), and 50 training instances are built from the `customers-orders` demo
dataset. The shared encoder's training data is mostly not held and cannot be reviewed.

## Figures re-scored against the proposals

The as-served records keep no answer rows, so a served miss is re-scored only where the replayed answer is the same
reading, no retry took its place, and the replayed answer is itself wrong by the key.

| As served (records at commit ec71528c) | by the key | by the proposals | changed |
|---|---|---|---|
| Fresh dev, the whole sheet, 176 (a record of earlier code) | 146 | 148 | FD-0112, FD-0188 (11 of the 30 misses could not be re-scored: the reading changed with the code, or a retry took the answer's place) |
| Fresh dev, the Sheets sidebar's payload, 176 (code 5309cbd9) | 150 | 152 | FD-0173, FD-0188 (8 of the 26 misses could not be re-scored) |
| Messy, the whole workbook, 120 | 108 | 113 | right: messy14, 17, 36, 40, 41, 87, 194; wrong: messy19, 191 |
| Messy, as a client uploads it, 120 (code 5309cbd9) | 105 | 112 | the same, and right: messy93, messy111 |

First answers replayed at 5309cbd9: fresh dev 140 to 142 of 176 on the whole sheet, 136 to 138 on the sidebar's
payload. Two of the nine messy gains on a client's payload rest on readings the reviewer ranked low (the average
incentive in money, messy93; the two bills given apart, messy111): without them 110. If the owner rules that the
roster's present-tense questions count only the people still here, the messy figures are 103 and 102. None of these
figures takes out fresh dev's six yes/no answers that are right by accident: without them the sidebar's payload
stands at 146 of 176 by the proposals.

## Files

- `fresh_dev_review.csv`, `messy_dev_review.csv`, `demo_gate_review.csv`: one line a question, the key, the independent
  answer, the proposed verdict, what the proposal also accepts, the reason, the engine's answer where replayed, and an
  empty `Owner's verdict`. The `.json` beside each holds the counts.
- `fresh/`, `messy/`, `demo/`: the reviewers' answers; `comparison.json` in each is `scripts/compare_*.py`'s output;
  `demo/rates.json` is the ECB table the demo's request databases held on 2026-11-18.
- `engine_whole.json`, `engine_sidebar.json`, `engine_messy_whole.json`, `engine_messy_upload.json`: the engine's
  replayed answers (`scripts/dump_answers.py`); `engine_whole_erred.json`, the whole-sheet answers marked very likely
  wrong with the retry's recorded answer; `engine_yesno.json`, the yes/no questions not among the others;
  `engine_messy_*_more.json`, the two questions whose key the proposal replaces.
- `scripts/prep_fresh.py`, `scripts/prep_messy_demo.py`: what built the reviewers' inputs (the questions without
  their keys); `scripts/enron_shape_check.py`: the shape check, which reads the archived corpus.
- `training_data_review.json`, `enron_header_labels_shape_check.json`: the training data, the encoder, the ledger.

```
python -X utf8 regress/sets/reviews/2026-11-28/scripts/compare_fresh.py
python -X utf8 regress/sets/reviews/2026-11-28/scripts/compare_messy.py
python -X utf8 regress/sets/reviews/2026-11-28/scripts/compare_demo.py
python -X utf8 regress/sets/reviews/2026-11-28/scripts/build_fresh_review.py
python -X utf8 regress/sets/reviews/2026-11-28/scripts/build_messy_review.py
python -X utf8 regress/sets/reviews/2026-11-28/scripts/build_demo_review.py
```

## Limits

- The reviewers and the adjudicator are one model family. Agreement between them and a key written by another model
  is good evidence the key follows from the cells; it is not a person's review.
- "A reading a colleague would not call wrong" is a judgement. The proposals keep to readings the reviewers named
  without sight of the key or of the engine's answer; which of them to accept is the owner's call.
- Two rows of the frozen fresh set's `review.csv` were displayed while its format was read for this record. No
  decision used them; that set was already read on 2026-11-28.
