# The mark outside dev, read on DataBench's training questions (2026-12-26)

Every verdict here is a proposal. No key, grader, loader, engine file or mark formula was changed, and a published
key stays the measure on a public set. The results entry of this date in `spider/results/RESULTS.md` holds the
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

## To run it again

```
python -m regress.eval_sets fetch
python -X utf8 regress/sets/reviews/2026-12-26/scripts/keys_against_tables.py
python -X utf8 regress/sets/reviews/2026-12-26/scripts/mark_fit_outside_dev.py --dev regress/results/dev_decisions/TAG [--tables] [--drop]
```

The second needs the records of a dev replay that keeps its decisions (`python -m regress.run_dev_decisions --tag TAG`,
from recorded calls). The entry's figures used this branch's replay at df1267b6.
