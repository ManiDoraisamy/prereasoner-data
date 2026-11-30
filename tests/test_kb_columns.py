"""test_kb_columns.py — a request table's column joins a knowledgebase table by meaning (engine/kb_columns.py).

Registered in tests/run_all.py (a torch suite). Hermetic: a four-dimensional word index and a fake stock reader stand
in for bge-m3 and the knowledgebase's vectors, and a recording connection for PostgreSQL. It pins the contract: a
column joins a table only when the knowledgebase-table head (or, where the head is silent, the Decisions API) names it
AND half its distinct cells have a nearest word of that table; a cell reaches its nearest word when that word is its
own name or stands at the table's floor; and the word's own surface names the knowledgebase rows.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import numpy as np

import engine.kb_columns as kb
import engine.program.stock as stock
from engine.dataset_semantics import SYNTH_COLUMN_PREFIX

# The index: three countries, two cities. A cell's vector is set beside its word's.
WORDS = {"country": ["Germany", "India", "Japan"], "city": ["Lyon", "Paris"]}
AXES = {"India": 0, "Germany": 1, "Japan": 2, "Paris": 3, "Lyon": 3}


def _unit(vector):
    vector = np.asarray(vector, dtype=np.float32)
    return vector / np.linalg.norm(vector)


def _word_vector(surface):
    vector = np.zeros(4, dtype=np.float32)
    vector[AXES[surface]] = 1.0
    if surface == "Lyon":
        vector[2] = 0.5                       # Lyon and Paris share an axis, apart by Lyon's lean
    return _unit(vector)


CELLS = {"Inde": _unit([1.0, 0.25, 0.0, 0.0]),          # India by meaning: cosine 0.970
         "Allemagne": _unit([0.0, 1.0, 0.45, 0.0]),     # Germany, cosine 0.912
         "Xyzzy": _unit([0.3, 0.3, 0.3, 0.0]),          # nothing: 0.577 from each country
         "INDIA!": _unit([1.0, 0.0, 0.9, 0.9]),         # its own name, spelled otherwise, below the floor
         "Pariss": _unit([0.0, 0.0, 0.2, 1.0])}         # Paris, cosine 0.981


class _Reader:
    """The stock reader as engine/kb_columns.py reads it: encode() for cells, backbone.encode_texts() for the head."""

    def __init__(self):
        self.encoded = []
        reader = self

        class Backbone:
            @staticmethod
            def encode_texts(texts, max_tokens, batch):
                import torch
                return list(texts), torch.tensor(np.stack([reader._vector(text) for text in texts]))

        self.backbone = Backbone()

    @staticmethod
    def _vector(text):
        if text in CELLS:
            return CELLS[text]
        if text in AXES:
            return _word_vector(text)
        return _unit([0.0, 0.0, 0.0, 1.0]) if "Ville" in text else _unit([1.0, 1.0, 1.0, 1.0])

    def encode(self, texts):
        self.encoded.append(list(texts))
        return np.stack([self._vector(text) for text in texts])


def _data(folder: Path, floors=None):
    """A data folder holding a two-class head (country, none) and the four-dimensional word index."""
    weight = np.zeros((4, 2), dtype=np.float32)
    np.savez(folder / "kb_table_head.npz", weight=weight, bias=np.zeros(2, dtype=np.float32))
    (folder / "kb_table_head.json").write_text(json.dumps({"classes": ["country", "none"],
                                                            "thresholds": {"country": 0.5, "none": 0.5}}), encoding="utf-8")
    words = folder / "kb_words"
    words.mkdir()
    surfaces, rows, tables = [], [], {}
    for table in sorted(WORDS):
        start = len(surfaces)
        for surface in WORDS[table]:
            surfaces.append(surface)
            rows.append(_word_vector(surface))
        tables[table] = [start, len(surfaces)]
    matrix = np.stack(rows)
    scale = np.abs(matrix).max(axis=1) / 127.0
    np.save(words / "vectors.npy", np.round(matrix / scale[:, None]).astype(np.int8))
    np.save(words / "scale.npy", scale.astype(np.float32))
    (words / "words.json").write_text(json.dumps({"tables": tables, "surfaces": surfaces, "canonicals": surfaces,
                                                   "norms": [s.lower() for s in surfaces],
                                                   "floors": floors or {"country": 0.9, "city": 0.97}}), encoding="utf-8")
    return folder


class _Installed:
    """The fake reader installed as the process's stock reader, put back on exit."""

    def __enter__(self):
        self.held, stock._READER = stock._READER, _Reader()
        return stock._READER

    def __exit__(self, *exc):
        stock._READER = self.held


def test_a_cell_reaches_its_nearest_word_by_meaning():
    """'Inde' is India and 'Allemagne' Germany by meaning, at the country table's floor or more; a cell near no
    country reaches none; a cell whose nearest word is its own name spelled otherwise ('INDIA!') reaches it below the
    floor, as an exact lookup would."""
    with tempfile.TemporaryDirectory() as folder, _Installed():
        columns = kb.KbColumns(_data(Path(folder)))
        found = columns.nearest(["Inde", "Allemagne", "Xyzzy", "INDIA!"], "country")
    assert {cell: surface for cell, (surface, _sim) in found.items()} == {
        "Inde": "India", "Allemagne": "Germany", "INDIA!": "India"}, found
    assert found["INDIA!"][1] < 0.9 and found["Inde"][1] >= 0.9, found


def test_a_floor_is_its_tables_own():
    """The same cell meets one table's floor and misses a higher one: each table's floor is calibrated on its own
    words (training/kb_tables/calibrate.py)."""
    with tempfile.TemporaryDirectory() as folder, _Installed():
        strict = kb.KbColumns(_data(Path(folder), floors={"country": 0.95, "city": 0.97}))
        found = strict.nearest(["Inde", "Allemagne"], "country")
    assert set(found) == {"Inde"}, found


def test_a_cells_nearest_word_is_computed_once():
    """The share check and the cell matching read the same cells: the second asks the encoder for none of them."""
    with tempfile.TemporaryDirectory() as folder, _Installed() as reader:
        columns = kb.KbColumns(_data(Path(folder)))
        columns.nearest(["Inde", "Allemagne"], "country")
        columns.nearest(["Inde", "Allemagne", "Xyzzy"], "country")
        assert reader.encoded == [["Inde", "Allemagne"], ["Xyzzy"]], reader.encoded
        assert columns.share(["Inde", "Allemagne", "Xyzzy", "Inde"], "country") == 2 / 3


def test_the_head_names_a_table_only_at_its_threshold():
    """The head's table is the highest sigmoid at or over its threshold; none beats a table it outscores, and a column
    no class reaches is silent (None)."""
    with tempfile.TemporaryDirectory() as folder, _Installed():
        data = _data(Path(folder))
        weight = np.zeros((4, 2), dtype=np.float32)
        weight[3, 0] = 8.0                    # a column of cities' text scores country high (only to test the rule)
        np.savez(data / "kb_table_head.npz", weight=weight, bias=np.array([-5.0, -1.0], dtype=np.float32))
        columns = kb.KbColumns(data)
        named = columns.tables([("Ville", ["Paris", "Lyon"]), ("Customer", ["Ava", "Ben", "Cleo"])])
    assert named[0][0] == "country" and named[0][1] > 0.95, named
    assert named[1][0] is None, named


class _Route:
    """KbColumns as engine/knowledge_query.py _route_table reads it."""
    classes = ["country", "hospital", "human", "none"]

    def __init__(self, named, shares):
        self.named, self.shares, self.read = named, shares, []

    def tables(self, columns):
        self.read.extend(header for header, _cells in columns)
        return [self.named.get(header, (None, 0.9)) for header, _cells in columns]

    def share(self, cells, table):
        return self.shares[table]


def test_a_column_joins_when_both_checks_pass():
    """Pays is named country by the head and 3 in 4 of its cells match: a place route. Hospital is named hospital and
    3 in 5 match: a non-place join. Customer is silent, the Decisions API names it human, and 1 in 5 match: no join.
    The API is asked once, for the silent column alone; a numbers-only column and the engine's own currency column
    are never read."""
    from engine.knowledge_query import KnowledgeQuery

    reader = _Route({"Pays": ("country", 0.99), "Hospital": ("hospital", 0.8)},
                    {"country": 0.75, "hospital": 0.6, "human": 0.2})
    asked = []
    held = kb.kb_columns, kb.decide_tables
    kb.kb_columns = lambda: reader
    kb.decide_tables = lambda name, columns, classes: asked.append((name, [h for h, _c in columns], classes)) or ["human"]
    try:
        q = KnowledgeQuery.__new__(KnowledgeQuery)
        q.words = {"country": {}, "city": {}}
        table = {"name": "t", "columns": ["Pays", "Hospital", "Customer", "Amount", SYNTH_COLUMN_PREFIX + "currency"],
                 "rows": [["Inde", "Mayo Clinic", "Ava", "10", "EUR"], ["Allemagne", "Mercy Hospital", "Ben", "12", "EUR"],
                          ["Japon", "City Clinic", "Cleo", "7", "EUR"]]}
        routes, typing, entity_tables = q._route_table(table)
    finally:
        kb.kb_columns, kb.decide_tables = held
    assert routes == {("t", "Pays"): "country"}, routes
    assert entity_tables == {"Hospital": "hospital"}, entity_tables
    assert reader.read == ["Pays", "Hospital", "Customer"], reader.read
    assert asked == [("t", ["Customer"], reader.classes)], asked
    record = {item["column"]: item for item in typing}
    assert record["Customer"]["named_by"] == "decisions" and not record["Customer"]["joined"], record["Customer"]
    assert record["Pays"]["grounded_to"] == "country" and record["Hospital"]["grounded_to"] == "hospital", record


def test_the_decisions_fallback_answers_none_when_unavailable():
    """A table the Decisions API cannot answer for has no table for any of its silent columns; its answer otherwise
    names each column's most probable table, none as None."""
    import engine.llm as llm

    held = llm.decide
    try:
        def unavailable(state, questions):
            raise llm.LLMUnavailable("down")
        llm.decide = unavailable
        assert kb.decide_tables("t", [("a", ["x", "y", "z"]), ("b", ["1", "2", "3"])], ["country", "none"]) == [None, None]
        llm.decide = lambda state, questions: llm.Decision({"c0": {"country": 0.8, "none": 0.2},
                                                            "c1": {"country": 0.1, "none": 0.9}}, 0)
        assert kb.decide_tables("t", [("a", ["x", "y", "z"]), ("b", ["1", "2", "3"])], ["country", "none"]) == ["country", None]
    finally:
        llm.decide = held


def test_a_cell_meaning_leaves_unmatched_is_asked_of_the_decisions_api():
    """'Xyzzy' stands at no country's floor: the Decisions API chooses among its nearest countries (equally near, in the
    order of their names), its choice taken at
    DECIDE_FLOOR or more and none below; each (table, cell) is asked once a process, and a call that cannot be
    answered is asked again later. A cell meaning matches is never asked."""
    import engine.llm as llm

    asked = []

    def decide(state, questions):
        asked.append(sorted(q["instructions"].split('"')[1] for q in questions.values()))
        if len(asked) == 1:
            raise llm.LLMUnavailable("down")
        out = {}
        for name, question in questions.items():
            cell = question["instructions"].split('"')[1]
            best = "w1" if cell == "Xyzzy" else "w2"
            p = 0.9 if cell == "Xyzzy" else 0.6
            out[name] = {option: (p if option == best else (1 - p) / (len(question["criteria"]) - 1))
                         for option in question["criteria"]}
        return llm.Decision(out, 0)

    held = llm.decide
    llm.decide = decide
    try:
        with tempfile.TemporaryDirectory() as folder, _Installed():
            columns = kb.KbColumns(_data(Path(folder)))
            first = columns.match(["Inde", "Xyzzy", "Pariss"], "country")
            assert first == {"Inde": first["Inde"]}, first                 # the call failed: nothing chosen, nothing kept
            found = columns.match(["Inde", "Xyzzy", "Pariss"], "country")
            again = columns.match(["Xyzzy", "Pariss"], "country")
    finally:
        llm.decide = held
    assert asked == [["Pariss", "Xyzzy"], ["Pariss", "Xyzzy"]], asked
    assert {cell: surface for cell, (surface, _sim) in found.items()} == {"Inde": "India", "Xyzzy": "Germany"}, found
    assert {cell: surface for cell, (surface, _sim) in again.items()} == {"Xyzzy": "Germany"}, again


def test_the_decisions_api_chooses_among_entities_not_spellings():
    """'Londres' stood nearest London under five of its spellings ('London', 'London UK', 'London, UK', ...), the
    Decisions API spread its probability over them, none reached DECIDE_FLOOR, and the French cities' Europe total
    left London out (2026-11-30). A cell's options are its nearest entities, one a canonical name, each the nearest of
    its surfaces: London is one option, and the cell reaches the nearest of London's names."""
    import engine.llm as llm

    shown = []

    def decide(state, questions):
        out = {}
        for name, question in questions.items():
            shown.append(sorted(question["criteria"].values()))
            out[name] = {option: (0.9 if option == "w1" else 0.1 / (len(question["criteria"]) - 1))
                         for option in question["criteria"]}
        return llm.Decision(out, 0)

    held_decide, held_words, held_axes = llm.decide, dict(WORDS), dict(AXES)
    WORDS["city"] = ["London", "London, UK", "Lyon", "Paris"]
    AXES["London"] = AXES["London, UK"] = 2
    CELLS["Londres"] = _unit([0.0, 0.0, 1.0, 0.6])
    llm.decide = decide
    try:
        with tempfile.TemporaryDirectory() as folder, _Installed():
            data = _data(Path(folder))
            words = json.loads((data / "kb_words" / "words.json").read_text(encoding="utf-8"))
            words["canonicals"] = ["London" if s.startswith("London") else s for s in words["surfaces"]]
            (data / "kb_words" / "words.json").write_text(json.dumps(words), encoding="utf-8")
            found = kb.KbColumns(data).match(["Londres"], "city")
    finally:
        llm.decide = held_decide
        WORDS.clear(); WORDS.update(held_words)
        AXES.clear(); AXES.update(held_axes)
        CELLS.pop("Londres")
    names = [option for option in shown[0] if option.startswith("the city")]
    assert len(names) == len(set(names)) and sum("London" in option for option in names) == 1, shown
    assert found["Londres"][0] in ("London", "London, UK"), found


def test_a_share_the_first_cells_settle_reads_no_more():
    """A 12,165-row file's address columns, named streets by the head, each encoded 300 cells to find none of them a
    street (2026-11-30: 66 s of the table's preparation). The share is read on the first CHECK_FIRST cells of its draw
    and goes on only when they leave it unsettled; a settled column encodes no more."""
    import engine.llm as llm

    held = llm.decide
    llm.decide = lambda state, questions: llm.Decision({name: {option: (1.0 if option == "none" else 0.0)
                                                                for option in q["criteria"]}
                                                         for name, q in questions.items()}, 0)
    try:
        with tempfile.TemporaryDirectory() as folder, _Installed() as reader:
            columns = kb.KbColumns(_data(Path(folder)))
            addresses = [f"{n} Ogden Mills Plaza" for n in range(200)]
            assert columns.share(addresses, "country") == 0.0
            assert sum(len(batch) for batch in reader.encoded) == kb.CHECK_FIRST, [len(b) for b in reader.encoded]
            countries = ["Inde", "Allemagne"] * 3 + ["India", "Germany", "Japan"]
            assert columns.share(countries, "country") == 1.0           # every distinct cell read: fewer than the first
    finally:
        llm.decide = held


class _Recorder:
    """A preparation's connection: records each statement and answers it with ``rows``."""

    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def cursor(self):
        recorder = self

        class Cursor:
            def execute(self, sql, params=None):
                recorder.calls.append((sql, params))

            def fetchall(self):
                return list(recorder.rows)

        return Cursor()


class _Nearest:
    def __init__(self, found):
        self.found = found

    def match(self, cells, table):
        return {cell: self.found[cell] for cell in cells if cell in self.found}

    @staticmethod
    def norms(table, surfaces):
        return sorted(f"key:{surface}" for surface in surfaces)          # a stored key need not be the normalizer's


def test_a_words_rows_are_read_by_their_stored_key():
    """'Charite' is stored under the key 'charit', not what today's normalizer makes of it ('charite'), so a lookup by
    the normalized surface missed the row its own name matched and reported Charité unmatched (2026-11-30): a word's
    rows are read by the keys the index stores for it."""
    with tempfile.TemporaryDirectory() as folder, _Installed():
        data = _data(Path(folder))
        words = json.loads((data / "kb_words" / "words.json").read_text(encoding="utf-8"))
        words["norms"] = ["charit" if s == "India" else s.lower() for s in words["surfaces"]]
        (data / "kb_words" / "words.json").write_text(json.dumps(words), encoding="utf-8")
        columns = kb.KbColumns(data)
        assert columns.norms("country", ["India", "Germany", "Atlantis"]) == ["charit", "germany"]


def test_a_city_cell_names_the_cities_of_its_nearest_name():
    """'Pariss' takes the cities its nearest city name names, each once; the pair is the name's primary city, then the
    most populous. A cell with no nearest name has no candidates."""
    from engine.entities import EntityQuery

    connection = _Recorder([("Paris", "Q90", "France", True, 2100000), ("Paris", "Q90", "France", True, 2100000),
                            ("Paris", "Q830149", "United States", False, 25000)])
    held = kb.kb_columns
    kb.kb_columns = lambda: _Nearest({"Pariss": ("Paris", 0.98)})
    try:
        q = EntityQuery.__new__(EntityQuery)
        q._rconn = lambda: connection
        matches, named = q._city_matches(["Pariss", "Glenmont"])
        q._prepared = lambda table: type("P", (), {"columns": {"city": {"cells": matches}}})()
        pairs = q._city_pairs([{"name": "t", "columns": ["city"], "rows": [["Pariss"], ["Glenmont"]]}], "t", "city")
    finally:
        kb.kb_columns = held
    assert named == {"Paris": ["Q830149", "Q90"]} and list(matches) == ["Pariss"], (named, matches)
    assert [candidate[0] for candidate in matches["Pariss"]] == ["Q90", "Q830149"], matches
    assert pairs == [("Pariss", "Q90")], pairs
    sql, params = connection.calls[0]
    assert "surface = ANY" in sql and params[0] == "city" and params[2] == ["Paris"], (sql, params)


def test_the_matched_cities_vectors_are_encoded_without_a_database_read():
    """A table's preparation read the bge-small vectors of the city names its cells matched from knowledgebase."words":
    a cold read of 94 s for a 455-town column on production's knowledgebase (2026-11-30). They are the names' own
    bge-small vectors, encoded in process: one entry a name and a city it names, and no statement at all."""
    import engine.knowledge_query as knowledge_query
    from engine.prepared import encode_city_vector

    calls = []
    q = knowledge_query.KnowledgeQuery.__new__(knowledge_query.KnowledgeQuery)
    q._rconn = lambda: calls.append("connection") or None
    encoded = []

    class Embedder:
        @staticmethod
        def get():
            return Embedder

        @staticmethod
        def encode(texts):
            encoded.append(list(texts))
            return np.array([[1.0, 0.0, 0.0] if text == "Paris" else [0.0, 1.0, 0.0] for text in texts], dtype=np.float32)

    held = knowledge_query.Embedder
    knowledge_query.Embedder = Embedder
    try:
        entries = q._city_vectors({"Paris": ["Q830149", "Q90"], "Bombay": ["Q1156"]})
    finally:
        knowledge_query.Embedder = held
    assert not calls, "a database was read"
    assert encoded == [["Bombay", "Paris"]], encoded
    assert entries == [["bombay", "Q1156", encode_city_vector([0.0, 1.0, 0.0])],
                       ["paris", "Q830149", encode_city_vector([1.0, 0.0, 0.0])],
                       ["paris", "Q90", encode_city_vector([1.0, 0.0, 0.0])]], entries
    assert q._city_vectors({}) == [] and encoded == [["Bombay", "Paris"]], "nothing to encode for no name"


def test_a_non_place_cell_resolves_by_its_nearest_word():
    """A hospital cell takes the entity its nearest hospital word names; a name two entities share takes the
    primary one, then the lowest numeric qid, the same way every time (87 hospital names named two qids in
    production, 2026-10-02); a cell with no nearest word resolves to None."""
    from engine.knowledge_query import KnowledgeQuery

    connection = _Recorder([("Johns Hopkins Hospital", "Q1472068")])
    held = kb.kb_columns
    kb.kb_columns = lambda: _Nearest({"Johns Hopkns Hospital": ("Johns Hopkins Hospital", 0.97)})
    try:
        q = KnowledgeQuery.__new__(KnowledgeQuery)
        q._rconn = lambda: connection
        found = q._resolve_world_qids(["Johns Hopkns Hospital", "Xqzv Kpltr"], "hospital")
    finally:
        kb.kb_columns = held
    assert found == {"Johns Hopkns Hospital": "Q1472068", "Xqzv Kpltr": None}, found
    sql, params = connection.calls[0]
    assert "ORDER BY surface, is_primary IS TRUE DESC, length(qid), qid" in sql, sql
    assert params[0] == "hospital" and params[1] == ["key:Johns Hopkins Hospital"] and params[2] == ["Johns Hopkins Hospital"], params


def test_a_name_cell_takes_the_primary_canonical_name():
    """A country cell's canonical name is its nearest word's, the primary one where the word names two."""
    from engine.entities import EntityQuery

    connection = _Recorder([("India", "Republic of India", False), ("India", "India", True)])
    held = kb.kb_columns
    kb.kb_columns = lambda: _Nearest({"Inde": ("India", 0.97)})
    try:
        q = EntityQuery.__new__(EntityQuery)
        q._rconn = lambda: connection
        assert q._name_matches(["Inde", "Xyzzy"], "country") == {"Inde": "India"}
    finally:
        kb.kb_columns = held


_RECORD = {"table": "customers", "column": "city", "kind": "knowledgebase_table", "named_by": "head",
           "table_named": "city", "score": 0.99, "cell_share": 1.0, "joined": True, "grounded_to": "city"}


def test_the_typing_record_brackets_a_serve():
    """A serve opens the typing buffer, a table's preparation emits its records into it once a column, and taking
    them closes it: the next serve starts empty, and a record emitted outside a serve is dropped."""
    from engine.knowledge_query import KnowledgeQuery

    q = KnowledgeQuery.__new__(KnowledgeQuery)
    assert q.take_typing() == [], "no buffer open -> nothing captured"
    q._emit_typing([_RECORD])
    assert q._typing_run is None
    q.begin_typing()
    q._emit_typing([_RECORD])
    q._emit_typing([_RECORD])
    q._emit_typing([{**_RECORD, "column": "country"}])
    assert [(r["table"], r["column"]) for r in q.take_typing()] == [("customers", "city"), ("customers", "country")]
    assert q.take_typing() == [], "take clears the buffer"


def test_an_answer_carries_typing_only_when_a_column_was_typed():
    """A world answer surfaces its typing records; an own-data answer types nothing and carries none; a result that is
    not a dict passes through."""
    from engine.knowledge import KnowledgeReasoner

    reasoner = KnowledgeReasoner.__new__(KnowledgeReasoner)
    assert reasoner._attach_typing({"result": {"rows": [[2]]}}, [_RECORD]).get("typing") == [_RECORD]
    assert "typing" not in reasoner._attach_typing({"result": {"rows": [[883]]}}, [])
    assert reasoner._attach_typing(None, [_RECORD]) is None


def test_a_column_of_numbers_dates_or_true_false_names_no_entity():
    """Preparing a subscriptions export ran the encoder on every column, twice on most (2026-10-30): none of these
    names anything, and neither the head nor the knowledgebase is asked about them."""
    from engine.knowledge_typing import names_no_entity

    assert names_no_entity(["1", "2.5", "-3"])
    assert names_no_entity(["2026-01-01", "2026-02-03 12:00"])
    assert names_no_entity(["TRUE", "false", "True"])
    assert names_no_entity(["1", "2026-01-01", "TRUE"])
    assert not names_no_entity(["Paris", "1"])
    assert not names_no_entity(["Greater than 6 months", "3 to 6 months"])
    assert not names_no_entity(["NO", "SE"])             # country codes, not booleans


def test_a_city_cell_names_its_names_primary_city_then_the_most_populous():
    """Serving's pick among the cities a cell's city name names (engine/entities.py city_of, read by _city_pairs and
    the SemTab measurement): the name's primary city, then the most populous, whatever the cosine."""
    from engine.entities import city_of

    lexington = [["Q49241", "United States", False, 320_000, 0.99], ["Q1186285", "United States", True, 31_000, 0.91],
                 ["Q502270", "United States", True, 34_000, 0.80]]
    assert city_of(lexington) == "Q502270"
    assert city_of([["Q1", "France", False, 10, 0.9], ["Q2", "France", False, 20, 0.5]]) == "Q2"


def test_semtab_scores_as_semtab_publishes_them():
    """SemTab 2020's scores (regress/eval_sets.py, after its CEA_WD_Evaluator.py and CTA_WD_Evaluator.py): a cell is
    right for any of its QIDs, precision over the annotated targets and recall over all of them; a column scores 1 for
    its type, 0.8 ** d for an ancestor up to 5 levels up and 0.7 ** d for a descendant up to 3 levels down."""
    from regress import eval_sets

    truth = {("T", 1, 0): ("Q65", "Q18697180"), ("T", 2, 0): ("Q65",), ("T", 3, 0): ("Q90",), ("T", 4, 0): ("nil",)}
    score = eval_sets.semtab_cea_score(truth, {("T", 1, 0): "Q18697180", ("T", 2, 0): "Q84", ("U", 1, 0): "Q1"})
    assert (score["annotated"], score["right"], score["precision"], score["recall"]) == (2, 1, 0.5, 0.25), score
    ancestors = {"Q1549591": {"Q515": 1, "Q486972": 6}}
    descendants = {"Q515": {"Q1549591": 1, "Q200250": 4}, "Q5": {}}
    column = eval_sets.semtab_cta_column
    assert column(("Q515", "Q5"), "Q5", ancestors, descendants) == 1.0
    assert column(("Q1549591",), "Q515", ancestors, descendants) == 0.8
    assert column(("Q1549591",), "Q486972", ancestors, descendants) == 0.0          # an ancestor past five levels
    assert abs(column(("Q515",), "Q1549591", ancestors, descendants) - 0.7) < 1e-12
    assert column(("Q515",), "Q200250", ancestors, descendants) == 0.0              # a descendant past three levels
    cta = eval_sets.semtab_cta_score({("T", 0): ("Q1549591",), ("T", 1): ("Q5",)}, {("T", 0): "Q515"}, ancestors, descendants)
    assert (cta["annotated"], cta["score"], cta["exact"], cta["precision"], cta["recall"]) == (1, 0.8, 0, 0.8, 0.4), cta


TESTS = [
    test_a_city_cell_names_its_names_primary_city_then_the_most_populous,
    test_semtab_scores_as_semtab_publishes_them,
    test_a_cell_reaches_its_nearest_word_by_meaning,
    test_a_floor_is_its_tables_own,
    test_a_cells_nearest_word_is_computed_once,
    test_the_head_names_a_table_only_at_its_threshold,
    test_a_column_joins_when_both_checks_pass,
    test_the_decisions_fallback_answers_none_when_unavailable,
    test_a_cell_meaning_leaves_unmatched_is_asked_of_the_decisions_api,
    test_the_decisions_api_chooses_among_entities_not_spellings,
    test_a_share_the_first_cells_settle_reads_no_more,
    test_a_words_rows_are_read_by_their_stored_key,
    test_a_city_cell_names_the_cities_of_its_nearest_name,
    test_the_matched_cities_vectors_are_encoded_without_a_database_read,
    test_a_non_place_cell_resolves_by_its_nearest_word,
    test_a_name_cell_takes_the_primary_canonical_name,
    test_the_typing_record_brackets_a_serve,
    test_an_answer_carries_typing_only_when_a_column_was_typed,
    test_a_column_of_numbers_dates_or_true_false_names_no_entity,
]


def main() -> int:
    failed = 0
    for test in TESTS:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as error:  # noqa: BLE001 - report every failure
            failed += 1
            print(f"FAIL {test.__name__}: {type(error).__name__}: {error}")
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
