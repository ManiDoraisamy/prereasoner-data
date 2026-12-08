"""The typed column head's columns and labels (training/kb_tables/typed_columns.py, typed_real.py): an item's sure and
possible types, a column's labels from its cells' items, the state table's own type, the order between types, the
labels of a column known only by its table, the split, the forms a drawn name is written in, and a real cell's entity
by its link. Hermetic: a small labels folder written here, no model, no network."""
from __future__ import annotations

import json
import random
import tempfile
from pathlib import Path

from training.kb_tables import typed_columns as tc

TYPES = [("human", "Q5"), ("politician", "Q82955"), ("athlete", "Q2066131"), ("film", "Q11424"), ("city", "Q515"),
         ("administrative territorial entity", "Q56061"), ("song", "Q7366"), ("country", "Q6256"),
         ("sports team", "Q12973014"), ("federated state", "Q107390"), ("school", "Q3914"),
         ("sports organization", "Q4438121"), ("U.S. state", "Q35657", "state")]
HUMAN, FILM, CITY, TOWN, REGION = ["Q5"], ["Q11424"], ["Q515"], ["Q3957"], ["Q56061"]
INDIAN_STATE, SOVEREIGN, CLUB, PROVINCE, COACH = ["Q12443800"], ["Q3624078"], ["Q476028"], ["Q11828004"], "Q6633049"
COUNTY, SCHOOL = ["Q13410400"], ["Q1935049"]


def _labels(bearers: dict[str, list], rows: dict | None = None) -> tc.Labels:
    folder, exp = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
    (folder / "types.json").write_text(json.dumps({"types": [{"type": t[0], "qid": t[1], "words_type": t[-1] if len(t) == 3 else t[0]}
                                                             for t in TYPES], "occupations": ["Q82955", "Q2066131"]}), encoding="utf-8")
    # a sovereign state is a country one step up; an Indian state is a federated state one step up and a country
    # three; a football club is a sports team three steps up; a town is no city; a Canadian province and a U.S. state
    # are first-level divisions one step up; a county is an administrative territorial entity two steps up; a high
    # school is a school one step up and a sports organization three
    (folder / "closure_classes.json").write_text(json.dumps({
        "Q3624078": ["Q6256"], "Q12443800": ["Q131541", "Q107390"], "Q131541": ["Q1763527"], "Q1763527": ["Q6256"],
        "Q476028": ["Q847017"], "Q847017": ["Q15944511"], "Q15944511": ["Q12973014"], "Q3957": ["Q486972"],
        "Q11828004": ["Q10864048"], "Q35657": ["Q10864048"], "Q13406463": ["Q17442446"],
        "Q13410400": ["Q1"], "Q1": ["Q56061"], "Q1935049": ["Q3914", "Q2"], "Q2": ["Q3"], "Q3": ["Q4438121"]}), encoding="utf-8")
    (folder / "closure_occupations.json").write_text(json.dumps({"Q937857": ["Q2066131"]}), encoding="utf-8")
    (folder / "bearers.jsonl").write_text("".join(json.dumps({"name": n, "bearers": b}) + "\n" for n, b in bearers.items()),
                                          encoding="utf-8")
    if rows:
        (exp / "kb_qids.json").write_text(json.dumps(rows), encoding="utf-8")
    return tc.Labels(folder, exp)


def test_a_type_is_sure_up_to_three_steps_unless_the_item_is_nearer_to_a_rival():
    """An Indian state lies three subclass steps under country and one under federated state: it was labelled a
    country, and so was every column of Indian states (2026-12-03). Sure only one step up, a county lost administrative
    territorial entity, which it is two steps up, and the type its training columns (20,074 to 1,699). A type is sure
    of the class, its direct subclasses, and two or three steps down unless the item is nearer to another type that
    lies neither under nor over it; then it is possible, neither yes nor no."""
    labels = _labels({})
    sure, possible = labels.item_types(INDIAN_STATE, [])
    assert "federated state" in sure and "country" not in sure and "country" in possible
    assert "country" in labels.item_types(SOVEREIGN, [])[0]
    assert "administrative territorial entity" in labels.item_types(COUNTY, [])[0]       # two steps up, no rival
    assert "sports team" in labels.item_types(CLUB, [])[0]                               # three steps up, no rival
    sure, possible = labels.item_types(SCHOOL, [])
    assert "school" in sure and "sports organization" not in sure and "sports organization" in possible
    assert labels.item_types(TOWN, [])[1] == frozenset()                  # a town is no city by its class


def test_a_type_never_fires_under_one_half():
    """A cut was the lowest score that kept the precision, wherever that lay: bank's was 7.75e-28, under the least
    value serving's clipped sigmoid gives, and bank fired on every column as served (2026-12-03)."""
    import numpy as np

    from training.kb_tables import cuts
    scores = np.array([0.99] * 12 + [1e-20] * 3 + [1e-27] * 40)
    labels = np.array([1.0] * 15 + [0.0] * 40)
    assert cuts.cut(scores, labels, np.ones(55), 0.95) == 0.99            # not 1e-20, where the last three lie
    assert cuts.cut(scores[12:], labels[12:], np.ones(43), 0.95) == cuts.NEVER
    assert cuts.cut(np.array([0.9] * 9), np.ones(9), np.ones(9), 0.95) == cuts.NEVER      # nine right: too few
    assert cuts.LIKELY == 0.5 and np.exp(-cuts.CLIP) > 7.75e-28


def test_a_types_precision_is_the_one_under_which_real_columns_are_typed_best():
    """Thirty real columns of athletes score athlete 0.93 and human 0.99; two real columns of other people score athlete
    0.94. At 95% precision athlete's cut lies over them all, every athlete column is read as human, and that costs
    nothing where human on an athlete column counts right: athlete's cut stayed at 1.0000 (2026-12-03). A pick is
    right only when it is the column's own type, so athlete takes the precision that names the thirty at the cost of
    the two; film, which no real column moves, keeps the first."""
    import numpy as np

    from training.kb_tables import cuts
    types, below = ["human", "athlete", "film"], {"human": ["athlete"], "athlete": [], "film": []}
    rows = [((0.99, 0.93, 0.0), (1, 1, 0), True)] * 30 + [((0.99, 0.94, 0.0), (1, 0, 0), True)] * 2 \
        + [((0.99, 0.999, 0.0), (1, 1, 0), False)] * 12 + [((0.0, 0.0, 0.99), (0, 0, 1), False)] * 12
    scores = np.array([r[0] for r in rows], dtype=np.float32)
    labels = np.array([r[1] for r in rows], dtype=bool)
    known, real = np.ones_like(labels), np.array([r[2] for r in rows])
    at, kept, reached = cuts.choose(scores, labels, known, real, types, below, set(types), 4.0)
    assert kept["athlete"] < cuts.PRECISIONS[0] and kept["film"] == kept["human"] == cuts.PRECISIONS[0]
    assert 0.92 < at["athlete"] < 0.94 and reached == 28.0                # thirty right, two wrong
    assert cuts.cut(scores[:, 1], labels[:, 1].astype(float), np.where(real, 4.0, 1.0), 0.95) > 0.94


def test_a_row_of_the_knowledgebase_table_is_of_its_type_and_an_occupation_never_by_a_table():
    """The knowledgebase's city table holds towns: a town that is its row is a city, as the column that names it joins
    it. Its politician table held fifteen football coaches (2026-12-03): an occupation is read from a human's own
    occupations, never from a table's rows."""
    labels = _labels({}, rows={"city": ["Q111"], "politician": [COACH]})
    assert "city" in labels.item_types(TOWN, [], "Q111")[0] and "city" not in labels.item_types(TOWN, [], "Q222")[0]
    sure, possible = labels.item_types(HUMAN, ["Q937857"], COACH)
    assert "athlete" in sure and "politician" not in possible
    assert "athlete" not in labels.item_types(FILM, ["Q937857"])[0]       # an occupation is a human's
    # an actor who also played football holds it among three occupations: possibly an athlete, not surely
    sure, possible = labels.item_types(HUMAN, ["Q33999", "Q10800557", "Q937857"])
    assert "athlete" not in sure and "athlete" in possible
    assert {"athlete", "politician"} <= labels.item_types(HUMAN, ["Q937857", "Q82955"])[0]       # half of two: both


def test_the_state_table_is_a_type_of_its_own_apart_from_us_state():
    """The knowledgebase's state table holds Brandenburg, Réunion and Ontario beside Ohio. Named U.S. state, its 590
    columns taught the head that provinces are U.S. states (2026-12-03)."""
    labels = _labels({})
    by_name = {t["type"]: t for t in labels.types}
    assert by_name["U.S. state"]["table"] is None and by_name["state"] == {"type": "state", "qid": "Q10864048", "table": "state"}
    sure, possible = labels.item_types(PROVINCE, [])
    assert "state" not in sure and "state" in possible and "U.S. state" not in possible     # of the class, no row: unsaid
    assert "U.S. state" in labels.item_types(["Q35657"], [])[0]
    rows = _labels({"Ontario": [[PROVINCE, []]]}, rows={"state": ["Q1904"]})
    assert "state" in rows.item_types(PROVINCE, [], "Q1904")[0]            # a row of the table


def test_a_columns_labels_are_what_its_cells_items_support():
    """Half the cells sure of a type: 1. No more than one cell in ten possibly of it: 0. Between them nothing is said:
    of twelve people a quarter of whom are athletes, athlete was 0 on 654 columns (2026-12-03). A cell means its items
    of the column's type: a film that bears a politician's name does not make the column a film's."""
    politician = (frozenset({"human", "politician"}), frozenset({"human", "politician"}))
    athlete = (frozenset({"human", "athlete"}), frozenset({"human", "athlete"}))
    plain = (frozenset({"human"}), frozenset({"human"}))
    film = (frozenset({"film"}), frozenset({"film"}))
    order = ["human", "politician", "athlete", "film"]
    targets = tc.column_targets([[politician, film]] + [[politician]] * 7, "politician", order)
    assert targets == {"human": 1, "politician": 1, "athlete": 0}         # film: one cell in eight may be one, unsaid
    assert tc.column_targets([[politician, film]] + [[politician]] * 11, "politician", order)["film"] == 0
    mixed = tc.column_targets([[athlete]] * 3 + [[plain]] * 9, "human", order)
    assert mixed["human"] == 1 and "athlete" not in mixed and mixed["politician"] == 0
    unsure = (frozenset(), frozenset({"country"}))                        # an Indian state: possibly a country
    assert "country" not in tc.column_targets([[unsure]] * 6, None, ["country"])
    assert tc.column_targets([], None, order) == {}


def test_a_type_lies_under_another_by_the_class_graph():
    """An occupation lies under human; U.S. state under the state table's type, whose class is one step above its own; a
    film and a city lie under nothing here. Read off the drawn names' shares, the order turned with the pools: urban
    settlement lay under city once the city pool held the knowledgebase's words (2026-12-03). Every politician's item is
    a human's, and one human in ten is a politician: what a column known only by its table says of the others."""
    bearers = {f"P{i}": [[HUMAN, ["Q82955"]]] for i in range(10)} | {f"H{i}": [[HUMAN, []]] for i in range(90)}
    labels = _labels(bearers)
    below = labels.below()
    assert below["human"] == ["athlete", "politician"] and below["state"] == ["U.S. state"]
    assert below["film"] == [] and below["city"] == [] and below["politician"] == []
    pools = {"politician": [f"P{i}" for i in range(10)], "human": [f"P{i}" for i in range(10)] + [f"H{i}" for i in range(90)]}
    sure, possible = tc.implication(pools, labels)
    assert sure["politician"]["human"] == 1.0 and possible["human"]["politician"] == 0.1


def test_a_column_known_only_by_its_table_is_labelled_on_what_the_table_implies():
    """A knowledgebase column of cities is a city's; nearly every city is surely an urban settlement: 1; almost none
    may be a film: 0; four in five are surely administrative territorial entities, neither nearly all nor almost none:
    nothing is said. A real column judged none is 0 on the tables its judge was asked and says nothing of the other
    types: unknown is not no."""
    sure = {"city": {"city": 1.0, "administrative territorial entity": 0.8, "film": 0.0, "urban settlement": 0.97, "country": 0.0}}
    possible = {"city": {"city": 1.0, "administrative territorial entity": 0.9, "film": 0.01, "urban settlement": 0.99, "country": 0.2}}
    assert tc.table_targets("city", sure, possible, set()) == {"city": 1, "urban settlement": 1, "film": 0}
    assert tc.table_targets(None, sure, possible, {"city", "film"}) == {"city": 0, "film": 0}
    assert "film" not in tc.table_targets("city", sure, possible, set(), {"city": ["film"]})     # a type under it: unsaid


def test_a_name_is_on_one_side_of_the_split_and_is_written_as_a_sheet_may_write_it():
    """A misspelling doubles, drops or swaps letters inside a word: "Oldsmobil eAlero" moved a letter across the space
    (2026-12-03). A drawn name is written with its first letter raised, in capitals, in small letters or misspelt, never
    as a held-out name; a name holding a format character or the cell separator is cleaned or left out."""
    assert tc.split_of("Springfield") == tc.split_of("SPRINGFIELD") == tc.split_of("Springfield.")
    assert {tc.split_of(f"name {i}") for i in range(400)} == {"train", "calibration", "test"}
    wrong = tc.misspelt("France")
    assert wrong == tc.misspelt("France") and wrong not in (None, "France") and tc.misspelt("Abu") is None
    swapped = 0
    for i in range(300):
        name = f"Oldsmobile Alero {i}"
        wrong = tc.misspelt(name)
        if wrong is not None and len(wrong) == len(name):                 # two letters changed places: inside one word
            swapped += 1
            assert [sorted(word) for word in wrong.split(" ")] == [sorted(word) for word in name.split(" ")]
    assert swapped > 20
    names = [f"kolkata {i}" for i in range(60)]
    forms = [tc.styled(names, random.Random(seed), set()) for seed in range(60)]
    assert any(all(cell[0] == "K" and cell[1:8] == "olkata " for cell in form) for form in forms)
    assert any(all(cell.isupper() for cell in form) for form in forms)
    assert any(any(tc.fold(cell) != tc.fold(name) for cell, name in zip(form, names)) for form in forms)      # misspelt
    held = {tc.fold(tc.misspelt(form) or "") for name in names
            for form in (name, name.upper(), name.lower(), name[0].upper() + name[1:])}
    for seed in range(60):                               # every misspelling spells a held-out name: none is written
        assert all(tc.fold(cell) == tc.fold(name) for cell, name in zip(tc.styled(names, random.Random(seed), held), names))
    assert tc.clean("Autobianchi Bianchina Berlina" + chr(0x200E)) == "Autobianchi Bianchina Berlina"
    assert tc.clean("Buick Riviera (E-body; 1971-1973)") is None and tc.clean("18/36") is None and tc.clean("Élan") == "Élan"
    assert tc.clean("q18771518") is None and tc.clean("Educaci" + chr(0xFFFD) + "n") is None


def test_a_written_column_is_read_back_as_its_header_and_cells():
    assert tc.cells_of("Column A: Paris; Lyon; Nice") == ("Column A", ["Paris", "Lyon", "Nice"])
    assert tc.cells_of(": Paris; Lyon") == ("", ["Paris", "Lyon"])
    assert tc.plainly_written("Column A: Paris; Lyon; Nice") and not tc.plainly_written("Time: UTC: 9; 10; 11")
    assert not tc.plainly_written("x: " + "; ".join(str(i) for i in range(13)))


def test_a_drawn_columns_header_is_a_real_columns_or_a_blank_ones_name():
    """A third of the drawn columns were headed by their own label ("musician: ..."): the header gave the answer and
    no real column is headed "administrative territorial entity" (2026-12-03)."""
    draw = random.Random(3)
    made: dict[str, int] = {}
    real = ["Artist"] * 14 + ["Performer"] * 7
    for _n in range(400):
        header = tc.header_of(real, draw)
        made[header] = made.get(header, 0) + 1
    assert set(made) <= {"Artist", "Performer", "", *tc.NEUTRAL} and made["Artist"] > made["Performer"] > 0 and made[""] > 0
    assert made["Artist"] + made["Performer"] > 180                       # six in ten where the type has headers enough
    few = sum(tc.header_of(["Bank", "Lender"], draw) in ("Bank", "Lender") for _n in range(400))
    assert 0 < few < 60                                                   # two real headers head few of its columns
    assert {tc.header_of([], draw) for _n in range(200)} <= {"", *tc.NEUTRAL}


def test_a_real_cell_means_the_article_it_links_to():
    """Read by its name, "Carpet" was a village and "Wisconsin" under College a state (2026-12-03). A cell means the
    article one link of it names when the link's text is the cell's own or its head field; a flag's link has no text; a
    link to a section names no article; a name linked once is the same article where the table repeats it; a text
    linked to two articles is left unknown."""
    from training.kb_tables.typed_real import bare, key, linked
    page = """<table>
<tr><th>College</th><th>Venue</th></tr>
<tr><td><a href="//en.wikipedia.org/wiki/Wisconsin_Badgers_football" title="x">Wisconsin</a></td>
    <td><span><a href="//en.wikipedia.org/wiki/England"><img src="f.png"></a></span> <a href="//en.wikipedia.org/wiki/Liverpool">Liverpool</a> (Walton)<sup><a href="#cite_note-1">[1]</a></sup></td></tr>
<tr><td>Wisconsin</td><td><a href="//en.wikipedia.org/wiki/List_of_venues#Leeds">Leeds</a></td></tr>
<tr><td><a href="//en.wikipedia.org/wiki/Georgia_(U.S._state)">Georgia</a></td><td><a href="//en.wikipedia.org/wiki/File:Map.png">Map</a></td></tr>
<tr><td><a href="//en.wikipedia.org/wiki/Georgia_(country)">Georgia</a></td><td>Paris, <a href="//en.wikipedia.org/wiki/France">France</a></td></tr>
</table>"""
    found = linked(page)
    assert found == {"wisconsin": "Wisconsin Badgers football", "liverpool (walton)": "Liverpool"}
    assert key("Liverpool (Walton)[1]") == "liverpool (walton)"
    assert bare('"... Baby One More Time"') == "... Baby One More Time" and bare("Puma[93]") == "Puma"


TESTS = [
    test_a_type_is_sure_up_to_three_steps_unless_the_item_is_nearer_to_a_rival,
    test_a_type_never_fires_under_one_half,
    test_a_types_precision_is_the_one_under_which_real_columns_are_typed_best,
    test_a_row_of_the_knowledgebase_table_is_of_its_type_and_an_occupation_never_by_a_table,
    test_the_state_table_is_a_type_of_its_own_apart_from_us_state,
    test_a_columns_labels_are_what_its_cells_items_support,
    test_a_type_lies_under_another_by_the_class_graph,
    test_a_column_known_only_by_its_table_is_labelled_on_what_the_table_implies,
    test_a_name_is_on_one_side_of_the_split_and_is_written_as_a_sheet_may_write_it,
    test_a_written_column_is_read_back_as_its_header_and_cells,
    test_a_drawn_columns_header_is_a_real_columns_or_a_blank_ones_name,
    test_a_real_cell_means_the_article_it_links_to,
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
