# Current results

Each figure below names the revision it was measured at, the date and its record. Every record is in this
repository, so a clone can count it again. Every earlier measurement, Spider included, is in
[spider/results/RESULTS.md](../spider/results/RESULTS.md).

- **First answer** is the engine alone.
- **Served** is what production shows: the first answer, or the retry the engine starts at once when it marks an answer
  very likely wrong.
- **Retry clicked** is served with Retry also clicked on every answer marked likely wrong.

## In production, 2026-12-30

[5a54077b](https://github.com/ManiDoraisamy/prereasoner-data/commit/5a54077b) (engine hash `3c67a4e68203`), live since
2026-12-30 at 11:03 UTC (engine `prereasoner-api-00669-foq`, chat `prereasoner-chat-00377-wef`), with Option 1 settings
(`VECTORS=gemini-embedding-2`, `DECISIONS_MODEL=gemini-decision-2`, the retry by `gemini-4-neon`). It reads several linked
tabs better (`spider/results/RESULTS.md`, its two newest entries on the engine). It has no complete run of
the public sets below: on HiTab it gives 424 right first answers and serves 419, two fewer of each than the table, and six
questions of the two other sets are not answered yet (`regress/sets/public/records/live-5a54077b/`). On
the 1,960 questions of the keep gate it won none and lost none, with as many wrong answers that carry no warning, against
[2ff4b673](https://github.com/ManiDoraisamy/prereasoner-data/commit/2ff4b673) (engine hash `afc98b8e4298`), the engine live
before it, which the table is of (`regress/sets/gates/2026-12-30-q53-cand.json`, `regress/sets/gates/2026-12-30-q54-cand.json`).
The table's records are under `regress/sets/public/records/live-2ff4b673/`.

Since v0.4.1 production reads a currency that says which lines count, as in "total amount of GBP orders in Europe", answers
amounts written in several currencies, ties tabs that list the same things, and shows the sheets of every worked-out answer.

From 06:38 to 07:04 UTC that day production ran [8db73fcd](https://github.com/ManiDoraisamy/prereasoner-data/commit/8db73fcd),
taken back because it misread a rate held on another tab; it was not run on the sets below.

| Set | Questions | First answer | Served | Retry clicked |
|---|---:|---:|---:|---:|
| DataBench test, files within the upload limit | 450 | 388 (86.2%) | 398 (88.4%) | 405 (90.0%) |
| WikiTableQuestions test sample, its first 489 | 489 | 393 (80.4%) | 400 (81.8%) | 410 (83.8%) |
| HiTab test sample | 500 | 426 (85.2%) | 421 (84.2%) | 398 (79.6%) |
| Fresh judge half, totals only | 296 | 263 (88.9%) | 267 (90.2%) | 265 (89.5%) |

- **On the three public sets no first answer and no mark differs from v0.4.1's.** WikiTableQuestions is three higher because its
  grader was repaired on 2026-12-30 ([9b4072b1](https://github.com/ManiDoraisamy/prereasoner-data/commit/9b4072b1)): the answer
  "4th" now counts right for the key "4th".
- **How it was counted:** the engine was run again on the paid answers that v0.4.0's run kept, its retries too, so the count
  cost nothing. One Retry it offers had no kept answer; its first answer was right and counts as right under Retry clicked.
- **The judge half** is the keep gate's own read of this engine: `regress/sets/frozen_reads/2026-12-30-q52-candj.json`.
- The left-out DataBench questions, the 489 of WikiTableQuestions and HiTab's lost retries are as described under v0.4.1. In the
  marks there, WikiTableQuestions' likely correct is now 280 of 326, and the judge half's very likely correct 126 of 128.

Count it again, with no model call:

```powershell
python -m regress.run_public --summary live-2ff4b673
```

## Previous: v0.4.1, 2026-12-29

The engine in production from 2026-12-29 at 07:44 UTC to 2026-12-30 at 00:20 UTC (engine `prereasoner-api-00655-pol`,
chat `prereasoner-chat-00365-yur`), and in the open-source release
[v0.4.1](https://github.com/ManiDoraisamy/prereasoner-data/tree/v0.4.1):
[d081964f](https://github.com/ManiDoraisamy/prereasoner-data/commit/d081964f) (engine hash `53907e5c9bc6`), with
Option 1 settings (`VECTORS=gemini-embedding-2`, `DECISIONS_MODEL=gemini-decision-2`, the retry by `gemini-4-neon`).
Its records are under `regress/sets/public/records/fix-d081964f/`.

It repairs v0.4.0's mark. What the engine reads beside an answer can now lower its mark only to likely wrong, with a
Retry button, instead of starting a retry at once. No first answer moved on the 1,960 questions of the keep gate.

The table was graded before the repair of the WikiTableQuestions grader. This engine gives the same first answers and marks as
2ff4b673, so under the repaired grader its WikiTableQuestions row is the one above: 393, 400 and 410.

| Set | Questions | First answer | Served | Retry clicked |
|---|---:|---:|---:|---:|
| DataBench test, files within the upload limit | 450 | 388 (86.2%) | 398 (88.4%) | 405 (90.0%) |
| WikiTableQuestions test sample, its first 489 | 489 | 390 (79.8%) | 397 (81.2%) | 407 (83.2%) |
| HiTab test sample | 500 | 426 (85.2%) | 421 (84.2%) | 398 (79.6%) |
| Fresh judge half, totals only | 296 | 262 (88.5%) | 266 (89.9%) | 264 (89.2%) |

- **How it was counted:** the engine was run again on the paid answers that v0.4.0's run kept
  (`launch-12367052`), and each retry took the answer that run kept for that question, so the count cost nothing. Every
  answer the engine retried at once had a kept retry. One answer it offered a Retry had none; its first answer was
  right and counts as right under Retry clicked.
- **DataBench test** has 522 questions. 72 are on two files over the upload limit, which the engine refuses; they are
  left out above.
- **WikiTableQuestions** stopped after 489 of the sample's 1,000 questions, in the sample's own order, when v0.4.0's run
  reached its API spend cap. The row is not the test's score.
- **HiTab** still serves five fewer right answers than it first gives: the engine retried 9 answers at once, 6 of
  them right, and the retries lost 5 and won none. Clicking Retry on every answer marked likely wrong loses 23 more.
- **The judge half** is the keep gate's own read of this engine, asked live:
  `regress/sets/frozen_reads/2026-12-29-m41-candj.json`.

Claude Fable 5.2 answered HiTab right on 409 of 500 (81.8%), graded at
[7126487b](https://github.com/ManiDoraisamy/prereasoner-data/commit/7126487b) on 2026-12-22. It answered in a Claude Code
session: for each question it tried SQL queries on the question's tables, then gave one query as its answer. Its record
is `regress/sets/public/records/2026-12-22-fable-agent/hitab-test/`.

### Marks

Each answer carries one of four marks. A cell is the first answers that were right, of the answers given that mark.

| Set | Very likely correct | Likely correct | Likely wrong | Very likely wrong |
|---|---:|---:|---:|---:|
| DataBench test, within the limit | 159 of 163 | 189 of 202 | 30 of 48 | 10 of 37 |
| WikiTableQuestions, first 489 | 67 of 73 | 277 of 326 | 44 of 74 | 2 of 16 |
| HiTab test sample | 25 of 25 | 348 of 389 | 47 of 77 | 6 of 9 |
| Fresh judge half | 125 of 127 | 124 of 141 | 10 of 16 | 3 of 11 |

### Refused and asked

- DataBench test: 72 questions refused, all on the two files over the upload limit.
- WikiTableQuestions and HiTab: none refused or asked.
- Fresh judge half: one first answer asked the person back, because the measure the question names is not a number. As
  served, two answers asked the person back. A retry asks back when it finds the sheet cannot answer the question.

### Count it again

The records hold every answer, so the counts need no model call:

```powershell
python -m regress.run_public --summary fix-d081964f
```

A new run of a set asks the models again, under a spend cap in US dollars:

```powershell
python -m regress.run_public --run NAME --set hitab-test --system prereasoner --cap 11.5
```

## Previous: v0.4.0, 2026-12-29

The engine released on 2026-12-29 at 03:33 UTC, and in
[v0.4.0](https://github.com/ManiDoraisamy/prereasoner-data/tree/v0.4.0):
[a268e99a](https://github.com/ManiDoraisamy/prereasoner-data/commit/a268e99a), measured from a clean checkout of
[12367052](https://github.com/ManiDoraisamy/prereasoner-data/commit/12367052), whose `engine/` is the same. Its records
are under `regress/sets/public/records/launch-12367052/` (`--summary launch-12367052`).

| Set | Questions | First answer | Served | Retry clicked |
|---|---:|---:|---:|---:|
| DataBench test, files within the upload limit | 450 | 387 (86.0%) | 396 (88.0%) | 404 (89.8%) |
| WikiTableQuestions test sample, its first 489 | 489 | 390 (79.8%) | 399 (81.6%) | 407 (83.2%) |
| HiTab test sample | 500 | 426 (85.2%) | 410 (82.0%) | 398 (79.6%) |
| Fresh judge half, totals only | 296 | 262 (88.5%) | 265 (89.5%) | 264 (89.2%) |

On HiTab it marked 32 answers very likely wrong, 21 of them right, and their retries lost 16 and won none. The judge
half is `regress/sets/frozen_reads/2026-12-29-f40-judge.json`.

## Previous: 2026-12-20

Measured at [9c7ad641](https://github.com/ManiDoraisamy/prereasoner-data/commit/9c7ad6419fc28dd91abd6a0d70ba8950ae0ace4e).
Option 2's figure is still the README's [roadmap](../README.md#open-source-roadmap) figure for step 3: Option 2 has
not been measured since. These runs counted DataBench's 72 over-limit questions as wrong.

| System | HiTab test, right of 500 | Revision | Date | Record |
|---|---|---|---|---|
| Option 1 (`VECTORS=gemini-embedding-2`), served | 424 (84.8%), first answer 420 (84.0%) | 9c7ad641 | 2026-12-20 | `regress/sets/public/records/k-9c7ad641-o1/hitab-test/` |
| Option 2 (`VECTORS=bge-m3`), served | 423 (84.6%), first answer 416 (83.2%) | 9c7ad641, run with uncommitted changes in its checkout | 2026-12-21 | `regress/sets/public/records/k-9c7ad641-o2/hitab-test/` |

Option 1 on the other sets, in the same run (`k-9c7ad641-o1` and `k-9c7ad641-o1-judge`):

| Set | Questions | First answer | Served |
|---|---:|---:|---:|
| DataBench test | 522 | 359 | 376 (72.0%) |
| WikiTableQuestions test | 1,000 | 795 | 831 (83.1%) |
| Fresh judge half | 296 | 221 | 241 (81.4%) |

The judge half is read in totals only (`regress/sets/frozen_reads/2026-12-20-k-9c7ad641-o1-judge.json`).
