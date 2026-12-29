# WikiTableQuestions' grader and a key as its table writes it (2026-12-29)

The figures are in `spider/results/RESULTS.md`, the entry of this date on WikiTableQuestions' grader. This folder holds
the script that counts them.

From 2026-12-25 until this change, WikiTableQuestions' and HiTab's graders read a number key's answer from the
result's first column of numbers and nowhere else. WikiTableQuestions' evaluator reads the key "4th" as the number 4,
"4th" is text to the sheet, and the answer `4th` was counted wrong. The max review reported it (training nt-1023,
nt-8628, nt-8720). No key, loader or engine file changes; the graders now also hand their set's own comparison the
result's cells as the result writes them (`regress/answers.py` `answer_readings`' `key`).

| File | What it does |
|---|---|
| `scripts/wtq_key_as_written.py` | Reads the training split alone: the kinds of its 14,152 keys to the evaluator and as their tables write them; a result that is the key's own text, under the grader before and after; the 66 kept training runs' 22,297 recorded answers under the published evaluator alone and both graders, with every question whose grade moves and what is left; HiTab's dev sample; and the graders left alone, each key's own text under fresh dev's (654 keys) and DataBench dev's (320). With `--test`, the public test samples' kept answers under the checkout's graders, in totals alone |

```
python regress/sets/reviews/2026-12-29/scripts/wtq_key_as_written.py
python regress/sets/reviews/2026-12-29/scripts/wtq_key_as_written.py --test
```

Each takes under a minute and needs the public datasets (`python -m regress.eval_sets fetch`). "Before" is counted by
the reader without the key, which is the reading the graders took until this change; "after" is the checkout's graders.
The first command opens no test question. The second reads the test samples' kept records and prints counts and nothing
of a question, a key or an answer.
