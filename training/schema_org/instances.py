"""Canonical, provenance-complete semantic examples shared by every source adapter."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from engine.schema_org import SchemaContract, schema_uri

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+#=-]{0,511}$")
_GROUP_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+=-]{0,255}$")     # the separator itself is forbidden here
SPLITS = ("train", "validation", "test")

SPLIT_SALT = "schema-org-corpus:v8"     # fresh heldout split after class-evidence scope correction
DERIVATION_SEP = "#"                    # everything right of the FIRST separator is invisible to the split
SPLIT_BOUNDARIES = ((80, "train"), (90, "validation"), (100, "test"))
STRATUM_SEP = "::"                      # '<relation>::<stratum>::<rows>': a group that names the stratum it was drawn from
HELD_OUT_STRATA = 10                    # of 100 strata: every row of these is test


def group_id(instance_id: str) -> str:
    """The SPLIT GROUP: everything left of the first derivation separator.

    Instances derived from the same underlying rows/entity (a table and its columns, a presentation
    variant, a row window, an anonymised twin) share one group and therefore ONE split draw."""
    return instance_id.split(DERIVATION_SEP, 1)[0]


def _bucket(key: str) -> int:
    return int(hashlib.sha256(f"{SPLIT_SALT}\0{key}".encode()).hexdigest()[:8], 16) % 100


def stratum_id(instance_id: str) -> str | None:
    """'<relation>::<stratum>' of a group drawn from a relation that falls into strata (a country's postal codes, a
    locale's currency names, a year's rates), else None."""
    parts = group_id(instance_id).split(STRATUM_SEP)
    return STRATUM_SEP.join(parts[:2]) if len(parts) == 3 else None


def held_out(instance_id: str) -> bool:
    """Whether the instance comes from a stratum kept whole out of training.

    A split by row group alone puts every stratum on both sides: the test rows of a country's postal codes sit
    1,800 rows from training rows of the same country, so a held-out score says how the head reads more rows of
    what it trained on and nothing of a country it never saw. One stratum in ten is test in every row."""
    stratum = stratum_id(instance_id)
    return stratum is not None and _bucket("stratum\0" + stratum) < HELD_OUT_STRATA


def deterministic_split(instance_id: str) -> str:
    """Split by GROUP, not by instance.

    Keying on the instance let every derived instance draw independently, so a table could sit in train
    while a column built from the same rows sat in test — the column's text is a byte-identical substring
    of the table's, and its label is the same header->property mapping over the same column, so the head
    (one linear layer over a FROZEN encoder) could satisfy the held-out gate by memorising the surface
    form. `source` is deliberately NOT in the key: a derived family carries a different source string
    (`geonames` vs `geonames_columns`), which would split it away from its parent. Group ids are globally
    unique by construction instead. A group of a held-out stratum is test whatever its own draw."""
    group = group_id(instance_id)
    if not _GROUP_ID.fullmatch(group):
        raise ValueError(f"invalid split group id: {group!r}")
    if held_out(instance_id):
        return "test"
    bucket = _bucket(group)
    for upper, name in SPLIT_BOUNDARIES:
        if bucket < upper:
            return name
    raise AssertionError("unreachable: bucket is bounded by the modulus")


@dataclass(frozen=True)
class SemanticInstance:
    source: str
    release_id: str
    relation: str
    instance_id: str
    text: str
    classes: tuple[str, ...]
    properties: tuple[str, ...]
    split: str
    mapping_version: str
    provenance_ids: tuple[str, ...] = ()
    # Properties whose label on this text nobody has established: no part of the loss, of calibration or of a score.
    # Every other property is known: held where listed in ``properties``, not held otherwise. A publisher's row
    # states all of its own; an ordinary sheet is judged only where a head fired on it (corpus.ordinary_sheet_instances).
    unknown: tuple[str, ...] = ()

    @property
    def states_classes(self) -> bool:
        """Whether the instance says which classes it is of. A source's identity tells a class; an instance that
        leaves a property unknown was labelled fire by fire with no such identity behind it, says nothing of classes
        either way, and is no part of a class's signature, fit or calibration."""
        return not self.unknown

    @classmethod
    def create(cls, *, source: str, release_id: str, relation: str, instance_id: str,
               text: str, classes, properties, mapping_version: str,
               provenance_ids=(), unknown=()) -> SemanticInstance:
        return cls(
            source.strip(), release_id.strip(), relation.strip(), instance_id.strip(), text.strip(),
            tuple(sorted({schema_uri(value) for value in classes})),
            tuple(sorted({schema_uri(value) for value in properties})),
            deterministic_split(instance_id.strip()), mapping_version.strip(),
            tuple(sorted({str(value).strip() for value in provenance_ids if str(value).strip()})),
            tuple(sorted({schema_uri(value) for value in unknown})),
        )

    def validate(self, contract: SchemaContract) -> None:
        for label, value in (("source", self.source), ("release_id", self.release_id),
                             ("relation", self.relation), ("instance_id", self.instance_id),
                             ("mapping_version", self.mapping_version)):
            if not value or (label in {"source", "relation", "instance_id"} and not _ID.fullmatch(value)):
                raise ValueError(f"invalid semantic instance {label}: {value!r}")
        invalid_provenance = [value for value in self.provenance_ids if not _ID.fullmatch(value)]
        if invalid_provenance:
            raise ValueError(f"invalid semantic provenance ids: {invalid_provenance!r}")
        if not self.text or len(self.text) > 16_000:
            raise ValueError("semantic instance text must contain 1..16000 characters")
        if self.split not in SPLITS:
            raise ValueError(f"unknown semantic split: {self.split}")
        # The split must be DERIVED, never assigned. This makes a post-hoc `replace(..., split=...)`
        # patch — the previous way derived instances inherited a parent split, implemented twice in two
        # modules — fail the build instead of silently shipping a leaked corpus.
        if self.split != deterministic_split(self.instance_id):
            raise ValueError(
                f"split {self.split!r} is not derived from group {group_id(self.instance_id)!r} "
                f"(instance {self.instance_id!r}); derive it, do not assign it"
            )
        if not self.properties and not self.unknown:
            raise ValueError("semantic instance requires at least one property, or to say which it does not know")
        if set(self.properties) & set(self.unknown):
            raise ValueError(f"a property is both held and unknown: {sorted(set(self.properties) & set(self.unknown))}")
        if self.unknown and self.classes:
            raise ValueError("an instance that leaves a property unknown states no class (states_classes)")
        # classes MAY be empty: a class-free instance is a LABELED NEGATIVE — a real table that is none of
        # the ontology's classes (e.g. the demo uploads). It still supervises its property labels and puts
        # negative pressure on every class calibration; an instance with neither classes nor properties
        # would be vacuous and is still rejected above.
        unknown_classes = set(self.classes) - set(contract.classes)
        unknown_properties = (set(self.properties) | set(self.unknown)) - set(contract.properties)
        if unknown_classes or unknown_properties:
            raise ValueError(
                f"semantic instance uses unknown terms: classes={sorted(unknown_classes)} "
                f"properties={sorted(unknown_properties)}"
            )

    def record(self) -> dict:
        record = {
            "source": self.source, "release_id": self.release_id,
            "relation": self.relation, "instance_id": self.instance_id,
            "text": self.text, "classes": self.classes, "properties": self.properties,
            "split": self.split, "mapping_version": self.mapping_version,
            "provenance_ids": self.provenance_ids,
        }
        if self.unknown:            # written only where it says something: every other instance's line is as it was
            record["unknown"] = self.unknown
        return record

    @classmethod
    def from_record(cls, record: dict) -> SemanticInstance:
        return cls(
            record["source"], record["release_id"], record["relation"], record["instance_id"],
            record["text"], tuple(record["classes"]), tuple(record["properties"]),
            record["split"], record["mapping_version"], tuple(record.get("provenance_ids", ())),
            tuple(record.get("unknown", ())),
        )


def write_jsonl(instances, path: str | Path) -> tuple[int, str]:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    count = 0
    with path.open("w", encoding="utf-8", newline="\n") as target:
        for instance in instances:
            line = json.dumps(instance.record(), sort_keys=True, ensure_ascii=True,
                              separators=(",", ":")) + "\n"
            target.write(line)
            digest.update(line.encode("utf-8"))
            count += 1
    return count, digest.hexdigest()


def read_jsonl(path: str | Path):
    with Path(path).open(encoding="utf-8") as source:
        for line in source:
            if line.strip():
                yield SemanticInstance.from_record(json.loads(line))
