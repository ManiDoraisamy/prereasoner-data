# Records of 2026-11-29: the Schema.org property head

What `spider/results/RESULTS.md` reports under this date. Every `.json` here names the commit of the code that wrote
it, the scored corpus by hash, the encoder each embedding cache states, and every fit by its weights.

| File | What it holds |
|---|---|
| `released_corpus_five_seeds.json` | Five seeds of the released corpus on the released head's own CPU embeddings, set against the released head: the spread a comparison is read against |
| `drawn_across_on_its_test.json`, `drawn_across_on_released_test.json` | The earlier experiment (an even stride across each source, 07c2f163) scored again, five seeds a side |
| `equal_draw_on_its_test.json`, `equal_draw_on_released_test.json` | The equal draw (corpus 1f238362, the generator at 3f74d1d3) against the released corpus, five seeds a side |
| `with_slices_on_its_test.json`, `with_slices_on_released_test.json` | The equal draw with the mixed and left-out slices (corpus 86368bc3, the generator at 1d8b3a8e), each addition left out of a fit in turn; not kept |
| `real_workbooks.json` | Each of those corpora's five fits on the 1,836 real-workbook texts, against `regress/sets/schema_columns` |
| `probes.txt` | The hand-written probes of `tests/test_schema_probes.py`, property layer, for every fit |
| `no_seed_released_corpus.json`, `no_seed_on_equal_draw_test.json`, `no_seed_on_released_test.json`, `no_seed_real_workbooks.json` | The fit with no seed against the seeded fits |
| `solved_released_corpus.json`, `solved_released_real_workbooks.json` | The trainer's solved head on the released corpus against the five seeded fits (the trainer since this commit) |
| `ordinary_sheets_held_out_workbooks.json`, `ordinary_sheets_on_equal_draw_test.json` | The equal draw with half the development workbooks' texts in the corpus, on the other half and on the corpus's held-out rows |
| `ordinary_tables_on_its_test.json`, `ordinary_tables_on_released_test.json`, `ordinary_tables_real_workbooks.json` | The corpus with ordinary tables (bd831282, the generator and the trainer at 74fb3f24) against the equal draw, both solved, and the released corpus's five seeds; written by the code at cefe9a01 |
| `promoted_on_its_test.json`, `promoted_on_released_test.json` | The promoted head (ca66e5f2: corpus bd831282, the official job at 9d657f3d on a leased GPU, single-precision embeddings) against the released one (cef8a43c), scored on the pod |
| `serving_precision_real_workbooks.json` | The released head, the promoted one and three fits of the recovered labels (an ordinary table's labels weighing 1, 4 and as much as the publishers' rows) on the real-workbook texts at single precision |
| `weight_grid_on_its_test.json` | Those three fits on their corpus's test split (716a2756: the equal draw and the 3,204 texts with the third judge's labels) |
| `second_on_its_test.json`, `second_on_released_test.json`, `second_real_workbooks.json` | The second head promoted (07573040: corpus cfe5bcb4, the official job at d974962a) against the first (ca66e5f2) and the head before the day (cef8a43c), at single precision, written by the code at d974962a |
| `weights_real_workbooks.json`, `round_two_weights_on_its_test.json` | Fits at other weights of an ordinary table's label, on the 899 tables and on all 1,331 (the strict check in force), on the real-workbook texts and on the corpus's test split |
| `third_on_its_test.json`, `third_on_released_test.json`, `third_real_workbooks.json` | The third head promoted (4198d249: corpus f3a68345, the near misses read by the judges; the official job at 55d3f8f1) against the first two and the head before the day, at single precision, written by the code at 55d3f8f1 and efb44a55 |
| `fifth_on_its_test.json`, `fifth_on_released_test.json`, `fifth_real_workbooks.json` | The fifth head promoted (3ee0b2ec: corpus 4799f11f, DataBench's training datasets and a fourth and fifth pass of near misses; the official job at 5c9f3e7e) against the first four and the head before 2026-11-29, at single precision, written by the code at d8190782; the real workbooks are read as the importer sends them since 0296d7a4, and `pass_four` there is the head fitted on the fourth pass alone (56cc7947, corpus 1d213604, not promoted) |
| `sixth_pass_real_workbooks.json`, `sixth_pass_on_its_test.json` | The head fitted with a sixth pass of near misses (5a34b31f: corpus e55e09b0, the official job at 6d9c21bc; not promoted) against the fifth head (called `released` in the one scored on the pod), written by the code at 545daeab |
| `publisher_fires_judged.jsonl`, `thresholds_with_judged_publisher_fires.txt` | The 475 specific properties the fourth head fires on a publisher's validation or test row that the corpus calls not held, as two blind judges read them (by instance and the text's sha256), and what its thresholds and its fires on real workbooks would be with the validation labels so read (`scripts/publisher_fires.py`, `scripts/thresholds_if.py`) |
| `round_four_weights_real_workbooks.json` | That corpus fitted at a weight of 4, 2 and 8 of an ordinary table's label, on the real-workbook texts |
| `fourth_on_its_test.json`, `fourth_on_released_test.json`, `fourth_real_workbooks.json` | The fourth head promoted (391533c5: corpus c09a8cda, two more passes of the judges over the near misses; the official job at 62562c7d) against the first three and the head before the day, at single precision, written by the code at 62562c7d |
| `round_three_real_workbooks.json`, `round_three_on_its_test.json`, `round_three_weights_on_its_test.json` | The head fitted with BIRD's training tables as ordinary tables (corpus 10861aa9, the official job at b35dc99a; not promoted), at a weight of 4 and of 2 and 8, against the promoted head (called `released` in the two scored on the pod) |
| `ordinary_tables_judgments.jsonl` | Every judge's verdict on every fire or near miss on the training tables (WikiTableQuestions', BIRD's and DataBench's), by the text's sha256, and the label settled from them: what `training/schema_org/fixtures/ordinary_sheets.jsonl` holds (`scripts/ordinary_tables_fixture.py` settles them) |

`scripts/` holds what `training/schema_org` does not: `embed_job.sh` and `embed_texts.py` (one GPU lease that embeds a
list of texts by the trainer's own call), `exact_fit.py` (the fit with no seed), `exact_fit_real.py` and
`held_texts.py` (the ordinary-sheets measurement), `probe_scores.py`. They are measurements, run from the repository
root at 26e92285, whose trainer they call; none of them writes a head that `training/schema_org/promote.py` accepts.
The pod's: `pod_fit_job.sh` (one lease: the official job on a candidate corpus and its manifest, then the scores read
there), `fetch_bundle.py` (the adapter and the released head from the public bundle), `embed_extra.py`, `probe_pod.py`,
`weighted_fit.py` (the trainer's fit at another weight of the ordinary tables), `two_floor.py` (what the threshold rule
does with no refit), `bird_texts.py` (what the head reads on BIRD's training tables, before the loader was in `real_sheets`), `near_misses.py` (the properties a head gives a training table's text some chance of and does not fire, written as fires are for the judges), `floor_rules.py` (how a threshold should answer to the ordinary tables, with no refit: the rules
compared before the check became a test) and `prep_round2.py` (the unjudged fires as the judges read them); they run
at 9d657f3d or later. `lay_out.py` lays a judging round out (chunks, and one prompt a judge from
`regress/sets/schema_columns/judge_brief.md`), `publisher_fires.py` lists what a head fires on publisher rows that the
corpus calls not held, `thresholds_if.py` recomputes a head's thresholds with those as the judges read them, and
`property_scores.py` shows where one property's instances score; they run at f194a9d7. `pod_fit_job.sh` also fits at other weights when given them.

The corpora are rebuilt by `python -m training.schema_org.corpus` at the commits named above from the source releases
each manifest names; the seeded fits by `python -m training.schema_org.refits --seeds 17 18 19 20 21` at 26e92285 (the seed sweep left the tree with the seeded fit); the comparisons
by `python -m training.schema_org.evaluate` and `python -m training.schema_org.real_sheets fires`. The GPU embeds under
bf16 where serving embeds in fp32 on the CPU: on the released corpus's texts the two agree to a cosine of .9996 and
move 263 of 2.7 million decisions, and a head for promotion is fitted on the CPU's.
