"""Registered domain adapters for the generic calculation engine.

Specifications recognize intent and bind typed columns.  They do not render SQL and they do not
execute arithmetic.  The shared searcher materializes their plans as ASTs and the shared verifier
checks those ASTs after ranking.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping

from engine.calculations.core import (
    CalculationIntent,
    CalculationPlan,
    ComputationEvidence,
    branch_realizes_plan,
)
from engine.currency_intent import CURRENCY_OTHER, CURRENCY_OWN, CURRENCY_UNSAID, CurrencyIntentKind, currency_intent
from engine.sql_ast import Aggregate, BinaryExpr, ColumnRef, Literal, SQLType
from engine.sql_schema import SchemaGraph, spaced_name


_ID_WORDS = frozenset({"id", "identifier", "key", "code"})
_MONEY_WORDS = frozenset({
    "amount", "budget", "charge", "cost", "expense", "fee", "gdp", "income",
    "paid", "payment", "price", "principal", "profit", "revenue", "sale", "sales",
    "spend", "subtotal", "turnover", "value",
})
_PERSON_WORDS = frozenset({"capita", "inhabitant", "inhabitants", "people", "person", "persons", "population"})
_RATE_WORDS = frozenset({"fraction", "percent", "percentage", "pct", "rate"})
OperandScores = Mapping[str, Mapping[tuple[str, str], float]]


def _words(value: str) -> tuple[str, ...]:
    spaced = spaced_name(value)
    return tuple(word.lower() for word in re.findall(r"[A-Za-z0-9]+", spaced))


def _column_label(column: ColumnRef) -> str:
    return f"{column.table}.{column.name}"


def _role_score(operand_scores: OperandScores | None, role: str, column: ColumnRef) -> float:
    if not operand_scores:
        return 0.0
    return float(operand_scores.get(role, {}).get((column.table, column.name), 0.0))


@dataclass(frozen=True)
class CurrencySpecification:
    """The currency an answer is wanted in. It plans nothing: an amount in another currency is a column the reading is
    offered (engine/program/connected.py Conversion). It says what the chosen answer made of the wish, from what the
    answer's amounts are in (core.AmountsEvidence), as the sheet says it: no name of a column decides what is money."""

    name: str = "currency"

    def detect(self, question: str) -> CalculationIntent | None:
        detected = currency_intent(question)
        if detected is None:
            return None
        return CalculationIntent(
            specification=self.name,
            operation="filter" if detected.kind == CurrencyIntentKind.FILTER else "convert",
            phrase=detected.phrase,
            target=detected.target,
            explicit=detected.explicit,
            attributes={
                "intent_rule": detected.rule,
                "negated": "true" if detected.negated else "false",
                "_question": question,
            },
            operands={"measure": "monetary amount"},
        )

    def plans(
        self,
        intent: CalculationIntent,
        graph: SchemaGraph,
        operand_scores: OperandScores | None = None,
    ) -> tuple[CalculationPlan, ...]:
        return ()

    def assess(self, intent: CalculationIntent, evidence: ComputationEvidence, tables,
               graph: SchemaGraph) -> dict[str, Any] | None:
        if evidence.verified:
            return self.realized(intent, evidence)
        return {**self._record(intent, evidence), "status": "unmet", "realization": None,
                "reason": "the selected planner supplied no typed calculation evidence"}

    @staticmethod
    def _record(intent: CalculationIntent, evidence: ComputationEvidence) -> dict[str, Any]:
        return {**intent.record(), "computation": evidence.record(), "available_targets": [], "proposal": ""}

    def realized(self, named: CalculationIntent | None, evidence: ComputationEvidence) -> dict[str, Any] | None:
        """What an own-data answer made of the currency its question names, None where there is nothing to record.
        ``named``: the currency phrase the question's words hold (``detect``), which tells a filter ("not in USD") and an
        order to convert; whether the answer is wanted in a currency, and in which, is the path's own closed question
        (``amounts.asked``, engine/program/answer.py convert_target), in any language.

        An answer is kept from a person in two cases alone, both of a question that is sure to want a currency: its amounts
        are in others and nothing could read them in this one, or the sheet names no currency and the question asks for a
        conversion by name. "What is the average salary in euros?" of a sheet that names none has its number: until
        2026-12-28 a header that was not one of 21 English words ("Salary", "Rent", "Hours", "Gehalt") was asked back
        whatever the sheet said."""
        amounts = evidence.amounts
        if amounts is None:
            return None
        if named is not None and named.operation == "filter":
            left_out = named.attributes.get("negated") == "true"
            if named.target in (amounts.excluded if left_out else amounts.kept):
                return {**self._record(named, evidence), "status": "satisfied", "realization": "currency_exclusion" if left_out else "currency_filter",
                        "reason": f"every query branch {'excludes' if left_out else 'filters rows to'} {named.target}"}
        target, held = amounts.asked, amounts.held
        if not target or not (amounts.converted or held):
            return None
        intent = named if named is not None and named.operation == "convert" and named.target == target else CalculationIntent(
            self.name, "convert", target, target, False, {"intent_rule": "convert_question"}, {"measure": "monetary amount"})
        record = {**self._record(intent, evidence), "figure": amounts.figure}
        if amounts.converted:
            done = f"each amount is read in {target} at its exchange rate"
            if amounts.left_out:
                return {**record, "status": "partial", "realization": "converted", "reason": f"{done}; {amounts.left_out} had no rate and are left out"}
            return {**record, "status": "satisfied", "realization": "converted", "reason": done}
        if held == {target}:
            return {**record, "status": "satisfied", "realization": "identity", "source_currency": {"state": "observed", "values": [target]},
                    "reason": f"every amount it reads is in {target}"}
        if held <= {target, CURRENCY_UNSAID}:
            if intent.explicit and amounts.sure:
                return {**record, "status": "unmet", "realization": None, "source_currency": {"state": "absent", "values": []},
                        "reason": "an explicit conversion needs a currency to convert from, and the sheet names none"}
            return {**record, "status": "satisfied", "realization": "unit_annotation", "source_currency": {"state": "absent", "values": []},
                    "reason": f"the sheet names no currency; {target} is the unit the question states"}
        # the reading was offered each amount in the target and took it as it stands; or one currency picks the same name in any; or the wish is not sure
        if amounts.offered or not amounts.sure or amounts.names and len(held) == 1 and CURRENCY_OWN not in held:
            return None
        codes = sorted(held - {target, CURRENCY_OWN, CURRENCY_OTHER, CURRENCY_UNSAID})
        return {**record, "status": "unmet", "realization": None,
                "source_currency": {"state": "observed" if codes else "several" if CURRENCY_OWN in held else "other", "values": codes},
                "reason": f"no exchange rate reads its amounts, in {', '.join(codes) or 'a currency it does not tell'}, in {target}"}


def _numeric_candidates(
    graph: SchemaGraph,
    phrase: str,
    preferred: frozenset[str] = frozenset(),
    learned: Mapping[tuple[str, str], float] | None = None,
) -> tuple[ColumnRef, ...]:
    phrase_words = set(_words(phrase))
    scored = []
    for schema_column in graph.columns:
        column = schema_column.ref
        words = set(_words(column.name))
        if not column.type.numeric or words & _ID_WORDS:
            continue
        overlap = len(words & phrase_words)
        preferred_hit = bool(words & preferred)
        exact = bool(words) and words <= phrase_words
        score = 4 * exact + 2 * overlap + preferred_hit
        if score:
            semantic = float((learned or {}).get((column.table, column.name), 0.0))
            scored.append((score, semantic, column))
    if not scored:
        return ()
    best_lexical = max(score for score, _, _ in scored)
    return tuple(column for lexical, _semantic, column in sorted(
        scored, key=lambda item: (-item[0], -item[1], item[2].table, item[2].name)
    ) if lexical == best_lexical)


def _unit_for(column: ColumnRef) -> str:
    words = set(_words(column.name))
    if words & _MONEY_WORDS:
        return "currency"
    if words & _PERSON_WORDS:
        return "person"
    return re.sub(r"\W+", "_", column.name.lower()).strip("_") or "quantity"


@dataclass(frozen=True)
class RatioSpecification:
    name: str = "ratio"

    def detect(self, question: str) -> CalculationIntent | None:
        text = " ".join(question.split())
        match = re.search(
            r"\b(?P<numerator>[A-Za-z0-9 _-]+?)\s+per\s+"
            r"(?P<denominator>capita|person|people|residents?|inhabitants?)\b",
            text,
            re.I,
        )
        if match:
            numerator = re.sub(r"\b(?:what|is|the|show|list|total|sum|average)\b", " ", match.group("numerator"), flags=re.I)
            numerator_phrase = " ".join(numerator.split())
            return CalculationIntent(
                specification=self.name,
                operation="divide",
                phrase=match.group(0),
                target="per_capita",
                attributes={"ratio_kind": "per_capita"},
                operands={"numerator": numerator_phrase, "denominator": "population"},
            )
        match = re.search(r"\bratio\s+of\s+(?P<numerator>.+?)\s+to\s+(?P<denominator>.+?)(?:\s+(?:by|where|for)\b|$)", text, re.I)
        if not match:
            match = re.search(r"\b(?P<numerator>.+?)\s+divided\s+by\s+(?P<denominator>.+?)(?:\s+(?:where|for)\b|$)", text, re.I)
        if not match:
            return None
        return CalculationIntent(
            specification=self.name,
            operation="divide",
            phrase=match.group(0),
            target="ratio",
            attributes={"ratio_kind": "explicit"},
            operands={
                "numerator": match.group("numerator").strip(),
                "denominator": match.group("denominator").strip(),
            },
        )

    def plans(
        self,
        intent: CalculationIntent,
        graph: SchemaGraph,
        operand_scores: OperandScores | None = None,
    ) -> tuple[CalculationPlan, ...]:
        numerators = _numeric_candidates(
            graph,
            intent.operands.get("numerator", ""),
            _MONEY_WORDS,
            (operand_scores or {}).get("numerator"),
        )
        denominators = _numeric_candidates(
            graph,
            intent.operands.get("denominator", ""),
            _PERSON_WORDS,
            (operand_scores or {}).get("denominator"),
        )
        out = []
        for numerator in numerators:
            for denominator in denominators:
                if numerator == denominator:
                    continue
                output_unit = f"{_unit_for(numerator)}/{_unit_for(denominator)}"
                out.append(CalculationPlan(
                    self.name,
                    BinaryExpr(Aggregate("SUM", numerator), "/", Aggregate("SUM", denominator)),
                    intent.target or "ratio",
                    output_unit,
                    "ratio_of_sums",
                    (("numerator", numerator), ("denominator", denominator)),
                    numerator.table,
                    2.5
                    + _role_score(operand_scores, "numerator", numerator)
                    + _role_score(operand_scores, "denominator", denominator),
                ))
        return tuple(sorted(
            out,
            key=lambda plan: (-plan.score, tuple(_column_label(c) for c in plan.required_columns)),
        ))

    def assess(self, intent: CalculationIntent, evidence: ComputationEvidence, tables,
               graph: SchemaGraph) -> dict[str, Any]:
        base = {**intent.record(), "computation": evidence.record(), "status": "unmet", "realization": None}
        if not evidence.verified:
            return {**base, "reason": "the selected planner supplied no typed calculation evidence",
                    "available": []}
        plans = self.plans(intent, graph)
        if not plans:
            return {**base, "reason": "the numerator and denominator could not be bound unambiguously",
                    "available": []}
        matched = []
        for branch in evidence.branches:
            branch_matches = [
                plan for plan in plans
                if branch_realizes_plan(branch, plan, graph)
            ]
            if len(branch_matches) != 1:
                return {**base, "reason": "every query branch must compute the same typed ratio",
                        "available": [plan.record() for plan in plans]}
            matched.append(branch_matches[0])
        if not matched or len({plan.expression for plan in matched}) != 1:
            return {**base, "reason": "set-operation branches disagree on ratio operands",
                    "available": [plan.record() for plan in plans]}
        plan = matched[0]
        return {
            **base,
            "status": "satisfied",
            "realization": "ratio",
            "reason": "every query branch divides the bound aggregate numerator by the bound aggregate denominator",
            "output_unit": plan.output_unit,
            "bindings": plan.record()["bindings"],
            "rule": plan.rule,
            "available": [plan.record() for plan in plans],
        }


def _rate_scale(graph: SchemaGraph, column: ColumnRef) -> tuple[float, str] | None:
    words = set(_words(column.name))
    if words & {"percent", "percentage", "pct"}:
        return 100.0, "percent"
    if words & {"fraction", "decimal"}:
        return 1.0, "fraction"
    # A generic 0.8 rate could mean 0.8% or an 80% fraction. Observed
    # magnitudes cannot establish its unit; require an explicit column unit.
    return None


def _has_temporal_alignment(graph: SchemaGraph, measure: ColumnRef, rate: ColumnRef) -> bool:
    if measure.table == rate.table:
        return True
    temporal_words = {"date", "effective", "from", "to", "until", "valid", "year"}
    rate_temporal = {
        column.ref for column in graph.by_table.get(rate.table, ())
        if set(_words(column.ref.name)) & temporal_words
    }
    if not rate_temporal:
        return True
    return any(
        foreign_key.tables == frozenset((measure.table, rate.table))
        and any(
            left in rate_temporal or right in rate_temporal
            for left, right in foreign_key.column_pairs
        )
        for foreign_key in graph.foreign_keys
    )


@dataclass(frozen=True)
class RateApplicationSpecification:
    name: str = "rate_application"

    def detect(self, question: str) -> CalculationIntent | None:
        text = " ".join(question.split())
        low = text.lower()
        kind = "tax" if re.search(r"\b(?:tax|vat|levy)\b|\bfiscal\s+charge\b", low) else (
            "commission" if re.search(r"\bcommission\b|\b(?:merchant|processing)\s+fee\b", low) else
            "interest" if re.search(r"\binterest\b|\bfinancing\s+charge\b", low) else
            "discount" if re.search(r"\bdiscount\b", low) else None
        )
        if kind is None:
            return None
        amount_output = bool(re.search(r"\b(?:amount|charge|cost|due|payable)\b", low))
        aggregate_output = bool(re.search(r"\b(?:total|sum)\b", low))
        action = bool(re.search(r"\b(?:apply|calculate|compute)\b", low))
        names_rate = bool(re.search(
            rf"\b(?:{kind}|tax|vat|levy|commission|interest|discount|merchant fee|processing fee)\s+"
            r"(?:percent(?:age)?|pct|fraction|rate)\b",
            low,
        ))
        if names_rate and not amount_output:
            return None
        asks_amount = amount_output or aggregate_output or action
        if not asks_amount:
            return None
        unsupported = ""
        if re.search(r"\b(?:bracket|marginal|progressive|tiered)\b", low):
            unsupported = "piecewise rate schedules are not represented"
        if kind == "interest" and not (
            re.search(r"\b(?:annual|yearly|one[ -]year)\b", low)
            and re.search(r"\bsimple\b", low)
        ):
            unsupported = "interest requires an explicit annual one-year simple-interest policy"
        kind_pattern = re.escape(kind)
        subtract = bool(re.search(
            rf"\b(?:subtract(?:ing)?|deduct(?:ing|ed)?|reduce(?:d|s|ing)?)\b[^.;,]*\b{kind_pattern}\b"
            rf"|\b(?:net of|after)\b(?:\s+\w+){{0,3}}\s+\b{kind_pattern}\b"
            rf"|\b{kind_pattern}\b(?:\s+\w+){{0,3}}\s+\b(?:deducted|subtracted)\b",
            low,
        ))
        add_words = r"add(?:ing|ed)?|plus|including" + (r"|with" if kind != "discount" else "")
        add = bool(re.search(
            rf"\b(?:{add_words})\b(?:\s+\w+){{0,2}}\s+\b{kind_pattern}\b"
            rf"|\binclusive of\b(?:\s+\w+){{0,2}}\s+\b{kind_pattern}\b",
            low,
        ))
        asks_rate_amount = bool(re.search(
            rf"\b(?:total|sum|calculate|compute)\s+(?:the\s+)?{kind}\s+(?:amount|charge|cost|due)\b",
            low,
        ))
        if kind == "discount" and not asks_rate_amount:
            subtract = True
        if subtract and add:
            unsupported = "the requested add-or-subtract direction is ambiguous"
        if re.search(r"\b(?:gross|net)\b", low) and not (subtract or add):
            unsupported = "gross or net requests require an explicit add-or-subtract direction"
        operation = "subtract_rate" if subtract and not add else (
            "add_rate" if add and not subtract else "apply_rate"
        )
        return CalculationIntent(
            specification=self.name,
            operation=operation,
            phrase=kind,
            target=kind,
            attributes={"rate_kind": kind, "unsupported": unsupported},
            operands={"measure": "monetary amount", "rate": f"{kind} percentage"},
        )

    def plans(
        self,
        intent: CalculationIntent,
        graph: SchemaGraph,
        operand_scores: OperandScores | None = None,
    ) -> tuple[CalculationPlan, ...]:
        if intent.attributes.get("unsupported"):
            return ()
        kind = intent.attributes.get("rate_kind", intent.target or "")
        rate_synonyms = {
            "tax": {"tax", "vat", "levy"},
            "commission": {"commission", "merchant", "processing", "fee"},
            "interest": {"interest", "financing"},
            "discount": {"discount"},
        }.get(kind, {kind})
        rates = []
        for schema_column in graph.columns:
            column = schema_column.ref
            words = set(_words(column.name))
            if column.type.numeric and words & rate_synonyms and words & _RATE_WORDS:
                scale = _rate_scale(graph, column)
                if scale is not None:
                    rates.append((column, scale))
        measure_preference = {"principal"} if kind == "interest" else _MONEY_WORDS
        measures = [
            column.ref for column in graph.columns
            if column.ref.type.numeric
            and set(_words(column.ref.name)) & measure_preference
            and not set(_words(column.ref.name)) & (_RATE_WORDS | rate_synonyms)
            and not set(_words(column.ref.name)) & _ID_WORDS
        ]
        out = []
        for measure in measures:
            for rate, (divisor, scale_rule) in rates:
                if not _has_temporal_alignment(graph, measure, rate):
                    continue
                normalized_rate = (rate if divisor == 1.0 else
                                   BinaryExpr(rate, "/", Literal(divisor, SQLType.REAL)))
                if intent.operation == "subtract_rate":
                    factor = BinaryExpr(Literal(1, SQLType.INTEGER), "-", normalized_rate)
                    alias = "net_amount"
                    mode = "subtract"
                elif intent.operation == "add_rate":
                    factor = BinaryExpr(Literal(1, SQLType.INTEGER), "+", normalized_rate)
                    alias = "gross_amount"
                    mode = "add"
                else:
                    factor = normalized_rate
                    alias = f"{kind}_amount"
                    mode = "amount"
                out.append(CalculationPlan(
                    self.name,
                    Aggregate("SUM", BinaryExpr(measure, "*", factor)),
                    alias,
                    "currency",
                    f"{kind}_{mode}_{scale_rule}" if mode != "amount" else f"{kind}_{scale_rule}",
                    (("measure", measure), ("rate", rate)),
                    measure.table,
                    2.0
                    + _role_score(operand_scores, "measure", measure)
                    + _role_score(operand_scores, "rate", rate),
                    measure,
                    factor,
                ))
        return tuple(sorted(
            out,
            key=lambda plan: (-plan.score, tuple(_column_label(c) for c in plan.required_columns)),
        ))

    def assess(self, intent: CalculationIntent, evidence: ComputationEvidence, tables,
               graph: SchemaGraph) -> dict[str, Any]:
        base = {**intent.record(), "computation": evidence.record(), "status": "unmet", "realization": None}
        if not evidence.verified:
            return {**base, "reason": "the selected planner supplied no typed calculation evidence",
                    "available": []}
        if intent.attributes.get("unsupported"):
            return {**base, "reason": intent.attributes["unsupported"], "available": []}
        plans = self.plans(intent, graph)
        if not plans:
            return {
                **base,
                "reason": "no unambiguous monetary measure and dimensionless rate are connected by typed keys",
                "available": [],
            }
        matched = []
        for branch in evidence.branches:
            branch_matches = [
                plan for plan in plans
                if branch_realizes_plan(branch, plan, graph)
            ]
            if len(branch_matches) != 1:
                return {**base, "reason": "every query branch must apply the same bound rate expression",
                        "available": [plan.record() for plan in plans]}
            matched.append(branch_matches[0])
        if not matched or len({plan.expression for plan in matched}) != 1:
            return {**base, "reason": "set-operation branches disagree on rate bindings",
                    "available": [plan.record() for plan in plans]}
        plan = matched[0]
        realization = {
            "subtract_rate": "rate_subtraction",
            "add_rate": "rate_addition",
        }.get(intent.operation, "rate_application")
        return {
            **base,
            "status": "satisfied",
            "realization": realization,
            "reason": "every query branch applies the requested typed rate expression to the bound monetary measure",
            "output_unit": plan.output_unit,
            "bindings": plan.record()["bindings"],
            "rule": plan.rule,
            "available": [plan.record() for plan in plans],
        }


SPECIFICATIONS = (
    CurrencySpecification(),
    RatioSpecification(),
    RateApplicationSpecification(),
)
