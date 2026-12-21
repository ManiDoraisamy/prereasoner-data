# Training Data Card

## Semantic Contract

Datatypes are standardized on SQL (owner, 2026-12-01/02): a cell's base type is an SQL type read by a parser,
a knowledgebase table built from source releases ([SOURCE_DATA.md](SOURCE_DATA.md)) is a user-defined type, a
composite cell is an SQL row type, and keys are PRIMARY and FOREIGN KEYs
([ARCHITECTURE.md](ARCHITECTURE.md#datatypes-in-sqls-terms)). Source-owned releases supply observations and
facts. Wikidata supplies public entity identity and many observations, but it does not override
publisher-owned facts.

The multi-source property corpus and the property head trained on it were deleted on 2026-12-02; git history
holds their records.

## Learned Artifacts And Their Data

- The shared encoder: see [Historical Encoder Data](#historical-encoder-data).
- Knowledgebase word vectors for both configurations come from `training/kb_tables/promote.py`.
  It also installs the typed column head for bge-m3 only.
- The bge-m3 configuration uses the key head from `training/keys/promote.py`. The default Gemini
  Embedding 2 bundle uses closed Decisions questions instead of either head.

- The sheet compiler's line model: `training/sheet/`, the one writer of `engine/data/sheet_line_model.json`
  (`training/sheet/promote.py`).

## Known Limitations And Biases

- The encoder's data is primarily a capped Wikidata sample, not the distribution of every spreadsheet.
- Wikidata is the largest source, so its coverage and missing-reference patterns materially shape
  the encoder.
- Publisher snapshots differ in dates, scope, quality guarantees, and redistribution terms.

## Historical Encoder Data

`training/props/` built the shared encoder and its historical 71-coordinate compatibility head from
primarily Wikidata-derived inputs plus SQL intent and calculation contrasts. The promoted byte
identity is pinned, but the original run lacks a complete corpus/split manifest and contains two
non-property labels. No served code reads the 71 property-named coordinates; the encoder serves only
its intent, ranking, and diagnostic paths until a retrain.

## Reproduction

`training/requirements.txt` is the maintained input; its transitive CPU environment is hash-locked in
`training/requirements.lock.txt`. The encoder's rebuild is in `training/props/README.md`. Candidate artifacts
stay in ignored experiment directories; promotion is the only writer of runtime model files.

## Licensing And Privacy

Source terms and attribution are in `THIRD_PARTY.md` and `docs/SOURCE_DATA.md`. Using an observation for
training does not change its upstream license. Public fixtures contain no customer rows. Consent-bound
evaluation metadata, when an operator has it, belongs under ignored `regress/private/` and must not be
published.
