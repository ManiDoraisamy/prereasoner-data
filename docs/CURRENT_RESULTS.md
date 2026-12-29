# Current results

Each figure below names the revision it was measured at, the date and its record. Every record is in this
repository, so a clone can count it again. Every earlier measurement, Spider included, is in
[spider/results/RESULTS.md](../spider/results/RESULTS.md).

- **First answer** is the engine alone.
- **Served** is what production shows: the first answer, or the retry the engine starts at once when it marks an answer
  very likely wrong.
- **Retry clicked** is served with Retry also clicked on every answer marked likely wrong.

## The launch engine, 2026-12-29

The engine released on 2026-12-29 at 03:33 UTC, and in the open-source release
[v0.4.0](https://github.com/ManiDoraisamy/prereasoner-data/tree/v0.4.0):
[a268e99a](https://github.com/ManiDoraisamy/prereasoner-data/commit/a268e99a), with Option 1 settings
(`VECTORS=gemini-embedding-2`, `DECISIONS_MODEL=gemini-decision-2`, the retry by `gemini-4-neon`). It was measured from a
clean checkout of [12367052](https://github.com/ManiDoraisamy/prereasoner-data/commit/12367052), whose `engine/` is the
same, and its records are under `regress/sets/public/records/launch-12367052/`.

Production has run [9d0f9362](https://github.com/ManiDoraisamy/prereasoner-data/commit/9d0f9362) since 04:33 UTC the
same day (engine `prereasoner-api-00652-tis`, chat `prereasoner-chat-00362-fib`). Its `engine/` adds the embedded page to
a268e99a's: five files that sign in, serve and store a page, none of which answers a question. v0.4.0 holds a268e99a's
`engine/` without the embedded page.

| Set | Questions | First answer | Served | Retry clicked |
|---|---:|---:|---:|---:|
| DataBench test, files within the upload limit | 450 | 386 (85.8%) | 395 (87.8%) | 403 (89.6%) |
| WikiTableQuestions test sample, its first 489 | 489 | 390 (79.8%) | 399 (81.6%) | 407 (83.2%) |
| HiTab test sample | 500 | 426 (85.2%) | 410 (82.0%) | 396 (79.2%) |
| Fresh judge half, totals only | 296 | 262 (88.5%) | 265 (89.5%) | 264 (89.2%) |

- **DataBench test** has 522 questions. 72 are on two files over the upload limit, which the engine refuses; they are
  left out above. Two of the 450 ended in an engine error and count as wrong.
- **WikiTableQuestions** stopped after 489 of the sample's 1,000 questions, in the sample's own order, when the run reached
  its API spend cap. The row is not the test's score.
- **HiTab** serves fewer right answers than it first gives. Of the 32 answers the engine marked very likely wrong, 21 were
  right, and their retries lost 16 of them and won none.
- **The judge half** is the keep gate's read of the same engine:
  `regress/sets/frozen_reads/2026-12-29-f40-judge.json`.

Claude Fable 5.2 answered HiTab right on 409 of 500 (81.8%), graded at
[7126487b](https://github.com/ManiDoraisamy/prereasoner-data/commit/7126487b) on 2026-12-22. It answered in a Claude Code
session: for each question it tried SQL queries on the question's tables, then gave one query as its answer. Its record
is `regress/sets/public/records/2026-12-22-fable-agent/hitab-test/`.

### Marks

Each answer carries one of four marks. A cell is the first answers that were right, of the answers given that mark.

| Set | Very likely correct | Likely correct | Likely wrong | Very likely wrong |
|---|---:|---:|---:|---:|
| DataBench test, within the limit | 158 of 162 | 189 of 202 | 27 of 44 | 12 of 40 |
| WikiTableQuestions, first 489 | 67 of 73 | 277 of 326 | 38 of 65 | 8 of 25 |
| HiTab test sample | 25 of 25 | 348 of 389 | 32 of 54 | 21 of 32 |
| Fresh judge half | 125 of 127 | 124 of 141 | 9 of 13 | 4 of 14 |

### Refused and asked

- DataBench test: 72 questions refused, all on the two files over the upload limit. Two engine errors carry no mark.
- WikiTableQuestions and HiTab: none refused or asked.
- Fresh judge half: one first answer asked the person back, because the measure the question names is not a number. As
  served, five answers asked the person back. A retry asks back when it finds the sheet cannot answer the question.

### Count it again

The records hold every answer, so the counts need no model call:

```powershell
python -m regress.run_public --summary launch-12367052
```

A new run of a set asks the models again, under a spend cap in US dollars:

```powershell
python -m regress.run_public --run NAME --set hitab-test --system prereasoner --cap 11.5
```

## Previous: 2026-12-20

The README's [roadmap](../README.md#open-source-roadmap) figures were measured at
[9c7ad641](https://github.com/ManiDoraisamy/prereasoner-data/commit/9c7ad6419fc28dd91abd6a0d70ba8950ae0ace4e). These
counted DataBench's 72 over-limit questions as wrong.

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
