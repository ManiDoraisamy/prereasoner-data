"""Tests for the shared execution-engine router (engine.routing) + cross-process SQL repeatability.

engine.routing.route() is the SINGLE routing decision, called by both live serving (engine.knowledge_compose)
and the Spider eval (spider.probe.full_eval). Invariant under test: the typed-AST planner owns EVERY own-data
query; the ComposeEngine may stand ONLY on a NECESSARY world dependency — a world attribute/value the upload
does not already provide. A world_join alone is NOT sufficient (contrastive tests below).
"""
from __future__ import annotations
import os
import subprocess
import sys
from types import SimpleNamespace

from engine.routing import route, compose_owns, world_grounded, Route, COMPOSITION_OPS, WORLD_DEP_OPS, DEPTH_PRIMS
from engine.compose import ComposeEngine
from engine.knowledge_compose import ComposedKnowledgeQuery


def _views(*ops):
    return [{"op": op, "columns": []} for op in ops]


_NECESSARY = {"is_necessary": True, "necessary": ["continent"]}
_REDUNDANT = {"is_necessary": False, "necessary": []}


def test_own_data_composition_routes_to_ast():
    # own-data HAVING / share / group-by / yoy have NO world dependency -> the typed-AST planner owns them.
    assert route(_views("group_agg", "having"), None) is Route.DELEGATE
    assert route(_views("share"), None) is Route.DELEGATE
    assert compose_owns(_views("yoy"), None) is False
    assert compose_owns(["having", "group_agg"], None) is False       # flat op-list form (the eval's res['plan'])
    assert compose_owns([], None) is False
    print("  PASS  own-data composition -> AST")


def test_necessary_world_composite_stands():
    # a NECESSARY world dependency + an analytical composition = a genuine world composite -> compose owns it.
    assert route(_views("world_join", "topn"), _NECESSARY) is Route.COMPOSE
    assert compose_owns(["world_join", "share"], _NECESSARY) is True
    assert compose_owns(_views("world_filter", "yoy"), _NECESSARY) is True
    print("  PASS  necessary world composite -> compose stands")


def test_redundant_world_join_is_own_data():
    # THE reviewer's case: a world_join happened but the referenced attribute is ALREADY uploaded -> the join was
    # redundant -> own-data -> the typed-AST planner owns it. world_join op present but is_necessary False.
    assert route(_views("world_join", "share"), _REDUNDANT) is Route.DELEGATE
    assert compose_owns(_views("world_join", "group_agg"), _REDUNDANT, result_rows=[["Europe", 1]]) is False
    print("  PASS  redundant world_join (attr uploaded) -> AST, not compose")


def test_plain_world_lookup_defers_to_delegate():
    # a NECESSARY world dependency but NO composition (a bare world-filtered scalar) -> the KnowledgeQuery
    # delegate is authoritative; route() returns AST (compose does not own it).
    assert route(_views("world_join", "world_filter"), _NECESSARY, result_rows=[[270]]) is Route.DELEGATE
    print("  PASS  plain world lookup -> delegate (route AST)")


def test_composed_gate_with_no_world_match_delegates_without_crashing():
    query = ComposedKnowledgeQuery.__new__(ComposedKnowledgeQuery)
    expected = {"result": {"columns": ["total"], "rows": [[3]]}}
    query.qw = SimpleNamespace(
        ingest=lambda tables: (tables, []),
        serve=lambda *args, **kwargs: expected,
    )
    query._composed = lambda tables, question, measure=False: True
    query._world_lookup = lambda tables: None
    result = query.serve(
        [{"name": "orders", "columns": ["amount"], "rows": [[1], [2]]}],
        "total amount", "user-a",
    )
    assert result is expected
    print("  PASS  composed cue + empty world lookup -> delegate")


def test_no_word_of_the_question_overrides_the_compose_gate():
    """The compose gate is the primitive head's reading and the world measure the reader takes, never a word of the
    question: until 2026-12-08 "distinct", "unique" or "different" beside a count word and an uploaded column's name
    kept a question from compose by those words. The question that rule was written for (2026-09-14: distinct order
    IDs grouped by country) is the reader's: read from the upload's own columns it is the upload's answer before the
    gate is asked (tests/test_compose.py test_a_question_the_upload_reads_whole_skips_the_world_lookup)."""
    query = ComposedKnowledgeQuery.__new__(ComposedKnowledgeQuery)
    query.reader = SimpleNamespace(present=lambda question: {"GROUP"})
    tables = [{"name": "customers", "columns": ["order ID", "customer", "city"], "rows": []}]
    distinct = "Count the unique values in the 'order ID' column across all data rows."
    for question in (distinct, distinct.replace("unique ", ""), "Count customers by population"):
        assert query._composed(tables, question) is True, question
    # A world measure is the reader's evidence, not a word: until 2026-12-08 "population" in the question was enough.
    query.reader = SimpleNamespace(present=lambda question: set())
    assert query._composed(tables, distinct) is False
    assert query._composed(tables, "total population of the cities") is False, "a world word alone is no evidence"
    assert query._composed(tables, "total population of the cities", True) is True, "a world measure the reader takes is"
    print("  PASS  no word of the question overrides the compose gate")


def test_world_group_by_stands():
    # a necessary world dependency + a MULTI-column group_agg that produced rows -> per-dimension breakdown -> compose.
    grouped = [{"op": "world_join"}, {"op": "group_agg", "columns": ["continent", "total"]}]
    assert compose_owns(grouped, _NECESSARY, result_rows=[["Europe", 180], ["Asia", 90]]) is True
    # a single-column (scalar) world group is not a genuine breakdown.
    assert compose_owns([{"op": "world_join"}, {"op": "group_agg", "columns": ["total"]}], _NECESSARY,
                        result_rows=[[270]]) is False
    print("  PASS  world group-by -> compose; scalar world agg -> delegate")


def test_required_op_the_plan_cannot_realize_delegates():
    # A question that EXPLICITLY requires an op the plan does not realize can never be owned by that plan,
    # however well it grounds and composes. The shipped failure: 'total value for contracts in Asia in US
    # dollars' -> compose grounded Asia, grouped by contract, and RAW-SUMMED mixed currencies because its
    # op library has no 'convert' (2026-09-06). required_ops derives {'convert'} from the shared currency
    # intent owner; routing then refuses ownership and the delegate's conversion path realizes it.
    from engine.routing import required_ops
    grouped = [{"op": "world_join"}, {"op": "world_filter"},
               {"op": "group_agg", "columns": ["contract", "value"]}]
    rows = [["License", 3900000], ["Maintenance", 480000]]
    assert compose_owns(grouped, _NECESSARY, rows) is True                       # without the requirement it stands
    assert compose_owns(grouped, _NECESSARY, rows, frozenset({"convert"})) is False   # with it, it must delegate
    # a (hypothetical) plan that DOES realize the required op still stands.
    converted = grouped + [{"op": "convert"}]
    assert compose_owns(converted, _NECESSARY, rows, frozenset({"convert"})) is True
    # the derivation itself: an explicit conversion target requires 'convert'; a plain question requires nothing.
    assert required_ops("total value for contracts in Asia in US dollars") == {"convert"}
    assert required_ops("total value for contracts in Asia") == frozenset()
    print("  PASS  a required op the plan cannot realize -> delegate")


def test_constants_are_coherent():
    assert "having" in COMPOSITION_OPS and "having" not in WORLD_DEP_OPS   # own-data HAVING is the planner's
    assert WORLD_DEP_OPS == {"world_join", "world_filter"}
    assert "HAVING" in DEPTH_PRIMS
    assert world_grounded(_views("world_join")) is True and world_grounded(_views("group_agg")) is False
    print("  PASS  routing constants coherent")


# --- Contrastive: the SAME query, once with the attribute reachable only via world grounding, once already ---
# --- uploaded. Necessity must differ (the whole point of the explicit world_dependency record). reader=None ---
# --- exercises the deterministic heuristic path (no encoder needed). ---
_WORLD = {"name": "world", "columns": ["city", "country", "continent"],
          "rows": [["Paris", "France", "Europe"], ["Lyon", "France", "Europe"], ["Tokyo", "Japan", "Asia"]]}


def _dep(tables, question):
    res = ComposeEngine(reader=None).run([dict(t) for t in tables], question, world=_WORLD)
    return res.get("world_dependency")


def test_contrastive_redundant_world_filter_with_joinable_city():
    # BOTH cases keep a joinable `city` column (so the world join fires in both) — the ONLY difference is whether
    # `country`/`France` is also uploaded. The redundant world filter must NOT make the query world-necessary.
    cities = {"name": "s", "columns": ["city", "amount"], "rows": [["Paris", 100], ["Lyon", 80], ["Tokyo", 50]]}
    dep_world = _dep([cities], "total amount in France")
    assert dep_world and dep_world["is_necessary"], f"France via city->country must be world-necessary: {dep_world}"
    # same query, city STILL joinable, but 'France' is already a value in an uploaded 'country' column -> the direct
    # value-filter binds it, so the world_filter is REDUNDANT -> own-data.
    with_country = {"name": "s", "columns": ["city", "country", "amount"],
                    "rows": [["Paris", "France", 100], ["Lyon", "France", 80], ["Tokyo", "Japan", 50]]}
    dep_own = _dep([with_country], "total amount in France")
    assert not (dep_own and dep_own.get("is_necessary")), \
        f"redundant world_filter (France already uploaded, city still joinable) must NOT be necessary: {dep_own}"
    print("  PASS  contrastive: joinable city, redundant world filter (France uploaded) -> not necessary")


def test_contrastive_abbreviation_still_needs_world():
    # Uploaded country values are ABBREVIATIONS ('FR') that cannot satisfy 'France' by a direct value-filter, so
    # world resolution (city -> full country name) remains NECESSARY even though a 'country' column is present.
    abbrev = {"name": "s", "columns": ["city", "country", "amount"],
              "rows": [["Paris", "FR", 100], ["Lyon", "FR", 80], ["Tokyo", "JP", 50]]}
    dep = _dep([abbrev], "total amount in France")
    assert dep and dep["is_necessary"], f"abbreviated 'FR' can't satisfy 'France' directly -> world necessary: {dep}"
    print("  PASS  contrastive: uploaded abbreviation 'FR' -> world resolution still necessary")


def test_a_threshold_on_a_world_attribute_composes():
    # 'What is the total sales in big cities with population over 1,000,000?' compares a world attribute the
    # upload lacks. The delegate's world path binds equality filters only and declined it ('no rows matched'),
    # while compose served a threshold on the sales total (2026-09-28). The comparison is a necessary world
    # dependency, and it composes.
    threshold = {"is_necessary": True, "necessary": [], "world_threshold": ["population"]}
    assert route(_views("world_join", "filter", "group_agg"), threshold, result_rows=[[300]]) is Route.COMPOSE
    world = {"name": "world", "columns": ["city", "country", "population"],
             "rows": [["Tokyo", "Japan", 14264798], ["Osaka", "Japan", 2751862], ["Lyon", "France", 519127]]}
    sales = {"name": "s", "columns": ["city", "sales"], "rows": [["Tokyo", 100], ["Osaka", 200], ["Lyon", 30]]}
    question = "What is the total sales in big cities with population over 1,000,000?"
    res = ComposeEngine(reader=None).run([sales], question, world=world)
    dep = res["world_dependency"]
    assert dep["world_threshold"] == ["population"] and dep["is_necessary"], dep
    assert res["answer"]["rows"] == [[300]] and compose_owns(res["views"], dep, res["answer"]["rows"]), res["answer"]
    # Contrast: an upload with its own population is own-data. Serving leaves the colliding world attribute out
    # of the lookup (ComposedKnowledgeQuery._world_lookup), so nothing from the world is compared.
    own = {"name": "s", "columns": ["city", "population", "sales"],
           "rows": [["Tokyo", 14264798, 100], ["Osaka", 2751862, 200], ["Lyon", 519127, 30]]}
    res = ComposeEngine(reader=None).run([own], question, world={**world, "columns": ["city", "country"],
                                                                   "rows": [r[:2] for r in world["rows"]]})
    assert res["answer"]["rows"] == [[300]], res["answer"]
    assert not compose_owns(res["views"], res["world_dependency"], res["answer"]["rows"]), res["world_dependency"]
    # Negative: a necessary world EQUALITY filter with nothing composed still belongs to the delegate.
    equality = {"is_necessary": True, "necessary": [], "world_filter_necessary": True, "world_threshold": []}
    assert route(_views("world_join", "world_filter", "group_agg"), equality, result_rows=[[270]]) is Route.DELEGATE
    print("  PASS  a threshold on a world attribute composes; own-data and equality lookups do not")


def test_injected_attribute_cannot_make_its_own_join_necessary():
    # CIRCULAR-NECESSITY regression: compose can put a world attribute in its OWN group-by; an attribute
    # the question never names must not make the join that supplied it "necessary". The shipped failure:
    # 'Count all non-empty Order ID rows below the header in the Customers sheet' — _mentions' loose stem
    # read the verb 'Count' as naming 'country' ('country'[:5]), compose grouped by customer+country, the
    # injected column made the join "necessary", compose owned a plain row count, and Sonnet summed the
    # 9-row breakdown itself (2026-09-14).
    cities = {"name": "customers", "columns": ["order id", "customer", "city", "amount"],
              "rows": [["1", "Poirot", "Paris", 100], ["2", "Lupin", "Lyon", 80], ["3", "Kenji", "Tokyo", 50]]}
    dep = _dep([cities], "Count all non-empty Order ID rows below the header in the Customers sheet")
    assert not (dep and dep.get("is_necessary")), \
        f"an attribute the question never names must not create necessity: {dep}"
    # POSITIVE control: the question NAMING the attribute keeps necessity (whole-word, not the loose stem).
    dep_named = _dep([cities], "total amount by country")
    if dep_named is not None:                                # world join fired -> the named attribute is necessary
        assert dep_named.get("is_necessary") or "country" not in {c.lower() for c in dep_named.get("supplied", [])}, \
            f"a question that says 'country' keeps country-necessity: {dep_named}"
    print("  PASS  contrastive: injected world attribute (verb 'Count' != 'country') -> not necessary")


_REPEAT_SCRIPT = (
    "import os, sys\n"
    "sys.path.insert(0, os.environ['PR_ROOT'])\n"
    "from engine.program.catalog import Catalog\n"
    "from engine.program.language import Agg, Col, Equals\n"
    "from engine.program.lowering import to_query\n"
    "from engine.program.names import SUM\n"
    "from engine.sheet import compile_workbook, workbook_from_json\n"
    "from engine.sql_ast import render_query\n"
    "rows=[['city','amount'],['Paris',100],['Lyon',80],['Paris',50]]\n"
    "catalog=Catalog.from_model(compile_workbook(workbook_from_json({'name':'b','tabs':[{'name':'t','rows':rows}]})))\n"
    "q=to_query(Agg(SUM, Col('t0', 1), 't0', (Equals(Col('t0', 0), 'Paris'),)), catalog)\n"
    "print('SQL::' + render_query(q))\n"
)


def test_cross_process_sql_repeatability():
    # Every own-data candidate is a program the decoder builds, which lowering (engine/program/lowering.py) makes a
    # typed AST, and that construction must be deterministic ACROSS processes (review Finding 4): two fresh
    # interpreters, same sheet and program, byte-identical SQL. Pin threads/hashseed so ordering can't drift.
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    env = {**os.environ, "PR_ROOT": root, "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "PYTHONHASHSEED": "0"}
    outs, err = [], ""
    for _ in range(2):
        r = subprocess.run([sys.executable, "-c", _REPEAT_SCRIPT], capture_output=True, text=True,
                           env=env, timeout=300)
        err = r.stderr[-500:]
        line = next((l[5:] for l in r.stdout.splitlines() if l.startswith("SQL::")), "")
        outs.append(line.strip())
    assert outs[0] and outs[0] != "NONE", f"planner produced no SQL: {outs}\nstderr: {err}"
    assert outs[0] == outs[1], f"cross-process SQL differs:\n  run1={outs[0]}\n  run2={outs[1]}"
    print(f"  PASS  cross-process SQL byte-identical: {outs[0]}")


def test_a_compose_refusal_is_the_answer_in_serving_and_evaluation_alike():
    """Review of the messy-data fixes (2026-10-08): serving answered compose's refusal of a measure it cannot
    aggregate, while the Spider evaluator dropped the refusal and handed the question to the AST planner. route()
    decides it for both: Route.CLARIFY, ahead of every other route."""
    from types import SimpleNamespace

    from engine.compose import ComposeEngine
    from engine.sql_rank import PoolSelection
    from spider.probe import full_eval
    from tests.test_sql_ast import _hermetic_planner

    assert route(_views("world_join", "topn"), _NECESSARY, refusal="The amount column ...") is Route.CLARIFY
    assert route(_views("world_join", "topn"), _NECESSARY, refusal=None) is Route.COMPOSE
    # The evaluator follows the same decision through the production compose engine.
    sheet = {"name": "orders", "columns": ["city", "amount"],
             "rows": [["Paris", "not-a-number"], ["Lyon", "310"], ["Paris", "95"]]}
    reader = SimpleNamespace(present=lambda question: {"GROUP"})
    planner = _hermetic_planner()
    planner.select_query = lambda question, tables: PoolSelection((), (), None)   # no reading the upload answers
    record = full_eval.predict(planner, ComposeEngine(reader=None), reader, [sheet],
                               "total amount by city in Europe")
    assert record["stage"] == "compose_clarify" and record["ok"] is False, record
    assert record["error"].startswith("The amount column has a value that isn't a number"), record["error"]
    # Contrast: a clean amount column is not refused by compose.
    clean = {**sheet, "rows": [["Paris", "120"], ["Lyon", "310"], ["Paris", "95"]]}
    record = full_eval.predict(planner, ComposeEngine(reader=None), reader, [clean],
                               "total amount by city in Europe")
    assert record.get("stage") != "compose_clarify", record


TESTS = [
    test_a_compose_refusal_is_the_answer_in_serving_and_evaluation_alike,
    test_own_data_composition_routes_to_ast,
    test_necessary_world_composite_stands,
    test_redundant_world_join_is_own_data,
    test_plain_world_lookup_defers_to_delegate,
    test_composed_gate_with_no_world_match_delegates_without_crashing,
    test_no_word_of_the_question_overrides_the_compose_gate,
    test_world_group_by_stands,
    test_required_op_the_plan_cannot_realize_delegates,
    test_constants_are_coherent,
    test_contrastive_redundant_world_filter_with_joinable_city,
    test_contrastive_abbreviation_still_needs_world,
    test_injected_attribute_cannot_make_its_own_join_necessary,
    test_a_threshold_on_a_world_attribute_composes,
    test_cross_process_sql_repeatability,
]

if __name__ == "__main__":
    print("=== routing + necessity + cross-process repeatability ===")
    failed = 0
    for t in TESTS:
        try:
            t()
        except Exception as exc:                                     # noqa: BLE001
            failed += 1
            print(f"  FAIL  {t.__name__}: {type(exc).__name__}: {exc}")
    print(f"test_routing: {len(TESTS) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
