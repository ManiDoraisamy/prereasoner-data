# The mark outside dev, read on DataBench's training questions (2026-12-26)

Every verdict here is a proposal. No key, grader, loader, engine file or mark formula was changed, and a published
key stays the measure on a public set. The results entries of this date in `spider/results/RESULTS.md` hold the
figures; this folder holds what they are read from.

## What was read

`databench-train`, the find set: 400 of DataBench's gold training questions, read for diagnosis and never a gate or
a test set. Its answers are those of commit a3815cf7 (2026-12-22, the mark formula in place), the kept run
`ops-find-final`: 60 questions refused for their workbook's size, 339 answers marked, 42 of them graded wrong (29
served with no warning, 4 warned, 9 very likely wrong and owed a retry). Today's engine has no recorded calls for
this set, and no call was made for it.

## What is here

| File | What it holds |
|---|---|
| `databench_find_keys.json` | Each of the 42 marked answers graded wrong: the question, its key, what the engine read and answered, what the table says (computed), and its class |
| `databench_find_marks.jsonl.gz` | Each of the 339 marked answers: its mark, level, grade, and the 57 facts the mark read |
| `scripts/keys_against_tables.py` | Computes each table's side, compares it with the record (`--write` writes it), and recounts the levels by the tables |
| `scripts/marks_with_facts.py` | A run of recorded calls with every mark kept beside its facts (how the marks file was made, on a3815cf7) |
| `scripts/mark_fit_outside_dev.py` | The mark's facts fitted on dev, on dev and the find answers, and on the find answers alone, each scored on the find answers |
| `scripts/levels_off_dev.py` | The four levels on fresh dev's third and fourth rounds (the workbooks rules were written from) beside their never-read halves, in counts and intervals alone (the second results entry of this date) |

## The classes

| Class | Meaning | No warning | Warned or owed a retry |
|---|---|---|---|
| key | No reading of the question makes the key the table's answer, and the engine's answer is the table's | 11 | 0 |
| tie | More lines hold the value at the cut than the question asks for; the key takes some of them, the engine others | 6 | 1 |
| two readings | The wording, or two columns of the table, give two answers; the key takes the other | 10 | 1 |
| misread | The engine read the question wrongly | 2 | 11 |

The `key` and `tie` verdicts are computed from the table by the script. `two readings` and `misread` are one
reader's judgment, written beside the rows that show it. The count is one-sided: only answers graded wrong were
read, so an answer graded right against a wrong key is not found.

## The levels on this project's own questions

A second count of the same date, made because the finding above is DataBench's alone. Fresh dev's third and fourth
rounds were split by workbook before use: the find halves (302 questions, read for development) and the judge halves
(`regress/sets/fresh_judge`, 296 questions, never read). `scripts/levels_off_dev.py` counts the four levels on both.
On the workbooks the rules were written from, 7 of 259 answers served with no warning are wrong; on the never-read
halves, 26 of 237, every one of them at "likely correct" (109 of 135 right), while "very likely correct" is right 102
of 102. The never-read halves are counted from the keep gate's own read and nothing of them is opened or printed:
this folder holds no question, key or answer of theirs. The figures and their limits are in the results entry
"On this project's own questions an answer served with no warning is wrong four times as often ...".

## To run it again

```
python -m regress.eval_sets fetch
python -X utf8 regress/sets/reviews/2026-12-26/scripts/keys_against_tables.py
python -X utf8 regress/sets/reviews/2026-12-26/scripts/mark_fit_outside_dev.py --dev regress/results/dev_decisions/TAG [--tables] [--drop]
python -X utf8 regress/sets/reviews/2026-12-26/scripts/levels_off_dev.py --dev regress/results/dev_decisions/TAG [TAG ...] --judge regress/results/frozen/TAG
```

The second needs the records of a dev replay that keeps its decisions (`python -m regress.run_dev_decisions --tag TAG`,
from recorded calls). The entry's figures used this branch's replay at df1267b6. The third reads fresh dev's records
of one or more dev replays (a plain one; one made with `--upload sidebar`, the form the judge half is read in) beside
the records of a served read of the judge half, which only a keep gate's read makes
(`python -m regress.run_frozen --set judge --upload --tag TAG`); it prints nothing of the never-read half but counts.
Its figures used this branch's replays at 4dbb9eea and the gate's read of 2026-12-26.
