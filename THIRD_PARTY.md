# Third-Party Models And Data

Prereasoner's source code is licensed under [Apache-2.0](LICENSE). That license does not replace the terms of
models, datasets, hosted services, or Python and JavaScript packages used with the project.

The principal runtime and training inputs are listed below. Schema.org defines the semantic
coordinate system. Wikidata and the publisher datasets provide observations projected into that
system; no source's facts are relicensed merely because they are used for training.

| Component | Use | Upstream terms |
|---|---|---|
| [Qwen2.5-0.5B](https://huggingface.co/Qwen/Qwen2.5-0.5B) | Base encoder for the trained LoRA adapter | Apache-2.0 |
| [XLM-RoBERTa base and large](https://huggingface.co/FacebookAI/xlm-roberta-large) | Base encoders of the fine-tuned own-data readers (`engine/data/readers/`) | MIT |
| [BAAI/bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5) | Entity-resolution embeddings | MIT |
| [spaCy en_core_web_md](https://spacy.io/models/en#en_core_web_md) | English parsing and entity candidates | MIT; the installed wheel contains its license and source notices |
| [Gemini on Vertex AI](https://cloud.google.com/vertex-ai/generative-ai/docs/models), called through the `google-genai` SDK (Apache-2.0) | Hosted model, always on, for the chat assistant, starter questions, and reference generation, in the operator's own Google Cloud project | The operator's Google Cloud agreement and the [Service Specific Terms](https://cloud.google.com/terms/service-terms) that apply to Vertex AI |
| [Gemini Developer API](https://ai.google.dev/gemini-api/docs), Decisions endpoint, called over HTTPS by `engine/llm.py:decide` | Hosted closed-choice model, always on, for the engine's own-data questions: it returns probabilities over options the engine built, never text, SQL, or a program; authenticated by the deployment's API key (`GOOGLE_API_KEY`) | The [Gemini API Additional Terms of Service](https://ai.google.dev/gemini-api/terms) that apply to the operator's key and project |
| [Wikidata](https://www.wikidata.org/wiki/Wikidata:Copyright) | Entity identifiers and the largest current set of property-labelled training observations | Structured data is CC0; other Wikidata content can have different terms |
| [Schema.org](https://schema.org/docs/terms.html) | Versioned ontology shell: named classes, properties, and inheritance used by training and evidence | CC BY-SA 3.0 |
| [SheetJS Community Edition 0.20.3](https://cdn.sheetjs.com/) | Sandboxed browser parsing for attached Excel workbooks; `web/public/vendor/xlsx-0.20.3.full.min.js` is pinned at SHA-256 `cc015130aa8521e7f088f88898eba949ccdcbfb38df0bd129b44b7273c3a6f41` | Apache-2.0 |

The database synchronizers can ingest additional publisher snapshots. Those snapshots are
not distributed with this repository and remain subject to their publisher terms:

| Source | Imported scope | Terms and required handling |
|---|---|---|
| [IANA Time Zone Database](https://www.iana.org/time-zones/tz-link) | Country and time-zone structures | Public-domain tzdb data; preserve release identity and source notices |
| [Unicode CLDR](https://cldr.unicode.org/index/downloads) | Territory, currency, display-name, and unit structures | Unicode License v3 |
| [Google libphonenumber](https://github.com/google/libphonenumber) | Numbering metadata and formats | Apache-2.0 plus notices shipped by the upstream repository |
| [GeoNames](https://www.geonames.org/) | Postal data and the scoped cities extract | CC BY 4.0; attribution required |
| [European Central Bank](https://www.ecb.europa.eu/services/using-our-site/disclaimer/html/index.en.html) | EUR reference-rate history | ECB reuse conditions; cite the ECB, preserve accuracy, and identify modifications |
| [European Commission TEDB](https://eur-lex.europa.eu/eli/dec/2011/833/oj/eng/pdf) | Dated EU VAT responses | Commission Decision 2011/833/EU; acknowledge the source and retain third-party exceptions |
| [Nager.Date](https://github.com/nager/Nager.Date) | Bounded public-holiday snapshots | Upstream software is MIT; holiday facts are community-maintained and source provenance must remain visible |
| [CDC/NCHS](https://www.cdc.gov/other/agencymaterials.html) | ICD-10-CM hierarchy | U.S. Government material unless a source-specific notice says otherwise; attribution and non-endorsement requirements apply |
| [NIH/NLM CDE Repository](https://www.nlm.nih.gov/web_policies.html) | CDEs, forms, and form elements | Government works and contributed works differ; retain per-record copyright and render-denial fields |

Credential-gated WHO ICD-11 and LOINC importers do not confer redistribution rights. A user
must accept the publisher terms and supply the source artifact or credentials. The exact
sync scope, quality limits, and rights-bearing fields are documented in
[`docs/SOURCE_DATA.md`](docs/SOURCE_DATA.md).

Spider 1.0 is distributed by the Yale LILY Lab under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). This repository retains only
aggregate evaluation measurements; questions, gold SQL, databases, and per-example outputs are not
part of the source distribution. Follow the dataset owner's terms and cite the Spider paper when
downloading it through the instructions in `docs/SQL_AST.md`.

The own-data readers (`engine/data/readers/`) are fine-tuned on questions with readings derived from gold SQL:
Spider's train and dev questions (20 train databases held out for calibration; the Spider test set appears in
no training step), [BIRD](https://bird-bench.github.io/) train (Li et al., NeurIPS 2023; CC BY-SA 4.0), and
[Spider-Syn](https://github.com/ygan/Spider-Syn) (Gan et al., ACL 2021; MIT), whose questions reword Spider's.
Keep those attributions when redistributing the readers. A Spider DEV result is therefore not a held-out
measurement of them; the Spider test set is.

The Schema.org property head (`schema_property_head.pt`) is fitted, beside the publisher tables above, on tables of
[WikiTableQuestions](https://github.com/ppasupat/WikiTableQuestions) (Pasupat and Liang, ACL 2015; CC BY-SA 4.0),
its training tables that no dev question reads, and on the tables of the training databases of
[BIRD](https://bird-bench.github.io/) (Li et al., NeurIPS 2023; CC BY-SA 4.0), as ordinary tables that hold few
Schema.org properties. The repository holds each text's hash and labels
(`training/schema_org/fixtures/ordinary_sheets.jsonl`), never the tables: `python -m regress.eval_sets fetch`
downloads WikiTableQuestions, and BIRD's `train.zip` is unpacked by hand. Keep those attributions when
redistributing the head. The corpus the generator builds also reads, the same way, the training datasets of
[DataBench](https://huggingface.co/datasets/cardiffnlp/databench) (Osés Grijalba et al., LREC-COLING 2024; MIT);
the head in the runtime bundle was fitted before they were added.

Python packages installed from the requirement files and browser libraries loaded by the frontend retain their
upstream licenses. Before publishing a model bundle or container image, preserve the notices shipped by those
dependencies and review the exact artifact set being distributed.
