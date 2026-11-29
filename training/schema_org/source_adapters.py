"""Read active source releases and emit canonical Schema.org semantic instances.

Facts remain in publisher-owned PostgreSQL schemas.  This module is a read-only semantic
projection for training: it never creates a schema, changes a release, or copies mutable
facts into serving artifacts.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path

from engine.model_revisions import QWEN_MODEL_ID, QWEN_REVISION
from engine.schema_model import MAX_SAMPLE_VALUES, sample_values
from engine.schema_org import SchemaContract, schema_uri
from training.schema_org.instances import (
    STRATUM_SEP,
    SemanticInstance,
    deterministic_split,
    held_out,
    stratum_id,
)
from training.schema_org.source_catalog import (
    SOURCE_MAPPINGS,
    WIKIDATA_MAPPINGS,
    SourceMapping,
    mapping_version,
)

GROUP_SIZE = 8
VARIANT_EVERY = 4                   # 1 in N groups ALSO emits a presentation variant (canonical rows unchanged)
WITHOUT_EVERY = 4                   # 1 in N groups ALSO emits itself with one mapped column left out


def _active_release(cur, source: str) -> dict | None:
    cur.execute(
        "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
        "WHERE table_schema=%s AND table_name='release')", (source,),
    )
    if not cur.fetchone()[0]:
        return None
    cur.execute(
        f'SELECT release_id, source_version, source_url, content_sha256, license_name, license_url '
        f'FROM "{source}".release WHERE status=%s',
        ("active",),
    )
    row = cur.fetchone()
    if row is None:
        return None
    keys = ("release_id", "source_version", "source_url", "content_sha256",
            "license_name", "license_url")
    record = dict(zip(keys, row))
    missing = [key for key, value in record.items() if not str(value or "").strip()]
    if missing:
        raise ValueError(f"active source {source!r} lacks release provenance: {missing}")
    if not re.fullmatch(r"[0-9a-f]{64}", str(record["content_sha256"])):
        raise ValueError(f"active source {source!r} has invalid content_sha256")
    return record


def _column_names(mapping: SourceMapping) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        mapping.id_columns + tuple(name for name, _ in mapping.columns) + mapping.text_columns
    ))


# What each relation's draw read and left out, for the manifest: a cap without its denominator reads as the whole.
DRAWN: dict[str, dict] = {}


def draw_record() -> dict:
    return dict(sorted(DRAWN.items()))


def _stratum_sql(mapping: SourceMapping) -> str:
    """The SQL of a row's stratum: the declared column's text, or its leading characters with its length (ICD's
    chapter letter and the depth of the code: 'S.7'). One stratum, '', where the mapping declares none."""
    if not mapping.stratum:
        return "''"
    column, leading = mapping.stratum
    value = f"COALESCE(CAST(\"{column}\" AS TEXT), '')"
    return value if not leading else f"substr({value}, 1, {int(leading)}) || '.' || length({value})"


def _quota(sizes: list[int], wanted: int) -> int:
    """The most runs one stratum gives so that all of them together give at most ``wanted``: a small stratum gives
    what it has, and the rest share what that leaves."""
    runs = [-(-size // GROUP_SIZE) for size in sizes]
    low, high = 1, max(runs, default=1)
    while low < high:
        middle = (low + high + 1) // 2
        if sum(min(have, middle) for have in runs) <= wanted:
            low = middle
        else:
            high = middle - 1
    return low


def _token(value) -> str:
    """A value as it may stand in a split group id, where ':' and '#' are separators."""
    return re.sub(r"[^A-Za-z0-9._+=/-]", "_", str(value)) or "_"


def _run_id(mapping: SourceMapping, stratum: str, rows: list[dict]) -> str:
    """The id of a run of rows, which is its SPLIT KEY and must be globally unique, so it carries the source. A
    run of a relation that falls into strata names its stratum between separators (instances.stratum_id)."""
    first, last = ("/".join(str(row[c]) for c in mapping.id_columns) for row in (rows[0], rows[-1]))
    head = f"{mapping.source}.{mapping.relation}"
    if not mapping.stratum:
        return f"{head}:{first}..{last}"
    return f"{head}{STRATUM_SEP}{_token(stratum).replace('/', '_')}{STRATUM_SEP}{_token(first)}..{_token(last)}"


def _drawn_runs(cur, mapping: SourceMapping, release_id: str):
    """(run id, rows) as the corpus draws the mapping: runs of GROUP_SIZE consecutive rows in key order, as many
    from each stratum as from any other and spread evenly across it, at most max_rows in all. A relation no larger
    than max_rows is read whole, in order.

    The draw was the head of the key order (ORDER BY key LIMIT max_rows): 999 of 1,000 runs of postal codes from one
    country of 121, eleven locales beginning with "a" of CLDR's 312, the exchange rates of 1999 alone, ICD chapters
    A to F (regress/sets/reviews/2026-11-28/training_data_review.json). An even stride across the key order mends
    the range and copies the file's row counts: five countries held 45% of the postal runs, 37 of 64 fewer than
    five, and ICD's seven-character injury codes went from a tenth of the code cells to four tenths
    (spider/results/RESULTS.md, 2026-11-29)."""
    columns = _column_names(mapping)
    quoted = ",".join(f'"{column}"' for column in columns)
    order = ",".join(f'"{column}"' for column in mapping.id_columns)
    relation = f'"{mapping.source}"."{mapping.relation}"'
    stratum = _stratum_sql(mapping)
    cur.execute(f"SELECT {stratum} AS drawn_stratum, count(*) FROM {relation} WHERE release_id=%s "
                f"GROUP BY 1 ORDER BY 1", (release_id,))
    sizes = [int(row[1]) for row in cur]
    wanted = max(1, mapping.max_rows // GROUP_SIZE)
    kept = min(len(sizes), wanted)                       # more strata than runs to give: one run from every nth
    quota = 1 if kept < len(sizes) else _quota(sizes, wanted)
    record = DRAWN[f"{mapping.source}.{mapping.relation}"] = {
        "rows": sum(sizes), "row_cap": mapping.max_rows, "strata": len(sizes), "strata_drawn": kept,
        "runs_per_stratum": quota, "runs": 0, "rows_drawn": 0, "strata_held_out": 0,
    }
    if not sizes:
        return
    cur.execute(
        f"SELECT {quoted}, drawn_stratum, drawn_at FROM ("
        f"SELECT {quoted}, {stratum} AS drawn_stratum, "
        f"ROW_NUMBER() OVER (PARTITION BY {stratum} ORDER BY {order}) - 1 AS drawn_at, "
        f"COUNT(*) OVER (PARTITION BY {stratum}) AS stratum_rows, "
        f"DENSE_RANK() OVER (ORDER BY {stratum}) - 1 AS stratum_at "
        f"FROM {relation} WHERE release_id=%s) numbered "
        f"WHERE (stratum_at * %s) %% %s < %s "
        f"AND ((drawn_at / {GROUP_SIZE}) * %s) %% ((stratum_rows + {GROUP_SIZE - 1}) / {GROUP_SIZE}) < %s "
        f"ORDER BY stratum_at, drawn_at",
        (release_id, kept, len(sizes), kept, quota, quota),
    )
    run, at = [], None
    for row in list(cur):
        values, stratum_value, position = dict(zip(columns, row)), row[-2], int(row[-1])
        here = (stratum_value, position // GROUP_SIZE)
        if run and here != at:
            yield _run_id(mapping, at[0], run), run
            run = []
        at = here
        run.append(values)
        record["rows_drawn"] += 1
        if position % GROUP_SIZE == 0:
            record["runs"] += 1
    if run:
        yield _run_id(mapping, at[0], run), run


MIN_MIXED_RUNS = GROUP_SIZE // 2    # a block of fewer runs than this is too few to mix


def _mixed(runs: list[tuple[str, list[dict]]]):
    """(id, rows) of slices that take one row from each of GROUP_SIZE runs.

    A run is eight neighbours of a reference file: one country's postal codes, one chapter's codes in order. A
    person's column holds values from across such a file. The runs of a mixed slice share one split, and stand all
    inside or all outside the held-out strata; the slice hangs off the first of them and so draws that split."""
    cells: dict[tuple[str, bool], list] = {}
    for run_id, rows in runs:
        cells.setdefault((deterministic_split(run_id), held_out(run_id)), []).append((run_id, rows))
    for key in sorted(cells):
        ordered = sorted(cells[key], key=lambda run: hashlib.sha256(("mix\0" + run[0]).encode("utf-8")).hexdigest())
        for start in range(0, len(ordered), GROUP_SIZE):
            block = ordered[start:start + GROUP_SIZE]
            if len(block) < MIN_MIXED_RUNS:
                continue
            for turn in range(GROUP_SIZE):
                rows = [run_rows[(turn + place) % len(run_rows)] for place, (_run_id, run_rows) in enumerate(block)]
                yield f"{block[0][0]}#mix={turn}", rows


def _slices(cur, mapping: SourceMapping, release_id: str):
    """(base id, rows) of every slice the corpus draws from the mapping: its runs, then the slices mixed from them."""
    runs = list(_drawn_runs(cur, mapping, release_id))
    record = DRAWN[f"{mapping.source}.{mapping.relation}"]
    record["strata_held_out"] = len({stratum_id(run_id) for run_id, _rows in runs if held_out(run_id)})
    mixed = list(_mixed(runs))
    record["mixed_slices"] = len(mixed)
    yield from runs
    yield from mixed


def _derived(base_id: str, tag: str) -> str:
    """The id of an instance derived from a slice: everything right of the first '#' is invisible to the split."""
    return f"{base_id}{'+' if '#' in base_id else '#'}{tag}"


def _own_values(mapping: SourceMapping, rows: list[dict], column: str):
    """The column's cells that hold a value of their own: a publisher's mark for "none here" (CLDR's three up-arrows
    for a name inherited from the parent locale) is no value, and was taught as a currency's name."""
    return (row.get(column) for row in rows if row.get(column) not in mapping.absent)


def _source_columns(mapping: SourceMapping, rows: list[dict], contract: SchemaContract, *,
                    drop_static: bool, drop_text: bool,
                    without: str | None = None) -> list[tuple[str, list[str], tuple[str, ...]]]:
    """(header, values, property URIs) per column, ready for facet packing; ``without`` names a column left out.

    A `static_text` entry becomes a REAL column carrying the mapping's `static_properties`, so a label can
    never outlive the value that evidences it: previously `static_properties` were attached unconditionally
    while a variant that dropped the static text left e.g. a cdc instance labeled codingSystem/inCodeSet
    with 'ICD-10-CM' appearing nowhere in its text at all."""
    out: list[tuple[str, list[str], tuple[str, ...]]] = []
    if not drop_static:
        static = tuple(sorted({schema_uri(n) for n in mapping.static_properties}
                              & set(contract.properties)))
        for aux, value in mapping.static_text:
            out.append((aux.replace("_", " "), [str(value)], static))
            static = ()                              # attach the static labels once, to their own column
    declared = {column: properties for column, properties in mapping.columns}
    # PRESENTATION columns, deliberately not the SQL projection: _column_names includes id_columns so the
    # query can ORDER BY them, but several are synthetic ingest counters (`source_order`) that no real
    # upload contains. Rendering them teaches a value shape that will never be seen again.
    names = tuple(dict.fromkeys(
        tuple(c for c, _ in mapping.columns) + ((), mapping.text_columns)[not drop_text]
    ))
    for column in names:
        values = sample_values(_own_values(mapping, rows, column))
        if not values or column == without:
            continue
        uris = tuple(sorted({schema_uri(n) for n in declared.get(column, ())}
                            & set(contract.properties)))
        out.append((column.replace("_", " "), values, uris))
    return out


def source_instances(cur, contract: SchemaContract, *, mappings=SOURCE_MAPPINGS):
    """Whole-relation instances, FACETED so every label is evidenced inside the encoder's window.

    A single flat rendering of a wide relation blew past max_len=128 — ec_tedb texts ran a median of 372
    tokens and geonames 248 — so latitude/longitude/country/timezone were labeled on text the encoder never
    reads. That is wrong supervision, not weak: the head can only learn 'this table-name prefix means
    longitude', which then false-fires on the prefix and never fires on a real coordinate column. Facet 0
    keeps the whole-table shape (so the serving shape stays in distribution) and the remaining columns ride
    along in sibling facets that share the group."""
    version = mapping_version(mappings)
    for mapping in mappings:
        active = _active_release(cur, mapping.source)
        if active is None:
            continue
        release_id = active["release_id"]
        # Every instance derived from a slice's rows hangs off its id after a '#' (or a '+' once it holds one).
        for base_id, group in _slices(cur, mapping, release_id):
            bucket = int(hashlib.sha256(("present\0" + base_id).encode("utf-8")).hexdigest()[:8], 16)
            canonical = f"{mapping.source}.{mapping.relation}"
            renderings = [(base_id, canonical, False, False, None)]
            left_out = int(hashlib.sha256(("without\0" + base_id).encode("utf-8")).hexdigest()[:8], 16)
            if left_out % WITHOUT_EVERY == 0 and len(mapping.columns) > 1:
                # THE SAME TABLE WITH ONE MAPPED COLUMN LEFT OUT. Columns only ever parted where the token
                # budget split a facet, so which columns a text showed together followed how long their values
                # were: a postal table showing a country and a code alone was one country's rows, and the head
                # trained across 64 countries fired addressLocality on it without a place name in sight. Leaving
                # a column out by a draw of its own makes its property depend on the column and nothing beside.
                column = mapping.columns[(left_out // WITHOUT_EVERY) % len(mapping.columns)][0]
                renderings.append((_derived(base_id, f"without={column}"), canonical, False, False, column))
            if bucket % VARIANT_EVERY == 0:
                # PRESENTATION VARIANTS of the same rows, with table name and auxiliary columns varied
                # INDEPENDENTLY. Coupling them (canonical+aux vs renamed+no-aux) leaves the combination
                # "renamed table that still carries its aux column" absent from training, and the head then
                # keys the aux column's property on the table name instead of the column: `codingSystem`
                # fired 1.000 on `table cdc.icd10cm code | coding system: ICD-10-CM` and 0.001 on
                # `table diagnosis codes | coding system: ICD-10-CM` — same column, different table name.
                # THREE INDEPENDENT AXES: table name, publisher annotations (static_text), and context
                # columns (text_columns). Varying them together leaves real combinations untrained — a user
                # export of FX rates is renamed, keeps its date column, and carries no "base currency: EUR"
                # annotation, and that exact shape had never been seen. Emit the combinations a real upload
                # actually takes, all sharing the parent group so none can leak.
                bare = mapping.relation.replace("_", " ")
                variant_name = (bare, bare if bare.endswith("s") else bare + "s")[(bucket >> 2) % 2]
                renderings.append((_derived(base_id, "v1"), variant_name, True, True, None))    # renamed, bare columns
                renderings.append((_derived(base_id, "v2"), variant_name, False, False, None))  # renamed, all kept
                renderings.append((_derived(base_id, "v3"), variant_name, True, False, None))   # renamed, context
                                                                                                # kept, annotations dropped
            for instance_id, table_name, drop_static, drop_text, without in renderings:
                packed = _source_columns(mapping, group, contract,
                                         drop_static=drop_static, drop_text=drop_text, without=without)
                for index, facet in enumerate(_facets(table_name, [], packed)):
                    if not facet:
                        continue
                    instance = emit_instance(
                        columns=facet, text=_facet_text(table_name, facet), contract=contract,
                        source=mapping.source, release_id=release_id,
                        relation=f"{mapping.source}.{mapping.relation}",
                        instance_id=instance_id if index == 0 else _derived(instance_id, f"facet={index}"),
                        classes=mapping.classes, mapping_version=version,
                    )
                    if instance is not None:
                        yield instance


def _bridge_properties(path: str | Path, contract: SchemaContract) -> dict[str, frozenset[str]]:
    """Wikidata P-id -> the SET of schema.org properties it maps to, filtered against the ontology contract.

    Set-valued on purpose. The bridge legitimately carries several targets for one P-id (P571 is both
    startDate and dateCreated), and multi-target is already the convention in SOURCE_MAPPINGS
    (holiday_date -> startDate+endDate). A last-wins dict silently destroyed one target per conflicting
    P-id — and worse, let an INVALID target shadow a valid one: P625 -> GeoCoordinates (a schema.org
    class, rejected by the contract) shadowed P625 -> geo, so the most common geo property in the
    snapshot contributed nothing at all. Filtering here means an invalid target can never shadow."""
    import csv
    from collections import defaultdict
    found = defaultdict(set)
    with Path(path).open(encoding="utf-8") as source:
        for row in csv.reader(source):
            if len(row) < 2:
                continue
            uri = schema_uri(row[1])
            if uri in contract.properties:                  # a class or unknown term never enters the map
                found[row[0].rsplit("/", 1)[-1]].add(uri)
    return {pid: frozenset(targets) for pid, targets in found.items()}


_GENERIC_EVIDENCE: dict[str, frozenset[str]] = {}
_SEGMENT_COST: dict[str, int] = {}     # rendered segment -> token count (packing is hot)


def generic_evidence(contract: SchemaContract) -> frozenset[str]:
    """Properties that cannot ESTABLISH any class, DERIVED from the ontology rather than hand-listed.

    A property whose only declared domain is Thing applies to every entity in the vocabulary, so a facet
    showing nothing else is not evidence of a class: labeling it with the entity's class creates a positive
    the model cannot recall, and teaches the signature builder that universal properties are distinctive.
    Both happened — WebSite's learned signature was literally description(0.86) + name(0.85), and Place
    recall fell to 0.02 because 41% of its positives were name-and-description-only facets.

    This was a hand-picked set of six, and the omission it invited duly appeared: `identifier` is also
    domain-Thing, so 2,785 facets asserted PropertyValueSpecification / GeoCoordinates / Place / Country on
    an opaque id column alone — the very pathology the set exists to prevent. Asking the ontology yields
    those six plus identifier, additionalType, disambiguatingDescription, owner, potentialAction, sameAs and
    subjectOf, and stays correct when the vocabulary changes."""
    # emit_instance calls this once per candidate instance (~50k per build) and the scan is over 1,521
    # properties, so memoize on the contract identity (SchemaContract itself is unhashable).
    cached = _GENERIC_EVIDENCE.get(contract.contract_sha256)
    if cached is None:
        cached = _GENERIC_EVIDENCE[contract.contract_sha256] = frozenset(
            uri for uri in contract.property_order
            if tuple(contract.properties[uri].domains) == (schema_uri("Thing"),)
        )
    return cached

PER_PROPERTY_ENTITIES = 100     # per (pool, P-id); the deterministic split can put fewer than 10 in validation
# Preserve the established named-property basis with measured source support. These are semantic targets,
# not P-ids, so a reviewed bridge update cannot accidentally remove the extra sampling budget. At 250
# source entities the expected validation support is 25 groups, leaving useful margin above the 10-group
# calibration floor without widening every Wikidata scan.
WIKIDATA_PROPERTY_ENTITY_OVERRIDES = {
    schema_uri("author"): 250,
    schema_uri("isBasedOn"): 250,
    schema_uri("owns"): 250,
    schema_uri("parentTaxon"): 250,
    schema_uri("producer"): 250,
}
BASELINE_ENTITIES = 100         # per pool, qid-ordered: guarantees class-shape coverage independent of props
MAX_VALUES_PER_PROPERTY = 3
MAX_FACETS = 3
ENCODER_BUDGET_TOKENS = 112     # headroom under the encoder's max_len=128 (training AND serving)

_QID = re.compile(r"^Q\d+$")
_WD_TIME = re.compile(r"^([+-])(\d{4,})-(\d\d)-(\d\d)T")
_WD_QUANTITY = re.compile(r"^[+-]\d+(\.\d+)?$")


def wikidata_property_entity_limit(pid: str, bridge: dict[str, frozenset[str]]) -> int:
    """Return the audited entity cap for one Wikidata property mapping."""
    return max(
        (WIKIDATA_PROPERTY_ENTITY_OVERRIDES.get(uri, PER_PROPERTY_ENTITIES)
         for uri in bridge.get(pid, ())),
        default=PER_PROPERTY_ENTITIES,
    )


def _domain_ok(targets, classes, contract: SchemaContract) -> tuple[str, ...]:
    """Keep only bridge targets whose schema.org DOMAIN admits at least one of the instance's classes.

    Making the bridge set-valued stopped one target silently shadowing another, but it also means a P-id
    with two mappings now emits BOTH — and some are domain-wrong. P276 maps to `location` and to
    `itemLocation` (domain ArchiveComponent); emitting the latter on a Hospital or Restaurant is simply a
    false label, and because the two always co-occur no calibration can separate them, so the wrong one
    inherits the right one's precision. The ontology already knows which is admissible, so ask it.
    Class-free instances have nothing to check against and keep every target."""
    if not classes:
        return tuple(sorted(targets))
    admissible = set()
    for class_name in classes:
        # normalise HERE. Callers hold bare names in some paths and URIs in others, and a raw
        # `contract.classes[bare_name]` miss combined with the permissive fallback below turned this whole
        # filter into a silent no-op: it returned every target unfiltered, emitted `itemLocation` (domain
        # ArchiveComponent) on 1,091 Hospital/Place instances, and inflated the trained basis by 20
        # dimensions that had no admissible class. A lookup miss must never be indistinguishable from
        # "nothing to filter".
        item = contract.classes.get(schema_uri(class_name))
        if item is None:
            raise ValueError(f"unknown class in domain filter: {class_name!r}")
        admissible.update(item.compatible_properties)
    if not admissible:                      # class genuinely declares no compatible properties
        return tuple(sorted(targets))
    kept = tuple(sorted(target for target in targets if target in admissible))
    DROPPED["label_domain_inadmissible"] += len(set(targets)) - len(kept)
    return kept


def _label_map(cur) -> dict[str, str]:
    """qid -> human label, unioned across the snapshot's label-bearing tables. Used to render QID-valued
    properties as readable text; a value that cannot be resolved is DROPPED rather than shown as 'Q1234',
    because teaching an opaque identifier is memorising junk."""
    cur.execute(
        "SELECT qid,label FROM capped.entity WHERE label IS NOT NULL "
        "UNION SELECT qid,label FROM capped.type WHERE label IS NOT NULL"
    )
    labels = {qid: label for qid, label in cur.fetchall()}
    cur.execute("SELECT to_regclass('wikidata.entity_label')")
    if cur.fetchone()[0] is None:
        return labels
    cur.execute(
        "SELECT l.qid,l.label FROM wikidata.entity_label l "
        "JOIN wikidata.release r ON r.release_id=l.release_id "
        "WHERE r.status='active' AND l.language='en' ORDER BY l.qid"
    )
    for qid, label in cur.fetchall():
        labels.setdefault(qid, label)
    return labels


def active_wikidata_label_release(cur) -> dict | None:
    """Return the immutable active label release used to render QID-valued evidence."""
    cur.execute("SELECT to_regclass('wikidata.release')")
    if cur.fetchone()[0] is None:
        return None
    cur.execute(
        "SELECT release_id,source_version,source_url,content_sha256,completeness,"
        "import_scope,license_name,license_url,table_counts "
        "FROM wikidata.release WHERE status='active'"
    )
    row = cur.fetchone()
    if row is None:
        return None
    keys = (
        "release_id", "source_version", "source_url", "content_sha256", "completeness",
        "import_scope", "license_name", "license_url", "table_counts",
    )
    return dict(zip(keys, row, strict=True))


def _property_headers(cur) -> dict[str, str]:
    """P-id -> the publisher's own property name ('P105' -> 'taxon rank'). Deriving the header from the
    schema.org target instead would be circular supervision: the head could read the answer off the header."""
    cur.execute("SELECT DISTINCT property_id, property_name FROM capped.type_property "
                "WHERE property_name IS NOT NULL")
    return {pid: name for pid, name in cur.fetchall()}


def _render_values(raw, labels: dict[str, str]) -> list[str]:
    """Render a Wikidata property value list into readable strings a real upload could plausibly contain.

    Wikidata's storage syntax is not a value shape any user uploads, and teaching it wastes capacity on
    tokens the model will never see again: reduced-precision timestamps are stored as +1949-00-00T00:00:00Z
    (month and day literally 00, which no date parser accepts), and quantities carry an explicit sign
    (+2, +692300). Render the meaning, drop what cannot be rendered honestly."""
    out = []
    for value in (raw or ())[:8]:
        if not isinstance(value, str) or not value.strip():
            continue
        text = value.strip()
        if _QID.fullmatch(text):
            resolved = labels.get(text)
            if not resolved:
                DROPPED["value_unresolvable_qid"] += 1
                continue                                   # unresolvable QID -> drop, never teach the id
            text = resolved
        else:
            stamp = _WD_TIME.match(text)
            if stamp:
                sign, year, month, day = stamp.group(1), stamp.group(2), stamp.group(3), stamp.group(4)
                if len(year) > 4 or sign == "-":
                    DROPPED["value_out_of_range_date"] += 1
                    continue           # geological precision, or BCE (no upload carries a negative year,
                                       # and dropping the sign would render 900 BCE as 0900 CE)
                text = (f"{year}-{month}-{day}" if month != "00" and day != "00"
                        else f"{year}-{month}" if month != "00" else year)
            elif _WD_QUANTITY.fullmatch(text):
                text = text.lstrip("+")                    # '+692300' -> '692300'
        text = text.replace("\n", " ").strip()[:160]
        if text and text not in out:
            out.append(text)
        if len(out) == MAX_VALUES_PER_PROPERTY:
            break
    return out


_TOKENIZER: list = []                  # [tokenizer] once loaded

# Every bounded sweep in this module discards data. CLAUDE.md requires that a bound LOG what it dropped —
# silent truncation reads as "covered everything" when it did not. These counters are read by
# corpus.build() into the manifest so each cap has a denominator.
DROPPED: Counter = Counter()


def reset_drop_counts() -> None:
    DROPPED.clear()


def drop_counts() -> dict:
    return dict(sorted(DROPPED.items()))


def _visible(text: str) -> str:
    """The prefix of `text` the encoder actually reads.

    Truncation is by TOKENS (max_len=128 in both training and serving), and the char/token ratio swings
    with content — numeric-heavy rows run ~1.65 — so a character budget is only a proxy. Use the real
    tokenizer when it is available and fall back to the proxy offline."""
    if not _TOKENIZER:
        try:
            from transformers import AutoTokenizer
            _TOKENIZER.append(
                AutoTokenizer.from_pretrained(QWEN_MODEL_ID, revision=QWEN_REVISION)
            )
        except Exception as exc:                                # a corpus is a training artifact, never a
            raise RuntimeError(                                 # serving path: silently switching to a
                "the evidence gate needs the real tokenizer (Qwen/Qwen2.5-0.5B) — a character proxy "
                "produces a DIFFERENT corpus on a machine without it, so builds stop being reproducible"
            ) from exc
    tokenizer = _TOKENIZER[0]
    return tokenizer.decode(tokenizer(text, truncation=True, max_length=ENCODER_BUDGET_TOKENS)["input_ids"])


def classes_shown(classes, properties, contract: SchemaContract) -> tuple[str, ...]:
    """The classes a facet may claim: those it shows a property of their own for, as the ontology admits properties to
    classes, beyond the generic properties every entity has.

    A relation carries every class of its mapping onto every facet. The facet of a postal-code table showing longitude
    alone claimed PostalAddress beside GeoCoordinates: 1,338 of the 2,773 PostalAddress positives of the corpus drawn
    across each source showed coordinates and nothing of an address, the very evidence a place's facet shows without
    that class, and the class fell to .58 validation recall. It had looked decodable only while every postal row was
    one country's."""
    specific = set(properties) - generic_evidence(contract)
    return tuple(name for name in classes if specific & set(contract.classes[schema_uri(name)].compatible_properties))


def emit_instance(*, columns, text: str, contract: SchemaContract, **fields):
    """The ONE way to construct a semantic instance. Returns the instance, or None if it is not emittable.

    Every emitter must come through here, because the evidence invariant is only checkable while the
    property's VALUES are still in hand — and a rule enforced by convention at each call site is a rule
    that gets forgotten. It was: the gate was added to three new emitters and omitted from the oldest one,
    which then labeled half its instances with properties the encoder could never read (`longitude` was
    91% blind) while reporting perfect held-out precision, because the head had learned the table-name
    prefix instead. Passing `columns` is mandatory, so a new emitter cannot silently skip the check."""
    if not _evidence_ok(text, columns):
        DROPPED["instance_unevidenced"] += 1
        return None
    properties = {uri for _header, _values, uris in columns for uri in uris}
    if not properties:
        DROPPED["instance_no_mapped_property"] += 1
        return None                                  # a facet of unmapped columns teaches nothing
    # A CLASS must be evidenced too, not just carried along from the row it came from. Splitting a wide
    # relation into facets gives each facet a partial view, and asserting the class on all of them creates
    # positives the model cannot possibly recall: `cdc.icd10cm_code#facet=1` showed a column of disease
    # descriptions and claimed MedicalCode, with no code and no coding system in the text. 41% of cdc
    # positives were that shape, and class recall fell to 0.60; for Place it fell to 0.02. Worse, those
    # instances teach the signature builder that `name`/`description` are class-distinctive — WebSite's
    # learned signature became literally description + name. A facet keeps its class only when it shows
    # something beyond the generic surface properties every entity has.
    if not (properties - generic_evidence(contract)):
        if fields.get("classes"):
            DROPPED["class_stripped_generic_only"] += 1
        fields = {**fields, "classes": ()}
    elif fields.get("classes"):
        shown = classes_shown(fields["classes"], properties, contract)
        DROPPED["class_stripped_no_property_of_its_own"] += len(fields["classes"]) - len(shown)
        fields = {**fields, "classes": shown}
    instance = SemanticInstance.create(text=text, properties=properties, **fields)
    instance.validate(contract)
    return instance


def _evidence_ok(text: str, columns) -> bool:
    """Every labeled property must have at least one of its values inside the part of the text the encoder
    actually reads. This is the invariant that makes the whole change worth doing: the previous corpus
    labeled instances with properties whose values appeared nowhere in the text, and — separately — the
    encoder truncates at max_len=128, so even rendered values past the budget were invisible (ec_tedb texts
    median 372 tokens, geonames 248). Wrong supervision either way."""
    visible = _visible(text)
    return all(any(value in visible for value in values) for _header, values, _props in columns if values)


def _fits(text: str) -> bool:
    """Does the whole rendered text survive the encoder's window? Pack against the budget we gate on."""
    if not _TOKENIZER:
        _visible("")                                            # prime the lazy tokenizer load (or raise)
    return len(_TOKENIZER[0](text)["input_ids"]) <= ENCODER_BUDGET_TOKENS


def _facets(header: str, base_columns, property_columns):
    """Pack property columns into <=MAX_FACETS renderable groups that each fit the encoder budget, with the
    identity columns (name/description) repeated in every facet so each facet stands alone."""
    # Packing used to re-render AND re-tokenize the whole accumulated facet on every column append, which is
    # O(C^2) tokenizer work per instance — on the order of a million redundant tokenizations of already-seen
    # prefixes across a 46k-instance build. Each column's rendered segment is instead measured ONCE, and the
    # running total decides. Segment counts are not perfectly additive (BPE can merge across a boundary), so
    # the estimate only short-circuits when it is clear of the budget by more than the worst-case boundary
    # error; anything near the edge still gets the exact check. Packing decisions are therefore unchanged —
    # which the identical corpus sha after this change demonstrates.
    base_cost = _segment_cost(header, base_columns)
    costs = [_segment_cost(header, [column]) - _segment_cost(header, []) for column in property_columns]
    facets, current, current_cost = [], [], 0
    for index, column in enumerate(property_columns):
        estimate = base_cost + current_cost + costs[index]
        slack = len(current) + 2                                  # <=1 token of error per segment boundary
        if estimate + slack <= ENCODER_BUDGET_TOKENS:
            fits = True                                           # clear of the budget: no exact check needed
        elif estimate - slack > ENCODER_BUDGET_TOKENS:
            fits = False                                          # clear over: likewise
        else:
            fits = _fits(_facet_text(header, base_columns + current + [column]))
        if current and not fits:
            facets.append(current)
            current, current_cost = [column], costs[index]
        else:
            current = current + [column]
            current_cost += costs[index]
        if len(facets) == MAX_FACETS:
            DROPPED["columns_beyond_max_facets"] += len(property_columns) - index
            break
    if current and len(facets) < MAX_FACETS:
        facets.append(current)
    return facets or ([[]] if base_columns else [])


def _segment_cost(header: str, columns) -> int:
    """Token cost of rendering exactly `columns` under `header`, memoized per rendered text."""
    text = _facet_text(header, columns)
    cost = _SEGMENT_COST.get(text)
    if cost is None:
        if not _TOKENIZER:
            _visible("")
        cost = _SEGMENT_COST[text] = len(_TOKENIZER[0](text)["input_ids"])
    return cost


def _facet_text(header: str, columns) -> str:
    from engine.schema_model import (
        summarize_table,  # the SERVING renderer; never re-render
    )
    names = [name for name, _values, _props in columns]
    depth = max((len(values) for _n, values, _p in columns), default=0)
    rows = [[(values[i] if i < len(values) else None) for _n, values, _p in columns] for i in range(depth)]
    return summarize_table({"name": header, "columns": names, "rows": rows})


def wikidata_lookups(cur, bridge_path: str | Path, contract: SchemaContract):
    """The three tables BOTH wikidata generators need: the P-id bridge, the qid->label map (a ~478k-row
    fetch) and the publisher's property headers. Loaded once by corpus.build and passed in, because each
    generator used to load its own copy — two full label fetches and two bridge parses per corpus build for
    byte-identical data."""
    return _bridge_properties(bridge_path, contract), _label_map(cur), _property_headers(cur)


def wikidata_instances(cur, contract: SchemaContract, *, bridge_path: str | Path,
                       lookups=None, mappings=WIKIDATA_MAPPINGS):
    """Project the capped Wikidata snapshot into per-ENTITY semantic instances, without mutating it.

    Per-entity, not per-8-entity-group: a coarse instance spanning entities that each also become instances
    has no single split ancestor. Selection is property-STRATIFIED — a qid-ordered LIMIT over a 50k-row class
    saw only the alphabetical head and starved every property outside it."""
    bridge, labels, headers = lookups or wikidata_lookups(cur, bridge_path, contract)
    version = mapping_version()
    name_uri, description_uri = schema_uri("name"), schema_uri("description")
    selected: dict[str, dict] = {}
    for mapping in mappings:
        cur.execute(
            "SELECT e.qid,e.label,e.description,e.properties FROM capped.entity e "
            "JOIN capped.entity_type t ON t.entity_qid=e.qid WHERE t.type_qid=%s ORDER BY e.qid",
            (mapping.type_qid,),
        )
        per_property, baseline = Counter(), 0
        for qid, label, description, properties in cur:
            keep = False
            if baseline < BASELINE_ENTITIES:
                baseline += 1
                keep = True
            for pid in sorted(properties or {}):
                if (pid in bridge
                        and per_property[pid] < wikidata_property_entity_limit(pid, bridge)
                        and _render_values((properties or {}).get(pid), labels)):
                    per_property[pid] += 1
                    keep = True
            if not keep:
                continue
            entry = selected.get(qid)
            if entry is None:                       # dedup by QID across pools; a multi-typed entity gets
                selected[qid] = {                   # ONE instance (and one split draw), classes merged
                    "qid": qid, "label": label, "description": description,
                    "properties": properties or {}, "pool": mapping.pool,
                    "classes": set(mapping.classes),
                }
            else:
                entry["classes"].update(mapping.classes)

    for qid in sorted(selected):
        entry = selected[qid]
        base_columns = []
        label = str(entry["label"] or "").strip()
        if not label or _QID.fullmatch(label):
            continue                                                  # no readable name -> nothing to learn
        base_columns.append(("name", [label[:160]], (name_uri,)))
        description = str(entry["description"] or "").strip()
        if description:
            base_columns.append(("description", [description[:160]], (description_uri,)))
        property_columns = []
        for pid in sorted(entry["properties"], key=lambda p: int(p[1:]) if p[1:].isdigit() else 0):
            targets = bridge.get(pid)
            if not targets:
                continue
            values = _render_values(entry["properties"][pid], labels)
            if values:
                admissible = _domain_ok(targets, entry["classes"], contract)
                if admissible:
                    property_columns.append((headers.get(pid, pid), values, admissible))
        header = f"wikidata {entry['pool']}"
        for index, facet in enumerate(_facets(header, base_columns, property_columns)):
            columns = base_columns + facet
            instance = emit_instance(
                columns=columns, text=_facet_text(header, columns), contract=contract,
                source="wikidata", release_id="capped.entity:live-audited",
                relation=f"wikidata.{entry['pool']}",
                instance_id=f"wikidata:{qid}" + (f"#facet={index}" if index else ""),
                classes=tuple(sorted(entry["classes"])), mapping_version=version,
                provenance_ids=(f"wikidata:{qid}",),
            )
            if instance is not None:
                yield instance


COLUMN_EVERY = 8                    # 1 in N source row-groups also emits per-column instances
WIKIDATA_COLUMNS_PER_PROPERTY = 6   # cap per (pool, P-id); values drawn from disjoint entity blocks
COLUMN_BLOCK = MAX_SAMPLE_VALUES    # entities per column instance == what summarize_table renders
ANON_EVERY = 4                      # 1 in N wikidata column instances also gets a header-anonymised twin


def _column_text(table_name: str, header: str, values) -> str:
    from engine.schema_model import summarize_table  # SERVING renderer; identical text
    return summarize_table({"name": table_name, "columns": [header], "rows": [[v] for v in values]})


def source_column_instances(cur, contract: SchemaContract, *, mappings=SOURCE_MAPPINGS):
    """One instance per (sampled row-group, mapped column) — the granularity the old family router types.

    Labels are CERTAIN: SourceMapping already declares each column's property tuple, so no inference is
    needed. Class-free by design: one distinctive column is not enough to assert a class, and these are
    exactly the negatives that teach that. They share their parent group, so they cannot leak."""
    version = mapping_version()
    for mapping in mappings:
        active = _active_release(cur, mapping.source)
        if active is None:
            continue
        release_id = active["release_id"]
        for base_id, group in _slices(cur, mapping, release_id):
            if int(hashlib.sha256(("col\0" + base_id).encode("utf-8")).hexdigest()[:8], 16) % COLUMN_EVERY:
                continue
            for column, properties in mapping.columns:
                targets = tuple(sorted({schema_uri(n) for n in properties} & set(contract.properties)))
                if not targets:
                    continue
                # limit=len(group): a source COLUMN instance may show every row of its group, unlike a table
                # summary which caps each column at MAX_SAMPLE_VALUES.
                values = sample_values(_own_values(mapping, group, column), limit=len(group))
                if len(values) < 2:
                    continue
                instance = emit_instance(
                    columns=[(column, values, targets)], contract=contract,
                    text=_column_text(f"{mapping.source}.{mapping.relation}", column, values),
                    source=f"{mapping.source}_columns", release_id=release_id,
                    relation=f"{mapping.source}.{mapping.relation}.{column}",
                    instance_id=_derived(base_id, f"col={column}"),
                    classes=(), mapping_version=version,
                )
                if instance is not None:
                    yield instance


def wikidata_column_instances(cur, contract: SchemaContract, *, bridge_path: str | Path,
                              lookups=None, mappings=WIKIDATA_MAPPINGS):
    """Per-property COLUMN instances from the snapshot: a column of real values for one Wikidata property.

    This is what teaches the head to read a column of dates as birthDate or a column of ranks as taxonRank —
    the per-entity instances alone only ever show one value per property."""
    bridge, labels, headers = lookups or wikidata_lookups(cur, bridge_path, contract)
    version = mapping_version()
    for mapping in mappings:
        cur.execute(
            "SELECT e.qid,e.properties FROM capped.entity e JOIN capped.entity_type t "
            "ON t.entity_qid=e.qid WHERE t.type_qid=%s ORDER BY e.qid",
            (mapping.type_qid,),
        )
        pending: dict[tuple[str, str], list[tuple[str, str]]] = {}
        emitted = Counter()
        for qid, properties in cur:
            qid = str(qid)
            entity_split = deterministic_split(f"wikidata:{qid}")
            for pid in sorted(properties or {}):
                if pid not in bridge or emitted[pid] >= WIKIDATA_COLUMNS_PER_PROPERTY:
                    continue
                rendered = _render_values((properties or {}).get(pid), labels)
                if not rendered:
                    continue
                pending_key = (pid, entity_split)
                block_rows = pending.setdefault(pending_key, [])
                if rendered[0] not in {value for _qid, value in block_rows}:
                    block_rows.append((qid, rendered[0]))
                if len(block_rows) < COLUMN_BLOCK:
                    continue
                index = emitted[pid]
                emitted[pid] += 1
                pending[pending_key] = []
                block_qids = [row_qid for row_qid, _value in block_rows]
                block = [value for _row_qid, value in block_rows]
                targets = _domain_ok(bridge[pid],
                                     {schema_uri(c) for c in mapping.classes}, contract)
                if not targets:
                    continue
                header = headers.get(pid, pid)
                # Group on the first contributing entity and build blocks only from entities with the
                # same deterministic split. The explicit provenance IDs let the corpus verifier prove
                # that no QID occurs in different splits through another entity or column instance.
                group = f"wikidata:{block_qids[0]}#column={mapping.pool}:{pid}:{index:03d}"
                instance = emit_instance(
                    columns=[(header, block, targets)], contract=contract,
                    text=_column_text(f"wikidata {mapping.pool}", header, block),
                    source="wikidata_columns", release_id="capped.entity:live-audited",
                    relation=f"wikidata.{mapping.pool}.{pid}", instance_id=group,
                    classes=(), mapping_version=version,
                    provenance_ids=tuple(f"wikidata:{row_qid}" for row_qid in block_qids),
                )
                if instance is None:
                    continue
                yield instance
                if int(hashlib.sha256(group.encode("utf-8")).hexdigest()[:8], 16) % ANON_EVERY == 0:
                    # ANTI-SHORTCUT twin: a wikidata column header is a natural-language property label, so
                    # the head could learn header->URI and ignore the values entirely. The twin removes the
                    # header and shares the group, so it cannot leak.
                    twin = emit_instance(
                        columns=[("value", block, targets)], contract=contract,
                        text=_column_text(f"wikidata {mapping.pool}", "value", block),
                        source="wikidata_columns", release_id="capped.entity:live-audited",
                        relation=f"wikidata.{mapping.pool}.{pid}", instance_id=f"{group}#anon",
                        classes=(), mapping_version=version,
                    )
                    if twin is not None:
                        yield twin


def active_source_manifest(cur, *, mappings=SOURCE_MAPPINGS) -> dict:
    sources = sorted({mapping.source for mapping in mappings})
    active = {}
    absent = []
    for source in sources:
        row = _active_release(cur, source)
        if row is None:
            absent.append(source)
        else:
            active[source] = row
    return {
        "schema_version": 1, "mapping_version": mapping_version(mappings),
        "active_sources": active, "absent_sources": absent,
        "mappings": [mapping.record() for mapping in mappings],
    }
