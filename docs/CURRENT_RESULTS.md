# Current results

Each figure below names the revision it was measured at, the date and its record. Every record is in this
repository, so a clone can count it again. Every earlier measurement, Spider included, is in
[spider/results/RESULTS.md](../spider/results/RESULTS.md).

"Served" counts the engine's first answer, or the retry its mark owes when it marks an answer very likely wrong.
"First answer" counts the engine alone.

## HiTab test

These are the figures on the README's [roadmap](../README.md#open-source-roadmap). HiTab test has 500 questions
asked of report tables from Statistics Canada and the US National Science Foundation.

| System | Right of 500 | Revision | Date | Record |
|---|---|---|---|---|
| Option 1 (`VECTORS=gemini-embedding-2`), served | 424 (84.8%), first answer 420 (84.0%) | [9c7ad641](https://github.com/ManiDoraisamy/prereasoner-data/commit/9c7ad6419fc28dd91abd6a0d70ba8950ae0ace4e) | 2026-12-20 | `regress/sets/public/records/k-9c7ad641-o1/hitab-test/` |
| Option 2 (`VECTORS=bge-m3`), served | 423 (84.6%), first answer 416 (83.2%) | 9c7ad641, run with uncommitted changes in its checkout | 2026-12-21 | `regress/sets/public/records/k-9c7ad641-o2/hitab-test/` |
| Claude Fable 5.2 | 409 (81.8%) | graded at [7126487b](https://github.com/ManiDoraisamy/prereasoner-data/commit/7126487b) | 2026-12-22 | `regress/sets/public/records/2026-12-22-fable-agent/hitab-test/` |

Claude Fable 5.2 answered in a Claude Code session. For each question it tried SQL queries on the question's tables,
then gave one query as its answer. The record holds that query and its grade.

## Option 1 on the other sets

The same run of 9c7ad641 on 2026-12-20, `k-9c7ad641-o1` and `k-9c7ad641-o1-judge`. The
[testing guide](TESTING.md#reading-the-benchmark-results) defines each column.

| Set | Questions | First answer | Served |
|---|---:|---:|---:|
| DataBench test | 522 | 359 | 376 (72.0%) |
| WikiTableQuestions test | 1,000 | 795 | 831 (83.1%) |
| Fresh judge half | 296 | 221 | 241 (81.4%) |

DataBench counts its 72 questions on two files over the upload limit as wrong. The judge half is read in totals only
(`regress/sets/frozen_reads/2026-12-20-k-9c7ad641-o1-judge.json`).
