# The mark where the choice is split, and an answer contested by a list sure of none (2026-12-30)

The figures are in `spider/results/RESULTS.md`, the entry of this date on the mark where the choice is split. This
folder holds the script that counts them.

Four things were noticed of marks on training questions while the engine of 2026-12-30 was built: an answer whose
choice call gave its likeliest reading 0.57 and the next 0.37 came out very likely correct; five of 713 very likely
correct answers stood on a choice under 0.8; a list whose own choice holds "none of these" at 0.9 still counts as
contesting another list's answer (`engine/program/answer.py` `_decided`, `engine/program/closed.py` `marked_beside`);
and two builds level in log loss differed in the wrong answers given with no warning by the answers next to the cut.
The script asks the records whether any of the first three is a mark too sure. None is, and no fact of the formula
changes.

| File | What it does |
|---|---|
| `scripts/mark_split_choice.py` | Reads the dev references and the decisions of a kept find run. (1) The references' answers marked very likely correct, by the choice's likeliest reading and by the answer's mass. (2) The formula's own facts refitted out of fold by workbook: every decision by the likeliest reading, the answer's mass and the next answer's, with how many are right beside the mean mark. (3) The contested decisions by whether every other list asked holds none at 0.9 or over, and what the same formula gives them with the contest left out. (4) Three facts that would tell such a contest apart, out of fold at 10, 5 and 20 folds. (5) The same three over ten deals of the workbooks to ten folds, each against the facts in place on the same deal: in how many the log loss is lower, the mean difference with a 95% interval over workbooks drawn again, and the wrong decisions among as many given with no warning |

```
python -X utf8 regress/sets/reviews/2026-12-30/scripts/mark_split_choice.py                  (the find run x40mfind, the checkout's references)
python -X utf8 regress/sets/reviews/2026-12-30/scripts/mark_split_choice.py RUN              (another kept run of the find sets)
python -X utf8 regress/sets/reviews/2026-12-30/scripts/mark_split_choice.py RUN REFERENCE    (the references in the folder REFERENCE)
```

The entry's figures, the references of the engine in production on 2026-12-30:

```
git archive 452bb308 regress/sets/dev_decisions/reference | tar -x -C DIR
python -X utf8 regress/sets/reviews/2026-12-30/scripts/mark_split_choice.py x40mfind DIR/regress/sets/dev_decisions/reference
```

It takes about five minutes, asks no model and runs no engine. It reads dev's records and the find sets' (the
training splits of WikiTableQuestions and DataBench and HiTab's dev sample), no set a change is judged on, and prints
counts and losses, nothing of a question, a key or an answer.

What the entry's figures read: the references as `452bb308` keeps them (the engine `afc98b8e4298`, in production as
`2ff4b673`), and `x40mfind`, the find sets read at `b88458af`. The script's first line names the engine the references
it read were kept on. No kept find run is of the engine of the references, so the two halves are of two builds; the
grades of `x40mfind` are that run's own, and four of its WikiTableQuestions answers are counted right since `9b4072b1`.

With no folder named the script reads the references of the checkout it runs in, so its counts move with them. At
`0b4abb12` they are those of the build for several tabs (the engine `6384b3598f21`, in production for 26 minutes on
2026-12-30 and taken back): there the first table reads 897 and 896, 166 and 165, 8 and 8, and the out-of-fold rows
203 of 204 and 536 of 545. Neither reading changes what the entry concludes.
