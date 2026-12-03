# The knowledgebase's user-defined types: frozen test sets (2026-12-02)

Frozen before any fit of the value-level types (training/kb_tables/dims.py), by `python -m training.kb_tables.dims
assemble` on experiment kbdims-20261202. The experiment contract is in DECISIONS.md and spider/results/RESULTS.md
(2026-12-02/03).

| File | What it holds |
|---|---|
| `types.json` | The 54 user-defined types: the 52 rows of knowledgebase."types" whose label or world table is a table, and the two word types no row declares (continent Q5107, element Q11344, their class read from their words' own data); each type's words type (U.S. state's words are type `state`); the four occupation types (athlete, writer, musician, politician) |
| `hierarchy.json` | Each type and the types it lies under, from the labels (95% of a type's known names hold the other) |
| `tests.json` | T1: 4,500 held-out single names, 100 for each of 45 types with that many test names, each with every type it holds; T2: 450 columns, 10 of 12 held-out names per type; T4: 500 held-out confusers (medications, occupations, offices, events, diseases, awards) with the types they hold, if any |
| `semtab.json` | T3: the 667 columns of SemTab's Tough Tables the typing reads, each with the values its share is read on (`engine/kb_columns.py` `check_sample`) |

Held out means: the names split by their folded spelling (`training/kb_tables/dims.py` `split_of`, seed
`kbdims-split-v1`), so no test name, nor a case or punctuation variant of it, is a training or calibration name.

sha256: tests.json 241b25f1..., semtab.json 22fd3517..., types.json 3e60c985..., hierarchy.json a7fb1558...

The inputs they were drawn from (the Wikidata draws and labels of 2026-12-02, `draws.jsonl` a4f84efa...,
`bearers.jsonl` f9a749a2..., `lookups.jsonl` 73e59935..., `dataset.jsonl.gz` 2f49e94b...) are in the archive (group
`kb-types-20261202`, `python -m training.archive fetch kb-types-20261202`).
