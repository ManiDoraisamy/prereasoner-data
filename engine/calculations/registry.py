"""Single registry and serving policy for deterministic calculations."""
from __future__ import annotations

from typing import Any

from engine.calculations.core import ComputationEvidence
from engine.calculation_status import SERVED
from engine.calculations.specifications import SPECIFICATIONS
from engine.sql_schema import SchemaGraph


_BY_NAME = {specification.name: specification for specification in SPECIFICATIONS}


def unserved(assessment: dict) -> bool:
    """Whether a calculation's record keeps its answer from being served: one neither satisfied nor partial."""
    return assessment.get("status") not in SERVED

if len(_BY_NAME) != len(SPECIFICATIONS):
    raise RuntimeError("calculation specification names must be unique")

def specifications():
    return SPECIFICATIONS


def detect_calculations(question: str):
    """Return all explicit calculation intents in stable registry order."""
    return tuple(
        intent for specification in SPECIFICATIONS
        if (intent := specification.detect(question)) is not None
    )


def _unrealized_grain(question: str, graph: SchemaGraph, evidence: ComputationEvidence):
    """Group-by columns the question asked for that a branch does not compute at.

    Shared across every specification because the grain is not family-specific: a per-country
    question answered by one global figure is the wrong quantity whether the calculation is a ratio,
    a conversion, or a rate application. Verifying the expression while ignoring the grain certifies
    a number that answers a different question — the exact failure this registry exists to prevent.
    """
    from engine.sql_rank import analyze_question

    roles = analyze_question(question, graph)
    requested = roles.group_columns
    if not requested or not evidence.branches:
        return ()
    # Compare on (table, name): ColumnRef equality also covers the declared SQL type, and the same
    # column reached through the question roles and through the AST can carry different types.
    key = lambda column: (column.table, column.name)                              # noqa: E731
    known_pairs = {
        frozenset((key(left), key(right)))
        for foreign_key in graph.foreign_keys
        for left, right in foreign_key.column_pairs
    }
    requested_keys = {key(column) for column in requested}
    for branch in evidence.branches:
        if not branch.grouping:
            return tuple(sorted(requested, key=key))       # one figure over every row
        # "by country" can bind to both sides of an equality join. Grouping by either side has the
        # same grain, but only when this branch actually realizes that registered-key join.
        equivalent = {}
        for join in branch.joins:
            for left, right in join.column_pairs:
                left_key, right_key = key(left), key(right)
                if frozenset((left_key, right_key)) not in known_pairs:
                    continue
                equivalent.setdefault(left_key, set()).add(right_key)
                equivalent.setdefault(right_key, set()).add(left_key)
        reachable = {key(column) for column in branch.grouping}
        pending = list(reachable)
        while pending:
            for neighbor in equivalent.get(pending.pop(), ()):
                if neighbor not in reachable:
                    reachable.add(neighbor)
                    pending.append(neighbor)
        # The requested columns are the lexical CANDIDATES for one grouping phrase, not a
        # conjunction: "by country" matches the country column of every table that has one, and
        # grouping by any single one of them answers the question. Requiring all of them declined
        # correct answers as soon as a second table carried the same column name.
        if reachable & requested_keys:
            continue
        # A dimension is routinely grouped by its DISPLAY column while the phrase binds to its key:
        # "by customer" binds customers.customer_id (the "id" token is stripped) but the right query
        # groups by customers.name, so a grouping column is accepted by its TABLE: requiring a column
        # match here turned correct answers into declines.
        if any(column.table in roles.group_tables for column in branch.grouping):
            continue
        return tuple(sorted(requested, key=key))
    return ()


def assess_calculations(
    question: str,
    tables,
    graph: SchemaGraph,
    evidence: ComputationEvidence,
) -> tuple[dict[str, Any], ...]:
    missing_grain = _unrealized_grain(question, graph, evidence)
    intents = detect_calculations(question)
    rows = []
    for intent in intents:
        row = _BY_NAME[intent.specification].assess(intent, evidence, tables, graph)
        if row is None:
            continue
        if missing_grain and row.get("status") == "satisfied":
            ungrouped = any(not branch.grouping for branch in evidence.branches)
            row = {**row, "status": "unmet", "realization": None,
                   "reason": "the question asks for "
                             + " or ".join(f"{c.table}.{c.name}" for c in missing_grain)
                             + (" but the selected query computes one figure over every row"
                                if ungrouped else
                                " but the selected query groups at a different grain"),
                   # the specification's own proposal answers ITS failure (say, a different output
                   # currency); offering it here would rephrase the wrong part of the question
                   "proposal": "",
                   "unrealized_grouping": [{"table": c.table, "column": c.name}
                                           for c in missing_grain]}
        rows.append(row)
    if len(rows) > 1 and all(row.get("status") == "satisfied" for row in rows):     # no plan realizes two of them in one expression
        rows = [{**row, "status": "unmet", "realization": None,
                 "reason": "the selected query does not exactly compose every requested calculation"} for row in rows]
    return tuple(rows)


def assess_currency(question: str, evidence: ComputationEvidence) -> tuple[dict[str, Any], ...]:
    """The currency record of an answer of the Decisions path, one or none (CurrencySpecification.realized). Its reading is
    its own certificate for every other calculation it chose: this registry reads the request's schema by the names of its
    columns, the path's programs read its store, and a ratio, a rate or a filter it detects in a question's words would ask
    back every answer that holds one."""
    currency = _BY_NAME["currency"]
    row = currency.realized(currency.detect(question), evidence)
    return () if row is None else (row,)


def attach_calculation_evidence(response: dict, assessments) -> dict:
    """Attach one canonical list and the temporary currency compatibility projection."""
    rows = tuple(assessment for assessment in (assessments or ()) if assessment is not None)
    if not rows:
        response.pop("calculations", None)
        response.pop("currency", None)
        return response
    response["calculations"] = list(rows)
    currency = next((row for row in rows if row.get("specification") == "currency"), None)
    if currency is not None:
        response["currency"] = currency
    else:
        response.pop("currency", None)
    return response


def _plain_reason(assessment: dict) -> str:
    """The sentence a user reads for one unmet calculation. The assessment's own reason names the
    check, for traces and the chat model, and stays in `unmet`: "the selected planner supplied no
    typed calculation evidence" was a whole reply (Chrome gate, 2026-10-04)."""
    target = str(assessment.get("target") or "").strip()
    specification = assessment.get("specification")
    grouping = [str(item.get("column") or "").replace("_", " ")
                for item in assessment.get("unrealized_grouping") or () if isinstance(item, dict)]
    if grouping:
        return f"I couldn't calculate this for each {' or '.join(grouping)}."
    if specification == "currency" and target:
        source = assessment.get("source_currency") or {}
        if source.get("state") == "absent":
            return (f"Your data doesn't say which currency the amounts are in, so I can't convert them "
                    f"into {target}. Which currency are they in?")
        told = {"several": "several currencies", "other": "another currency"}.get(source.get("state"))
        if source.get("values"):
            *others, last = source["values"]
            told = f"{', '.join(others)} and {last}" if others else last
        if told:
            return f"Your data gives these amounts in {told}, and I couldn't convert them into {target}."
        return f"I couldn't confirm this amount in {target}."
    if specification == "rate_application" and target:
        if "direction" in str((assessment.get("attributes") or {}).get("unsupported") or ""):
            return f"I couldn't tell whether to add or subtract the {target}."
        return f"I couldn't confirm how to apply the {target} rate."
    if specification == "ratio":
        return "I couldn't confirm the ratio this question asks for."
    return "I couldn't confirm the calculation this question asks for."


def calculation_clarify(question: str, response: dict, assessments) -> dict:
    """Replace an uncertified numeric result with one structured calculation clarification."""
    failed = tuple(
        assessment for assessment in (assessments or ())
        if assessment is not None and unserved(assessment)
    )
    if not failed:
        return response
    unmet = [
        {
            "name": f"calculation:{assessment['specification']}",
            "requested": assessment.get("target"),
            "detail": assessment.get("operation"),
            "available": assessment.get("available", assessment.get("available_targets", [])),
            "reason": assessment.get("reason", "calculation was not verified"),
        }
        for assessment in failed
    ]
    proposals = [assessment.get("proposal") for assessment in failed if assessment.get("proposal")]
    reason = " ".join(dict.fromkeys(_plain_reason(assessment) for assessment in failed))
    result = {
        "question": question,
        "as_of": response.get("as_of"),
        "clarify": True,
        "original_sql": response.get("sql") or response.get("original_sql"),
        "proposed": proposals[0] if len(proposals) == 1 else "",
        "bindings": [
            {
                "token": assessment.get("phrase", ""),
                "kind": assessment.get("operation", "calculation"),
                "target": assessment.get("target"),
                "available": assessment.get("available", assessment.get("available_targets", [])),
            }
            for assessment in failed
        ],
        "dropped": [assessment.get("phrase", "") for assessment in failed],
        "unmet": unmet,
        "reason": reason,
        "calculations": list(assessments),
        "result": None,
        "error": None,
        "model": "engine - clarify (typed calculation semantics not satisfied)",
    }
    if response.get("clarify") and response.get("model") != result["model"]:
        result["prior_clarification"] = {
            "model": response.get("model"),
            "dropped": list(response.get("dropped") or ()),
            "reason": response.get("reason"),
        }
    currency = next((row for row in assessments if row.get("specification") == "currency"), None)
    if currency is not None:
        result["currency"] = currency
    return result
