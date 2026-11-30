# Training and model promotion

> **Status (2026-11-22).** The trained own-data readers (`engine/readers`, their weights in `engine/data/readers`, their training in `training/readers`) were replaced by the Decisions path (`engine/program`, `DECISIONS.md` 2026-11-20); they remain in git history before that change, and `training/readers/` keeps only the GPU lease loop. The Decisions path trains no question reader: it reads with stock bge-m3 and the engine's word reader, and Gemini's Decisions API (external) makes its closed choices; an answer most likely wrong is retried by one query Gemini 4 Neon writes (`engine/retry.py`). The current own-data path is in [PROMPT_TO_SQL.md](PROMPT_TO_SQL.md) and [ARCHITECTURE.md](ARCHITECTURE.md#own-data-sql-planner); what this document says of the readers is historical.

This page explains which model code runs today, how its data is built, and how one candidate becomes
the runtime bundle. Historical experiments live in `training/props/pipeline.md`; they are background,
not another serving path.

## What the model learns

Schema.org 30.0 supplies the vocabulary: 1,521 properties, 926 classes, inheritance, domains, and
ranges. It supplies names and relationships, not factual rows. Wikidata and publisher-owned source
releases provide observations that explicit adapters map to those coordinates.

The model learns relation and column shapes. Mutable answer facts remain in versioned PostgreSQL
source releases. The model does not invent a join, arithmetic rule, or factual value.

## Runtime Architecture

```text
table summary
    |
    v
pinned Qwen 0.5B + LoRA shared representation
    |                         |
    |                         +-> structural intent signals (composition, world routes)
    v
80-URI Schema.org property head
    |
    v
class_score = sigmoid(bias + sum(property_probability * signed_weight))
    |
    v
released Schema.org class -> coarse resolver family proposal
    |
    v
exact source-key grounding -> typed planner/join/calculation -> SQL execution
```

The learned class proposal and every named contribution are inspectable. Exact source-key grounding
authorizes access to world data. Typed code owns SQL and calculation semantics. When no calibrated
class qualifies, the model abstains; deterministic source membership can still recover a grounded
entity route.

## The Model Tracks

### Shared encoder (`training/props/`)

This track produced the Qwen LoRA and relational readout loaded by serving. It supplies structural
intent for composition and the world routes, column typing, and the representation consumed by the
Schema.org head. The own-data path (the Decisions path) does not use it.

Its allocation (`encoder_meta.pt["alloc"]`) retains a historical 90-content-dimension layout: 9
structural, 71 property-named, and 10 intent dimensions. Two old labels are not valid Schema.org 30.0
properties. Those coordinates are compatibility and diagnostic outputs, not the active class
vocabulary. On this branch `engine/data/alloc.json` no longer mirrors it: it holds only the schema.org
property basis of the new reader (the 71 and 12 additions with their evidence in
`training/props/basis_additions_20261112.json`), and the old props pipeline (`training/props/`,
`training/taxonomy/`) that reads the structural and intent entries runs from main until integration.

The exact runtime bytes are hash-pinned, but the original encoder training run predates the current
corpus manifest and does not have complete source/split provenance. Treat
`training/props/pipeline.md` as a historical reproduction contract, not proof that the original run
can be independently recreated byte for byte.

### Generalized named-dimension model (`training/schema_org/`)

This is the active ontology-validated property and class layer:

- 53,944 derivation-group-isolated instances
- 41,790 train, 5,070 validation, 7,084 untouched test
- 81 trained property URIs; 64 validation-qualified
- all 1,521 properties and 926 classes represented
- 13 classes released; every unsupported class abstains

The released classes are
`DefinedTerm`, `Event`, `ExchangeRateSpecification`, `GeoCoordinates`, `MedicalCode`, `Movie`,
`MusicRecording`, `Periodical`, `PostalAddress`, `Product`, `PropertyValueSpecification`, `Taxon`,
and `UnitPriceSpecification`.

The class layer is deterministic once property probabilities are known. Each class has a fitted
bias, signed property weights, a validation-calibrated threshold, support, and validation/test
metrics. Selection uses train and validation only. Test is untouched until final evaluation.

### Own-data readers (`training/readers/`, removed 2026-11-20)

History. Until 2026-11-20 the own-data SQL planner (`engine/tables.py:TableQuery.select_query`) was
read by four learned parts: a stage-1 schema-item model (XLM-R base), stage-2 reading models (XLM-R
large), a re-scorer (XLM-R base), and a logistic choice fitted on held-out calibration databases that
ranked the candidates and refused below its threshold. They classified readings of a question; the
deterministic builder in `engine/readers/readings.py` made each reading a typed AST. `training/readers/`
trained them from Spider, BIRD and Spider-Syn questions whose gold SQL was converted to readings, plus
questions Gemini (`engine/llm.py`) wrote on the training databases: rewordings of training questions
(`rewordings.py`), questions over lookup tables built from them (`lookups.py`), and questions for
queries built in the structures the readers misread (`structures.py`); each kept the gold readings of
its query, and none touched a calibration or test database. `python -m training.readers.promote`
installed a bundle into `engine/data/readers/`. That pipeline is in git history before the change;
[`training/readers/README.md`](../training/readers/README.md) says what remains. The Decisions path
that replaced the readers trains no question reader (see the status note above).

History: earlier designs trained a 0.5B LoRA SQL proposer (`training/proposer/`) and fit a linear
arbiter on its pools (`training/rank/`). Both pipelines were removed with the models they served;
their Spider runs remain in `spider/results/RESULTS.md` as measurements of those designs.

## Corpus Build

`training/schema_org/corpus.py` reads only explicit source adapters and release records. Current
sources include Wikidata, IANA, Unicode CLDR, Google libphonenumber, GeoNames, ECB, European
Commission TEDB, Nager.Date, CDC/NCHS, NIH/NLM CDE, public product-template fixtures, class-free
demo uploads, and ordinary tables: WikiTableQuestions training tables that no dev question reads, the tables of
BIRD's training databases and DataBench's training datasets (the first 500 rows of each of the last two), each as a
client sends it, labelled where a head fired (`training/schema_org/fixtures/ordinary_sheets.jsonl`). The build reads
WikiTableQuestions and DataBench from the fetched datasets (`python -m regress.eval_sets fetch`; DataBench's files
need `pandas` and `pyarrow`, as the evaluation does) and BIRD's databases from `bird/extracted/train/train_databases`
under `PREREASONER_DATASETS` (BIRD's `train.zip`, unpacked), and stops if a judged text is no longer what its table
reads as.

Important invariants:

- Split assignment is by derivation group, never by rendered instance.
- A publisher relation is drawn in runs of eight consecutive rows, as many from each stratum (a country, a locale, a
  year, a code's chapter and depth) as from any other and spread across it; the manifest's `source_draw` records each
  relation's rows, strata and runs.
- One stratum in ten is test in every row, so test holds countries, locales, years and code shapes the head never
  trained on, beside unseen rows of the strata it did.
- Source identities and identical text cannot cross splits.
- A label may be unknown (`SemanticInstance.unknown`). An ordinary table's text holds the specific properties blind
  judges call right (two of them, or one and a third where the second only doubts; a text longer than the encoder's
  128 tokens is judged as cut there); the ones left undecided, and the properties any entity has, are unknown; every
  other property is taken as not held. The judges read every property a head fired on the text or gave three
  chances in ten: one a head nearly fired is not assumed away. An unknown label is no part of the loss, of a threshold or of a score, and an
  instance that leaves one unknown states no class and is no part of a class's signature, fit or calibration.
- A label of an ordinary table weighs four times a publisher's in the loss (`ORDINARY_TABLE_WEIGHT`, chosen on the
  judged development fires): one instance in sixteen is an ordinary table, and all of what serving reads is.
- A property's threshold holds the precision floor on all of its validation instances and is not shown under it by
  the ordinary tables among them: nine validation instances in ten are a publisher's rows, and a threshold certified
  on the whole says little of what a person uploads. The ordinary tables are few, so they refuse a threshold only
  where their wrong fires are more than a property at the floor would give by chance one time in twenty. Promotion
  checks it.
- A property label is kept only when its evidence survives tokenization and truncation.
- Wide tables become bounded related facets.
- Source release IDs, URLs, content hashes, licenses, mappings, drop reasons, and split counts are
  recorded in `training/schema_org/data/semantic_manifest.json`.
- Generated corpus rows are ignored; the committed manifest and code define their identity.

See `docs/DATA_CARD.md` for composition and limitations and `docs/SOURCE_DATA.md` for source terms.

## Build, Train, Promote

From a clean repository with the CPU environment in `training/requirements.lock.txt`:

```powershell
python -m training.schema_org.corpus
python -m training.schema_org.train_property_head
python -m training.schema_org.promote <corpus-prefix> --revision <immutable-hf-commit>
python -m tests.test_schema_coverage
python -m tests.test_schema_decode
python -m tests.test_route_wired
```

Candidates are written only under
`training/schema_org/data/experiments/<corpus-sha>/`. Training never writes runtime files.
`training.schema_org.promote` is the sole writer of the promoted property head, model metadata,
training manifest, and class signatures in `engine/data/`.

Promotion rejects a candidate unless it can prove:

1. the ontology, corpus, encoder, trainer source, and dependency identity;
2. validation-only property and class qualification;
3. untouched-test release floors for every class being promoted;
4. valid finite logistic weights, bias, and thresholds;
5. no zero-evidence class can cross its threshold;
6. all candidate artifacts agree by hash; and
7. the exact property head is present at an immutable public weight revision.

## Comparing A Candidate

The head is solved, with no seed: the trainer minimises its weighted cross-entropy with an L2 penalty by full-batch
L-BFGS to a gradient tolerance, the penalty the one of a fixed grid with the lowest validation loss, so a corpus has
one head. The heads fitted before 2026-11-29 were reached by shuffled minibatches stopped early; five seeds of the
released corpus qualified 56 to 62 properties and stood more than a point apart on 41 of the 54 they shared
(`spider/results/RESULTS.md`).

```powershell
python -m training.schema_org.evaluate --corpus <corpus.jsonl> --cache <embeddings.npz> `
    --head released=<folder> --head candidate=<other folder>
```

`evaluate` scores heads on the properties all of them qualify and lists the properties one gains or loses apart.
Several folders under one name are several fits of one corpus, compared by their ranges. It reads cached embeddings
and never runs the encoder.

Neither split of the corpus is a person's sheet. `python -m training.schema_org.real_sheets texts` writes what the head
reads on the development workbooks as a client sends them, and `real_sheets fires` scores families of fits against the
verdicts two blind judges gave on every specific property any head fired there (`regress/sets/schema_columns`); a fire
no one has judged is written out for judging and counted apart; the report counts a head's fires by development set.
On 2026-11-29 every head fitted on publishers' rows alone, the released one included, was wrong on more than four of
five such fires; with ordinary tables in the corpus the solved head is wrong on half.

## Compute And GPU Leases

Embedding-cache generation is the expensive encoder stage. Every text is embedded in single precision, on
a GPU as on a CPU: what serving computes (a GPU's embeddings were computed under bfloat16 autocast until
2026-11-29, and a head fitted on those is calibrated for scores serving never produces). A cache may be
reused only when its text and encoder fingerprints match and it states that precision. The linear
property-head optimizer can run deterministically on CPU and records Python, Torch, NumPy, scikit-learn,
device, and platform versions.

For a GPU run, use `training/tools/run_schema_training.sh` through the wrapper below. Its optional last
argument names the manifest of a corpus that is not the committed one yet, read where it lies so that the
checkout stays clean; promotion installs that manifest with the candidate.

```powershell
python -m training.tools.runpod_api lease --help
```

The wrapper creates a bounded lease from a digest-pinned image and terminates the pod on success,
failure, timeout, interruption, and process exit. The runner verifies its CUDA-enabled Torch before
installing the rest of the hash-locked training closure. `--keep` is the explicit exceptional
behavior, and a command that succeeded but whose download did not finish keeps its pod until its
provider deadline (exit 5), because the pod holds the only copy. Never use an ad hoc pod-creation
command for repository training.

## Runtime Artifacts

| Artifact | Purpose |
|---|---|
| `engine/data/qwen_lora/` | shared encoder adapter |
| `engine/data/encoder.pt` | relational readout |
| `engine/data/encoder_meta.pt` | readout constructor and allocation metadata |
| `engine/data/schema_property_head.pt` | 80-property linear head |
| `engine/data/kb_table_head.npz`, `kb_table_head.json` | knowledgebase-table head and its classes and thresholds (`training/kb_tables`) |
| `engine/data/kb_words/` | the knowledgebase's word vectors and each table's floor (`training/kb_tables`) |
| `engine/data/schema_property_model.json` | thresholds, metrics, fingerprints, release gates |
| `engine/data/schema_class_signatures.json` | all 926 class definitions and released class scores |
| `engine/data/schema_training_manifest.json` | immutable corpus/trainer/runtime/evaluation provenance |
| `engine/data/sheet_line_model.json` | the sheet compiler's header decision (installed only by `training/sheet/promote.py`) |
| `engine/data/weights_manifest.json` | public weight revision and every runtime SHA-256; under `base_models`, the hashes of the stock bge-m3 files the image bakes from the hub (not trained here) |

The public bundle is `prereasoner/prereasoner-weights` at immutable revision
`1bd1b502c6fbef737e4d32333eb2b4932e5e6815`. `python -m engine.fetch_weights` downloads and verifies
it without requiring a token. That revision also holds the retired readers' files (`readers/`); the
manifest does not list them and the fetcher does not download them.

## Changing The Model

Do not train directly into `engine/data/`, edit thresholds by hand, or leave multiple active
checkpoints. A model change is complete only when the candidate is promoted atomically, the old
runtime path is removed or explicitly retained for a documented compatibility responsibility, the
model/data cards match the manifest, and serving-faithful regression tests pass.
