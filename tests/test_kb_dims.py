"""The knowledgebase's user-defined types as named dimensions on single values (training/kb_tables/dims.py and the
column rule training/kb_tables/dims_eval.py scores): the labels, the split, the hierarchy, the column's type, a cell's
violation. Hermetic: a small experiment folder written here, no model, no database, no network."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import numpy as np


def _experiment(folder: Path, draws: list[dict], lookups: list[dict], types: list[str]) -> Path:
    (folder / "types.json").write_text(json.dumps({"types": [{"type": t, "qid": f"Q{i}", "rows": 1, "words": 1, "words_type": t}
                                                              for i, t in enumerate(types, 1)], "occupations": []}), encoding="utf-8")
    (folder / "draws.jsonl").write_text("".join(json.dumps(d) + "\n" for d in draws), encoding="utf-8")
    (folder / "lookups.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lookups), encoding="utf-8")
    return folder


def test_a_known_name_is_one_on_every_type_its_bearers_hold_and_zero_on_the_rest():
    """'Kolkata' is borne by a city (and so an administrative territorial entity): 1 on both, 0 on film. 'London' is a
    city, a film and a neighborhood. A name no Wikidata item bears (a person's name nobody holds) is 1 on the type it was
    drawn for and masked on the rest: unknown is not "no"."""
    from training.kb_tables.dims import labelled
    types = ["city", "administrative territorial entity", "film", "neighborhood", "human"]
    with tempfile.TemporaryDirectory() as folder:
        exp = _experiment(Path(folder), [
            {"source": "words", "of": "city", "names": ["Kolkata", "London"]},
            {"source": "wikidata", "of": "human", "names": ["Jane Nobodyheld"]}],
            [{"name": "Kolkata", "known": True, "types": ["city", "administrative territorial entity"]},
             {"name": "London", "known": True, "types": ["city", "administrative territorial entity", "film", "neighborhood"]},
             {"name": "Jane Nobodyheld", "known": False, "types": []}], types)
        order, names, _types = labelled(exp)
    assert names["Kolkata"]["known"] and names["Kolkata"]["pos"] == {"city", "administrative territorial entity"}
    assert names["London"]["pos"] == {"city", "administrative territorial entity", "film", "neighborhood"}
    assert not names["Jane Nobodyheld"]["known"] and names["Jane Nobodyheld"]["pos"] == {"human"}
    assert order == types


def test_the_split_keeps_one_name_on_one_side_whatever_its_case_or_entity():
    """Springfield names nine places: a split by entity put the same name in training and test. The split is by the
    folded spelling, so 'Springfield', 'SPRINGFIELD' and 'Springfield.' fall together."""
    from training.kb_tables.dims import split_of
    assert split_of("Springfield") == split_of("SPRINGFIELD") == split_of("Springfield.")
    sides = {split_of(f"name {i}") for i in range(400)}
    assert sides == {"train", "calibration", "test"}


def test_a_misspelling_differs_from_its_name_and_is_the_same_every_time():
    from training.kb_tables.dims import misspelt
    assert misspelt("France") == misspelt("France") and misspelt("France") not in (None, "France")
    assert misspelt("Abu") is None                                   # too short to misspell safely


def test_a_type_lies_under_another_when_nearly_all_its_known_names_are_the_others():
    """Every politician Wikidata names is a human: politician lies under human. Humans are not all politicians."""
    from training.kb_tables.dims import hierarchy
    names = {f"p{i}": {"known": True, "pos": {"politician", "human"}} for i in range(40)}
    names.update({f"h{i}": {"known": True, "pos": {"human"}} for i in range(60)})
    tree = hierarchy(["human", "politician"], names)
    assert tree["politician"] == ["human"] and tree["human"] == []


def _candidate(scores: dict[str, dict[str, float]], types: list[str], under: dict[str, list[str]]):
    from training.kb_tables.dims_eval import Candidate
    folder = Path(tempfile.mkdtemp())
    texts = sorted(scores)
    (folder / "dims.json").write_text(json.dumps({"types": types, "thresholds": {t: 0.5 for t in types},
                                                  "hierarchy": under}), encoding="utf-8")
    (folder / "scores_texts.json").write_text(json.dumps(texts), encoding="utf-8")
    np.savez_compressed(folder / "scores.npz",
                        scores=np.array([[scores[t].get(k, 0.0) for k in types] for t in texts], dtype=np.float16))
    return Candidate(folder)


def test_a_column_takes_the_most_specific_type_half_its_values_hold():
    """A column of politicians fires human and politician on every value: it is a politician column (the Decisions API
    named the general table on 10 of 10 such columns). A column of lakes, three of which are also town names, is a
    geographical feature column: the larger share between unrelated types."""
    types = ["human", "politician", "city", "geographical feature"]
    under = {"politician": ["human"]}
    scores = {f"Politician {i}": {"human": 0.9, "politician": 0.8} for i in range(4)}
    scores.update({"Albert": {"city": 0.7, "geographical feature": 0.8}, "Athabasca": {"city": 0.6, "geographical feature": 0.9},
                   "Baikal": {"city": 0.6, "geographical feature": 0.95}, "Amadjuak": {"geographical feature": 0.9}})
    candidate = _candidate(scores, types, under)
    assert candidate.column([f"Politician {i}" for i in range(4)]) == "politician"
    assert candidate.column(["Albert", "Athabasca", "Baikal", "Amadjuak"]) == "geographical feature"


def test_a_cell_that_does_not_hold_its_columns_type_is_a_violation():
    """'N/A' in a city column fires no type: the column stays city and the cell is reported, never retyped."""
    types = ["city"]
    scores = {name: {"city": 0.9} for name in ("London", "Paris", "Brussels")}
    scores["N/A"] = {}
    candidate = _candidate(scores, types, {})
    values = ["London", "Paris", "Brussels", "N/A"]
    assert candidate.column(values) == "city"
    assert candidate.violations(values, "city") == 1


TESTS = [
    test_a_known_name_is_one_on_every_type_its_bearers_hold_and_zero_on_the_rest,
    test_the_split_keeps_one_name_on_one_side_whatever_its_case_or_entity,
    test_a_misspelling_differs_from_its_name_and_is_the_same_every_time,
    test_a_type_lies_under_another_when_nearly_all_its_known_names_are_the_others,
    test_a_column_takes_the_most_specific_type_half_its_values_hold,
    test_a_cell_that_does_not_hold_its_columns_type_is_a_violation,
]


def main() -> None:
    failures = []
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failures.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\n{len(TESTS) - len(failures)}/{len(TESTS)} passed")
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
