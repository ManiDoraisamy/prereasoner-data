"""Single source of truth for execution-engine routing — the ONE pure decision function that BOTH live
serving (engine.knowledge_compose) and the Spider evaluation (spider.probe.full_eval) call, so the two can
never drift.

Invariant
---------
The own-data planner (``engine.tables.TableQuery.select_query``: the Decisions path over the sheet's programs, each
a typed AST) owns EVERY query answerable from the uploaded tables alone. The ``ComposeEngine`` is a world-enrichment / analytical-lowering component, NOT a competing SQL
planner: it may host a query ONLY when the query's *validated plan* grounds a **necessary** world dependency
— a world attribute/value the uploaded schema does not already provide — AND composes over it.

Necessity is explicit, NOT inferred from ``world_join``
-------------------------------------------------------
A ``world_join`` proves world data was joined, not that it was *needed*. If the uploaded table already carries
the referenced country/continent, the join is redundant and the query is own-data. ``ComposeEngine.run``
therefore emits a ``world_dependency`` record (which world attributes it supplied, which the upload lacks, and
whether a value had to be world-resolved); ``route`` decides on ``world_dependency['is_necessary']``, never on
the presence of a ``world_join`` op alone.

Primitive-head predictions (``DEPTH_PRIMS``) and a reading that takes a number the request's links reach in the
knowledgebase (engine/sql_rank.py ``PoolSelection.reaches_world_measure``) are EVIDENCE that a compose plan is worth
*building*; they are never authority to *select the engine*. Whether the world routes answer a question at all is the
reader's account (``reader_decides``); no word of the question decides it.
"""
from __future__ import annotations
import enum

# --- EVIDENCE to attempt a compose plan (a primitive-head read). NOT authority. ---
DEPTH_PRIMS = frozenset({"EXCL", "RATIO", "TOPN", "SHARE", "TIME", "HAVING", "SORT", "DIVIDE", "RUNNING", "GROUP"})

# Ops that JOIN/FILTER on the world model (they CREATE a world dependency — necessity is judged separately).
WORLD_DEP_OPS = frozenset({"world_join", "world_filter"})
# Analytical composition ops (the ComposeEngine's lowering library). Over a *necessary* world dependency these
# are genuine world composites; over own-data they belong to the typed-AST planner and must NOT stand here.
COMPOSITION_OPS = frozenset({"yoy", "running", "share", "divide", "having", "topn", "sort", "time_filter"})


class Route(enum.Enum):
    CLARIFY = "clarify"    # compose refused the question (a named measure it cannot aggregate) -> its reason replies
    COMPOSE = "compose"    # a NECESSARY world-grounded composite -> the ComposeEngine hosts it
    DELEGATE = "delegate"  # everything else -> hand to the delegate, which owns own-data (typed-AST planner) vs
    #                        an ordinary world lookup (KnowledgeQuery). route() is a compose-ownership decision;
    #                        the AST-vs-KnowledgeQuery split is made downstream by the delegate, not here.


def reader_decides(selection) -> bool:
    """Whether the reader decided the question: the Decisions path decided one of its readings, answered or warned
    (``selection.selected``, engine/tables.py:select_query). That reading is the answer, whatever it reads: the
    upload's own columns or the columns the request's links reach in the knowledgebase (engine/program/connected.py:
    "city → country", "city → population"), which the path reads beside the upload's own. No world route is consulted
    for it: not the compose plan, the knowledgebase join, the non-geo lookup or the search. Serving asks it first and
    again before building a compose plan; the Spider evaluator asks it before compose, as serving does. The world
    routes answer what the reader leaves undecided, and a question stating the currency it wants its answer in.

    Until 2026-12-09 (``upload_answers_alone``) only a decided reading that took no reached column was served at once;
    one that took a reached column went to the world routes, which answered with their own reading and trail. On the
    50 dev questions whose request reaches the knowledgebase no answer moved when the decided reading was served
    instead, and the median answer took 10.8 s where it took 13.1 s (owner, 2026-12-09: kept with numbers served as
    numbers and the knowledgebase columns the reading takes shown with their badge in its trail).

    Building the compose plan first looked the upload up in the world, typing every text column of every tab, for
    32 s on an eight-tab workbook (2026-10-05). Until 2026-11-28 only compose asked the reader; the other routes took
    any question in which they found a place or a world type's word, before the upload was read: on the fresh dev
    workbooks (US government tables, a state on every line) 4 of the first 12 questions were taken that way and
    returned an error or a question back, where the path's own answer was right. Until 2026-12-08 a question that
    named a world measure ("population", "atomic number") or asked for a world type ("which country") the upload's
    column names lacked was held from the reader by those words (``WORLD_MEASURES``, ``asked_world_types``)."""
    return selection is not None and selection.selected is not None


def _ops(plan):
    """Normalize a plan to a list of op strings. Accepts built view dicts (``{'op': ...}``, the serving shape)
    or a flat list of op strings (the eval's ``res['plan']``)."""
    return [v.get("op") if isinstance(v, dict) else v for v in (plan or [])]


def world_grounded(plan) -> bool:
    """True iff the plan JOINED/FILTERED on the world model. A weaker signal than necessity (see module doc):
    diagnostic only — ``route`` decides on ``world_dependency['is_necessary']``, not this."""
    return any(op in WORLD_DEP_OPS for op in _ops(plan))


def _composes(plan, result_rows) -> bool:
    """The plan performs a genuine composition: an analytical op, or a multi-column group_agg that produced
    rows (a per-dimension breakdown the delegate cannot express as one scalar)."""
    ops = _ops(plan)
    if any(op in COMPOSITION_OPS for op in ops):
        return True
    if result_rows:
        for v in (plan or []):
            if isinstance(v, dict) and v.get("op") == "group_agg" and len(v.get("columns") or []) >= 2:
                return True
    return False


def required_ops(question) -> frozenset:
    """Ops the QUESTION explicitly demands, derived from the shared intent owners (never re-detected by
    callers — both serving and the eval call THIS). Currently: an explicit currency-conversion target
    requires a ``convert`` step. A plan that cannot realize a required op must not win ownership —
    standing on it silently drops the requirement (a compose stack raw-summed mixed currencies and
    dropped 'in US dollars' on 2026-09-06)."""
    from engine.currency_intent import currency_conversion_target
    return frozenset({"convert"}) if currency_conversion_target(str(question or "")) else frozenset()


def route(plan, world_dependency=None, result_rows=None, required=frozenset(), refusal=None) -> Route:
    """THE routing decision — the single pure function BOTH serving and the Spider eval call.

    ``plan``             the built compose view stack (list of dicts) or flat op list (the eval's res['plan']).
    ``world_dependency`` ComposeEngine.run's explicit record, or None when no world join grounded.
    ``result_rows``      the engine's result rows (confirms a world group-by produced a real breakdown).
    ``required``         ops the question explicitly demands (see ``required_ops``); a plan missing any of
                         them cannot own the query, no matter how well it grounds or composes.
    ``refusal``          ComposeEngine.run's reason when it refused the question (``compose.UnreadableMeasure``):
                         Route.CLARIFY, in serving and evaluation alike. Serving alone once acted on it, and
                         the evaluator handed the same question to the AST planner (review, 2026-10-08).

    Returns Route.COMPOSE iff the plan realizes every required op, grounds a NECESSARY world dependency,
    AND composes over it. Otherwise Route.DELEGATE — hand off to the delegate, which owns own-data (the
    typed-AST planner) and ordinary world lookups (KnowledgeQuery). route() decides ONLY compose-ownership;
    the AST-vs-KnowledgeQuery split is made downstream, so a necessary-but-non-composing world lookup is
    DELEGATE, not COMPOSE.

    A comparison on a world attribute the upload lacks ('cities with population over 1,000,000', recorded as
    ``world_dependency['world_threshold']``) composes: the delegate's world path binds equality filters only,
    so it declined those questions or answered them without the comparison (2026-09-28)."""
    if refusal:
        return Route.CLARIFY                                  # the question names a measure nothing can aggregate
    if required and not set(required) <= set(_ops(plan)):
        return Route.DELEGATE                                 # an explicit requirement the plan cannot realize
    if not (world_dependency and world_dependency.get("is_necessary")):
        return Route.DELEGATE                                 # no NECESSARY world dependency -> delegate (own-data)
    if world_dependency.get("world_threshold"):
        return Route.COMPOSE                                  # a row threshold on a world attribute
    return Route.COMPOSE if _composes(plan, result_rows) else Route.DELEGATE


def compose_owns(plan, world_dependency=None, result_rows=None, required=frozenset()) -> bool:
    """Boolean convenience over ``route``: does the ComposeEngine own this query?"""
    return route(plan, world_dependency, result_rows, required) is Route.COMPOSE
