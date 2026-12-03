"""The typed column head's columns and labels (training/kb_tables/typed_columns.py): a drawn column's types from its
items' own classes, the order between types, a column's type among the fired ones, the labels of a column known only
by its table, the split and the misspellings. Hermetic: a small labels folder written here, no model, no network."""
from __future__ import annotations

import json
import random
import tempfile
from pathlib import Path

from training.kb_tables import typed_columns as tc

TYPES = [("human", "Q5"), ("politician", "Q82955"), ("athlete", "Q2066131"), ("film", "Q11424"), ("city", "Q515"),
         ("administrative territorial entity", "Q56061"), ("song", "Q7366")]
HUMAN, FILM, CITY, TOWN, REGION = ["Q5"], ["Q11424"], ["Q515"], ["Q3957"], ["Q56061"]


def _labels(bearers: dict[str, list]) -> tc.Labels:
    folder = Path(tempfile.mkdtemp())
    (folder / "types.json").write_text(json.dumps({"types": [{"type": t, "qid": q} for t, q in TYPES],
                                                   "occupations": ["Q82955", "Q2066131"]}), encoding="utf-8")
    # a town (Q3957) is an administrative territorial entity two subclass steps up; a city (Q515) by itself is not
    (folder / "closure_classes.json").write_text(json.dumps({"Q3957": ["Q486972"], "Q486972": ["Q56061"]}), encoding="utf-8")
    (folder / "closure_occupations.json").write_text(json.dumps({"Q937857": ["Q2066131"]}), encoding="utf-8")
    (folder / "bearers.jsonl").write_text("".join(json.dumps({"name": n, "bearers": b}) + "\n" for n, b in bearers.items()),
                                          encoding="utf-8")
    return tc.Labels(folder)


def test_a_drawn_columns_types_are_those_half_its_items_hold():
    """Eight politicians are politician and human; the one who also wrote does not make the column a writer's, and a
    film that bears a politician's name does not make it a film's: the item meant is the one of the column's type.
    Labelled by name, 'Mark Smith' was an athlete because some Mark Smith is one (2026-12-03)."""
    bearers = {f"Politician {i}": [[HUMAN, ["Q82955"]]] for i in range(8)}
    bearers["Politician 0"] = [[HUMAN, ["Q82955"]], [FILM, []]]                 # a film of the same name
    bearers["Politician 1"] = [[HUMAN, ["Q82955", "Q937857"]]]                 # one of them a footballer too
    labels = _labels(bearers)
    targets = tc.column_targets([f"Politician {i}" for i in range(8)], "politician", labels)
    assert targets["politician"] == 1 and targets["human"] == 1
    assert targets["film"] == 0 and targets["athlete"] == 0 and set(targets) == {t for t, _q in TYPES}


def test_a_column_of_humans_is_no_politicians_column_when_one_in_eight_is_one():
    bearers = {f"Person {i}": [[HUMAN, []]] for i in range(7)} | {"Person 7": [[HUMAN, ["Q82955"]]]}
    targets = tc.column_targets([f"Person {i}" for i in range(8)], "human", _labels(bearers))
    assert targets["human"] == 1 and targets["politician"] == 0


def test_a_type_lies_under_another_when_most_of_its_items_are_the_others():
    """Every politician is a human and few humans are politicians: politician lies under human. Four cities in five are
    administrative territorial entities and one such entity in ten is a city: city lies under it. A film and a song
    share nothing: neither lies under the other, and the higher score names the column."""
    bearers = {f"P{i}": [[HUMAN, ["Q82955"]]] for i in range(10)} | {f"H{i}": [[HUMAN, []]] for i in range(90)}
    bearers |= {f"C{i}": [[CITY + TOWN, []]] for i in range(8)} | {f"T{i}": [[CITY, []]] for i in range(2)}
    bearers |= {f"R{i}": [[REGION, []]] for i in range(90)} | {f"F{i}": [[FILM, []]] for i in range(5)}
    labels = _labels(bearers)
    pools = {"politician": [f"P{i}" for i in range(10)], "human": [f"P{i}" for i in range(10)] + [f"H{i}" for i in range(90)],
             "city": [f"C{i}" for i in range(8)] + [f"T{i}" for i in range(2)],
             "administrative territorial entity": [f"C{i}" for i in range(8)] + [f"R{i}" for i in range(90)],
             "film": [f"F{i}" for i in range(5)]}
    implies = tc.implication(pools, labels)
    assert implies["politician"]["human"] == 1.0 and implies["human"]["politician"] == 0.1
    assert implies["city"]["administrative territorial entity"] == 0.8
    below = tc.under(implies)
    assert below["human"] == ["politician"] and below["administrative territorial entity"] == ["city"]
    assert below["film"] == [] and below["politician"] == []


def test_a_column_of_best_known_items_is_labelled_by_its_items():
    """A column of Canadian provinces is federated state and administrative territorial entity, and not U.S. state:
    no province's item is one. Labelled by what federated state implies (one federated state in nine is a U.S. state),
    U.S. state was unsaid, and the head named 'british columbia; manitoba; nova scotia' U.S. state (2026-12-03). A type
    some of the names' other items hold is unsaid."""
    province = ({"federated state", "administrative territorial entity"}, {"federated state", "administrative territorial entity"})
    georgia = ({"federated state", "administrative territorial entity", "U.S. state"},
               {"federated state", "administrative territorial entity", "U.S. state", "country"})
    order = ["federated state", "administrative territorial entity", "U.S. state", "country", "film"]
    assert tc.item_targets([province] * 10, order) == {"federated state": 1, "administrative territorial entity": 1,
                                                       "U.S. state": 0, "country": 0, "film": 0}
    assert "U.S. state" not in tc.item_targets([province] * 8 + [georgia] * 2, order)    # two in ten: unsaid


def test_a_column_known_only_by_its_table_is_labelled_on_what_the_table_implies():
    """A knowledgebase column of cities is a city's; nearly every city's item holds nothing of film, so film is 0;
    four cities in five are administrative territorial entities, which is neither nearly all nor almost none: nothing
    is said. A real column judged none is 0 on the tables its judge was asked and says nothing of the types added
    since: unknown is not no."""
    implies = {"city": {"city": 1.0, "administrative territorial entity": 0.8, "film": 0.01, "urban settlement": 0.97},
               "film": {"city": 0.0, "administrative territorial entity": 0.0, "film": 1.0, "urban settlement": 0.0}}
    assert tc.table_targets("city", implies, set()) == {"city": 1, "urban settlement": 1, "film": 0}
    assert tc.table_targets(None, implies, {"city", "film"}) == {"city": 0, "film": 0}


def test_a_name_is_on_one_side_of_the_split_and_a_misspelling_never_writes_a_held_out_name():
    assert tc.split_of("Springfield") == tc.split_of("SPRINGFIELD") == tc.split_of("Springfield.")
    assert {tc.split_of(f"name {i}") for i in range(400)} == {"train", "calibration", "test"}
    wrong = tc.misspelt("France")
    assert wrong == tc.misspelt("France") and wrong not in (None, "France") and tc.misspelt("Abu") is None
    names = [f"Kolkata {i}" for i in range(40)]
    written = tc.noisy(names, random.Random(1), {tc.fold(tc.misspelt(n) or n) for n in names})
    assert written == names                                           # every misspelling was a held-out name: none written
    assert tc.noisy(names, random.Random(1), set()) != names


def test_a_written_column_is_read_back_as_its_header_and_cells():
    assert tc.cells_of("Column A: Paris; Lyon; Nice") == ("Column A", ["Paris", "Lyon", "Nice"])
    assert tc.cells_of(": Paris; Lyon") == ("", ["Paris", "Lyon"])


def test_a_real_column_is_labelled_by_what_its_cells_mean_together():
    """Real cells name several items each ('Georgia' a country and a state; 'London' a city and a film). The type most
    known cells have an item of is the column's; each cell then means its item of that type, and a type is 1 when half
    the known cells hold it on every such item, 0 when almost none hold it on any. Occupations say nothing on a real
    column: 'Mark Smith' names a footballer and a writer alike. A column most of whose cells nothing names is left out:
    unknown is not no."""
    from training.kb_tables.typed_real import bare, column_labels
    cities = ["Paris", "Lyon", "Nice", "Rome", "Oslo", "Bern", "Kyiv", "Riga", "Lima", "Bonn", "Graz"]
    bearers = {"London": [[CITY, [], 300], [FILM, [], 4]], **{city: [[CITY, [], 200], [FILM, [], 1]] for city in cities[:1]},
               **{city: [[CITY, [], 150]] for city in cities[1:]},
               "Mark Smith": [[HUMAN, ["Q2066131"], 12], [HUMAN, ["Q82955"], 9]], "Jo Bloggs": [[HUMAN, [], 5]],
               "Ann Lee": [[HUMAN, ["Q82955"], 30]], "Brennan": [[[], [], 40], [CITY, [], 1]],
               "Kehoe": [[[], [], 25]], "Moran": [[[], [], 33]]}
    labels = _labels({})
    top, targets, known = column_labels(["London", "Paris", "Lyon[3]", *cities[2:9], "Unheard Of"], bearers, labels)
    assert top == "city" and known == 10 and targets["city"] == 1 and targets["human"] == 0
    assert "film" not in targets            # London and Paris each name a film too, two cells in ten: neither yes nor no
    _top, targets, _known = column_labels(["London", *cities[1:]], bearers, labels)
    assert targets["film"] == 0             # one cell in eleven with a film of its name: no
    top, targets, _known = column_labels(["Mark Smith", "Jo Bloggs", "Ann Lee"], bearers, labels)
    assert top == "human" and targets["human"] == 1 and "athlete" not in targets and "politician" not in targets
    assert column_labels(["Brennan", "Kehoe", "Moran"], bearers, labels) == "no type of ours"   # surnames, not hamlets
    assert column_labels(["Zork", "Blarg", "Quux", "London"], bearers, labels) == "under half its cells known"
    assert bare('"... Baby One More Time"') == "... Baby One More Time" and bare("Puma[93]") == "Puma"


TESTS = [
    test_a_real_column_is_labelled_by_what_its_cells_mean_together,
    test_a_drawn_columns_types_are_those_half_its_items_hold,
    test_a_column_of_humans_is_no_politicians_column_when_one_in_eight_is_one,
    test_a_type_lies_under_another_when_most_of_its_items_are_the_others,
    test_a_column_of_best_known_items_is_labelled_by_its_items,
    test_a_column_known_only_by_its_table_is_labelled_on_what_the_table_implies,
    test_a_name_is_on_one_side_of_the_split_and_a_misspelling_never_writes_a_held_out_name,
    test_a_written_column_is_read_back_as_its_header_and_cells,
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
