# regress/sets: the evaluation's own inputs and records

Everything an evaluation of this repository reads, other than public datasets and public model weights, is here, so a
clone reproduces every measurement the repository reports (`spider/results/RESULTS.md`) without this project's
machines. Public datasets are fetched from their pinned sources and checked against the digests in `sources.json`:

```
python -m regress.eval_sets fetch          # WikiTableQuestions 1.0.2, SQUALL, DataBench into PREREASONER_DATASETS
python -m spider.probe.fetch_data --include-train   # Spider's databases (the calibration split's are train databases)
python -m engine.fetch_weights             # the runtime weights, pinned by engine/data/weights_manifest.json
```

The loaders, graders and the call store are `regress/eval_sets.py`; the dev replay is `regress/run_dev_decisions.py`;
the public benchmark and the training find set are `regress/run_public.py`.

| Folder | What it is | Source and license |
|---|---|---|
| `fresh_dev/` | Our 320 development questions on 71 public US government workbooks (79 files in `workbooks/`, as downloaded; the second round of 2026-11-29, FD-0209 to FD-0352, is 144 questions on 27 workbooks of other publications, six candidates a workbook with a sum, an average and a count among them, every one that passed both checks kept, and no review: `accepted.json` covers the first round); `questions.jsonl` with each gold, `accepted.json` (the answers a review accepts beside a key: another form of the key's answer, or a reading as good as the key's; from `reviews/2026-11-28/`, proposed, the owner's verdict overrides; the loader grades them as each item's alternate and a served record says which answers met the key alone), `manifest.json` (method, sources), `scripts/` (the pipeline that built it, and `common.py`, its normalizers the grader uses), `work/` (its intermediate files; `same_publication_as_frozen.json` lists the workbooks the dev set leaves out) | Workbooks: US government open data (public domain or open-portal terms, per `manifest.json`). Questions and golds: this project |
| `fresh_frozen/` | The frozen twin: questions on other public US government workbooks, run once at a launch gate and never read for development (`verification.json`, the owner's review in `review.csv`/`review.json`) | As above |
| `fresh_unseen/` | The unseen set: 208 questions on 52 public U.S. federal workbooks from 36 sites neither fresh set draws on (`work/used_sources.json`), four a workbook, half as typed into a chat box; each key computed by a program and reached again by a blind check shown no sheet and no key (`work/`: every candidate, its re-run and its check). Read once at a launch gate (`python -m regress.run_frozen --set unseen --upload`) and never for development; the owner's review is `verify.html`, recorded in `verification.json` | Works of the U.S. Government (17 U.S.C. 105), each file's agency and page in `manifest.json` |
| `schema_columns/` | What Schema.org property heads fire on the development workbooks as a client sends them, judged: `judgments.jsonl` holds each (table or column text, specific property) any head fired, where it comes from, and the verdict of each of two judges who read the text and the property's schema.org definition and nothing else (`judge_brief.md`); a fire is right or wrong only where both say so (`eval_sets.schema_column_verdicts`). The text is kept for our own workbooks; a WikiTableQuestions or DataBench text is rebuilt by `python -m training.schema_org.real_sheets texts` | This project; judges: Claude Haiku 5.5 and Claude Sonnet 5.5 |
| `frozen_reads/` | Each read of a frozen set through the served entry (`python -m regress.run_frozen --set ...`): counts alone (right before and after the retry, by mark, route, form and domain), the commit it ran at and the batch its API answers were kept in. No question, answer or id | This project |
| `reviews/<date>/` | A review of the evaluation and training data in use: independent answers written without the keys, each key's proposed verdict with a column for the owner's, the engine's replayed answers on its misses, and the scripts that compare and build them (its README) | This project; cell text quoted from the dev sets' workbooks (US government works, synthetic messy workbooks, the demo datasets) |
| `dev_decisions/served/` | The dev sets through the served entry (`run_dev_decisions --served --keep`): each question's route, mark, and whether its answer was right before and after the retry | This project |
| `dev_decisions/reference/` | The dev replay's reference: every dev and demo question's record in the last kept measurement (listed answers, their grades, the choice probabilities, the served label, the calls it made) | This project |
| `dev_decisions/records/` | The dev replay records a results entry compares (by tag) | This project |
| `demo_maps/` | The request databases production built for the demo datasets on 2026-11-18 (`<dataset>.main.sqlite`, `.kb.sqlite`) and the links it recorded (`<dataset>.json`): the demo gate's inputs offline | Demo data: `web/public/dataset/`; knowledgebase rows: Wikidata (CC0), ECB rates |
| `calls/` | The Decisions API's answers by request-body hash (`engine.llm.decision_hash`), one batch per recording: probabilities over options the engine built, no text | This project's API spend |
| `public/samples/` | The public benchmark's samples of WikiTableQuestions test ids (seed, size, the samples each leaves out) | Ids of WikiTableQuestions (CC BY-SA 4.0) |
| `public/records/<run>/<set>/<system>.jsonl.gz` | Every public run's per-question records (engine, served, Gemini 4 Neon, Claude Opus 5.5, Claude Fable 5.2; `judge-<model>-<thinking>`, the judge test's picks over the engine's listings, one file per judge: the test of 2026-11-26, whose harness ran until commit c7d725d3) | Questions quoted from WikiTableQuestions (CC BY-SA 4.0) and DataBench (MIT) |
| `public/calls/<system>/` | The written queries' answers by request-body hash: the retry's (Gemini 4 Neon at low thinking), and the frontier systems'; `judge/`, the judges' one-key answers to the choice's closed question, recorded while a second judge set the mark (2026-11-26 to 2026-11-27): the served second judge's on a public run, and every judge's of the judge test (both replay at commit c7d725d3) | This project's API spend |
| `retry_calls/` | The dev replay's retry answers (`--retry`), when recorded | This project's API spend |
| `judge_calls/` | The second judge's answers to the dev replay, as recorded while a second judge set the mark (2026-11-26 to 2026-11-27; the references kept then replay at commit c7d725d3) | This project's API spend |

A kept change to the Decisions path re-measures every dev and demo question with
`python -m regress.run_dev_decisions --record --keep` (three processes, as its docstring says), packs the new calls
(`python -m regress.eval_sets pack`) and commits the references and calls with the change, so the next replay is at
parity from a clone. The frozen splits (`fresh_frozen/`, WikiTableQuestions' and DataBench's test splits outside the
committed samples) and `fresh_unseen/` are read only by the evaluation that names them.
