"""COVERAGE RATCHET for the Schema.org named-dimension model.

This suite exists because of a real defect that shipped silently: when the corpus moved to multi-source
Schema.org instances, learned coverage ROTATED instead of growing — 22 new source-shaped property dims came
in (codeValue, currentExchangeRate, latitude, ...) while 33 Wikidata-ENTITY dims (birthDate, gender,
hasOccupation, nationality, taxonName, taxonRank, ...) fell to ~zero corpus support and dropped out of the
trained basis. Trained dims went 71 -> 60. Every per-class held-out metric still looked perfect, because the
starved classes simply stopped being evaluated. Nothing failed.

So the ratchet asserts the thing the metrics could not: the basis must not shrink, and the entity properties
must actually carry corpus support. Reads only committed artifacts + the corpus manifest — no torch, no
Postgres.

python -m tests.test_schema_coverage
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from engine.artifact_provenance import (
    ADAPTER_FILES,
    adapter_sha256,
    canonical_json_sha256,
    semantic_encoder_fingerprint,
    sha256_file,
    sha256_tree,
)
from engine.config import BASE_MODEL_ID, BASE_MODEL_REVISION, DATA_DIR
from engine.fetch_weights import _downloadable_files

MANIFEST = Path("training/schema_org/data/semantic_manifest.json")
MODEL_META = DATA_DIR / "schema_property_model.json"

# The pre-existing Wikidata-derived basis this model must not regress below: the 71 schema.org properties of
# `alloc.json`. The file holds only schema.org properties; the ones the sheet addition rule added since
# (training/props/basis_additions_20261112.json, each with its train, held-out and agreement evidence) are the
# reader's, not this world head's, so the ratchet measures the 71 and every other entry must have its record.
LEGACY_PROPERTY_DIMS = 71
ADDITIONS = Path(__file__).resolve().parents[1] / "training" / "props" / "basis_additions_20261112.json"
ADDITION_EVIDENCE = ("train_columns", "held_out_columns", "two_pass_agreement")

# Entity properties whose starvation caused Country/City/Hospital/Taxon/MusicGroup to fail calibration.
# `birthDate` survives because it is carried by the class-free Horse pool, where no class domain constrains
# it; `hasOccupation` and `nationality` do not, and are declared unreachable below.
ENTITY_DIMS = ("birthDate", "taxonRank", "parentTaxon", "geo")

# Dims deliberately NOT required, each for a measured reason rather than convenience. They are listed —
# not deleted — so the exclusions stay visible and are re-checked by test_excluded_dims_stay_excluded.
#
#   GeoCoordinates  a schema.org CLASS, never a property. The old basis carried it as a property dim only
#                   because that pipeline resolved bare names without validating against the ontology.
#                   `geo` (P625) is the property-level replacement and IS required above.
#   taxonName       not present in Schema.org v30 in any form — it is a Bioschemas term. Same root cause:
#                   the old basis never validated. For Taxon the entity label IS the P225 string, so the
#                   evidence is carried by `name`.
#   gender          P21's seven values are bare QIDs that resolve to no label anywhere in the snapshot.
#                   Under the evidence rule (never label a property whose value the encoder cannot read)
#                   it is unreachable from this data. The old model had it only from a hardcoded
#                   PERSON_MODAL stamp over a file that no longer exists in the repo.
UNREACHABLE_DIMS = {
    "GeoCoordinates": "schema.org class, not a property; replaced by `geo`",
    "taxonName": "absent from Schema.org v30 (Bioschemas term); evidence carried by `name`",
    "gender": "P21 values are 7 unresolvable QIDs; 0% renderable in this snapshot",
    # Data-reason exclusions are added ONLY after a retrain shows the dim actually starved. Predicting
    # them is how four dims (hasOccupation, nationality, affiliation, birthPlace) were briefly excluded
    # while the model was still learning them — an exclusion that protects a learnable dim is a dodge.
    #
    # The active bounded `wikidata.entity_label` release made actor, director, productionCompany,
    # operatingSystem and brand learnable. The remaining block still has too few independent labeled
    # groups in at least one split. THE REMEDY IS DATA, NOT A LOWER GATE: broadening the reviewed label
    # snapshot makes an entry reachable, at which point test_excluded_dims_stay_excluded fails it as stale.
    **{name: "values remain QID references with insufficient independent labeled groups in this snapshot"
       for name in ("character", "award", "editor", "lyricist",
                    "founder", "affiliation", "hasOccupation", "nationality", "locationCreated",
                    "programmingLanguage", "servesCuisine", "connectedTo",
                    "distance", "previousItem", "partOfSeries", "asin", "color", "license", "startTime",
                    "uploadDate")},
}

# Support floors the trainer enforces (training/schema_org/train_property_head.py). Held-out floors are
# additionally counted in DISTINCT GROUPS, because column instances add instances without adding
# independent observations.
MIN_TRAIN, MIN_VALIDATION, MIN_TEST = 25, 10, 5
MIN_VALIDATION_GROUPS, MIN_TEST_GROUPS = 10, 5


def _uri(name):
    return f"https://schema.org/{name}"


def _basis_and_additions():
    alloc = json.loads((DATA_DIR / "alloc.json").read_text(encoding="utf-8"))
    additions = json.loads(ADDITIONS.read_text(encoding="utf-8"))["properties"]
    return {d["name"] for d in alloc["dims"]}, additions


def _legacy_property_names():
    basis, additions = _basis_and_additions()
    return basis - {entry["property"] for entry in additions}


def test_legacy_basis_is_the_documented_size():
    # Pins the baseline this ratchet measures against, so a change to alloc.json can't silently move the bar:
    # an entry without an addition record grows the legacy set, and a record must name an entry with its evidence.
    basis, additions = _basis_and_additions()
    names = _legacy_property_names()
    assert len(names) == LEGACY_PROPERTY_DIMS, \
        f"legacy basis changed: alloc.json has {len(names)} property dims, ratchet assumes {LEGACY_PROPERTY_DIMS}"
    stray = sorted(entry["property"] for entry in additions if entry["property"] not in basis)
    unevidenced = sorted(entry["property"] for entry in additions if any(entry.get(key) is None for key in ADDITION_EVIDENCE))
    assert not stray and not unevidenced, f"addition records outside alloc.json {stray} or without evidence {unevidenced}"
    print(f"  PASS  legacy basis pinned at {LEGACY_PROPERTY_DIMS} schema.org property dims, "
          f"{len(additions)} additions each with its evidence record")


def test_trained_basis_covers_the_legacy_one():
    # THE ratchet, as SET CONTAINMENT rather than cardinality.
    #
    # Counting was the original mistake repeated: the defect this suite exists to catch was a ROTATION —
    # 22 dims in, 33 out — and a count cannot see that. A count also let a real bug pass unnoticed: a
    # domain filter that silently never ran inflated the basis to 95 dims, 20 of which had no admissible
    # class, and `>= 71` was satisfied by the inflation. Containment cannot be satisfied that way: every
    # legacy property must either still be trained or be explicitly listed as unreachable with a reason.
    meta = json.loads(MODEL_META.read_text(encoding="utf-8"))
    trained = {uri.rsplit("/", 1)[1] for uri in meta["trained_properties"]}
    legacy = _legacy_property_names()
    missing = sorted(legacy - trained - set(UNREACHABLE_DIMS))
    assert not missing, (
        f"COVERAGE ROTATION: {len(missing)} legacy property dims dropped out of the trained basis without "
        f"being declared unreachable: {missing}. Either restore their corpus support, or add each to "
        f"UNREACHABLE_DIMS with a measured reason."
    )
    retained = len(legacy & trained)
    print(f"  PASS  trained basis ({len(trained)}) covers the legacy basis: "
          f"{retained}/{len(legacy)} legacy dims RETAINED ({100 * retained // len(legacy)}%), "
          f"{len(legacy & set(UNREACHABLE_DIMS))} declared unreachable with measured reasons, "
          f"{len(trained - legacy)} newly gained")


def test_entity_properties_are_trained_not_starved():
    # The specific dims whose loss silently un-served Country/City/Hospital/Taxon/MusicGroup.
    meta = json.loads(MODEL_META.read_text(encoding="utf-8"))
    trained = set(meta["trained_properties"])
    missing = [name for name in ENTITY_DIMS if _uri(name) not in trained]
    assert not missing, (
        f"entity properties absent from the trained basis: {missing} — the corpus is starving them, so any "
        f"class whose signature needs them cannot be served (this is exactly the 71->60 rotation)."
    )
    print(f"  PASS  all {len(ENTITY_DIMS)} entity properties trained: {', '.join(ENTITY_DIMS)}")


def test_entity_properties_clear_the_support_floor():
    # Being 'trained' is necessary but not sufficient — a dim calibrated on 3 positives produced 81 false
    # positives before. Assert real support in every split, counted in INDEPENDENT GROUPS as well as
    # instances so clone inflation cannot satisfy a held-out floor.
    meta = json.loads(MODEL_META.read_text(encoding="utf-8"))
    metrics = meta["property_metrics"]
    thin = []
    for name in ENTITY_DIMS:
        entry = metrics.get(_uri(name)) or {}
        support, groups = entry.get("support"), entry.get("group_support")
        if not support:
            thin.append(f"{name}: untrained")
        elif (support["train"] < MIN_TRAIN or support["validation"] < MIN_VALIDATION
                or support["test"] < MIN_TEST):
            thin.append(f"{name}: instances {support}")
        elif groups and (groups["validation"] < MIN_VALIDATION_GROUPS
                         or groups["test"] < MIN_TEST_GROUPS):
            thin.append(f"{name}: only {groups} independent groups")
    assert not thin, f"entity properties below the support floor {(MIN_TRAIN, MIN_VALIDATION, MIN_TEST)}: {thin}"
    print(f"  PASS  entity properties clear the ({MIN_TRAIN}/{MIN_VALIDATION}/{MIN_TEST}) floor in both "
          f"instances and independent groups")


def test_targeted_wikidata_dimensions_clear_calibration_floor():
    """The bounded Wikidata sampler must retain legacy dimensions under a fresh split."""
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    targets = {"author", "isBasedOn", "owns", "parentTaxon", "producer"}
    overrides = manifest["caps"].get("per_property_entity_overrides", {})
    missing_policy = sorted(name for name in targets if overrides.get(name, 0) < 250)
    assert not missing_policy, f"targeted Wikidata sampling policy missing or too small: {missing_policy}"

    group_support = manifest["property_group_support"]
    thin = {
        name: group_support.get(_uri(name), {})
        for name in sorted(targets)
        if group_support.get(_uri(name), {}).get("validation", 0) < MIN_VALIDATION_GROUPS
    }
    assert not thin, f"targeted Wikidata dimensions still below the validation-group floor: {thin}"
    print(f"  PASS  targeted Wikidata dimensions clear the {MIN_VALIDATION_GROUPS}-group calibration floor")


def test_class_evidence_excludes_every_universal_property():
    # REGRESSION: the class-evidence gate keeps a facet's class when it shows any NON-generic property, and
    # "generic" was a hand-picked set of six. It missed `identifier` — also domain Thing — so 2,785 facets
    # asserted PropertyValueSpecification / GeoCoordinates / Place / Country on an opaque id column alone,
    # which is the exact pathology the gate exists to prevent. Derived from the ontology it cannot be
    # incomplete: a property whose only domain is Thing applies to everything and establishes nothing.
    from engine.schema_org import load_contract
    from training.schema_org.source_adapters import generic_evidence
    contract = load_contract()
    generic = generic_evidence(contract)
    missing = [name for name in ("name", "description", "image", "alternateName", "mainEntityOfPage",
                                 "url", "identifier")
               if _uri(name) not in generic]
    assert not missing, f"universal (domain-Thing) properties absent from the generic set: {missing}"
    for uri in generic:
        domains = tuple(contract.properties[uri].domains)
        assert domains == (_uri("Thing"),), \
            f"{uri} is treated as generic but its domain is {domains} — it DOES establish a class"
    # and a class-bearing property must never be swept in
    for name in ("codeValue", "currentExchangeRate", "latitude", "taxonRank"):
        assert _uri(name) not in generic, f"{name} is class-bearing evidence and must not be generic"
    print(f"  PASS  generic set derived from the ontology: {len(generic)} domain-Thing properties, "
          f"including identifier")


def test_excluded_dims_stay_excluded():
    # The exclusions above are load-bearing claims, not conveniences. Re-verify each against the compiled
    # ontology so an exclusion can never quietly become a way to dodge the ratchet: a dim excluded as
    # "not a property" must really be absent from contract.properties.
    from engine.schema_org import load_contract
    contract = load_contract()
    wrong = [name for name in ("GeoCoordinates", "taxonName")
             if _uri(name) in contract.properties]
    assert not wrong, f"excluded as non-properties but present in the v30 contract: {wrong} — the exclusion is invalid"
    assert _uri("geo") in contract.properties, "`geo` must be a real property (it replaces GeoCoordinates)"
    # The DATA-reason exclusions must be falsifiable against the corpus, not merely asserted against a
    # literal defined three lines above. If one of these ever gains real support, the exclusion is stale and
    # must be removed rather than quietly protecting a dim the model could now learn.
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    groups = manifest["property_group_support"]
    stale = []
    for name, reason in UNREACHABLE_DIMS.items():
        if _uri(name) not in contract.properties:
            continue                                   # the ontology-reason exclusions, checked above
        support = groups.get(_uri(name), {})
        if (support.get("train", 0) >= MIN_TRAIN and support.get("validation", 0) >= MIN_VALIDATION_GROUPS
                and support.get("test", 0) >= MIN_TEST_GROUPS):
            stale.append(f"{name}: now has {support} independent groups, but is excluded as {reason!r}")
    assert not stale, "exclusions that the corpus no longer justifies:\n  " + "\n  ".join(stale)
    print(f"  PASS  {len(UNREACHABLE_DIMS)} exclusions re-verified: ontology-reasons against the contract, "
          f"data-reasons against actual corpus support")


def test_corpus_carries_column_level_instances():
    # Unification: the head must see COLUMN-shaped instances, not only whole-table texts. Without them it
    # cannot type a column, which is the sole reason the 9-family router still owns Wikidata column typing.
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    sources = manifest["counts"]["source"]
    column_sources = {name: n for name, n in sources.items() if "column" in name}
    assert column_sources, (
        f"no column-level instances in the corpus (sources: {sorted(sources)}) — the head can only type whole "
        f"tables, so column typing cannot unify with engine/router.py"
    )
    print(f"  PASS  corpus carries column-level instances: {column_sources}")


def test_split_is_drawn_per_derivation_group():
    """REGRESSION for the leakage repair, which had no test guarding it.

    Splits are drawn per DERIVATION GROUP — everything left of the first '#' — so a table, its columns, its
    presentation variants and its row windows share one draw. Keying on the whole instance id instead let a
    table sit in train while a column built from the SAME rows sat in test: the column's text is a
    byte-identical substring of the table's, and the head is one linear layer over a FROZEN encoder, so it
    could satisfy the held-out gate by memorising the surface form.

    `SemanticInstance.validate` re-derives the split with the same function, so it cannot catch a revert of
    `group_id`; nothing else in the suite could either. These assertions fail if the grouping is removed.
    """
    from training.schema_org.instances import (
        DERIVATION_SEP,
        SPLIT_SALT,
        deterministic_split,
        group_id,
    )
    parent = "geonames.place:100399..101322"
    derived = [f"{parent}#col=latitude", f"{parent}#facet=1", f"{parent}#v1", f"{parent}#v2+facet=2"]
    for instance_id in derived:
        assert group_id(instance_id) == parent, f"{instance_id} must reduce to its parent group"
        assert deterministic_split(instance_id) == deterministic_split(parent), (
            f"{instance_id} drew a different split from its parent — a column and the table it came from "
            f"would sit on opposite sides of the held-out boundary"
        )
    # the separator is what makes the grouping work; a group id may not contain it
    assert DERIVATION_SEP == "#" and SPLIT_SALT
    try:
        deterministic_split("has space")
    except ValueError:
        pass
    else:
        raise AssertionError("a group id with characters outside the id grammar must be rejected")
    # distinct groups must still land independently (the grouping must not collapse the corpus)
    draws = {deterministic_split(f"src.rel:{n}") for n in range(200)}
    assert draws == {"train", "validation", "test"}, f"grouping collapsed the split space: {draws}"
    print("  PASS  split drawn per derivation group; derived instances inherit their parent's draw")


def test_artifacts_agree_on_corpus_identity():
    # The ratchet is meaningless if the metrics describe a different corpus than the manifest.
    meta = json.loads(MODEL_META.read_text(encoding="utf-8"))
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert meta["corpus_sha256"] == manifest["corpus"]["sha256"], (
        f"model meta describes corpus {meta['corpus_sha256'][:16]} but the manifest is "
        f"{manifest['corpus']['sha256'][:16]} — retrain after rebuilding the corpus"
    )
    print(f"  PASS  model meta and manifest agree on corpus {meta['corpus_sha256'][:16]}")


def test_runtime_bundle_is_fully_fetchable_and_pinned():
    manifest = json.loads((DATA_DIR / "weights_manifest.json").read_text(encoding="utf-8"))
    fetchable = set(_downloadable_files(manifest))
    assert fetchable == set(manifest["files"]), (
        "fetch_weights must provision every external file in the promoted manifest; "
        f"missing={sorted(set(manifest['files']) - fetchable)}, "
        f"unmanifested={sorted(fetchable - set(manifest['files']))}"
    )
    meta = json.loads(MODEL_META.read_text(encoding="utf-8"))
    assert meta["weights_sha256"] == manifest["files"]["schema_property_head.pt"], (
        "Schema.org model metadata and the runtime manifest pin different property heads"
    )
    for name, record in manifest["committed_artifacts"].items():
        path = DATA_DIR / name
        assert b"\r" not in path.read_bytes(), f"committed JSON artifact is not LF-canonical: {name}"
        assert sha256_file(path) == record["sha256"], (
            f"committed runtime artifact {name} does not match weights_manifest.json"
        )
    training = json.loads((DATA_DIR / "schema_training_manifest.json").read_text(encoding="utf-8"))
    recorded_identity = training.pop("artifact_sha256")
    assert recorded_identity == canonical_json_sha256(training)
    for name, expected in training["artifacts"].items():
        path = DATA_DIR / name
        actual = sha256_file(path) if path.exists() else manifest.get("files", {}).get(name)
        assert actual == expected, (
            f"training provenance for {name} does not match the promoted runtime artifact"
        )
    print("  PASS  every promoted runtime artifact is fetchable or committed and hash-pinned")


def test_schema_embedding_cache_is_bound_to_its_encoder():
    from training.schema_org.train_property_head import _cached_embeddings

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "cache.npz"
        np.savez(
            path,
            embeddings=np.array([[1.0, 2.0]], dtype=np.float32),
            text_hashes=np.array(["text-sha"]),
            encoder_artifact_sha256=np.array("encoder-a"),
            precision=np.array("float32"),
        )
        assert set(_cached_embeddings(path, "encoder-a")) == {"text-sha"}
        assert not _cached_embeddings(path, "encoder-b"), (
            "embeddings from a different encoder adapter were reused"
        )
        # A GPU's embeddings used to be computed under bfloat16 autocast, where serving computes in float32. A
        # cache that does not say it is single precision is one of those, or may be.
        unstated = Path(directory) / "unstated.npz"
        np.savez(unstated, embeddings=np.array([[1.0, 2.0]], dtype=np.float32), text_hashes=np.array(["text-sha"]),
                 encoder_artifact_sha256=np.array("encoder-a"))
        assert not _cached_embeddings(unstated, "encoder-a"), "a cache that does not state its precision was reused"
        legacy = Path(directory) / "legacy.npz"
        np.savez(
            legacy,
            embeddings=np.array([[1.0, 2.0]], dtype=np.float32),
            text_hashes=np.array(["text-sha"]),
        )
        assert not _cached_embeddings(legacy, "encoder-a"), (
            "an unversioned legacy embedding cache was accepted"
        )
    print("  PASS  Schema.org embedding caches are invalidated when the encoder changes or the precision is unstated")


def test_source_entity_cannot_span_semantic_splits():
    from training.schema_org.corpus import _verify_splits

    items = [
        SimpleNamespace(
            instance_id=f"group{i}", split=("train" if i < 80 else "validation" if i < 90 else "test"),
            text=f"text {i}", provenance_ids=(f"row:{i}",),
        )
        for i in range(100)
    ]
    items[-1].provenance_ids = items[0].provenance_ids
    try:
        _verify_splits(items)
    except ValueError as exc:
        assert "source row" in str(exc) and "occurs in splits" in str(exc), str(exc)
    else:
        raise AssertionError("the same source entity was accepted in train and test")
    print("  PASS  source entity identities cannot cross semantic splits")


def test_encoder_identity_is_the_adapter_model_files():
    # PEFT's save_pretrained writes a README.md beside the adapter. The identity used to hash the whole
    # directory, so a stale local README entered the Schema.org head's recorded encoder identity, and every
    # production container (which holds only the manifest-pinned files) refused to load the head.
    with tempfile.TemporaryDirectory() as directory:
        adapter = Path(directory) / "qwen_lora"
        adapter.mkdir()
        (adapter / "adapter_config.json").write_bytes(b'{"r": 16}')
        (adapter / "adapter_model.safetensors").write_bytes(b"weights")
        clean = semantic_encoder_fingerprint(adapter, "base", "revision")
        assert adapter_sha256(adapter) == sha256_tree(adapter), (
            "an identity recorded from a clean adapter directory must stay valid"
        )
        (adapter / "README.md").write_text("model card", encoding="utf-8")
        assert semantic_encoder_fingerprint(adapter, "base", "revision") == clean, (
            "a file that is not part of the adapter model changed the encoder identity"
        )
        (adapter / "adapter_model.safetensors").write_bytes(b"retrained")
        assert semantic_encoder_fingerprint(adapter, "base", "revision") != clean, (
            "changed adapter weights kept the old encoder identity"
        )
        (adapter / "adapter_model.safetensors").unlink()
        try:
            adapter_sha256(adapter)
        except FileNotFoundError:
            pass
        else:
            raise AssertionError("an incomplete adapter produced an identity")
    print("  PASS  encoder identity = base model pin + the adapter's model files; a README cannot change it")


def test_promoted_head_is_paired_with_the_promoted_adapter():
    # SchemaInterpreter refuses a head whose recorded encoder identity is not the bundle's adapter.
    adapter = DATA_DIR / "qwen_lora"
    if not all((adapter / name).is_file() for name in ADAPTER_FILES):
        print("  SKIP  runtime adapter not fetched (python -m engine.fetch_weights)")
        return
    live = semantic_encoder_fingerprint(adapter, BASE_MODEL_ID, BASE_MODEL_REVISION)
    meta = json.loads(MODEL_META.read_text(encoding="utf-8"))
    training = json.loads((DATA_DIR / "schema_training_manifest.json").read_text(encoding="utf-8"))
    assert meta["encoder_artifact_sha256"] == live, (
        f"the promoted Schema.org head records encoder {meta['encoder_artifact_sha256'][:12]}, "
        f"but the promoted adapter is {live[:12]}: the interpreter cannot load"
    )
    assert training["model"]["encoder_artifact_sha256"] == live, (
        "the Schema.org training manifest and the promoted adapter disagree on the encoder"
    )
    print(f"  PASS  the promoted head is paired with the promoted adapter ({live[:12]})")


class _PublisherCursor:
    """A SQLite cursor behind the adapters' PostgreSQL placeholders: a publisher relation to draw from, in memory."""

    def __init__(self, connection):
        self.cursor = connection.cursor()

    def execute(self, sql, parameters=()):
        self.cursor.execute(sql.replace("%s", "?").replace("%%", "%"), parameters)

    def fetchone(self):
        return self.cursor.fetchone()

    def __iter__(self):
        return iter(self.cursor)


def _publisher_relation():
    """One stratum of 900 rows, twenty of 40 and one of 3, as a publisher's file holds its countries; and an older
    release the draw must not read."""
    import sqlite3

    connection = sqlite3.connect(":memory:")
    connection.execute("ATTACH DATABASE ':memory:' AS publisher")
    connection.execute("CREATE TABLE publisher.code (release_id TEXT, country TEXT, code INTEGER, label TEXT)")
    rows = [("r1", "AA", n, f"label {n}") for n in range(900)]
    for k in range(20):
        rows += [("r1", f"C{k:02d}", n, f"label {n}") for n in range(1000 + 100 * k, 1040 + 100 * k)]
    rows += [("r1", "ZZ", n, "few") for n in range(9000, 9003)]
    rows += [("r0", "AA", n, "an older release") for n in range(50)]
    connection.executemany("INSERT INTO publisher.code VALUES (?, ?, ?, ?)", rows)
    return connection


def test_a_source_is_drawn_alike_from_every_stratum():
    # The draw was ORDER BY key LIMIT max_rows: 999 of 1,000 runs of postal codes came from one country of 121
    # (regress/sets/reviews/2026-11-28/training_data_review.json). An even stride across the key order then copied
    # the file's row counts: five countries held 45% of the runs and 37 of 64 fewer than five.
    from collections import Counter

    from training.schema_org.instances import stratum_id
    from training.schema_org.source_adapters import GROUP_SIZE, _drawn_runs, _quota, draw_record
    from training.schema_org.source_catalog import SourceMapping

    connection = _publisher_relation()
    columns = (("code", ("termCode",)), ("label", ("name",)))
    mapping = SourceMapping("publisher", "code", ("DefinedTerm",), ("code",), columns, max_rows=800, stratum=("country", 0))
    runs = list(_drawn_runs(_PublisherCursor(connection), mapping, "r1"))
    per = Counter(stratum_id(run_id) for run_id, _rows in runs)
    assert _quota([900] + [40] * 20 + [3], 100) == 4
    assert per == {"publisher.code::AA": 4, **{f"publisher.code::C{k:02d}": 4 for k in range(20)}, "publisher.code::ZZ": 1}, (
        f"the strata are not drawn alike: {per}")
    assert runs[0][0] == "publisher.code::AA::0..7", runs[0][0]
    starts = [rows[0]["code"] for run_id, rows in runs if stratum_id(run_id) == "publisher.code::AA"]
    assert starts == [0, 232, 456, 680], f"a stratum's runs stand at {starts}: the head of it, not its range"
    assert all([row["code"] for row in rows] == list(range(rows[0]["code"], rows[0]["code"] + len(rows)))
               and len(rows) <= GROUP_SIZE for _run_id, rows in runs), "a drawn run is no longer consecutive rows"
    record = draw_record()["publisher.code"]
    assert {key: record[key] for key in ("rows", "row_cap", "strata", "strata_drawn", "runs_per_stratum", "runs", "rows_drawn")} == {
        "rows": 1703, "row_cap": 800, "strata": 22, "strata_drawn": 22, "runs_per_stratum": 4, "runs": 85, "rows_drawn": 675}, record
    # More strata than runs to give: one run from each of evenly chosen strata.
    few = SourceMapping("publisher", "code", ("DefinedTerm",), ("code",), columns, max_rows=80, stratum=("country", 0))
    chosen = [stratum_id(run_id).rsplit("::", 1)[1] for run_id, _rows in _drawn_runs(_PublisherCursor(connection), few, "r1")]
    assert len(chosen) == len(set(chosen)) == 10 and chosen[0] == "AA" and chosen[-1] > "C15", chosen
    # Leading characters and the length: a code's chapter letter and its depth.
    shaped = SourceMapping("publisher", "code", ("DefinedTerm",), ("code",), columns, max_rows=800, stratum=("label", 5))
    shapes = {stratum_id(run_id).rsplit("::", 1)[1] for run_id, _rows in _drawn_runs(_PublisherCursor(connection), shaped, "r1")}
    assert shapes == {"label.7", "label.8", "label.9", "label.10", "few.3"}, shapes
    # A relation that declares no stratum and fits its cap is read whole and in order, under the ids it always had.
    whole = SourceMapping("publisher", "code", ("DefinedTerm",), ("code",), columns, max_rows=5000)
    plain = list(_drawn_runs(_PublisherCursor(connection), whole, "r1"))
    assert [row["code"] for _run_id, rows in plain for row in rows] == sorted(
        list(range(900)) + [n for k in range(20) for n in range(1000 + 100 * k, 1040 + 100 * k)] + [9000, 9001, 9002])
    assert plain[0][0] == "publisher.code:0..7" and all(stratum_id(run_id) is None for run_id, _rows in plain)
    print("  PASS  a publisher relation is drawn in runs of consecutive rows, alike from every stratum and across each")


def test_a_stratum_in_ten_is_held_out_whole():
    # The split was by run of eight rows alone: a country's test rows sat 1,800 rows from its training rows, and
    # "held-out" recall said nothing of a country the head had never seen.
    from collections import Counter

    from training.schema_org.instances import deterministic_split, held_out, stratum_id

    runs = [f"publisher.code::S{n:03d}::{row}..{row + 7}" for n in range(400) for row in (0, 80, 160)]
    held = {stratum_id(run_id) for run_id in runs if held_out(run_id)}
    assert 20 <= len(held) <= 60, f"{len(held)} of 400 strata are held out; one in ten was meant"
    assert all(deterministic_split(run_id) == "test" for run_id in runs if stratum_id(run_id) in held), (
        "a run of a held-out stratum is not test: the stratum is on both sides again")
    assert all(deterministic_split(f"{run_id}#v1+facet=1") == deterministic_split(run_id) for run_id in runs)
    seen = Counter(deterministic_split(run_id) for run_id in runs if stratum_id(run_id) not in held)
    assert set(seen) == {"train", "validation", "test"} and seen["train"] > 0.7 * sum(seen.values()), seen
    # A group that names no stratum draws as it always did.
    plain = ("geonames.place:100399..101322", "wikidata:Q42", "demo_uploads.CUST", "iana.zone:Africa/Abidjan..Africa/Johannesburg")
    assert all(stratum_id(group) is None and not held_out(group) for group in plain)
    assert [deterministic_split(group) for group in plain] == ["train", "train", "train", "train"], (
        [deterministic_split(group) for group in plain])
    print(f"  PASS  one stratum in ten is test in every row ({len(held)} of 400); a group with no stratum draws as before")


def test_a_publishers_mark_for_no_value_is_not_taught_as_a_value():
    from training.schema_org.source_adapters import _own_values
    from training.schema_org.source_catalog import INHERITED, SOURCE_MAPPINGS

    names = next(m for m in SOURCE_MAPPINGS if (m.source, m.relation) == ("cldr", "currency_name"))
    rows = [{"name": INHERITED, "currency_code": "LYD"}, {"name": "Libyan dinar", "currency_code": "LYD"}]
    assert list(_own_values(names, rows, "name")) == ["Libyan dinar"], "CLDR's inheritance mark was kept as a currency's name"
    assert list(_own_values(names, rows, "currency_code")) == ["LYD", "LYD"]
    assert all(not m.absent for m in SOURCE_MAPPINGS if m is not names), "a mark was declared for a publisher that writes none"
    print("  PASS  a publisher's mark for a value it does not hold is not a value")


def test_a_facet_claims_only_the_classes_it_shows_a_property_of():
    # Every facet of a postal-code table claimed PostalAddress, the facet showing longitude alone among them.
    from engine.schema_org import load_contract, schema_uri
    from training.schema_org.source_adapters import classes_shown

    contract = load_contract()
    both = ("PostalAddress", "GeoCoordinates")
    uris = lambda *names: {schema_uri(name) for name in names}  # noqa: E731
    assert classes_shown(both, uris("longitude"), contract) == ("GeoCoordinates",), "coordinates alone claimed a postal address"
    assert classes_shown(both, uris("latitude", "longitude", "name"), contract) == ("GeoCoordinates",)
    assert classes_shown(both, uris("addressLocality", "name"), contract) == ("PostalAddress",)
    assert classes_shown(both, uris("postalCode", "addressCountry"), contract) == both
    assert classes_shown(("Place", "GeoCoordinates"), uris("addressCountry"), contract) == ("GeoCoordinates",)
    assert classes_shown(both, uris("name", "identifier"), contract) == (), "a generic property showed a class"
    assert classes_shown(("MedicalCode",), uris("codeValue"), contract) == ("MedicalCode",)
    print("  PASS  a facet claims a class only when it shows a property the ontology admits for it")


def test_two_heads_are_compared_on_the_properties_both_qualify_and_by_their_ranges():
    # The first write-up of the corpus experiment scored one head on its 63 qualified properties and the other on 56,
    # and read a drop on the old test split that did not exist; and its "no property loses a point" failed between
    # two fits of the same corpus on 29 of 55 properties (spider/results/RESULTS.md, 2026-11-29).
    from training.schema_org.evaluate import against, compare

    a, b, c = (f"https://schema.org/{name}" for name in ("postalCode", "codeValue", "latitude"))

    def head(seed, qualified, weight, bias=(0.0, 0.0, 0.0)):
        return {"folder": f"fit-{seed}", "corpus": "c", "seed": seed, "weights": "w", "properties": (a, b, c),
                "weight": np.array(weight, dtype=np.float32), "bias": np.array(bias, dtype=np.float32),
                "thresholds": {a: 0.5, b: 0.5, c: 0.5}, "qualified": frozenset(qualified)}

    vectors = np.array([[1, -1, -1], [0.5, -0.5, -0.5], [-1, 1, -1], [-1, -1, 1]], dtype=np.float32)
    items = [{"instance_id": f"src.rel:{n}", "source": "src", "text": f"t{n}", "properties": labels}
             for n, labels in enumerate(([a], [a], [b], [c]))]
    identity = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    families = {
        "old": [head(1, {a, b}, identity), head(2, {a, b, c}, identity, bias=(-0.75, 0, 0))],     # the second misses a label of a
        "new": [head(1, {a, b, c}, [[1, 0, 0], [0, 1, 0], [0, 0, -1]])],                          # reads c backwards
        "worse": [head(1, {a, b}, [[-1, 0, 0], [0, 1, 0], [0, 0, 1]])],                           # reads a backwards
    }
    report = compare(items, vectors, families)
    assert report["common_properties"] == 2 and report["gained"]["new"] == ["latitude"] and report["lost"]["new"] == []
    assert report["unsteady"]["old"] == ["latitude"], "a property one fit of a family qualifies and another does not is not served by it"
    view = report["views"]["all"]["families"]
    assert view["old"]["micro"]["recall"] == [0.6667, 1.0], view["old"]["micro"]
    # A property only the new head serves is no part of the comparison, however it reads it.
    assert view["new"]["micro"] == {"recall": [1.0, 1.0], "precision": [1.0, 1.0]}, view["new"]["micro"]
    assert view["new"]["against_baseline"]["recall"] == "within" and view["new"]["properties_apart"] == {}
    assert view["new"]["properties"]["latitude"]["recall"] == [0.0, 0.0]
    assert view["worse"]["against_baseline"]["recall"] == "lower"
    assert view["worse"]["properties_apart"]["postalCode"]["recall"]["is"] == "lower"
    assert (against([0.9, 0.95], [0.8, 0.85]), against([0.8, 0.9], [0.85, 0.95]), against(None, [0.1, 0.2])) == (
        "higher", "within", "unmeasured")
    print("  PASS  heads are compared on the properties all of them qualify, apart only where their seed ranges do not touch")


def test_the_head_is_solved_not_searched():
    # The head was reached by shuffled minibatches stopped early, and the seed decided which properties it carried:
    # five seeds of one corpus qualified 56 to 62 (spider/results/RESULTS.md, 2026-11-29). One corpus has one head.
    try:
        import torch
    except ImportError:
        print("  SKIP  the head is solved, not searched (torch is not installed)")
        return
    from training.schema_org.train_property_head import GRADIENT_TOLERANCE, PENALTIES, fit_head

    rng = np.random.default_rng(0)
    vectors = rng.normal(size=(240, 8)).astype(np.float32)
    labels = (vectors[:, :2] + 0.3 * rng.normal(size=(240, 2)) > 0).astype(np.float32)     # a column's sign, with noise
    split = {"train": np.arange(0, 160), "validation": np.arange(160, 200), "test": np.arange(200, 240)}
    properties = ("https://schema.org/name", "https://schema.org/description")
    fit = lambda: fit_head(vectors, labels, split, properties, device=torch.device("cpu"))  # noqa: E731
    first, probabilities, record = fit()
    torch.manual_seed(99)
    torch.rand(1000)                                   # whatever ran before, and whatever the random state
    again = fit()[0]
    assert all(torch.equal(first[key], again[key]) for key in first), "one corpus gave two heads"
    assert set(first) == {"weight", "bias"} and first["weight"].dtype == torch.float32, "not the head serving loads"
    assert record["penalty"] in PENALTIES and record["gradient_tolerance"] == GRADIENT_TOLERANCE
    assert all(step["at_tolerance"] for step in record["penalties_tried"]), "a solve was stopped short of its tolerance"
    held = split["test"]
    right = ((probabilities[held] >= 0.5) == labels[held].astype(bool)).mean()
    assert right > 0.8, f"the solved head reads {right:.2f} of held-out labels: it has not learned the columns it was given"
    print(f"  PASS  the head is solved to its tolerance with no seed: two fits are one head (penalty {record['penalty']:.0e})")


def test_real_workbook_judgements_are_whole():
    # No held-out split of the corpus is a person's sheet. What the heads fire on the development workbooks was judged
    # by two blind judges (regress/sets/schema_columns); four fires in five were wrong for every head.
    from collections import Counter

    try:
        from regress.eval_sets import SCHEMA_COLUMNS, schema_column_verdicts
    except ImportError as missing:
        print(f"  SKIP  the real-workbook judgements are whole (the evaluation's dependencies are not installed: {missing.name})")
        return
    from training.schema_org.real_sheets import pair_id, score

    rows = [json.loads(line) for line in (SCHEMA_COLUMNS / "judgments.jsonl").open(encoding="utf-8")]
    said = ("right", "wrong", "unsure")
    assert len({row["pair"] for row in rows}) == len(rows) == 2127, "a judged pair is missing or twice in the set"
    assert all(row["judge_a"] in said and row["judge_b"] in said for row in rows), "a pair lacks a judge's verdict"
    verdicts = schema_column_verdicts()
    assert Counter(verdicts.values()) == {"wrong": 1604, "right": 217, "set aside": 306}, Counter(verdicts.values())
    # A text of our own workbooks is kept, and its pair's id is the hash of that text and the property: a text
    # rebuilt from the workbooks (real_sheets texts) meets its verdict by it.
    ours = [row for row in rows if "text" in row]
    assert {row["set"] for row in ours} == {"demo", "messy", "freshdev"} and all(
        ("text" in row) == (row["set"] in ("demo", "messy", "freshdev")) for row in rows)
    assert all(pair_id(row["text"], f"https://schema.org/{row['property']}") == row["pair"] for row in ours)
    # A head's fires are counted by the set their workbook is of: a head fitted on one public set's tables is read
    # on the others too. A fire nobody judged is counted apart, never as right or wrong.
    a, b = "https://schema.org/postalCode", "https://schema.org/height"
    texts = [{"set": "wtq", "text": "t0"}, {"set": "freshdev", "text": "t1"}, {"set": "freshdev", "text": "t2"}]
    fires = {(0, a): {"head": [None]}, (1, a): {"head": [None]}, (2, b): {"head": [None]}, (1, b): {"other": [None]}}
    judged = {pair_id("t0", a): "right", pair_id("t1", a): "wrong", pair_id("t1", b): "right"}
    family = score(fires, texts, judged, {"head": [{"seed": None}]})["families"]["head"]
    assert (family["right"], family["wrong"], family["unjudged"], family["precision"]) == ([1, 1], [1, 1], [1, 1], [0.5, 0.5])
    assert family["by_set"] == {"freshdev": {"right": [0, 0], "wrong": [1, 1]}, "wtq": {"right": [1, 1], "wrong": [0, 0]}}, family["by_set"]
    print(f"  PASS  {len(rows)} real-workbook fires judged twice: {dict(Counter(verdicts.values()))}; fires are counted by set")


def test_an_unknown_label_is_no_part_of_the_fit_or_of_a_score():
    # An ordinary sheet is judged only where a head fired on it. A label nobody established must teach nothing and
    # count as nothing: neither as a column the head should have read nor as one it should not.
    try:
        import torch
    except ImportError:
        print("  SKIP  an unknown label is no part of the fit or of a score (torch is not installed)")
        return
    from training.schema_org.evaluate import compare
    from training.schema_org.train_property_head import calibrate_properties, fit_head

    rng = np.random.default_rng(0)
    vectors = rng.normal(size=(240, 8)).astype(np.float32)
    labels = (vectors[:, :2] + 0.3 * rng.normal(size=(240, 2)) > 0).astype(np.float32)
    split = {"train": np.arange(0, 160), "validation": np.arange(160, 200), "test": np.arange(200, 240)}
    a, b = "https://schema.org/postalCode", "https://schema.org/codeValue"
    known = np.ones(labels.shape, dtype=bool)
    known[::3, 0] = False                              # a third of the first property's labels, on every split
    fit = lambda y, mask: fit_head(vectors, y, split, (a, b), device=torch.device("cpu"), weights=mask.astype(np.float64))  # noqa: E731
    said_no, said_yes = labels.copy(), labels.copy()
    said_no[::3, 0], said_yes[::3, 0] = 0.0, 1.0       # whatever stands where nothing is known
    first, probabilities, _record = fit(said_no, known)
    again = fit(said_yes, known)[0]
    assert all(torch.equal(first[key], again[key]) for key in first), "a label marked unknown moved the head"
    whole = fit(labels, np.ones(labels.shape, dtype=bool))[0]
    plain = fit_head(vectors, labels, split, (a, b), device=torch.device("cpu"))[0]
    assert all(torch.equal(whole[key], plain[key]) for key in whole), "a corpus with nothing unknown lost its head"
    assert not torch.equal(first["weight"], whole["weight"]), "the mask changed nothing: the unknown labels were fitted"
    # An ordinary table's labels weigh more than a publisher's, and an unknown one still weighs nothing.
    from training.schema_org.train_property_head import ORDINARY_TABLE_WEIGHT, label_weights

    ordinary_rows = np.zeros(240, dtype=bool)
    ordinary_rows[:40] = True
    weighed = label_weights(known, ordinary_rows)
    assert ORDINARY_TABLE_WEIGHT > 1 and weighed[1, 0] == ORDINARY_TABLE_WEIGHT and weighed[41, 0] == 1.0 and weighed[0, 0] == 0.0
    heavier = fit_head(vectors, labels, split, (a, b), device=torch.device("cpu"), weights=weighed)[0]
    assert not torch.equal(heavier["weight"], first["weight"]), "the ordinary tables' weight changed nothing"

    # Calibration: a validation instance scored at the top whose label is unknown is no false positive.
    scores = np.zeros((240, 2), dtype=np.float32)
    truth = np.zeros((240, 2), dtype=np.float32)
    held = split["validation"]
    truth[held[:20], 0], scores[held[:20], 0] = 1.0, 0.9
    scores[held[20], 0] = 0.99                          # fires hardest, labelled 0
    support = {name: {a: 30, b: 30} for name in split}
    index = {a: 0, b: 1}
    _thresholds, strict, _qualified = calibrate_properties(scores, truth, split, index, support, {})
    assert strict[a]["validation"]["fp"] == 1 and strict[a]["validation"]["precision"] < 1.0
    unknown = np.ones((240, 2), dtype=bool)
    unknown[held[20], 0] = False
    _thresholds, lenient, qualified = calibrate_properties(scores, truth, split, index, support, {}, unknown)
    assert lenient[a]["validation"] == {**lenient[a]["validation"], "fp": 0, "tp": 20, "precision": 1.0} and a in qualified

    # A score: the same fire is counted against a head only where the label is known.
    head = {"folder": "fit", "corpus": "c", "seed": None, "weights": "w", "properties": (a, b),
            "weight": np.eye(2, dtype=np.float32), "bias": np.zeros(2, dtype=np.float32),
            "thresholds": {a: 0.5, b: 0.5}, "qualified": frozenset((a, b))}
    read = np.array([[1, -1], [1, -1], [-1, 1]], dtype=np.float32)
    items = [{"instance_id": "src.rel:0", "source": "src", "text": "t0", "properties": [a]},
             {"instance_id": "ordinary_sheets.wtq:t#1", "source": "ordinary_sheets", "text": "t1", "properties": [], "unknown": [a]},
             {"instance_id": "ordinary_sheets.wtq:t#2", "source": "ordinary_sheets", "text": "t2", "properties": []}]
    report = compare(items, read, {"head": [head]})
    assert report["views"]["all"]["families"]["head"]["micro"] == {"recall": [1.0, 1.0], "precision": [0.5, 0.5]}, (
        report["views"]["all"]["families"]["head"]["micro"])            # codeValue's fire on t2 is wrong; postalCode's on t1 is unknown
    assert report["views"]["publishers"]["instances"] == 1 and report["views"]["ordinary_sheets"]["instances"] == 2
    print("  PASS  a label nobody established moves neither the head, nor a threshold, nor a score")


def test_a_threshold_holds_its_precision_on_ordinary_tables_too():
    # Nine validation instances in ten are a publisher's rows. A threshold certified on the whole let a property keep
    # its floor while most of what it fired on a person's sheet was wrong.
    from training.schema_org.train_property_head import (
        MIN_PROPERTY_PRECISION,
        _precision_threshold,
        calibrate_properties,
        shown_under,
    )

    a = "https://schema.org/numberOfEmployees"
    scores = np.zeros((300, 1), dtype=np.float32)
    labels = np.zeros((300, 1), dtype=np.float32)
    ordinary = np.zeros(300, dtype=bool)
    split = {"train": np.arange(0, 100), "validation": np.arange(100, 300), "test": np.arange(0, 0)}
    held = split["validation"]
    labels[held[:60], 0] = 1.0                                   # a publisher's column of head counts
    scores[held[:60], 0] = np.linspace(0.60, 0.95, 60)
    ordinary[held[150:]] = True                                  # fifty ordinary tables, none of them head counts
    scores[held[150:152], 0] = (0.62, 0.64)                      # two columns of plain counts read as head counts
    one = _precision_threshold(scores[held, 0], labels[held, 0], MIN_PROPERTY_PRECISION)
    assert one[1] and one[0] < 0.61, f"on the whole, 60 right and 2 wrong hold the floor at {one[0]:.2f}"
    two = _precision_threshold(scores[held, 0], labels[held, 0], MIN_PROPERTY_PRECISION, apart=ordinary[held])
    assert two[1] and 0.62 < two[0] < 0.64, (
        f"the threshold stands at {two[0]:.2f}: two wrong fires of two on ordinary tables show the floor broken, one does not")
    support = {name: {a: 60} for name in split}
    thresholds, metrics, qualified = calibrate_properties(scores, labels, split, {a: 0}, support, {}, None, ordinary)
    assert thresholds[a] == two[0] and metrics[a]["ordinary_tables"]["validation"]["fp"] == 1
    assert 0.6 <= metrics[a]["validation"]["recall"] < 1.0 and a in qualified
    # A property the ordinary tables do hold is read on them: its right fires there carry the floor.
    labels[held[150:152], 0] = 1.0
    again = _precision_threshold(scores[held, 0], labels[held, 0], MIN_PROPERTY_PRECISION, apart=ordinary[held])
    assert again[0] < 0.61, again
    # The ordinary tables are few. One wrong fire among seven right ones shows nothing of a floor of .95, and with
    # every training table in the corpus duration stopped qualifying on exactly that; two wrong among two do.
    assert not shown_under(1, 8, 0.95) and not shown_under(0, 3, 0.95) and not shown_under(1, 1, 0.95)
    assert shown_under(2, 2, 0.95) and shown_under(3, 10, 0.95) and shown_under(2, 5, 0.95)
    labels[held[150:152], 0] = 0.0
    labels[held[152:159], 0], scores[held[152:159], 0] = 1.0, 0.9          # seven ordinary columns of head counts
    scores[held[151], 0] = 0.0                                              # and one wrong fire, at .62
    lenient = _precision_threshold(scores[held, 0], labels[held, 0], MIN_PROPERTY_PRECISION, apart=ordinary[held])
    assert lenient[0] < 0.61, f"one wrong fire among eight on ordinary tables raised the threshold to {lenient[0]:.2f}"
    labels[held[152:159], 0], scores[held[152:159], 0] = 0.0, 0.0
    labels[held[150:152], 0] = 1.0
    # With no ordinary table among them the threshold is the one it always was.
    plain = _precision_threshold(scores[held, 0], labels[held, 0], MIN_PROPERTY_PRECISION)
    assert _precision_threshold(scores[held, 0], labels[held, 0], MIN_PROPERTY_PRECISION, apart=np.zeros(200, dtype=bool)) == plain
    print("  PASS  a property's threshold holds its precision on the ordinary tables among its validation instances")


def test_an_ordinary_sheet_is_labelled_where_it_was_judged():
    # Every publisher row is a relation whose columns a mapping names; a head fitted on those alone has never read a
    # column that is no Schema.org property, and fired wrong four times in five on real workbooks.
    from engine.schema_org import load_contract, schema_uri
    from training.schema_org.instances import SemanticInstance, deterministic_split, group_id
    from training.schema_org.source_adapters import generic_evidence

    contract = load_contract()
    generic = generic_evidence(contract)
    uri = schema_uri
    one = SemanticInstance.create(
        source="ordinary_sheets", release_id="r", relation="ordinary_sheets.column", instance_id="ordinary_sheets.wtq:csv/1.csv#abc",
        text="table year | columns: year", classes=(), properties=(), unknown=("dissolutionDate",), mapping_version="v")
    one.validate(contract)
    assert not one.states_classes and one.record()["unknown"] == (uri("dissolutionDate"),)
    assert SemanticInstance.from_record(json.loads(json.dumps(one.record()))) == one
    plain = SemanticInstance.create(source="s", release_id="r", relation="s.r", instance_id="s.r:1", text="t", classes=(),
                                    properties=("name",), mapping_version="v")
    assert plain.states_classes and "unknown" not in plain.record(), "an instance with nothing unknown is written as it always was"
    for wrong in ({"properties": ("postalCode",), "unknown": ("postalCode",)},        # held and unknown at once
                  {"classes": ("Place",), "properties": (), "unknown": ("postalCode",)},     # no source identity, yet a class
                  {"properties": (), "unknown": ()}):                                   # says nothing at all
        fields = {"source": "s", "release_id": "r", "relation": "s.r", "instance_id": "s.r:1", "text": "t",
                  "classes": (), "mapping_version": "v", **wrong}
        try:
            SemanticInstance.create(**fields).validate(contract)
        except ValueError:
            continue
        raise AssertionError(f"an instance that contradicts itself was accepted: {wrong}")

    try:
        from training.schema_org.corpus import ORDINARY_SHEETS, _ordinary_lines, ordinary_sheet_instances
        from training.schema_org.real_sheets import table_texts
    except ImportError as missing:
        print(f"  SKIP  an ordinary sheet is labelled where it was judged (the corpus's dependencies are not installed: {missing.name})")
        return
    import hashlib

    # The last value ends in a space, as a summary cut at its length does: the instance holds the text without it.
    table = {"name": "table", "columns": ["Year", "Team"], "rows": [[str(1990 + n), team] for n, team in enumerate(
        ("Ajax", "Feyenoord", "PSV", "Twente", "Utrecht", "Vitesse "))]}
    texts = {column: text for column, _kind, text in table_texts(table)}
    assert set(texts) == {"*", "Team"}, f"what the head reads on a table changed: {sorted(texts)}"
    digest = lambda text: hashlib.sha256(text.encode("utf-8")).hexdigest()  # noqa: E731
    with tempfile.TemporaryDirectory() as folder:
        fixture = Path(folder) / "ordinary.jsonl"
        lines = [{"set": "wtq-train", "book": "csv/1.csv", "table": "table", "column": "*", "kind": "table",
                  "text_sha256": digest(texts["*"]), "right": [], "wrong": ["dissolutionDate"], "aside": ["foundingDate"]},
                 {"set": "wtq-train", "book": "csv/1.csv", "table": "table", "column": "Team", "kind": "column",
                  "text_sha256": digest(texts["Team"]), "right": ["sportsTeam"], "wrong": [], "aside": []}]
        fixture.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8", newline="\n")
        made = {item.relation: item for item in ordinary_sheet_instances(
            contract, fixture=fixture, tables={"wtq-train": [("csv/1.csv", [table])]})}
        whole, column = made["ordinary_sheets.table"], made["ordinary_sheets.column"]
        assert whole.properties == () and set(whole.unknown) == generic | {uri("foundingDate")}
        assert uri("dissolutionDate") not in whole.unknown, "a property both judges call wrong is known: it is not held"
        assert column.properties == (uri("sportsTeam"),) and set(column.unknown) == generic
        assert whole.text == texts["*"].strip() and whole.classes == () and not whole.states_classes
        assert group_id(whole.instance_id) == group_id(column.instance_id) == "ordinary_sheets.wtq:csv/1.csv", (
            "a table's texts are not one split group")
        assert whole.split == column.split == deterministic_split(whole.instance_id)
        # The judges read a text. A table that no longer reads as that text has no label.
        moved = {**table, "rows": table["rows"][:4]}
        try:
            list(ordinary_sheet_instances(contract, fixture=fixture, tables={"wtq-train": [("csv/1.csv", [moved])]}))
        except ValueError as said:
            assert "2 of 2 judged texts" in str(said), said
        else:
            raise AssertionError("a judged label was carried over to a text the judges never read")

    held = _ordinary_lines(ORDINARY_SHEETS)
    names = {prop.name for prop in contract.properties.values()}
    generic_names = {contract.properties[item].name for item in generic}
    from training.schema_org.real_sheets import TRAINING

    assert len({line["text_sha256"] for line in held}) == len(held) == 6571
    assert {name: sum(1 for line in held if line["set"] == name) for name in TRAINING} == {
        "wtq-train": 4782, "bird-train": 1428, "databench-train": 361}
    assert len({(line["set"], line["book"], line["table"]) for line in held}) == 1892
    assert all("text" not in line for line in held), "the fixture names a text by its hash; the dataset holds the text"
    for line in held:
        said = [*line["right"], *line["wrong"], *line["aside"]]
        assert len(set(said)) == len(said) and set(said) <= names - generic_names, (line["book"], line["column"], said)
    assert {key: sum(len(line[key]) for line in held) for key in ("right", "wrong", "aside")} == {
        "right": 1517, "wrong": 2507, "aside": 584}
    print("  PASS  an ordinary table's text holds what both judges call right, leaves unknown what they set aside, "
          f"and loses its label when it is no longer that text ({len(held)} texts of 1,892 tables of three training sets)")


def test_a_database_table_is_read_as_an_uploaded_sheet():
    # BIRD's training tables are read as a sheet someone uploads: a CSV of the header and the first rows. A cell
    # holding a carriage return stopped the corpus build under Python 3.11, whose CSV writer does not quote it.
    import os
    import sqlite3

    try:
        from training.schema_org.real_sheets import TRAINING_ROWS, bird_training_databases, table_texts
        import regress.run_dev_decisions  # noqa: F401  what the loader imports when it is called
    except ImportError as missing:
        print(f"  SKIP  a database table is read as an uploaded sheet (the evaluation's dependencies are not installed: {missing.name})")
        return
    held = os.environ.get("PREREASONER_DATASETS")
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder) / "bird" / "extracted" / "train" / "train_databases" / "shop"
        home.mkdir(parents=True)
        connection = sqlite3.connect(home / "shop.sqlite")
        connection.execute('CREATE TABLE "order notes" (city TEXT, note TEXT)')
        connection.executemany('INSERT INTO "order notes" VALUES (?, ?)', [
            ("Lyon", "left at the door\r\nring twice"), ("Paris", "call first\rthen deliver"), ("Nice", "none"), ("Lille", "fragile")])
        connection.execute("CREATE TABLE tiny (a TEXT)")
        connection.execute("INSERT INTO tiny VALUES ('one row')")
        connection.commit()
        connection.close()
        os.environ["PREREASONER_DATASETS"] = folder
        try:
            found = list(bird_training_databases())
            assert list(bird_training_databases(books={"elsewhere"})) == []
        finally:
            if held is None:
                del os.environ["PREREASONER_DATASETS"]
            else:
                os.environ["PREREASONER_DATASETS"] = held
    assert [book for book, _request in found] == ["shop"] and TRAINING_ROWS >= 100
    (table,) = found[0][1]                                   # the table of one row is no sheet anyone asks about
    assert table["columns"] == ["city", "note"] and len(table["rows"]) == 4, table["columns"]
    assert table["rows"][0][1] == "left at the door\nring twice" and "\r" not in "".join(map(str, sum(table["rows"], [])))
    assert any(column == "city" for column, _kind, _text in table_texts(table))
    print("  PASS  a database table is read as an uploaded sheet, a carriage return in a cell and all")


def test_a_dataset_is_read_as_an_uploaded_sheet():
    # DataBench's training datasets are tables to fit on: the first rows of each, as a client would upload them, read
    # without the rest of a dataset of a million rows.
    import os

    try:
        import pandas as pd
        import pyarrow  # noqa: F401
        import regress.run_dev_decisions  # noqa: F401  what the loader imports when it is called
        from regress import eval_sets
        from training.schema_org.real_sheets import TRAINING, TRAINING_ROWS, databench_training_tables, table_texts
    except ImportError as missing:
        print(f"  SKIP  a dataset is read as an uploaded sheet (the evaluation's dependencies are not installed: {missing.name})")
        return
    held = os.environ.get("PREREASONER_DATASETS")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder) / eval_sets.SOURCES["databench"]["folder"] / "data"
        for n in eval_sets.DATABENCH_SPLITS["train"]:
            (root / f"{n:03d}_Shop_Orders").mkdir(parents=True)
        cities = ["Lyon", "Paris", "Nice", "Lille"]
        pd.DataFrame({"city": [cities[at % 4] for at in range(TRAINING_ROWS + 40)],
                      "note": ["call first\rthen deliver" if at == 1 else f"order {at}" for at in range(TRAINING_ROWS + 40)],
                      "amount": [float(at) for at in range(TRAINING_ROWS + 40)]}
                     ).to_parquet(root / "007_Shop_Orders" / "all.parquet", row_group_size=200)
        os.environ["PREREASONER_DATASETS"] = folder
        try:
            found = list(databench_training_tables(books={"007_Shop_Orders"}))
        finally:
            if held is None:
                del os.environ["PREREASONER_DATASETS"]
            else:
                os.environ["PREREASONER_DATASETS"] = held
    assert "databench-train" in TRAINING and [book for book, _request in found] == ["007_Shop_Orders"]
    (table,) = found[0][1]
    assert table["columns"] == ["city", "note", "amount"] and len(table["rows"]) == TRAINING_ROWS, (table["columns"], len(table["rows"]))
    assert table["rows"][1][1] == "call first\nthen deliver" and str(table["rows"][2][2]) in ("2", "2.0"), table["rows"][1:3]
    assert any(column == "city" for column, _kind, _text in table_texts(table))
    print("  PASS  a dataset is read as an uploaded sheet: its first rows, of however many row groups")


TESTS = [
    test_a_database_table_is_read_as_an_uploaded_sheet,
    test_a_dataset_is_read_as_an_uploaded_sheet,
    test_a_source_is_drawn_alike_from_every_stratum,
    test_a_stratum_in_ten_is_held_out_whole,
    test_two_heads_are_compared_on_the_properties_both_qualify_and_by_their_ranges,
    test_the_head_is_solved_not_searched,
    test_an_unknown_label_is_no_part_of_the_fit_or_of_a_score,
    test_a_threshold_holds_its_precision_on_ordinary_tables_too,
    test_an_ordinary_sheet_is_labelled_where_it_was_judged,
    test_real_workbook_judgements_are_whole,
    test_a_publishers_mark_for_no_value_is_not_taught_as_a_value,
    test_a_facet_claims_only_the_classes_it_shows_a_property_of,
    test_legacy_basis_is_the_documented_size,
    test_trained_basis_covers_the_legacy_one,
    test_entity_properties_are_trained_not_starved,
    test_entity_properties_clear_the_support_floor,
    test_targeted_wikidata_dimensions_clear_calibration_floor,
    test_class_evidence_excludes_every_universal_property,
    test_excluded_dims_stay_excluded,
    test_corpus_carries_column_level_instances,
    test_split_is_drawn_per_derivation_group,
    test_artifacts_agree_on_corpus_identity,
    test_runtime_bundle_is_fully_fetchable_and_pinned,
    test_encoder_identity_is_the_adapter_model_files,
    test_promoted_head_is_paired_with_the_promoted_adapter,
    test_schema_embedding_cache_is_bound_to_its_encoder,
    test_source_entity_cannot_span_semantic_splits,
]

if __name__ == "__main__":
    print("=== schema.org named-dimension coverage ratchet ===")
    failed = 0
    for t in TESTS:
        try:
            t()
        except Exception as exc:                                     # noqa: BLE001
            failed += 1
            print(f"  FAIL  {t.__name__}: {type(exc).__name__}: {exc}")
    print(f"test_schema_coverage: {len(TESTS) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
