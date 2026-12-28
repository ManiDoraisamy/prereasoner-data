"""test_kb_columns.py — a request table's column joins a knowledgebase table by meaning (engine/kb_columns.py).

Registered in tests/run_all.py (a torch suite). Hermetic: a four-dimensional word index and a fake stock reader stand
in for bge-m3 and the knowledgebase's vectors, and a recording connection for PostgreSQL. It pins the contract: a
column joins a table only when the typed column head names it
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
AXES = {"India": 0, "Germany": 1, "Japan": 2, "Paris": 3, "Lyon": 3, "Kent": 0, "Tasmania": 1, "Victoria": 2}
# The states' index (``_stated``): a county in the table of the type the API names, the states in a table under it.
AREAS = {"administrative territorial entity": ["Kent"], "state": ["Tasmania", "Victoria"]}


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
         "Pariss": _unit([0.0, 0.0, 0.2, 1.0]),         # Paris, cosine 0.981
         "VIC": _unit([0.0, 0.45, 1.0, 0.0]),           # Victoria's code: cosine 0.912, under the states' floor
         "TAS": _unit([0.0, 1.0, 0.45, 0.0]),           # Tasmania's: 0.912
         "Ava": _unit([0.5, 0.5, 0.5, 0.5])}            # a person: 0.5 from every word


class _Reader:
    """The stock reader as engine/kb_columns.py reads it: encode() for cells, forward() for the head."""

    def __init__(self):
        self.encoded, self.cache = [], set()
        reader = self

        class Backbone:
            @staticmethod
            def encode_texts(texts, max_tokens, batch):
                import torch
                return list(texts), torch.tensor(np.stack([reader._vector(text) for text in texts]))

        self.backbone = Backbone()

    def forward(self, texts, *, max_tokens, batch):
        distinct = sorted(set(texts), key=lambda text: (len(text), text))
        return self.backbone.encode_texts(distinct, max_tokens, batch)

    @staticmethod
    def _vector(text):
        if text in CELLS:
            return CELLS[text]
        if text in AXES:
            return _word_vector(text)
        return _unit([0.0, 0.0, 0.0, 1.0]) if "Ville" in text else _unit([1.0, 1.0, 1.0, 1.0])

    def encode(self, texts):
        """Vectors through a cache, as the stock reader keeps them: ``encoded`` records each batch of texts it encoded."""
        fresh = [text for text in dict.fromkeys(texts) if text not in self.cache]
        if fresh:
            self.encoded.append(fresh)
            self.cache.update(fresh)
        return np.stack([self._vector(text) for text in texts])


def _data(folder: Path, floors=None, words=None):
    """A data folder holding a typed head of two types (country, and human, which has no table here) and the
    four-dimensional word index (``words``: its tables' words, WORDS unless given)."""
    held = words or WORDS
    weight = np.zeros((4, 2), dtype=np.float32)
    np.savez(folder / "kb_table_head.npz", weight=weight, bias=np.zeros(2, dtype=np.float32))
    (folder / "kb_table_head.json").write_text(json.dumps({"types": ["country", "human"],
                                                            "thresholds": {"country": 0.5, "human": 0.5},
                                                            "hierarchy": {}, "tables": {"country": "country"}}), encoding="utf-8")
    words = folder / "kb_words"
    words.mkdir()
    surfaces, rows, tables = [], [], {}
    for table in sorted(held):
        start = len(surfaces)
        for surface in held[table]:
            surfaces.append(surface)
            rows.append(_word_vector(surface))
        tables[table] = [start, len(surfaces)]
    matrix = np.stack(rows)
    scale = np.abs(matrix).max(axis=1) / 127.0
    np.save(words / "vectors.npy", np.round(matrix / scale[:, None]).astype(np.int8))
    np.save(words / "scale.npy", scale.astype(np.float32))
    (words / "words.json").write_text(json.dumps({"tables": tables, "surfaces": surfaces, "canonicals": surfaces,
                                                   "norms": [s.lower() for s in surfaces],
                                                   "floors": floors or {"country": 0.9, "city": 0.97},
                                                   "vectors": stock.vector_name(), "under": {}}), encoding="utf-8")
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


def _headless(folder: Path) -> Path:
    """A data folder of the Gemini Embedding 2 bundle's shape: the word index with its types' tables and no typed head."""
    data = _data(folder)
    (data / "kb_table_head.npz").unlink()
    (data / "kb_table_head.json").unlink()
    words_file = data / "kb_words" / "words.json"
    words = json.loads(words_file.read_text(encoding="utf-8"))
    words["types"] = {"country": "country", "city": "city"}
    words_file.write_text(json.dumps(words), encoding="utf-8")
    return data


def test_without_a_head_the_decisions_api_names_each_columns_table():
    """The Gemini Embedding 2 bundle holds no typed column head (2026-12-13): a column's table is the one the Decisions
    API names among the types with a table and none, a table's columns asked in one call and kept once a process.
    Contrast: a column the API names none of is listed no table; another table with the same columns is asked again."""
    import engine.llm as llm
    from tests.test_answer import FakeTransport

    def rule(name, question, state):
        text = next(column["text"] for column in state["columns"] if column["id"] == name)
        return {"country": 0.9} if "Inde" in text else {"none": 0.9}

    transport = FakeTransport(rule)
    held = llm.DECISIONS_TRANSPORT
    with tempfile.TemporaryDirectory() as folder, _Installed():
        columns = kb.KbColumns(_headless(Path(folder)))
        llm.DECISIONS_TRANSPORT = transport
        try:
            header_cells = [("Nation", ["Inde", "Allemagne"]), ("Score", ["x", "y"])]
            assert not columns.head
            assert columns.named("results", header_cells) == [[("country", 0.9)], []]
            assert columns.named("results", header_cells) == [[("country", 0.9)], []] and len(transport.bodies) == 1
            assert columns.tables(header_cells) == [("country", 0.9), (None, 0.0)] and len(transport.bodies) == 2
            criteria = transport.bodies[0]["questions"]["c0"]["criteria"]
            assert sorted(criteria) == ["city", "country", "none"], criteria
        finally:
            llm.DECISIONS_TRANSPORT = held


def _stated(folder: Path, under) -> Path:
    """A headless data folder (``_headless``) of four types with a table: administrative territorial entity, whose table
    holds a county; U.S. state, whose table is the states'; city and country. ``under`` is the bundle's type order."""
    data = _data(folder, floors={"administrative territorial entity": 0.96, "state": 0.93, "country": 0.9, "city": 0.97},
                 words={**WORDS, **AREAS})
    (data / "kb_table_head.npz").unlink()
    (data / "kb_table_head.json").unlink()
    words_file = data / "kb_words" / "words.json"
    words = json.loads(words_file.read_text(encoding="utf-8"))
    words["types"] = {"administrative territorial entity": "administrative territorial entity", "U.S. state": "state",
                      "city": "city", "country": "country"}
    words["under"] = under
    words_file.write_text(json.dumps(words), encoding="utf-8")
    return data


def _typed_as(answers):
    """A Decisions rule: a column's type by its header (``answers``: header -> {option: probability}, else none), and
    a cell's entity its first option when that is the state its code stands for, else none of them."""
    codes = {"VIC": "Victoria", "TAS": "Tasmania"}

    def rule(name, question, state):
        if "columns" in state:
            text = next(column["text"] for column in state["columns"] if column["id"] == name)
            return dict(answers.get(text.split(":")[0], {"none": 0.9}))
        cell = question["instructions"].split('"')[1]
        return {"w1": 0.9} if f'"{codes.get(cell)}"' in question["criteria"].get("w1", "") else {"none": 0.9}

    return rule


def test_a_type_the_api_names_lists_the_tables_under_it():
    """The owner's event entries (2026-12-22): a State column of 'VIC' is an administrative territorial entity to the
    Decisions API (.83; U.S. state .014, as an Australian state is no U.S. state), that type's table holds counties and
    no state, and the column was listed that one table: it joined nothing, and "customers from US" found no country.
    A named type lists its own table, then those of the types under it in the bundle's order, the likelier by the API
    first. Contrasts: country, likelier than U.S. state but not under the named type, is never listed; a type with
    nothing under it lists its own table alone; a column named none lists nothing; a bundle with no order lists the
    named type's table alone, as it did."""
    import engine.llm as llm
    from tests.test_answer import FakeTransport

    rule = _typed_as({"State": {"administrative territorial entity": 0.8, "country": 0.07, "city": 0.05, "U.S. state": 0.02},
                      "Nation": {"country": 0.9}})
    held = llm.DECISIONS_TRANSPORT
    header_cells = [("State", ["VIC", "TAS"]), ("Nation", ["Inde", "Allemagne"]), ("Score", ["x", "y"])]
    try:
        with tempfile.TemporaryDirectory() as folder, _Installed():
            llm.DECISIONS_TRANSPORT = FakeTransport(rule)
            columns = kb.KbColumns(_stated(Path(folder), {"administrative territorial entity": ["U.S. state", "city"]}))
            named = columns.named("entries", header_cells)
            first = columns.tables(header_cells)
            fields = columns.listings(header_cells)
        with tempfile.TemporaryDirectory() as folder, _Installed():
            llm.DECISIONS_TRANSPORT = FakeTransport(rule)
            alone = kb.KbColumns(_stated(Path(folder), {})).named("entries", header_cells)
    finally:
        llm.DECISIONS_TRANSPORT = held
    assert named == [[("administrative territorial entity", 0.8), ("city", 0.05), ("state", 0.02)],
                     [("country", 0.9)], []], named
    assert first == [("administrative territorial entity", 0.8), ("country", 0.9), (None, 0.0)], first
    assert fields == named, fields                  # a composite cell's field is listed as a column is
    assert alone == [[("administrative territorial entity", 0.8)], [("country", 0.9)], []], alone
    assert kb.named_type({"none": 0.6, "city": 0.4}) is None and kb.named_type(None) is None
    assert kb.named_type({"city": 0.5, "country": 0.5}) == "city"


def test_a_state_column_joins_the_states_under_the_type_the_api_names():
    """Serving's preparation on the owner's shape (2026-12-22), with no typed head: State is named an administrative
    territorial entity, whose table holds none of its cells; the states' table, under it, holds them (a code by the
    Decisions API's choice of the state it stands for), so the column joins the states and is a place route. Contrasts
    on the same table: County's cells are the named type's own words, so it joins that table and no table under it is
    read for it; Customer is named none and joins nothing; with no order in the bundle State joins nothing, as it did,
    its record the named type's table, unjoined."""
    import engine.llm as llm
    from engine.knowledge_query import KnowledgeQuery
    from tests.test_answer import FakeTransport

    rule = _typed_as({"State": {"administrative territorial entity": 0.8, "U.S. state": 0.02},
                      "County": {"administrative territorial entity": 0.9}})
    table = {"name": "entries", "columns": ["State", "County", "Customer"],
             "rows": [["VIC", "Kent", "Ava"], ["TAS", "Kent", "Ava"], ["Victoria", "Kent", "Ava"], ["VIC", "Kent", "Ava"]]}

    def route(under):
        held, held_columns = llm.DECISIONS_TRANSPORT, kb.kb_columns
        try:
            with tempfile.TemporaryDirectory() as folder, _Installed():
                reader = kb.KbColumns(_stated(Path(folder), under))
                llm.DECISIONS_TRANSPORT, kb.kb_columns = FakeTransport(rule), (lambda: reader)
                q = KnowledgeQuery.__new__(KnowledgeQuery)
                q.words = {"country": {}, "city": {}, "u_s_state": {}}
                routes, typing, entity_tables, _splits = q._route_table(table)
                return routes, {item["column"]: item for item in typing}, entity_tables
        finally:
            llm.DECISIONS_TRANSPORT, kb.kb_columns = held, held_columns

    routes, record, entity_tables = route({"administrative territorial entity": ["U.S. state"]})
    assert routes == {("entries", "State"): "u_s_state"}, routes
    assert record["State"]["table_named"] == "state" and record["State"]["joined"], record["State"]
    assert record["State"]["named_by"] == "decisions" and record["State"]["cell_share"] == 1.0, record["State"]
    assert record["State"]["score"] == 0.02, record["State"]
    assert entity_tables == {"County": "administrative territorial entity"}, entity_tables
    assert record["County"]["joined"] and record["County"]["score"] == 0.9, record["County"]
    assert "Customer" not in record, record
    routes, record, _entities = route({})
    assert routes == {}, routes
    assert record["State"]["table_named"] == "administrative territorial entity" and not record["State"]["joined"], record["State"]


def test_word_vectors_of_another_source_are_refused():
    """Vectors of two sources do not compare: the bundle names the source its words were encoded with, and an engine
    reading another refuses it at load. Contrast: the bundle of the configured source loads."""
    with tempfile.TemporaryDirectory() as folder, _Installed():
        data = _headless(Path(folder))
        kb.KbColumns(data)
        words_file = data / "kb_words" / "words.json"
        words = json.loads(words_file.read_text(encoding="utf-8"))
        words["vectors"] = "another-model/12"
        words_file.write_text(json.dumps(words), encoding="utf-8")
        try:
            kb.KbColumns(data)
        except RuntimeError as refused:
            assert "another-model/12" in str(refused), refused
        else:
            raise AssertionError("word vectors of another source were loaded")


def test_a_cell_in_no_latin_script_is_no_other_names_spelling():
    """Every name in no Latin script had one key, the empty one, so a cell counted as its nearest such word spelled
    otherwise and reached it under the floor: 'Казань' reached 'Москва' (2026-12-03). Each keeps its own letters as
    its key: 'МОСКВА' is Москва spelled otherwise and reaches it under the floor, 'Казань' is not and does not, and
    the word's rows are read by that key."""
    from unittest.mock import patch
    with patch.dict(WORDS, {"city": ["Lyon", "Paris", "Москва"]}), patch.dict(AXES, {"Москва": 1}),             patch.dict(CELLS, {"Казань": _unit([0.3, 1.0, 0.3, 0.0]), "МОСКВА": _unit([0.2, 1.0, 0.4, 0.0])}),             tempfile.TemporaryDirectory() as folder, _Installed():
        columns = kb.KbColumns(_data(Path(folder)))
        found = columns.nearest(["Казань", "МОСКВА", "—"], "city")
        assert columns.norms("city", ["Москва"]) == ["москва"]
    assert {cell: surface for cell, (surface, _sim) in found.items()} == {"МОСКВА": "Москва"}, found
    assert found["МОСКВА"][1] < 0.97, found


def test_the_word_vectors_are_promoted_alone_under_the_installed_head():
    """After the knowledgebase's words change, their vectors are published and installed alone (HEAD_DIR
    ``installed``): no head file moves, every table must have a floor, and every table the installed head joins must
    still have words."""
    from unittest.mock import patch

    from training.kb_tables import promote
    with tempfile.TemporaryDirectory() as installed, tempfile.TemporaryDirectory() as candidate:
        _data(Path(installed))
        (Path(installed) / "weights_manifest.json").write_text(json.dumps({
            "version": 1, "files": {"kb_table_head.npz": "a" * 64},
            "committed_artifacts": {"kb_table_head.json": {}}}), encoding="utf-8")
        folder = _data(Path(candidate))
        with patch.object(promote, "RUNTIME_DIR", Path(installed)):
            assert promote.gate(promote.INSTALLED, folder) == []
            assert sorted(promote._sources(promote.INSTALLED, folder)) == [
                "kb_words/scale.npy", "kb_words/vectors.npy", "kb_words/words.json"]
            words = json.loads((folder / "kb_words" / "words.json").read_text(encoding="utf-8"))
            del words["floors"]["city"]
            words["tables"]["nation"] = words["tables"].pop("country")
            words["floors"]["nation"] = words["floors"].pop("country")
            (folder / "kb_words" / "words.json").write_text(json.dumps(words), encoding="utf-8")
            assert promote.gate(promote.INSTALLED, folder) == [
                "'city' has no floor (training.kb_tables.calibrate)",
                "the installed head joins tables the vectors do not hold: country"], promote.gate(promote.INSTALLED, folder)


def test_vector_only_bundle_validates_words_without_a_typed_head():
    from unittest.mock import patch

    from training.kb_tables import promote
    with tempfile.TemporaryDirectory() as installed, tempfile.TemporaryDirectory() as candidate:
        folder = _data(Path(candidate))
        path = Path(installed) / "weights_manifest.json"
        files = {name: "a" * 64 for name in promote._sources(promote.INSTALLED, folder)}
        manifest = {"version": 1, "files": files}
        with patch.object(promote, "RUNTIME_DIR", Path(installed)):
            assert promote.gate(promote.INSTALLED, folder) == ["missing weights_manifest.json"]
            path.write_text(json.dumps(manifest), encoding="utf-8")
            assert promote.gate(promote.INSTALLED, folder) == []
            words_path = folder / "kb_words" / "words.json"
            words = json.loads(words_path.read_text(encoding="utf-8"))
            del words["floors"]["city"]
            words_path.write_text(json.dumps(words), encoding="utf-8")
            assert promote.gate(promote.INSTALLED, folder) == ["'city' has no floor (training.kb_tables.calibrate)"]

            files["kb_table_head.npz"] = "b" * 64
            path.write_text(json.dumps(manifest), encoding="utf-8")
            assert promote.gate(promote.INSTALLED, folder) == [
                "the manifest must declare both typed head files or neither"]
            manifest["committed_artifacts"] = {"kb_table_head.json": {}}
            path.write_text(json.dumps(manifest), encoding="utf-8")
            assert promote.gate(promote.INSTALLED, folder) == ["the installed head requires kb_table_head.json"]


def test_publish_uploads_what_the_pinned_revision_does_not_hold():
    """1f4021e5 wrote the new word vectors' hashes into the manifest at a revision that held the old ones. publish
    compared the candidate with the manifest's hashes, found every file the same, uploaded nothing and returned that
    revision; the release build then failed fetching them (CI on 04577d90, 2026-12-18). publish compares with what the
    repository holds at the revision (engine/fetch_weights.py published_digests): it uploads every file the revision
    does not hold, on top of the revision, and nothing when the revision holds them all."""
    import types
    from unittest.mock import patch

    from engine.artifact_provenance import sha256_file
    from training.kb_tables import promote
    revision = "6" * 40
    commits = []

    class Api:
        def __init__(self, token=None):
            pass

        def create_commit(self, **kwargs):
            commits.append(kwargs)
            return types.SimpleNamespace(oid="7" * 40)

    hub = types.SimpleNamespace(HfApi=Api, CommitOperationAdd=lambda path_in_repo, path_or_fileobj: path_in_repo)
    with tempfile.TemporaryDirectory() as installed, tempfile.TemporaryDirectory() as candidate:
        folder = _data(Path(candidate))
        names = sorted(promote._sources(promote.INSTALLED, folder))
        local = {name: sha256_file(folder / name) for name in names}
        (Path(installed) / "weights_manifest.json").write_text(json.dumps(
            {"repository": "prereasoner/prereasoner-weights", "revision": revision, "files": local}), encoding="utf-8")
        for held, uploaded in (({name: "0" * 64 for name in names}, names), (dict(local), [])):
            commits.clear()
            with patch.object(promote, "RUNTIME_DIR", Path(installed)), patch.dict(sys.modules, {"huggingface_hub": hub}), \
                    patch("engine.fetch_weights.published_digests", lambda repository, at, files: dict(held)):
                published = promote.publish(promote.INSTALLED, folder)
            assert [sorted(c["operations"]) for c in commits] == ([uploaded] if uploaded else []), commits
            assert published == ("7" * 40 if uploaded else revision), published
            assert all(c["parent_commit"] == revision for c in commits), commits


def test_the_bundle_carries_the_knowledgebases_type_order():
    """The order between types is the knowledgebase's own tree (knowledgebase."types": each type's parent), read by the
    export beside the words and written into the word bundle among the types a column is named as: U.S. state stands
    under administrative territorial entity, so a State column the Decisions API names the parent may join the states
    (2026-12-22). Contrasts: city, under urban settlement in that tree, is not under administrative territorial entity;
    a type with nothing under it is left out; a chain that returns to itself ends; a type no column is named as is not
    carried. An export without its order is refused, and so is a bundle without one or one naming a type it lacks."""
    from training.kb_tables import promote, vectors
    from training.kb_tables.export import order_path, type_order

    tree = [("Q35657", "U.S. state", "Q107390"), ("Q107390", "federated state", "Q56061"),
            ("Q56061", "administrative territorial entity", "Q1"), ("Q1", "territory", None),
            ("Q515", "city", "Q2"), ("Q2", "urban settlement", "Q1"), ("Q6256", "country", "Q1"),
            ("Q8", "loop", "Q9"), ("Q9", "loop back", "Q8")]
    order = type_order(tree)
    assert order["administrative territorial entity"] == ["U.S. state", "federated state"], order
    assert order["territory"] == ["U.S. state", "administrative territorial entity", "city", "country", "federated state",
                                  "urban settlement"], order
    assert "city" not in order and "U.S. state" not in order, order
    assert order["loop"] == ["loop back"] and order["loop back"] == ["loop"], order
    types = {"U.S. state": "state", "administrative territorial entity": "administrative territorial entity",
             "city": "city", "country": "country"}
    with tempfile.TemporaryDirectory() as folder:
        words_path = Path(folder) / "words.jsonl.gz"
        assert order_path(words_path) == Path(folder) / "words.order.json"
        try:
            vectors.type_order(words_path, types)
            raise AssertionError("an export without its type order was read")
        except SystemExit as refused:
            assert "words.order.json is missing" in str(refused), refused
        order_path(words_path).write_text(json.dumps({"under": order}), encoding="utf-8")
        assert vectors.type_order(words_path, types) == {"administrative territorial entity": ["U.S. state"]}
    with tempfile.TemporaryDirectory() as candidate:
        folder = _data(Path(candidate))
        words_file = folder / "kb_words" / "words.json"
        words = json.loads(words_file.read_text(encoding="utf-8"))
        assert promote.words_problems(folder) == []
        words["types"], words["under"] = {"country": "country"}, {"country": ["city"]}
        words_file.write_text(json.dumps(words), encoding="utf-8")
        assert promote.words_problems(folder) == ["the order between the types names a type no column is named as"]
        del words["under"]
        words_file.write_text(json.dumps(words), encoding="utf-8")
        assert promote.words_problems(folder) == [
            "the words hold no order between their types (training.kb_tables.vectors assemble: under)"]


def test_the_words_export_is_audited_before_the_vectors_are_built():
    """The vectors serve what the words hold. On 2026-12-03 the words held 25,676 cities named by their own item id
    ('Q22905' for Bradford), nearly every hospital's word twice, and names in no Latin script under the empty key;
    the vectors had been built from them unread. The export names each kind and writes nothing while one stands. A
    name that reads like an id but is none ('Q5', a band) passes."""
    from training.kb_tables.export import audit

    def word(surface, canonical, kind, qid, norm):
        return {"surface": surface, "canonical": canonical, "type": kind, "qid": qid, "norm": norm}

    sound = [word("Bradford", "Bradford", "city", "Q22905", "bradford"), word("Q5", "Q5", "musical group", "Q3926181", "q5"),
             word("Москва", "Moscow", "city", "Q649", "москва"), word("Bombay", "Mumbai", "city", "Q1156", "bombay"),
             word("Bradford", "Bradford", "city", "Q49198", "bradford"), word("—", "—", "type", None, None)]
    assert audit(sound) == [], audit(sound)
    failing = sound + [word("Q22905", "Q22905", "city", "Q22905", "q22905"), word("Yorkshire", "Q163", "state", "Q163", "yorkshire"),
                       word("Bombay", "Mumbai", "city", "Q1156", "bombay"), word("Казань", "Kazan", "city", "Q900", None),
                       word(None, "Kazan", "city", "Q900", None)]
    assert audit(failing) == [
        "a word has no key though its surface has one: 1 (e.g. ('city', 'Казань', 'Q900'))",
        "a word has no surface: 1 (e.g. ('city', None, 'Q900'))",
        "a word is stored twice for one item: 1 (e.g. ('city', 'Bombay', 'Q1156'))",
        "a word, or the name it stands for, is its own item's id: 2 (e.g. ('city', 'Q22905', 'Q22905'))"], audit(failing)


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
        assert columns.shares([(["Inde", "Allemagne", "Xyzzy", "Inde"], "country")]) == [2 / 3]
        assert reader.encoded == [["Inde", "Allemagne"], ["Xyzzy"]], reader.encoded


def test_a_columns_cells_are_searched_a_bounded_number_at_a_time():
    """The search for each cell's nearest words held a product, its negation and argpartition's indices for every
    missing cell at once, about 0.7 MB a cell: a column of 4,000 cells asked 3.7 GB of an 8 GiB instance. It reads
    SEARCH_CELLS cells at a time, and each cell's nearest words are those it has read alone."""
    cells = ["Inde", "Allemagne", "Xyzzy", "France", "Paris"]
    with tempfile.TemporaryDirectory() as folder, _Installed():
        data = _data(Path(folder))
        alone = kb.KbColumns(data)
        expected = {cell: alone._top([cell], "country")[cell] for cell in cells}
        held = kb.SEARCH_CELLS
        kb.SEARCH_CELLS = 2
        try:
            found = kb.KbColumns(data)._top(cells, "country")
        finally:
            kb.SEARCH_CELLS = held
    assert found == expected, (found, expected)


def test_the_head_names_a_table_only_at_its_threshold():
    """A type fires at or over its threshold; the column's table is that of the most specific fired type that has one,
    and a column no such type reaches names none (None). A type with no table (human here) is the column's type and
    joins nothing."""
    with tempfile.TemporaryDirectory() as folder, _Installed():
        data = _data(Path(folder))
        weight = np.zeros((4, 2), dtype=np.float32)
        weight[3, 0] = 8.0                    # a column of cities' text scores country high (only to test the rule)
        weight[3, 1] = 8.0
        np.savez(data / "kb_table_head.npz", weight=weight, bias=np.array([-5.0, -50.0], dtype=np.float32))
        columns = kb.KbColumns(data)
        named = columns.tables([("Ville", ["Paris", "Lyon"]), ("Customer", ["Ava", "Ben", "Cleo"])])
        assert columns.types_of([("Ville", ["Paris", "Lyon"])]) == ["country"]
        np.savez(data / "kb_table_head.npz", weight=weight, bias=np.array([-50.0, -5.0], dtype=np.float32))
        columns = kb.KbColumns(data)
        assert columns.types_of([("Ville", ["Paris", "Lyon"])]) == ["human"]
        assert columns.tables([("Ville", ["Paris", "Lyon"])]) == [(None, 0.0)]
    assert named[0][0] == "country" and named[0][1] > 0.95, named
    assert named[1] == (None, 0.0), named


def test_a_type_fires_at_one_half_whatever_its_fitted_cut():
    """The head in production holds cuts down to 3.7e-25: element's, 4.1e-13, fired element on the demo's customer
    tier (Bronze, Gold, Silver) at a sigmoid of 5e-6, and the tier joined the chemical elements (2026-12-08). A type
    fires at its cut, one half at least (engine/type_order.py fires_at): under one half the column is more likely not
    the type. A cut over one half stands as fitted."""
    from engine.type_order import fires_at
    with tempfile.TemporaryDirectory() as folder, _Installed():
        data = _data(Path(folder))
        meta = json.loads((data / "kb_table_head.json").read_text(encoding="utf-8"))
        meta["thresholds"] = {"country": 4.1e-13, "human": 0.9}
        (data / "kb_table_head.json").write_text(json.dumps(meta), encoding="utf-8")
        weight = np.zeros((4, 2), dtype=np.float32)
        weight[3, 0] = 25.0                   # the cities' text scores country sigmoid(25 - 24.5) = .62; the customers' 6e-6
        np.savez(data / "kb_table_head.npz", weight=weight, bias=np.array([-24.5, -50.0], dtype=np.float32))
        columns = kb.KbColumns(data)
        scores = columns.scores([("Customer", ["Ava", "Ben", "Cleo"])])[0]
        assert 1e-6 < scores["country"] < 1e-5, scores
        assert columns.fired([("Customer", ["Ava", "Ben", "Cleo"])]) == [{}]
        assert columns.candidates([("Customer", ["Ava", "Ben", "Cleo"])]) == [[]]
        assert columns.types_of([("Customer", ["Ava", "Ben", "Cleo"])]) == [None]
        assert columns.leans([("Customer", ["Ava", "Ben", "Cleo"])]) == [{}]
        assert columns.types_of([("Ville", ["Paris", "Lyon"])]) == ["country"]
    assert fires_at(4.1e-13) == 0.5 and fires_at(0.97) == 0.97


def test_a_column_takes_the_most_specific_type_that_fires():
    """'Herculano Borges; Hermann Helewegh' fires human and politician: politician lies under human, so the column is a
    politician's. Between unrelated types the higher sigmoid names it."""
    under = {"human": ["politician"], "administrative territorial entity": ["city"], "film": [], "song": []}
    assert kb.most_specific({"human": 0.99, "politician": 0.62}, under) == "politician"
    assert kb.most_specific({"administrative territorial entity": 0.9, "city": 0.7, "human": 0.4}, under) == "city"
    assert kb.most_specific({"film": 0.6, "song": 0.8}, under) == "song" and kb.most_specific({}, under) is None


class _Route:
    """KbColumns as engine/knowledge_query.py _route_table reads it, with a typed column head."""

    head = True

    def __init__(self, named, shares, more=None, lean=None, below=None):
        self.named, self.held, self.more, self.lean, self.read, self.asked = named, shares, more or {}, lean or {}, [], []
        self.below = below or {}                 # a type -> the tables listed after its own (KbColumns.listed)
        self.table_of = {"city": "city", "country": "country", "hospital": "hospital", "human": "human", "school": "school"}

    def candidates(self, columns):
        self.read.extend(header for header, _cells in columns)
        return [[self.named[header], *self.more.get(header, ())] if header in self.named else [] for header, _cells in columns]

    def leans(self, columns):
        return [dict(self.lean.get(header, {})) for header, _cells in columns]

    def scores(self, columns):
        return [dict(self.lean.get(header, {})) for header, _cells in columns]

    def listed(self, kind, scores):
        return [(self.table_of[kind], scores[kind]), *self.below.get(kind, ())]

    def listings(self, columns):
        return [found[:1] for found in self.candidates(columns)]

    def shares(self, columns):
        self.asked.extend(table for _cells, table in columns)
        return [self.held[table] for _cells, table in columns]


def test_a_column_joins_when_both_checks_pass():
    """Pays is named country by the head and 3 in 4 of its cells match: a place route. Hospital is named hospital and
    3 in 5 match: a non-place join. Customer is silent and the head leans to no type: it joins nothing, and no other
    model is asked about it (``test_a_column_the_head_leans_on_is_asked_of_the_decisions_api``). A numbers-only
    column and the engine's own currency column are never read."""
    from engine.knowledge_query import KnowledgeQuery

    reader = _Route({"Pays": ("country", 0.99), "Hospital": ("hospital", 0.8)},
                    {"country": 0.75, "hospital": 0.6, "human": 0.2})
    held = kb.kb_columns
    kb.kb_columns = lambda: reader
    try:
        q = KnowledgeQuery.__new__(KnowledgeQuery)
        q.words = {"country": {}, "city": {}}
        table = {"name": "t", "columns": ["Pays", "Hospital", "Customer", "Amount", SYNTH_COLUMN_PREFIX + "currency"],
                 "rows": [["Inde", "Mayo Clinic", "Ava", "10", "EUR"], ["Allemagne", "Mercy Hospital", "Ben", "12", "EUR"],
                          ["Japon", "City Clinic", "Cleo", "7", "EUR"]]}
        routes, typing, entity_tables, heads = q._route_table(table)
    finally:
        kb.kb_columns = held
    assert routes == {("t", "Pays"): "country"}, routes
    assert entity_tables == {"Hospital": "hospital"}, entity_tables
    assert heads == {}, heads                       # no column writes several values in a cell
    assert reader.read == ["Pays", "Hospital", "Customer"], reader.read
    record = {item["column"]: item for item in typing}
    assert "Customer" not in record and record["Pays"]["named_by"] == "head", record
    assert record["Pays"]["grounded_to"] == "country" and record["Hospital"]["grounded_to"] == "hospital", record


def test_a_column_the_head_leans_on_is_asked_of_the_decisions_api():
    """The head decides first; the Decisions API is its fallback where it is unsure. Place lists no table but leans to
    city (.62, under city's cut): the API, asked the column's type among every type with a table and none, names city,
    so the column is listed city and joins it, named by "decisions". Thing leans to hospital and the API names school:
    the two disagree, and Thing joins nothing. Customer neither fires nor leans: it is not asked. Pays fires country:
    the head's alone. One call asks the two leaning columns; where the head leans on nothing no call is sent. Over the
    frozen test columns, with the head in production, the API's type taken on every column the head lists no table for
    named 12 more right and 13 wrong, taken where the head leans to it 8 more right and 1 wrong
    (spider/results/RESULTS.md, 2026-12-08)."""
    import engine.llm as llm
    from engine.knowledge_query import KnowledgeQuery

    sent = []

    def decide(state, questions):
        sent.append([column["text"].split(":")[0] for column in state["columns"]])
        assert all(set(q["criteria"]) == {"city", "country", "hospital", "human", "school", "none"} for q in questions.values())
        answers = {"Place": "city", "Thing": "school"}
        out = {}
        for column in state["columns"]:
            best = answers[column["text"].split(":")[0]]
            out[column["id"]] = {option: (0.9 if option == best else 0.02) for option in questions[column["id"]]["criteria"]}
        return llm.Decision(out, 0)

    def route(lean):
        reader = _Route({"Pays": ("country", 0.99)}, {"country": 0.75, "city": 0.8, "hospital": 0.9, "school": 0.9}, lean=lean)
        held, held_decide = kb.kb_columns, llm.decide
        kb.kb_columns, llm.decide = (lambda: reader), decide
        try:
            q = KnowledgeQuery.__new__(KnowledgeQuery)
            q.words = {"country": {}, "city": {}}
            table = {"name": "t", "columns": ["Pays", "Place", "Thing", "Customer"],
                     "rows": [["Inde", "Gilroy", "Mayo Clinic", "Ava"], ["Allemagne", "Morgantown", "Lake School", "Ben"],
                              ["Japon", "Somerville", "Pine Office", "Cleo"]]}
            return q._route_table(table), reader
        finally:
            kb.kb_columns, llm.decide = held, held_decide

    (routes, typing, entity_tables, _splits), reader = route({"Place": {"city": 0.62}, "Thing": {"hospital": 0.55}})
    assert routes == {("t", "Pays"): "country", ("t", "Place"): "city"}, routes
    assert entity_tables == {}, entity_tables
    record = {item["column"]: item for item in typing}
    assert record["Place"]["named_by"] == "decisions" and record["Place"]["joined"], record["Place"]
    assert record["Pays"]["named_by"] == "head" and "Thing" not in record and "Customer" not in record, record
    assert sent == [["Place", "Thing"]], sent
    assert reader.asked == ["country", "city"], reader.asked
    sent.clear()
    (routes, typing, _entities, _splits), _reader = route({})
    assert routes == {("t", "Pays"): "country"} and sent == [], (routes, sent)


def test_a_leaning_column_the_api_names_lists_the_tables_under_its_type():
    """With the head: a column it leans on, and the API names as the head leans, is listed that type's table and then
    those of the types under it, as a column whose type fired is (``KbColumns.candidates``). Thing leans to hospital
    and the API names hospital; the hospitals' table holds one in ten of its cells and the table under it nine in ten,
    so it joins that one. Listed its own table alone it joined nothing (2026-12-22). Contrast: with nothing under the
    type, the column is recorded with the type's own table, unjoined."""
    import engine.llm as llm
    from engine.knowledge_query import KnowledgeQuery

    def decide(state, questions):
        return llm.Decision({column["id"]: {option: (0.9 if option == "hospital" else 0.02)
                                            for option in questions[column["id"]]["criteria"]}
                             for column in state["columns"]}, 0)

    def route(below):
        reader = _Route({}, {"hospital": 0.1, "school": 0.9}, lean={"Thing": {"hospital": 0.6}}, below=below)
        held, held_decide = kb.kb_columns, llm.decide
        kb.kb_columns, llm.decide = (lambda: reader), decide
        try:
            q = KnowledgeQuery.__new__(KnowledgeQuery)
            q.words = {"country": {}, "city": {}}
            table = {"name": "t", "columns": ["Thing"], "rows": [["Mayo Clinic"], ["Lake School"], ["Pine Office"]]}
            _routes, typing, entity_tables, _splits = q._route_table(table)
            return typing[0], entity_tables, reader.asked
        finally:
            kb.kb_columns, llm.decide = held, held_decide

    record, entity_tables, asked = route({"hospital": [("school", 0.2)]})
    assert entity_tables == {"Thing": "school"} and asked == ["hospital", "school"], (entity_tables, asked)
    assert record["table_named"] == "school" and record["joined"] and record["named_by"] == "decisions", record
    record, entity_tables, asked = route({})
    assert entity_tables == {} and asked == ["hospital"], (entity_tables, asked)
    assert record["table_named"] == "hospital" and not record["joined"] and record["score"] == 0.6, record


def test_the_head_leans_to_a_type_under_its_cut_at_one_half_or_more():
    """``leans``: the types with a table whose sigmoid is LIKELY (one half) or more and under the type's cut. A type
    that fires is no lean, and a type with no table (human here) is never one."""
    with tempfile.TemporaryDirectory() as folder, _Installed():
        data = _data(Path(folder))
        meta = json.loads((data / "kb_table_head.json").read_text(encoding="utf-8"))
        meta["thresholds"] = {"country": 0.9, "human": 0.9}
        (data / "kb_table_head.json").write_text(json.dumps(meta), encoding="utf-8")
        weight = np.zeros((4, 2), dtype=np.float32)
        weight[3] = 1.0                       # the cities' text: both types at sigmoid(1 - 0.6) = .599
        np.savez(data / "kb_table_head.npz", weight=weight, bias=np.array([-0.6, -0.6], dtype=np.float32))
        columns = kb.KbColumns(data)
        leaning = columns.leans([("Ville", ["Paris", "Lyon"]), ("Customer", ["Ava", "Ben", "Cleo"])])
        assert columns.candidates([("Ville", ["Paris", "Lyon"])]) == [[]]
        assert list(leaning[0]) == ["country"] and 0.59 < leaning[0]["country"] < 0.61, leaning
        assert leaning[1] == {}, leaning                # the customers' text: sigmoid(.5 - .6) = .475, under one half
        meta["thresholds"] = {"country": 0.55, "human": 0.9}
        (data / "kb_table_head.json").write_text(json.dumps(meta), encoding="utf-8")
        columns = kb.KbColumns(data)
        assert columns.leans([("Ville", ["Paris", "Lyon"])]) == [{}]
        assert columns.candidates([("Ville", ["Paris", "Lyon"])])[0][0][0] == "country"


def test_the_decisions_api_is_asked_about_every_columns_cells_at_once():
    """A hospital report's tab asked the Decisions API about its typed columns' unmatched cells one column after
    another, at every table each column was read on (fresh dev's FD-0278, 2026-12-10). The share check asks about every
    column of a stage at once: each call here waits for the other, so a column at a time the first waits alone and
    fails. Two columns of a round that hold the same values ask about a cell once; a column of other values asks for
    itself, the API reading the cell beside them."""
    import threading

    import engine.llm as llm

    def answer(questions):
        return llm.Decision({name: {option: (0.9 if option == "w1" else 0.1 / (len(question["criteria"]) - 1))
                                    for option in question["criteria"]} for name, question in questions.items()}, 0)

    barrier, tables, cells = threading.Barrier(2, timeout=5), [], []

    def both(state, questions):
        tables.append(state["knowledgebase table"])
        barrier.wait()
        return answer(questions)

    def plain(state, questions):
        cells.append(sorted(question["instructions"].split('"')[1] for question in questions.values()))
        return answer(questions)

    held = llm.decide
    try:
        with tempfile.TemporaryDirectory() as folder, _Installed():
            data = _data(Path(folder))
            llm.decide = both
            shares = kb.KbColumns(data).shares([(["Xyzzy"], "country"), (["Qqq"], "city")])
            llm.decide = plain
            found = kb.KbColumns(data).matches([(["Xyzzy", "Inde"], "country"), (["Inde", "Xyzzy", "Inde"], "country")])
            same = list(cells)
            del cells[:]
            apart = kb.KbColumns(data).matches([(["Xyzzy"], "country"), (["Xyzzy", "Inde"], "country")])
    finally:
        llm.decide = held
    assert sorted(tables) == ["city", "country"] and shares == [1.0, 1.0], (tables, shares)
    assert same == [["Xyzzy"]], same
    assert found[0].keys() == {"Xyzzy", "Inde"} and found[1].keys() == {"Xyzzy", "Inde"}, found
    assert sorted(cells) == [["Xyzzy"], ["Xyzzy"]], cells
    assert apart[0].keys() == {"Xyzzy"} and apart[1].keys() == {"Xyzzy", "Inde"}, apart


def test_a_column_joins_the_first_of_its_tables_whose_words_it_holds():
    """'Gilroy; Morgantown; Somerville' fires administrative territorial entity and not city (city's cut is high): the
    parent's table holds none of its cells, the table of city, which lies under it, holds them. A column joins the
    first of its tables, the likeliest first, of which half its cells are words; one that joins none is recorded with
    its likeliest table, unjoined. Read on the parent's table alone, 73,888 of SemTab's city cells joined nothing
    (2026-12-03)."""
    from engine.knowledge_query import KnowledgeQuery

    reader = _Route({"Town": ("administrative territorial entity", 0.97), "Thing": ("hospital", 0.9)},
                    {"administrative territorial entity": 0.0, "city": 0.92, "hospital": 0.1, "school": 0.2},
                    more={"Town": [("city", 0.21)], "Thing": [("school", 0.4)]})
    held = kb.kb_columns
    kb.kb_columns = lambda: reader
    try:
        q = KnowledgeQuery.__new__(KnowledgeQuery)
        q.words = {"country": {}, "city": {}}
        table = {"name": "t", "columns": ["Town", "Thing"],
                 "rows": [["Gilroy", "Mayo Clinic"], ["Morgantown", "Lake School"], ["Somerville", "Pine Office"]]}
        routes, typing, _entities, _splits = q._route_table(table)
    finally:
        kb.kb_columns = held
    assert routes == {("t", "Town"): "city"}, routes
    record = {item["column"]: item for item in typing}
    assert record["Town"]["table_named"] == "city" and record["Town"]["joined"], record["Town"]
    assert record["Thing"]["table_named"] == "hospital" and not record["Thing"]["joined"], record["Thing"]
    assert reader.asked == ["administrative territorial entity", "hospital", "city", "school"], reader.asked


def test_a_column_of_values_under_a_title_is_never_read():
    """A report's tab carries its title line in every column, so a column of figures holds one TEXT cell. Under half of
    its distinct cells are TEXT, so under half could ever be knowledgebase words: the head does not read it. A column half of whose distinct cells are TEXT is read. A hospital report's two tabs of 354 columns made
    the head read 696 columns and their cells; its first question ran past the request's deadline (2026-12-02)."""
    from engine.knowledge_query import KnowledgeQuery

    assert not kb.names_entities(["FINAL REPORT", "202", "118", "54", "77", "202"])
    assert kb.names_entities(["n/a", "12", "Closed", "40", "12"])            # two of four distinct cells: half
    assert not kb.names_entities(["", " "]) and not kb.names_entities(["2026-01-01", "TRUE", "3"])
    reader = _Route({"Hospital": ("hospital", 0.8)}, {"hospital": 0.75, "human": 0.0})
    held = kb.kb_columns
    kb.kb_columns = lambda: reader
    try:
        q = KnowledgeQuery.__new__(KnowledgeQuery)
        q.words = {"country": {}, "city": {}}
        table = {"name": "report", "columns": ["Hospital", "Beds", "Notes"],
                 "rows": [["FINAL REPORT", "FINAL REPORT", "FINAL REPORT"], ["Mayo Clinic", "202", "n/a"],
                          ["Mercy Hospital", "118", "40"], ["City Clinic", "54", "Closed"], ["Grace Hospital", "77", "12"]]}
        _routes, typing, entity_tables, _splits = q._route_table(table)
    finally:
        kb.kb_columns = held
    assert reader.read == ["Hospital", "Notes"], reader.read
    assert entity_tables == {"Hospital": "hospital"}, entity_tables
    assert [record["column"] for record in typing] == ["Hospital"], typing     # Notes: silent


def test_a_column_no_table_names_is_not_split():
    """A composite column is read as a row type only when the head names a table for it: one it names none for joins
    nothing, and its fields would qualify no entity. A hospital report's project descriptions ("Renovation,
    phase 2") were split field by field, the head reading each field, for no join (2026-12-02)."""
    from engine.knowledge_query import KnowledgeQuery

    reader = _Parts({"Birthplace": ("state", 0.99), "Birthplace 2": ("state", 0.99)}, {"state": 1.0})
    held = kb.kb_columns
    kb.kb_columns = lambda: reader
    try:
        q = KnowledgeQuery.__new__(KnowledgeQuery)
        q.words = {"country": {}, "city": {}, "u_s_state": {}}
        projects = ["Renovation, phase 2", "New wing, phase 1", "Roof, west side", "Boiler, east side"]
        table = {"name": "report", "columns": ["Birthplace", "Project"],
                 "rows": [[county, project] for county, project in zip(COUNTIES, projects)]}
        _routes, typing, _entities, splits = q._route_table(table)
    finally:
        kb.kb_columns = held
    assert sorted(splits) == ["Birthplace"], splits
    assert "Project 2" not in reader.read and "Birthplace 2" in reader.read, reader.read
    assert [record["column"] for record in typing] == ["Birthplace"], typing


def test_a_cell_meaning_leaves_unmatched_is_asked_of_the_decisions_api():
    """'Xyzzy' stands at no country's floor: the Decisions API chooses among its nearest countries (equally near, in the
    order of their names), its choice taken at
    DECIDE_FLOOR or more and none below; a column's cell is asked once a process, and a call that cannot be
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
            again = columns.match(["Pariss", "Xyzzy", "Inde"], "country")
            decided = columns.decided("country", ["Inde", "Xyzzy", "Pariss", "Qqq"])
    finally:
        llm.decide = held
    assert asked == [["Pariss", "Xyzzy"], ["Pariss", "Xyzzy"]], asked
    assert {cell: surface for cell, (surface, _sim) in found.items()} == {"Inde": "India", "Xyzzy": "Germany"}, found
    assert {cell: surface for cell, (surface, _sim) in again.items()} == {"Inde": "India", "Xyzzy": "Germany"}, again
    assert decided == {"Xyzzy": "Germany", "Pariss": None}, decided       # asked: its choice, or none; never asked: left out


def test_a_cells_choice_is_kept_for_its_columns_context():
    """'WA' among VIC, NSW and QLD is Western Australia; among CA, TX and NY it is Washington. The Decisions API is
    shown the column's other values, and its choice was kept by the table and the cell alone: the first sheet a
    process read decided the cell for every later one, and a list of American customers read after an Australian one
    had its 'WA' lines counted as Australia's (2026-12-22). A choice is kept for its column's context: another column
    asks for itself, the first column read again does not ask, and a column's share and its cells are read under one
    context, the column's own (``column_context``), whichever of its cells a call asks about."""
    import engine.llm as llm

    asked, contexts = [], []

    def decide(state, questions):
        context = state.get("other values of the column") or []
        asked.append(sorted(q["instructions"].split('"')[1] for q in questions.values()))
        contexts.append(tuple(context))
        best = "w1" if "Inde" in context else "w2"
        return llm.Decision({name: {option: (0.9 if option == best else 0.1 / (len(question["criteria"]) - 1))
                                    for option in question["criteria"]} for name, question in questions.items()}, 0)

    wide = [f"Zq{n:02d}" for n in range(kb.CHECK_FIRST + 8)]              # more cells than a share's first read
    held = llm.decide
    llm.decide = decide
    try:
        with tempfile.TemporaryDirectory() as folder, _Installed():
            columns = kb.KbColumns(_data(Path(folder)))
            indian = columns.match(["Xyzzy", "Inde"], "country")
            other = columns.match(["Xyzzy", "Pariss"], "country")
            again = columns.match(["Inde", "Xyzzy"], "country")
            latest = columns.decided("country", ["Xyzzy"])
            del asked[:], contexts[:]
            columns.shares([(wide, "country")])
            columns.match(wide, "country")
    finally:
        llm.decide = held
    names = {cell: surface for found in (indian, other) for cell, (surface, _sim) in found.items() if cell == "Xyzzy"}
    assert indian["Xyzzy"][0] != other["Xyzzy"][0], (indian, other)        # each column's own choice
    assert again["Xyzzy"] == indian["Xyzzy"] and latest == {"Xyzzy": other["Xyzzy"][0]}, (again, latest, names)
    # the wide column: every call shows the column's own context, and no cell is asked twice
    assert set(contexts) == {kb.column_context(wide)}, contexts
    assert sorted(cell for call in asked for cell in call) == sorted(wide), asked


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
            assert columns.shares([(addresses, "country")]) == [0.0]
            assert sum(len(batch) for batch in reader.encoded) == kb.CHECK_FIRST, [len(b) for b in reader.encoded]
            countries = ["Inde", "Allemagne"] * 3 + ["India", "Germany", "Japan"]
            assert columns.shares([(countries, "country")]) == [1.0]    # every distinct cell read: fewer than the first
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
    rows are read by the keys the index stores for it. The database need not be the export the vectors were built
    from: vectors that record 'charite' missed a seed's row still under 'charit', its name's key (2026-12-04). A
    surface's rows are read by its recorded keys, its own key and its canonical name's."""
    with tempfile.TemporaryDirectory() as folder, _Installed():
        data = _data(Path(folder))
        words = json.loads((data / "kb_words" / "words.json").read_text(encoding="utf-8"))
        words["norms"] = ["charit" if s == "India" else s.lower() for s in words["surfaces"]]
        (data / "kb_words" / "words.json").write_text(json.dumps(words), encoding="utf-8")
        columns = kb.KbColumns(data)
        assert columns.norms("country", ["India", "Germany", "Atlantis"]) == ["charit", "germany", "india"]
        words["canonicals"] = ["Bharat" if s == "India" else s for s in words["surfaces"]]
        (data / "kb_words" / "words.json").write_text(json.dumps(words), encoding="utf-8")
        assert kb.KbColumns(data).norms("country", ["India"]) == ["bharat", "charit", "india"]


def test_a_city_cell_names_the_cities_of_its_nearest_name():
    """'Pariss' takes the cities its nearest city name names, each once; the pair is the name's primary city, then the
    most populous. A cell with no nearest name has no candidates."""
    from engine.entities import EntityQuery

    connection = _Recorder([("Paris", "Q90", "France", True, 2100000, "Paris"), ("Paris", "Q90", "France", True, 2100000, "Paris"),
                            ("Paris", "Q830149", "United States", False, 25000, "Paris")])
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


def test_a_non_place_cell_resolves_by_its_nearest_word():
    """A hospital cell takes the entity its nearest hospital word names; a name two entities share takes the
    entity whose own name it is, then the primary one, then the lowest numeric qid, the same way every time (87 hospital
    names named two qids in production, 2026-10-02); a cell with no nearest word resolves to None."""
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
    assert "ORDER BY surface, canonical = surface DESC, is_primary IS TRUE DESC, length(qid), qid" in sql, sql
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


def test_a_columns_types_are_sql_types():
    """A cell's primitive type is an SQL type: INTEGER, NUMERIC, DATE, TIMESTAMP, BOOLEAN or TEXT. A column with no TEXT
    names nothing: preparing a subscriptions export ran the encoder on every column, twice on most (2026-10-30), and
    neither the head nor the knowledgebase is asked about such a column."""
    shares = kb.sql_type_shares
    assert shares(["1", "2", "-3"])["INTEGER"] == 1.0 and shares(["2.5", "1,004.25"])["NUMERIC"] == 1.0
    assert shares(["2026-01-01", "2026-02-03"])["DATE"] == 1.0 and shares(["2026-02-03 12:00"])["TIMESTAMP"] == 1.0
    assert shares(["TRUE", "false", "True"])["BOOLEAN"] == 1.0
    assert shares(["1", "2026-01-01", "TRUE", ""])["TEXT"] == 0.0
    assert shares(["Paris", "1"]) == {"INTEGER": 0.5, "NUMERIC": 0.0, "DATE": 0.0, "TIMESTAMP": 0.0, "BOOLEAN": 0.0, "TEXT": 0.5}
    assert shares(["Greater than 6 months", "3 to 6 months"])["TEXT"] == 1.0
    assert shares(["NO", "SE"])["TEXT"] == 1.0            # country codes, not booleans


def test_a_cells_sql_type_is_the_sheet_compilers_reading_of_it():
    """A cell is typed as the sheet compiler reads its value (engine/sheet/values.py), never by a second parser. Typed
    by the old parser, a day written 03/04/2005 was TEXT, so a column of them was read for a knowledgebase type; an
    amount in brackets or with a euro mark was TEXT, and 45% was INTEGER though the compiler reads 0.45. A month
    written as a word is TEXT: its name is the model's to read when the workbook loads (engine/program/dates.py)."""
    typed = kb.sql_type
    assert [typed(t) for t in ("03/04/2005", "4/2019", "2026-02-03T12:00Z", "01/02/2024 10:30")] == ["DATE", "DATE", "TIMESTAMP", "TIMESTAMP"]
    assert [typed(t) for t in ("(1,234)", "€5", "45%", "1e5", "007")] == ["INTEGER", "INTEGER", "NUMERIC", "INTEGER", "INTEGER"]
    assert [typed(t) for t in ("1.234,56 €", "1 234,50", "1'234.50", "1.234.567", "38,40,42", "3.0.800")] == ["NUMERIC", "NUMERIC", "NUMERIC", "INTEGER", "TEXT", "TEXT"]
    assert [typed(t) for t in ("Aug 1960", "Yes", "1/2", "12 kg", "2026-01-05 (Monday)")] == ["TEXT"] * 5
    assert not kb.names_entities(["03/04/2005", "04/04/2005", "05/04/2005"])


def test_a_columns_sql_type_is_its_family_widened_to_hold_every_cell():
    """The family most of a column's filled cells are in, then the type of it that holds them all: 12, 13.50 and 7 are
    NUMERIC (the old majority said INTEGER, which cannot hold 13.50). A cell of another family violates the column's
    type and does not retype it; a tie between families is TEXT."""
    column = kb.column_sql_type
    shares = kb.sql_type_shares
    assert column(shares(["12", "13.50", "7"])) == "NUMERIC" and column(shares(["12", "7", "N/A"])) == "INTEGER"
    assert column(shares(["2026-01-05", "2026-01-06", "2026-01-07 10:30"])) == "TIMESTAMP"
    assert column(shares(["Paris", "1"])) == "TEXT" and column(shares(["TRUE", "false"])) == "BOOLEAN"
    assert column(shares(["1984", "Gold", "Amadi"])) == "TEXT"


def test_a_surrogate_key_is_no_knowledgebase_type():
    """A column whose distinct cells are codes (order ids, 'C-001') is a PRIMARY KEY: a value with no meaning of its
    own, reached through the key and never read for a knowledgebase type. Names that are unique are no key, nor are
    repeated codes."""
    assert kb.key_role(["1001", "1002", "1003"]) == "PRIMARY KEY"
    assert kb.key_role(["C-001", "C-002", "C-003", "C-004"]) == "PRIMARY KEY"
    assert kb.key_role(["Algeria", "Ghana", "Poland"]) is None
    assert kb.key_role(["C-001", "C-001", "C-002"]) is None


def test_a_cells_written_form_is_read_by_its_characters():
    """A cell's parts are separated by punctuation that does not stand between two letters or digits, a currency
    symbol is a part of its own, and spaces never separate parts (SemTab's Tough Tables, 2026-12-01). Cells that write
    two values together split; a name holding a number, a hyphen or a doubled space does not."""
    parts = kb.cell_parts
    assert parts("Adair County, Kentucky") == ("P,P", ("Adair County", "Kentucky"))
    assert parts("Plymouth, Massachusetts") == ("P,P", ("Plymouth", "Massachusetts"))
    assert parts("$1,004,000") == ("SP", ("$", "1,004,000"))
    assert parts("Action Party (Italy)") == ("P(P)", ("Action Party", "Italy"))
    assert parts("12,500 km2 (4,800 sq mi)") == ("P(P)", ("12,500 km2", "4,800 sq mi"))
    assert parts("Peugeot 107") == ("P", ("Peugeot 107",))
    assert parts("New  Jersey") == ("P", ("New Jersey",))
    assert parts("BB-8") == ("P", ("BB-8",)) and parts("PG-13") == ("P", ("PG-13",))
    assert parts("O'Brien") == ("P", ("O'Brien",))


def test_a_vowel_sign_is_part_of_its_letter_not_a_separator():
    """Devanagari, Tamil and Thai write vowels as combining marks after their letters. Read as punctuation, they split
    one name into parts: "डानडोंग" (Dandong) was read as a composite cell whose entity was "डानड", and a column of
    Hindi city names as a row type (2026-12-03). A mark belongs to its letter."""
    parts = kb.cell_parts
    assert parts("डानडोंग") == ("P", ("डानडोंग",)) and parts("ग्वांगयुआन") == ("P", ("ग्वांगयुआन",))
    assert parts("சென்னை") == ("P", ("சென்னை",)) and parts("กรุงเทพมหานคร") == ("P", ("กรุงเทพมหานคร",))
    assert parts("दोहा, क़तर") == ("P,P", ("दोहा", "क़तर"))
    assert kb.head_field("Rock Island County, Illinois") == "Rock Island County" and kb.head_field("Puma[75]") == "Puma[75]"


def test_a_composite_column_is_typed_by_the_entity_its_cells_name():
    """A column of "Rock Island County, Illinois" is a column of counties: its type is read on each cell's head field,
    not on the states that qualify them. Read whole, the typed head named it a state on 5 SemTab columns (2026-12-03).
    A column most of whose cells write one part is read as it is."""
    counties = ["Rock Island County, Illinois", "Cochise County, Arizona", "Montgomery County, Texas"]
    assert kb.typing_text("", counties) == kb.column_text("", ["Rock Island County", "Cochise County", "Montgomery County"])
    assert kb.typing_text("City", ["Paris", "Lyon", "Nice, France"]) == kb.column_text("City", ["Paris", "Lyon", "Nice, France"])


def test_a_full_stop_after_a_letter_separates_no_part():
    """A column of "A. Nageswara Rao; N. T. Rama Rao; S. Balachander" was typed on "A; N; S", and "Mrs. Camille Stout" on
    "Mrs": the full stop was read as a separator, each cell as a composite, and its first part as its entity
    (2026-12-03). A stop that follows a letter or a digit abbreviates or ends its word; the comma still separates."""
    parts = kb.cell_parts
    assert parts("A. Nageswara Rao") == ("P", ("A. Nageswara Rao",)) and parts("Mrs. Camille Stout")[1] == ("Mrs. Camille Stout",)
    assert parts("St. Louis, Missouri") == ("P,P", ("St. Louis", "Missouri")) and parts("Al Unser, Jr.") == ("P,P", ("Al Unser", "Jr."))
    assert parts("U.S. Route 395")[0] == "P" and parts("1. FC Köln")[0] == "P" and parts("$1,004,000.50") == ("SP", ("$", "1,004,000.50"))
    assert parts("...") == ("...", ()) and parts(". x") == (".P", ("x",))
    names = ["A. Nageswara Rao", "N. T. Rama Rao", "S. Balachander", "Gemini Ganesan"]
    assert kb.typing_text("Co-Star", names) == kb.column_text("Co-Star", names)
    assert kb.head_field("St. Louis, Missouri") == "St. Louis"


class _Parts:
    """KbColumns as the split reads it: each part column's table by its header, each table's share, and the cells
    that are words of a table by meaning."""

    head = True

    def __init__(self, named, shares, words=(), below=None):
        self.named, self.held, self.words, self.read = named, shares, set(words), []
        self.below = below or {}                 # a table -> the tables listed after it (KbColumns.listings)

    def tables(self, columns):
        self.read.extend(header for header, _cells in columns)
        return [self.named.get(header, (None, 0.9)) for header, _cells in columns]

    def candidates(self, columns):
        return [[found] if found[0] else [] for found in self.tables(columns)]

    def listings(self, columns):
        return [[found, *self.below.get(found[0], ())] if found[0] else [] for found in self.tables(columns)]

    def leans(self, columns):
        return [{} for _column in columns]

    def shares(self, columns):
        return [self.held.get(table, 0.0) for _cells, table in columns]

    def nearest(self, cells, table):
        return {cell: (cell, 1.0) for cell in cells if cell in self.words}


COUNTIES = ["Adair County, Kentucky", "Abbeville County, South Carolina", "Gila County, Arizona", "Nez Perce County, Idaho"]


def test_a_composite_column_is_a_row_type_only_when_a_field_has_a_type():
    """A county column's second field is states (a knowledgebase type): the column is a row type, each cell's head
    field its county and its state field qualifying it. A column of names written 'Surname, Given' has fields of no
    type: it is read whole. A money column's first field is a currency: its head field is the amount, an SQL NUMERIC.
    Cells that are themselves words of the table the head names for the whole column ('Washington, DC' among cities)
    are names, not rows."""
    reader = _Parts({"County 2": ("state", 0.99)}, {"state": 1.0})
    split = kb.read_split(reader, "County", COUNTIES, "state")
    assert split["share"] == 1.0 and split["forms"][0]["form"] == "P,P", split
    assert reader.read == ["County 2"], reader.read        # the head field is the column's own: read by its SQL type alone
    assert split["forms"][0]["fields"] == [{"type": "TEXT"}, {"type": "state", "share": 1.0}], split
    assert split["heads"]["Adair County, Kentucky"] == "Adair County", split
    assert split["qualifiers"]["Adair County, Kentucky"] == [("state", "Kentucky")], split
    assert kb.read_split(_Parts({}, {}), "Name", ["Smith, John", "Jones, Mary", "Brown, Ann"], None) is None
    money = kb.read_split(_Parts({}, {}), "GDP", ["$11,800", "$159,000", "$2,949.57"], None)
    assert money["forms"][0]["fields"] == [{"type": "currency"}, {"type": "NUMERIC"}], money
    assert money["heads"]["$159,000"] == "159,000" and money["qualifiers"] == {}, money
    cities = ["Washington, DC", "Saint Paul, MN", "Fort Worth, TX"]
    assert kb.read_split(_Parts({"City 2": ("state", 0.99)}, {"state": 1.0}), "City", cities, "city")["share"] == 1.0
    named = _Parts({"City 2": ("state", 0.99)}, {"state": 1.0}, words=cities)
    assert kb.read_split(named, "City", cities, "city") is None            # the same column, its cells city words


def test_a_composite_cells_field_is_typed_by_the_first_listed_table_that_holds_it():
    """'Geelong, VIC': the Decisions API names the state field an administrative territorial entity, whose table holds
    no state; U.S. state lies under it and holds every value. A field is typed as a column joins a table
    (``join_columns``): the first of its listed tables (``listings``) of which half its values are words. Read on its
    likeliest table alone, the field had no type, the cell was no row, and a City column so written joined nothing
    (2026-12-22). A field no listed table holds half of stays untyped, and the cell is read whole."""
    cities = ["Geelong, VIC", "Cairns, QLD", "Newcastle, NSW"]
    listed = {"City 2": ("administrative territorial entity", 0.75)}
    below = {"administrative territorial entity": [("state", 0.02)]}
    reader = _Parts(listed, {"administrative territorial entity": 0.0, "state": 1.0}, below=below)
    split = kb.read_split(reader, "City", cities, "city")
    assert split and split["forms"][0]["fields"] == [{"type": "TEXT"}, {"type": "state", "share": 1.0}], split
    assert split["heads"]["Geelong, VIC"] == "Geelong" and split["qualifiers"]["Cairns, QLD"] == [("state", "QLD")], split
    short = _Parts(listed, {"administrative territorial entity": 0.0, "state": 0.2}, below=below)
    assert kb.read_split(short, "City", cities, "city") is None


def test_a_county_column_joins_the_state_table_through_its_state_field():
    """SemTab's Tough Tables, table G04AXW0O (2026-12-01): a column of 'Adair County, Kentucky' cells and plain states
    joined the state table because each county was read as its state. Named state, as a row type it joins the state
    table through its state field, so a question by state counts each county in its state, and the column's typing
    says it is composite with a state field. A column of one value a cell is read as before."""
    from engine.knowledge_query import KnowledgeQuery

    reader = _Parts({"Birthplace": ("state", 0.99), "Birthplace 2": ("state", 0.99), "City": ("city", 0.99)},
                    {"state": 1.0, "city": 1.0})
    held = kb.kb_columns
    kb.kb_columns = lambda: reader
    try:
        q = KnowledgeQuery.__new__(KnowledgeQuery)
        q.words = {"country": {}, "city": {}, "u_s_state": {}}
        table = {"name": "people", "columns": ["Birthplace", "City", "Order"],
                 "rows": [[county, city, f"ORD-{n}"] for n, (county, city)
                          in enumerate(zip(COUNTIES + ["Ohio"], ["Columbia", "Abbeville", "Globe", "Lewiston", "Akron"]))]}
        routes, typing, entity_tables, splits = q._route_table(table)
    finally:
        kb.kb_columns = held
    assert routes == {("people", "Birthplace"): "u_s_state", ("people", "City"): "city"}, routes
    assert entity_tables == {}, entity_tables
    assert splits["Birthplace"]["heads"] == {cell: cell.split(",")[0] for cell in COUNTIES}, splits
    record = {item["column"]: item for item in typing}
    assert record["Birthplace"]["composite"] == 0.8 and record["Birthplace"]["row_type"][0]["fields"][1]["type"] == "state"
    assert "composite" not in record["City"], record["City"]
    assert record["Order"]["key"] == "PRIMARY KEY" and not record["Order"]["joined"], record["Order"]


def _prepared_city(q, cities, required, references, context_column=None):
    """prepare_table over one city column 'Town' (and, with ``context_column``, a country column beside it)."""
    import engine.knowledge_query as knowledge_query
    q._city_countries = lambda qids: {}
    q._city_vectors = lambda named: []
    q._reached_rows = lambda table, qids: None
    q._references = lambda table, qids: {qid: references.get(qid, set()) for qid in qids}
    held = knowledge_query.read_labels
    knowledge_query.read_labels = lambda qids: {}
    try:
        return q.prepare_table(cities)
    finally:
        knowledge_query.read_labels = held


def test_a_composite_city_is_the_city_its_other_fields_name():
    """'Plymouth, Massachusetts' (SemTab, table OSW6TAGK: 256 cells read as Plymouth, England) is the Plymouth whose
    knowledgebase row names Massachusetts, the entity its state field names; each match is kept under the whole cell.
    A cell whose fields name a region every candidate's row names another of matches nothing; a candidate whose row
    names no region at all is neither confirmed nor refuted, and stands when none is confirmed."""
    from engine.knowledge_query import KnowledgeQuery

    cells = ["Plymouth, Massachusetts", "Salem, Massachusetts", "Plymouth, Ohio"]
    q = KnowledgeQuery.__new__(KnowledgeQuery)
    split = {"heads": {cell: cell.split(",")[0] for cell in cells},
             "qualifiers": {cell: [("state", cell.split(", ")[1])] for cell in cells}}
    q._route_table = lambda table: ({("towns", "Town"): "city"}, [], {}, {"Town": split})
    q._qualifiers = lambda splits: {"Town": {cell: {("state", "Q771")} if "Massachusetts" in cell else {("state", "Q1397")}
                                             for cell in cells}}
    q._kind_qids = lambda kind: {"Q771", "Q1397", "Q21"}
    q._city_matches = lambda values: ({"Plymouth": [["Q43382", "United Kingdom", True, 267918, 1.0],
                                                    ["Q326295", "United States", False, 61217, 1.0]],
                                       "Salem": [["Q54140", "United States", True, 44000, 1.0]]}, {})
    record = _prepared_city(q, {"name": "towns", "columns": ["Town"], "rows": [[cell] for cell in cells]}, None,
                            {"Q43382": {"Q145", "Q21"}, "Q326295": {"Q30", "Q771"}, "Q54140": {"Q30", "Q771"}})
    town = record["columns"]["Town"]
    assert [c[0] for c in town["cells"]["Plymouth, Massachusetts"]] == ["Q326295"], town
    assert town["identity"] == {"Plymouth, Massachusetts": "Q326295", "Plymouth, Ohio": None, "Salem, Massachusetts": "Q54140"}
    assert "Plymouth, Ohio" not in town["cells"], town
    # a candidate whose row holds no region yet is neither confirmed nor refuted: it stands when none is confirmed
    assert q._keyed(["Q43382", "Q9"], {("state", "Q1397")}, {"Q43382": {"Q145", "Q21"}, "Q9": {"Q30"}}) == ["Q9"]


def test_a_city_is_the_city_its_rows_country_names():
    """'Birmingham' beside 'United States' (SemTab, table G04AXW0O: 941 cells read as Birmingham, England) is the
    Birmingham whose knowledgebase row names the United States, once the country column is a key of the city column:
    rows whose single candidate city lies in the row's country agree. Each (city, row's country) pair keeps its city
    for the row-by-row join, and the city cell its pick in most of its rows."""
    from engine.entities import EntityQuery
    from engine.knowledge_query import KnowledgeQuery

    rows = [["Birmingham", "United States"], ["Columbia", "United States"], ["Akron", "United States"],
            ["Lowell", "United States"], ["Birmingham", "United States"]]
    q = KnowledgeQuery.__new__(KnowledgeQuery)
    q._route_table = lambda table: ({("people", "City"): "city", ("people", "Country"): "country"}, [], {}, {})
    q._qualifiers = lambda splits: {}
    q._name_matches = lambda values, kind: {value: value for value in values}
    q._canonical_names = lambda kind, keys: {key: {"country": key, "qid": "Q30" if key == "United States" else None} for key in keys}
    candidates = {"Birmingham": [["Q2256", "United Kingdom", True, 1137100, 1.0], ["Q79867", "United States", False, 200733, 1.0]],
                  "Columbia": [["Q38453", "United States", True, 136000, 1.0]], "Akron": [["Q163132", "United States", True, 190000, 1.0]],
                  "Lowell": [["Q49162", "United States", True, 115000, 1.0]]}
    q._city_matches = lambda values: ({value: candidates[value] for value in values if value in candidates}, {})
    record = _prepared_city(q, {"name": "people", "columns": ["City", "Country"], "rows": rows}, None,
                            {"Q2256": {"Q145"}, "Q79867": {"Q30"}, "Q38453": {"Q30"}, "Q163132": {"Q30"}, "Q49162": {"Q30"}})
    city = record["columns"]["City"]
    assert city["context"]["column"] == "Country" and city["context"]["share"] == 1.0, city
    assert ["Birmingham", "United States", "Q79867"] in city["context"]["pairs"], city
    assert [c[0] for c in city["cells"]["Birmingham"]] == ["Q79867"], city
    q._prepared = lambda table: type("P", (), {"columns": record["columns"]})()
    table = {"name": "people", "columns": ["City", "Country"], "rows": rows}
    assert EntityQuery._city_pairs(q, [table], "people", "City")[0] == ("Akron", "Q163132")
    assert dict(EntityQuery._city_pairs(q, [table], "people", "City"))["Birmingham"] == "Q79867"
    assert q.context_column([table], "people", "City") == "Country"
    assert (("Birmingham", "United States"), "Q79867") in q._city_disamb_pairs([table], "people", "City", "Country")


def test_a_city_is_narrowed_by_every_key_of_its_row_and_pinned_on_the_finest():
    """'Springfield' beside 'Massachusetts' and 'United States' (SemTab, table G04AXW0O: 36 cells read as Springfield,
    Missouri) is the Springfield whose knowledgebase row names Massachusetts. The country column agreed on every row and
    the state column on fewer (a city whose region the knowledgebase does not hold confirms no state), so the country
    alone was the row's key, and it holds every American Springfield. Every key column narrows the candidates, the
    state's first, and the join pins each city on the state, the key naming the most entities; the country still
    separates a Georgetown whose region is not held."""
    from engine.entities import EntityQuery
    from engine.knowledge_query import KnowledgeQuery

    rows = [["Springfield", "Massachusetts", "United States"], ["Springfield", "Missouri", "United States"],
            ["Akron", "Ohio", "United States"], ["Lowell", "Massachusetts", "United States"],
            ["Springfield", "Massachusetts", "United States"], ["Georgetown", "Demerara-Mahaica", "Guyana"]]
    states = {"Massachusetts": "Q771", "Missouri": "Q1581", "Ohio": "Q1397", "Demerara-Mahaica": "Q1191993"}
    countries = {"United States": "Q30", "Guyana": "Q734", "Malaysia": "Q833"}
    q = KnowledgeQuery.__new__(KnowledgeQuery)
    q._route_table = lambda table: ({("people", "City"): "city", ("people", "State"): "u_s_state",
                                     ("people", "Country"): "country"}, [], {}, {})
    q._qualifiers = lambda splits: {}
    q._name_matches = lambda values, kind: {value: value for value in values}
    q._canonical_names = lambda kind, keys: {key: {"country": key, "qid": {**states, **countries}.get(key)} for key in keys}
    q._kind_qids = lambda kind: set((states if kind == "state" else countries).values())
    candidates = {"Springfield": [["Q135615", "United States", False, 169176, 1.0], ["Q49158", "United States", False, 155929, 1.0]],
                  "Akron": [["Q163132", "United States", True, 190000, 1.0]], "Lowell": [["Q49162", "United States", True, 115000, 1.0]],
                  "Georgetown": [["Q11180", "Malaysia", False, 708127, 1.0], ["Q10715", "Guyana", False, 118363, 1.0]]}
    q._city_matches = lambda values: ({value: candidates[value] for value in values if value in candidates}, {})
    references = {"Q135615": {"Q30", "Q1581"}, "Q49158": {"Q30", "Q771"}, "Q163132": {"Q30", "Q1397"},
                  "Q49162": {"Q30", "Q771"}, "Q11180": {"Q833"}, "Q10715": {"Q734"}}
    table = {"name": "people", "columns": ["City", "State", "Country"], "rows": rows}
    record = _prepared_city(q, table, None, references)
    context = record["columns"]["City"]["context"]
    assert context["column"] == "State", context
    assert ["Springfield", "Massachusetts", "Q49158"] in context["pairs"], context
    assert ["Springfield", "Missouri", "Q135615"] in context["pairs"], context
    assert ["Georgetown", "Demerara-Mahaica", "Q10715"] in context["pairs"], context
    q._prepared = lambda table: type("P", (), {"columns": record["columns"]})()
    assert q.context_column([table], "people", "City") == "State"
    pinned = dict(q._city_disamb_pairs([table], "people", "City", "State"))
    assert pinned[("Springfield", "Massachusetts")] == "Q49158" and pinned[("Springfield", "Missouri")] == "Q135615"
    assert dict(EntityQuery._city_pairs(q, [table], "people", "City"))["Springfield"] == "Q49158"


def test_a_party_is_the_party_its_rows_country_names():
    """'Republican People's Party' beside 'Turkey' (SemTab, table 8QA9EYPI: read as the Dutch party of that name) is
    the party whose knowledgebase row names Turkey, once the country column is a key of the party column: a column of
    any knowledgebase type is tied to its row's country as a city column is. Without the Turkish party the Dutch one is
    refuted by the row's country, and the cell names none."""
    import engine.knowledge_query as knowledge_query
    from engine.knowledge_query import KnowledgeQuery

    rows = [["Republican People's Party", "Turkey"], ["Republican People's Party", "Turkey"], ["Labour Party", "Norway"],
            ["Centre Party", "Sweden"], ["Venstre", "Denmark"]]
    countries = {"Turkey": "Q43", "Norway": "Q20", "Sweden": "Q34", "Denmark": "Q35"}
    q = KnowledgeQuery.__new__(KnowledgeQuery)
    q._route_table = lambda table: ({("ministers", "Country"): "country"}, [], {"Party": "political party"}, {})
    q._qualifiers = lambda splits: {}
    q._type_qid = lambda label: "Q7278"
    q._name_matches = lambda values, kind: {value: value for value in values}
    q._canonical_names = lambda kind, keys: {key: {"country": key, "qid": countries.get(key)} for key in keys}
    q._world_candidates = lambda values, label: {value: {"Republican People's Party": ["Q14256409", "Q19079"],
                                                         "Labour Party": ["Q1092"], "Centre Party": ["Q1124"],
                                                         "Venstre": ["Q1131"]}.get(value, []) for value in values}
    references = {"Q14256409": {"Q55"}, "Q19079": {"Q43"}, "Q1092": {"Q20"}, "Q1124": {"Q34"}, "Q1131": {"Q35"}}
    q._references = lambda table, qids: {qid: references.get(qid, set()) for qid in qids}
    q._reached_rows = lambda table, qids: None
    held = knowledge_query.read_labels
    knowledge_query.read_labels = lambda qids: {}
    try:
        record = q.prepare_table({"name": "ministers", "columns": ["Party", "Country"], "rows": rows})
    finally:
        knowledge_query.read_labels = held
    party = record["nongeo"]["Party"]
    assert party["matches"]["Republican People's Party"] == "Q19079", party
    assert party["context"]["column"] == "Country" and party["context"]["share"] == 1.0, party
    # the knowledgebase without the Turkish party: the Dutch one is refuted by the row's country, and the cell has none
    q._world_candidates = lambda values, label: {value: {"Republican People's Party": ["Q14256409"], "Labour Party": ["Q1092"],
                                                         "Centre Party": ["Q1124"], "Venstre": ["Q1131"]}.get(value, [])
                                                 for value in values}
    q._kind_qids = lambda kind: {"Q43", "Q20", "Q34", "Q35", "Q55"}
    knowledge_query.read_labels = lambda qids: {}
    try:
        record = q.prepare_table({"name": "ministers", "columns": ["Party", "Country"], "rows": rows})
    finally:
        knowledge_query.read_labels = held
    assert record["nongeo"]["Party"]["matches"]["Republican People's Party"] is None, record["nongeo"]["Party"]
    assert record["nongeo"]["Party"]["matches"]["Venstre"] == "Q1131", record["nongeo"]["Party"]


def test_a_city_is_its_names_primary_city_only_under_its_own_name():
    """The knowledgebase marks the most populous place of a canonical name primary, and an alias row carries its
    entity's mark: London was the primary city of 'Augusta' and won on population (SemTab, 170 cells). A city is the
    primary city of a surface only when the surface is its own name."""
    from engine.entities import EntityQuery, city_of

    connection = _Recorder([("Augusta", "Q84", "United Kingdom", True, 8799728, "London"),
                            ("Augusta", "Q181962", "United States", True, 202081, "Augusta"),
                            ("Augusta", "Q28206", "United States", False, 18899, "Augusta")])
    held = kb.kb_columns
    kb.kb_columns = lambda: _Nearest({"Augusta": ("Augusta", 1.0)})
    try:
        q = EntityQuery.__new__(EntityQuery)
        q._rconn = lambda: connection
        matches, _named = q._city_matches(["Augusta"])
    finally:
        kb.kb_columns = held
    assert city_of(matches["Augusta"]) == "Q181962", matches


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


def test_semtab_scores_a_pinned_city_column_row_by_row():
    """The served join pins each (city, row's key cell) pair (engine/entities.py _city_disamb_pairs), so 'Springfield'
    beside 'Missouri' joins Springfield, Missouri while the column's pick, the city of most of its rows, is
    Springfield, Massachusetts. The SemTab runner scored the pick on every row (SemTab table G04AXW0O: 180 cells the
    join serves right counted wrong); it scores the pinned pair, none where the join drops the row, and keeps the
    per-cell score apart."""
    from regress.run_semtab import annotate

    table = {"columns": ["City", "State"], "rows": [["Springfield", "Massachusetts"], ["Springfield", "Missouri"],
                                                    ["Springfield", "Oregon"], ["Akron", "Ohio"]]}
    found = ({"City": {"Springfield": "Q49158", "Akron": "Q163132"}},
             {"City": ("State", {("Springfield", "Massachusetts"): "Q49158", ("Springfield", "Missouri"): "Q135615",
                                 ("Akron", "Ohio"): "Q163132"})})
    targets = [(1, 0), (2, 0), (3, 0), (4, 0)]
    assert annotate(table["rows"], table, targets, found) == {"1,0": "Q49158", "2,0": "Q135615", "4,0": "Q163132"}
    assert annotate(table["rows"], table, targets, found, by_row=False) == {
        "1,0": "Q49158", "2,0": "Q49158", "3,0": "Q49158", "4,0": "Q163132"}


def test_semtab_given_the_table_lists_the_truths_table_on_its_typed_columns_alone():
    """SemTab's "given the table" ablation measures what a right table on the columns the ground truth types would
    change: each is listed the truth's table alone (none where no table of ours scores for its types), leans nowhere,
    and joins by serving's own rule; every other column is listed and leans as the head does, so the row keys beside
    them are as served. It replaced ``tables`` while serving's preparation reads ``candidates`` (since d541ce25), so
    from 2026-12-03 the head's own likeliest table joined, forced by a share of 1 (the review of 2026-12-08: 'Gilroy;
    Morgantown; Somerville', given city, joined administrative territorial entity). Its first fix listed every other
    column nothing, which dropped the keys and composite fields beside the typed columns: on the same 248,226 target
    cells given 176,636 right of 189,026 annotated where serving's own tables got 189,638 of 194,558 (2026-12-08)."""
    import engine.llm as llm
    from engine.knowledge_query import KnowledgeQuery
    from regress.run_semtab import given_head

    sent = []

    def decide(state, questions):
        sent.append([column["text"].split(":")[0] for column in state["columns"]])
        return llm.Decision({column["id"]: {option: (0.9 if option == "city" else 0.02) for option in questions[column["id"]]["criteria"]}
                             for column in state["columns"]}, 0)

    reader = _Route({"Town": ("administrative territorial entity", 0.97), "Thing": ("hospital", 0.9), "Pays": ("country", 0.99)},
                    {"administrative territorial entity": 0.0, "city": 0.8, "hospital": 0.6, "country": 0.9},
                    lean={"Thing": {"city": 0.6}, "Place": {"city": 0.62}})
    held, held_decide = kb.kb_columns, llm.decide
    kb.kb_columns, llm.decide = (lambda: reader), decide
    try:
        q = KnowledgeQuery.__new__(KnowledgeQuery)
        q.words = {"country": {}, "city": {}}
        table = {"name": "t", "columns": ["Town", "Thing", "Pays", "Place"],
                 "rows": [["Gilroy", "Mayo Clinic", "Inde", "Lyon"], ["Morgantown", "Lake School", "Japon", "Osaka"],
                          ["Somerville", "Pine Office", "Inde", "Pune"]]}
        with given_head(None, {"Town": "city"}, {"Thing"}):
            routes, typing, entities, _splits = q._route_table(table)
        assert "candidates" not in vars(reader) and "leans" not in vars(reader), "the head is put back"
    finally:
        kb.kb_columns, llm.decide = held, held_decide
    assert routes == {("t", "Town"): "city", ("t", "Pays"): "country", ("t", "Place"): "city"} and entities == {}, (routes, entities)
    assert [(item["column"], item["table_named"], item["joined"], item["named_by"]) for item in typing] == [
        ("Town", "city", True, "head"), ("Pays", "country", True, "head"), ("Place", "city", True, "decisions")], typing
    assert sent == [["Place"]], "a typed column is asked nothing; another leans as served"


def test_the_links_ledger_reads_every_answer_its_links_can_move_alike_on_both_sides():
    """regress/link_ledger.py judged the served side by its first answer and the linkless replay by its label "right",
    which leaves out a right answer marked likely wrong ("flagged_right") or retried ("asked"); and it listed only the
    answers whose read-as line names a link, though a key or a value's mapping moves answers that name none (the review
    of 2026-12-08). Both sides are the first answer, whatever its mark; every answer of a linked workbook is listed."""
    from regress.link_ledger import answers_of, right_of, summary_of

    flagged = {"label": "flagged_right", "listed_answer": ["7"], "listed_right": [True], "choose_p": {"r00": 0.6}, "pick": 0}
    assert right_of(flagged) is True and right_of({"first_right": False}) is False and right_of({"miss": True}) is None
    columns = [{"book": "b", "tab": "T", "column": "City", "joined": True, "grounded_to": "city", "table_named": "city"},
               {"book": "b", "tab": "T", "column": "Note", "joined": False, "grounded_to": None, "table_named": None}]
    records = {"q1": {"read_as": "the total of Sales where City → country is France", "first_right": True},
               "q2": {"read_as": "the number of lines where Store is Lyon", "first_right": False}}
    linkless = {"q1": flagged, "q2": {"label": "asked", "listed_answer": ["3", "4"], "listed_right": [False, True],
                                      "choose_p": {"r00": 0.2, "r01": 0.7}, "pick": 1}}
    answers = answers_of("b", ["q1", "q2", "q3"], columns, [], records, linkless)
    assert [(a["id"], a["links"], a["right"], a["linkless_right"]) for a in answers] == [
        ("q1", ["City"], True, True), ("q2", [], False, True)], answers
    summary = summary_of(1, columns, [], answers)
    assert summary["answers_on_linked_workbooks"] == {"answers": 2, "right": 1, "wrong": 1, "right_without_links_wrong_with": 1,
                                                      "wrong_without_links_right_with": 0}, summary
    assert summary["answers_through_a_link"]["answers"] == 1 and summary["answers_through_a_link"]["wrong_without_links_right_with"] == 0
    assert answers_of("b", ["q1"], [{"book": "b", "column": "City", "joined": False}], [], records, linkless) == []


TESTS = [
    test_without_a_head_the_decisions_api_names_each_columns_table,
    test_a_type_the_api_names_lists_the_tables_under_it,
    test_a_state_column_joins_the_states_under_the_type_the_api_names,
    test_a_leaning_column_the_api_names_lists_the_tables_under_its_type,
    test_the_bundle_carries_the_knowledgebases_type_order,
    test_word_vectors_of_another_source_are_refused,
    test_a_city_cell_names_its_names_primary_city_then_the_most_populous,
    test_semtab_scores_as_semtab_publishes_them,
    test_semtab_scores_a_pinned_city_column_row_by_row,
    test_semtab_given_the_table_lists_the_truths_table_on_its_typed_columns_alone,
    test_the_links_ledger_reads_every_answer_its_links_can_move_alike_on_both_sides,
    test_a_cell_reaches_its_nearest_word_by_meaning,
    test_a_cell_in_no_latin_script_is_no_other_names_spelling,
    test_the_word_vectors_are_promoted_alone_under_the_installed_head,
    test_vector_only_bundle_validates_words_without_a_typed_head,
    test_publish_uploads_what_the_pinned_revision_does_not_hold,
    test_the_words_export_is_audited_before_the_vectors_are_built,
    test_a_floor_is_its_tables_own,
    test_a_cells_nearest_word_is_computed_once,
    test_a_columns_cells_are_searched_a_bounded_number_at_a_time,
    test_the_head_names_a_table_only_at_its_threshold,
    test_a_type_fires_at_one_half_whatever_its_fitted_cut,
    test_a_column_takes_the_most_specific_type_that_fires,
    test_a_column_joins_when_both_checks_pass,
    test_a_column_the_head_leans_on_is_asked_of_the_decisions_api,
    test_the_head_leans_to_a_type_under_its_cut_at_one_half_or_more,
    test_the_decisions_api_is_asked_about_every_columns_cells_at_once,
    test_a_column_joins_the_first_of_its_tables_whose_words_it_holds,
    test_a_column_of_values_under_a_title_is_never_read,
    test_a_column_no_table_names_is_not_split,
    test_a_cell_meaning_leaves_unmatched_is_asked_of_the_decisions_api,
    test_a_cells_choice_is_kept_for_its_columns_context,
    test_the_decisions_api_chooses_among_entities_not_spellings,
    test_a_share_the_first_cells_settle_reads_no_more,
    test_a_words_rows_are_read_by_their_stored_key,
    test_a_city_cell_names_the_cities_of_its_nearest_name,
    test_a_non_place_cell_resolves_by_its_nearest_word,
    test_a_name_cell_takes_the_primary_canonical_name,
    test_the_typing_record_brackets_a_serve,
    test_an_answer_carries_typing_only_when_a_column_was_typed,
    test_a_columns_types_are_sql_types,
    test_a_cells_sql_type_is_the_sheet_compilers_reading_of_it,
    test_a_columns_sql_type_is_its_family_widened_to_hold_every_cell,
    test_a_surrogate_key_is_no_knowledgebase_type,
    test_a_cells_written_form_is_read_by_its_characters,
    test_a_vowel_sign_is_part_of_its_letter_not_a_separator,
    test_a_composite_column_is_typed_by_the_entity_its_cells_name,
    test_a_full_stop_after_a_letter_separates_no_part,
    test_a_composite_column_is_a_row_type_only_when_a_field_has_a_type,
    test_a_composite_cells_field_is_typed_by_the_first_listed_table_that_holds_it,
    test_a_county_column_joins_the_state_table_through_its_state_field,
    test_a_composite_city_is_the_city_its_other_fields_name,
    test_a_city_is_the_city_its_rows_country_names,
    test_a_city_is_narrowed_by_every_key_of_its_row_and_pinned_on_the_finest,
    test_a_party_is_the_party_its_rows_country_names,
    test_a_city_is_its_names_primary_city_only_under_its_own_name,
]


# The typed column head's tests: its stand-in backbone answers in torch tensors, as bge-m3's does (Option 2); Option 1's
# image and the public CI's hermetic job install no torch, and there they are skipped, as skipped.
NEEDS_TORCH = {test_semtab_scores_a_pinned_city_column_row_by_row,
               test_semtab_given_the_table_lists_the_truths_table_on_its_typed_columns_alone,
               test_the_head_names_a_table_only_at_its_threshold, test_a_type_fires_at_one_half_whatever_its_fitted_cut,
               test_the_head_leans_to_a_type_under_its_cut_at_one_half_or_more}


def main() -> int:
    import importlib.util
    failed = skipped = 0
    for test in TESTS:
        if test in NEEDS_TORCH and importlib.util.find_spec("torch") is None:
            skipped += 1
            print(f"SKIP {test.__name__}: needs torch (bge-m3's stack, which only Option 2's image installs)")
            continue
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as error:  # noqa: BLE001 - report every failure
            failed += 1
            print(f"FAIL {test.__name__}: {type(error).__name__}: {error}")
    print(f"{len(TESTS) - failed - skipped}/{len(TESTS)} passed, {skipped} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
