# The knowledgebase's user-defined types on columns: frozen test sets and baselines (2026-12-03)

Frozen before the typed column head's first fit (experiment kbcols-20261203, `training/kb_tables/typed_columns.py`,
`typed_head.py`, `typed_eval.py`; its contract and results in spider/results/RESULTS.md, 2026-12-03). `tests.json`,
`semtab.json` and `types.json` are the files frozen on 2026-12-02 for the value-level experiment (815c02ec), unchanged.

| File | What it holds |
|---|---|
| `types.json` | The 54 user-defined types: the 52 rows of knowledgebase."types" whose label or world table is a table, and continent and element; each type's Wikidata class and words type; the four occupation types |
| `tests.json` | `t2`: 450 headerless columns, 10 for each of 45 types, of 12 names held out from training by their folded spelling (`typed_columns.split_of`, seed `kbdims-split-v1`); `t1` and `t4`: the held-out single names and confusers of 2026-12-02, whose spellings no training column holds |
| `semtab.json` | The 667 columns of SemTab's Tough Tables the typing reads, each with the values its share is read on (`engine/kb_columns.py` `check_sample`) |
| `columns.json` | 60 headerless columns of 12 held-out confusers (medications, occupations, offices, events, diseases, awards), each with the types half its items hold, if any |
| `implies.json` | For every pair of types, the share of the one's verified training items that hold the other: the order between types a column's type is picked by (`typed_columns.under`) and the parents the headerless columns are scored with |
| `baselines.json` | The answer of the knowledgebase-table head in place (`engine/data/kb_table_head.npz` 2050774a) and of the Decisions API's column question (gemini-decision-1; `engine/kb_columns.py` `decide_tables` among the 54 types and none) for every test column: `t2`, `t3` (SemTab), `confusers`, and the head's for the real-workbook validation columns and the promoted head's held-out multilingual columns |

sha256: tests.json 241b25f1..., semtab.json 22fd3517..., types.json 7bcb3674...

The inputs they were drawn from are in the archive: the Wikidata draws, bearers and class parents of 2026-12-02 and
the Decisions answers recorded then (group `kb-types-20261202`), and the promoted head's four column files, whose
judged real-workbook columns and held-out multilingual columns the baselines read (group `kb-tables`).

Since the audit of 2026-12-03 (spider/results/RESULTS.md): the 553 real-workbook columns of `baselines.json` are a
test, in no fit and no cut (`training/kb_tables/typed_columns.py`: the judged workbooks of bucket 0 of seven); until
then they were the validation the cuts were chosen on. The fits since add a type, `state` (the knowledgebase's state
table's own), which `types.json`, `implies.json` and the baselines' answers do not hold: the baselines' "U.S. state"
on a real-workbook column is read as `state` (`typed_eval.FROZEN_NAME`), and a fit's own types and order come from
its experiment (EXP/types.json, hierarchy.json). `memberships.json` is run kbcols-20261203-jobs's; a later
experiment keeps its own beside its texts.
