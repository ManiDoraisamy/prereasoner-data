# Deterministic calculations

Prereasoner treats arithmetic as part of the query, not as a number added after the query runs.
Typed AST nodes represent the operands and operation. No model decides whether a result is correct.
An answer's calculation is certified by the Decisions path's reading; the currency it is in is checked against what
the sheet says of its amounts (step 3).

## Serving flow

1. The Decisions path builds its own programs: a calculation of two aggregates, a line's price times its number and an
   amount read in another currency are forms and columns of it. No candidate pool is expanded with calculation plans.
2. `describe_computation()` records each selected expression, complete join predicate, guaranteed
   filter, and set-operation branch.
3. A question that wants its answer in a currency is told what the answer's amounts are in
   (`engine/program/connected.py:amounts_read`, `registry.assess_currency`). The amounts are read in it at their rates
   (`converted`); in it as they stand on the lines the answer keeps (`identity`); or in none the sheet names, and the
   question then states their unit (`unit_annotation`: "what is the average salary in euros" of a sheet that names no
   currency is its average). Amounts the sheet says are in another currency are never served as the one asked for: the
   answer is held back and the reply says which currencies they are in. A person is asked which currency the amounts are
   in only where the question asks for a conversion in so many words and the sheet names none.
4. `registry.detect_calculations()` extracts an explicit calculation request; a route that supplies no typed evidence
   for one fails closed (`KnowledgeReasoner._verify_calculations`).

## Registered specifications

| Specification | Accepted shape | Required evidence |
|---|---|---|
| Currency | filter, identity, unit annotation, or amounts read at their rates (`amount → USD`), in a total, an average, a ranking or a limit | ISO target; of each amount the answer's program reads, whether it is a converted column, what the sheet says of its currency, and the codes on the lines the program keeps |
| Ratio | `SUM(numerator) / SUM(denominator)` | two eligible numeric roles, selected complete registered-key path, same operands on every branch |
| Rate application | rate amount, `SUM(amount * rate)`; inclusive total, `SUM(amount * (1 + rate))`; deducted total, `SUM(amount * (1 - rate))` | monetary measure, dimensionless flat rate, unambiguous direction, selected complete registered-key path, temporal coordinate when the rate is dated |

Rate application recognizes flat tax/VAT, commission, discount, and explicit annual one-year simple
interest. A named category such as customer tier or payment instrument can select one flat rate per
row through an ordinary typed key join. Per-capita is a named ratio whose denominator must bind to a
population/person measure. Division renders with real-valued semantics and a
`NULLIF(denominator, 0)` guard.

The generic calculation planner deliberately abstains on tiered or progressive schedules,
compound or variable-period interest, latest-prior/as-of joins, missing temporal alignment, unknown
rate units, and ambiguous add/subtract direction or operand bindings. Compatible row factors compose
inside one aggregate: for example, currency conversion plus a customer-tier discount becomes one
`SUM(amount * exchange_rate * (1 - discount_rate))`. A row factor applies to each row before the rows
are combined, so the planned `SUM` follows the base query's aggregate: a base that averages the measure
gets the `AVG` of the factored rows (`engine/calculations/core.py:_output_realizes_plan` accepts
either). The verifier requires the final AST to equal a
composition of every detected specification; proving either factor alone is insufficient. A question
that merely asks for a tax, commission, or discount *rate* is an ordinary projection, not a request to
apply that rate.

ECB conversion does not weaken that rule. Its offline projection expands the active source release
to exact calendar-date rows and preserves both the true source business date and release ID. Serving
therefore performs a normal composite equality join on the line's currency and day; it does not synthesize a
latest-prior predicate.

## Extension contract

Add one immutable specification to `engine/calculations/specifications.py` and register exactly one
instance in `SPECIFICATIONS`. It must implement deterministic `detect`, `plans`, and `assess` methods.
Plans contain AST nodes, never SQL strings. Assessment consumes `ComputationEvidence`, never rendered
SQL. A matching arithmetic expression is insufficient: every bound table must be reachable in that
branch through complete join predicates matching registered `SchemaGraph` edges. Add adversarial tests
for wrong operand types, partial composite joins, every set-operation branch, unsupported policies,
and missing typed evidence.

If operation or operand retrieval needs improvement, extend
`training/props/calculation_contrastive.py` with train and query-disjoint heldout examples. Aggregate
intent regressions belong in `training/props/augment_intent.py`; its release probes include ranking
questions where a number denotes `LIMIT`, not `COUNT`. Regenerate both corpora, train the existing
property/intent LoRA, and gate it with both `eval_intent` and `eval_calculations`. Do not add a
calculation-only model.

## Compatibility

Responses expose the canonical `calculations` list. Currency assessments are also copied to the
legacy `currency` field while clients migrate. The compatibility field is a projection of the same
assessment, not a second policy path.
