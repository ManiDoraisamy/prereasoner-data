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

# Whose fault the wrong answers on readable training questions are (2026-12-29)

`training_wrong.jsonl` lists the 171 of 1,502 training questions whose answer v0.4.1's engine (`d081964f`) gives and the
key counts wrong: WikiTableQuestions' training split 5600 to 6801 (1,202) and 300 of HiTab's. Each line holds the
question's id in its dataset, the level of the answer (`likely_correct` and `very_likely_correct` carry no warning),
whether a reading the key counts right stood on the engine's lists (`listed`), and what two readers hold of it beside its
table:

| Class | What it says |
|---|---|
| `engine` | the engine's answer does not follow from the table, or not from the question |
| `key` | the key does not follow from the table |
| `grader` | the answer holds the key's in a form the grader does not take |
| `two ways` | the question can be read as the engine reads it too |
| `untold` | the key rests on words neither the question nor the sheet holds |

`first` is the reading of the thread that builds the engine, of the questions whose right reading was listed. `second` is
another session's, of the 90 answers given with no warning, made from the question, the table, the key and the answer
alone, without the first reader's classes: 10 the engine's, 26 the key's, 27 the grader's, 23 readable two ways, 4 untold.
Both read 58 of these and give 42 the same class. Six of the grader's are counted right since the change above.
