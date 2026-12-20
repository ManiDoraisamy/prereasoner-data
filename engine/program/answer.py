"""A question over a workbook, answered or asked back: the program path with the Decisions API in its two places.

  prepare   the workbook compiled (engine/sheet), its text dates typed by the API and the workbook compiled again with
            them (engine/program/dates.py), the decoder warmed and each table's targets listed for the stock reading: once
            per workbook content (engine/prepared.py prepared_workbook keeps it), so it holds nothing of one request. A
            served request's links add the columns they reach (engine/program/connected.py), and the workbook so
            connected is prepared once per what it reaches (engine/prepared.py connected_workbook).
  convert   when the request's money columns can be read in other currencies, one closed question over the currencies:
            the one the question wants its answer in, if any, adds those columns converted.
  answer    on the request's tables (store.py, on the request's database): the stock reading (stock.py) -> the reading
            record (closed.py) -> one decide call, and a second over the value sets when the value question has an answer; beside them the said call over the question's own words and the order call over
            the question alone (whether it takes the first or the last lines of a table), and the holds call when the reading
            proposes that a column's cells hold some of the question's words (which of them the question keeps rows by) ->
            the fused reading -> the typed k-best decoder, top DECODE_K,
            every program verified on the request's tables -> the candidate order of the engine's prior chooser -> the
            candidates that returned rows -> the choice record -> one decide call -> the per-answer decision
            (closed.choose_answer): the answer and its mark, from the choice's own probability. Nothing waits for
            another model.

No model writes SQL or a program here: the API returns probabilities over options the engine built, the decoder builds
every program from the reading, and the verifier runs each one. Every external call goes through engine.llm.decide, and
LLMUnavailable reaches the caller: a question is not answered from a reading the API did not make.
"""
from __future__ import annotations

import contextvars
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from engine.llm import decide
from engine.named.chooser import PRIOR, score_candidates
from engine.named.units import Target
from engine.program.catalog import KIND_FAMILY, KIND_TABLE, Catalog
from engine.program.closed import (ANSWERED, CHOOSE_K, ERRED, WARNED, answer_key, choice_record, choose_answer, convert_choice, convert_record, group_records, group_values,
                                   fused_reading, grouping_fields, holds_record, order_record, reading_record, said_record, scale_record, table_scales, tie_record,
                                   value_set_question)
from engine.program.dates import typed_dates
from engine.program.decoder import Decoder
from engine.program.index import stated_probability
from engine.program.language import Program, coordinates
from engine.program.output import choice_words, in_header_words, read_as
from engine.program.scoring import DEFAULT_WEIGHTS
from engine.program.stock import stock_reader, workbook_targets
from engine.program.store import RequestTables
from engine.program.verifier import align_programs, bound_population, count_conflicts, scoped_order, semantic_conflicts, verified_binding, verify
from engine.request_timing import count, span
from engine.sheet import compile_workbook
from engine.sheet.names import TAB_NAME
from engine.sheet.payload import WorkbookPayload

DECODE_K = 50              # programs the decoder lists and the verifier runs


@dataclass
class Prepared:
    """One workbook, ready for questions: its catalog (text dates typed), decoder, each table's targets, the text dates
    typed (cell text -> ISO day or month) and, for a workbook a request's links connect (engine/program/connected.py),
    the column pairs its keys link. Nothing in it belongs to one request: the request's tables are built on the
    request's database (RequestTables). scales: each table's power of ten, the unit of magnitude it writes its figures
    in (closed.table_scales; 0 written in full), which a number the question states under a magnitude is read in.
    groups: {tab: {sheet column: {value: probability}}} of the key columns' values that stand for several of the others,
    each with the group question's probability (closed.group_values), whose lines the catalog holds as printed
    subtotals beside the lines they stand for; an answer leaving them out carries that probability."""
    catalog: Catalog
    decoder: Decoder
    targets: dict[str, tuple[list[Target], list[tuple[str, ...]]]]
    typed: dict[str, str] = field(default_factory=dict)
    linked: frozenset[tuple[str, str]] = frozenset()
    scales: dict[str, int] = field(default_factory=dict)
    groups: dict[str, dict[int, dict[str, float]]] = field(default_factory=dict)


@dataclass(frozen=True)
class Answer:
    """What the path says back. kind: answered (sure when the mark is from its formula's cut ``sure`` up: very likely
    correct; else likely correct), warned (likely wrong: given, with the coordinates the runner-up answer reads differently
    in uncertain; alike when the runner-up's reading reads word for word like it) or erred (very likely wrong: program,
    rows and read_as are then the likeliest reading, served when its retry cannot answer; empty when no candidate ran).
    mass: the likeliest answer's probability, summed over the candidates returning it; mark: the fitted formula's
    probability that it is right (engine/program/mark.py), which sets its kind.

    For serving, evaluation and display: listed_* hold every candidate that returned rows, in decoder order (the choice's
    r00, r01, ...): its program, read-as line, rows and its answer's identity (closed.answer_key); pick is the supported
    listing when physically constrained, otherwise the strongest for the winning answer (None when nothing ran). scores holds each listing's final answer mass, while
    probabilities keeps the raw choice. traces records applied adjustments by listing. tokens counts billed input tokens."""
    kind: str
    program: Program | None
    rows: tuple[tuple, ...]
    read_as: str
    mass: float | None
    uncertain: tuple[str, ...]
    listed_read_as: tuple[str, ...]
    listed_rows: tuple[tuple[tuple, ...], ...]
    listed_answers: tuple[str, ...]
    probabilities: dict[str, float] | None
    tokens: int
    listed_programs: tuple[Program, ...] = ()
    pick: int | None = None
    runner_up: int | None = None
    alike: bool = False
    sure: bool = False
    mark: float | None = None
    scores: tuple[float, ...] = ()
    traces: dict[int, dict] = field(default_factory=dict)


_observed_pool = contextvars.ContextVar("observed_pool", default=None)


@contextmanager
def observe_pool():
    """Expose the actual verified listings to a diagnostic caller even if the choice call fails.
    Local to one question. The observer never supplies an answer or changes what the chooser sees."""
    pool = {}
    token = _observed_pool.set(pool)
    try:
        yield pool
    finally:
        _observed_pool.reset(token)


def prepare(workbook: WorkbookPayload) -> Prepared:
    """A workbook ready for questions. Raises LLMUnavailable when the date-typing, the scale or a group call fails. The
    scale call reads the tables' titles and headers and the group calls each a key column's values (by its tab and
    sheet column), which typing dates does not move, so they run beside the date typing. Once dates are typed and the
    values that stand for several of their column's others are read, only the tabs holding a typed text or such a
    column are compiled again (compile_workbook's before), once, and a tab compiled again for its groups alone keeps
    the line roles its first compile read (compile_workbook's roles)."""
    roles: dict[int, dict] = {}
    with span("program_compile"):
        model = compile_workbook(workbook, roles=roles)
        catalog = Catalog.from_model(model)
    with ThreadPoolExecutor(max_workers=2) as beside:
        scaled = beside.submit(contextvars.copy_context().run, scales_of, catalog)
        grouped = beside.submit(contextvars.copy_context().run, groups_of, catalog)
        with span("decisions_dates"):
            typed = typed_dates(catalog)
        scales, groups = scaled.result(), grouped.result()
    if typed and not groups:
        from engine.sheet.grid import reads_typed
        # A proposed date may not occur on any sheet. Avoid rebuilding the catalog
        # or dropping the only reusable model for an unchanged single-tab workbook.
        if not any(reads_typed(tab, typed) for tab in workbook.tabs):
            return prepare_catalog(catalog, typed, scales=scales, groups=groups)
    if typed or groups:
        # its own span, apart from the first compile's: the [timing] line tells the first compile from the one again,
        # and counts the tabs compiled again and what made them (the texts typed as dates, the key columns grouped)
        # No reader needs the first catalog after the three calls join. A one-tab
        # workbook has no other tab to reuse, so release its model as well.
        del catalog
        if len(model.tabs) == 1:
            model = None
        with span("program_compile_again"):
            again = compile_workbook(workbook, typed, before=model, groups=groups, roles=roles)
            rebuilt = 1 if model is None else sum(1 for tab, first in zip(again.tabs, model.tabs) if tab is not first)
            del model
            catalog = Catalog.from_model(again)
        count("program_compile_again_tabs", rebuilt)
        count("dates_typed", len(typed))
        count("group_columns", sum(len(columns) for columns in groups.values()))
    return prepare_catalog(catalog, typed, scales=scales, groups=groups)


def scales_of(catalog: Catalog) -> dict[str, int]:
    """Each data table's unit of magnitude (closed.scale_record): one Decisions call, none when no table holds a
    number column. Raises LLMUnavailable."""
    state, questions, keys = scale_record(catalog)
    if not questions:
        return {}
    with span("decisions_scales"):
        return table_scales(decide(state, questions).fields, keys)


GROUP_CALLS = 4     # group calls sent at a time


def groups_of(catalog: Catalog) -> dict[str, dict[int, dict[str, float]]]:
    """{tab: {sheet column: {value that stands for several of the column's others: its probability}}} (closed.group_records,
    group_values): one Decisions call per column asked, GROUP_CALLS at a time; a column none of whose values does is
    left out, and a workbook with no such column asks nothing. Raises LLMUnavailable."""
    records = group_records(catalog)
    if not records:
        return {}
    # one header and one value list make one request body: asked once, applied to each column (a district column on
    # six year tabs: one call, not six)
    bodies = {json.dumps([state, questions], sort_keys=True): (state, questions) for state, questions, _tab, _col, _keys in records}
    with span("decisions_groups"), ThreadPoolExecutor(max_workers=min(GROUP_CALLS, len(bodies))) as pool:
        calls = {body: pool.submit(contextvars.copy_context().run, decide, *asked) for body, asked in bodies.items()}
        answers = {body: call.result() for body, call in calls.items()}
    count("decisions_group_calls", len(bodies))
    out: dict[str, dict[int, dict[str, float]]] = {}
    for state, questions, tab, col, keys in records:
        values = group_values(answers[json.dumps([state, questions], sort_keys=True)].fields, keys)
        if values:
            out.setdefault(tab, {})[col] = values
    return out


def family_columns(catalog: Catalog) -> frozenset[tuple[str, str]]:
    """Pairs of "<table>.<position>" column ids, both ways: a family table's column and the column of the same name on
    a tab the family merges. The two hold the same cells, so the API splits a value the question names between them,
    as it does between a key and the column it keys into; the value sets read the pair as one column
    (closed.value_set_scores). "Between Hawaii County and Maui County" named both counties on the family of state
    tabs and neither firmly on the Hawaii tab, where the answer was then read from one county's line (2026-11-29)."""
    pairs: set[tuple[str, str]] = set()
    for family in catalog.tables:
        if family.kind != KIND_FAMILY:
            continue
        tabs = {line.tab for line in family.lines}
        named: dict[str, int] = {}
        for position, column in enumerate(family.columns):
            if column.role != TAB_NAME and column.name:     # the column naming each line's tab is the family's own
                named.setdefault(column.name.casefold(), position)
        for table in catalog.tables:
            if table.kind != KIND_TABLE or table.tab not in tabs:
                continue
            for position, column in enumerate(table.columns):
                at = named.get(column.name.casefold())
                if at is not None:
                    a, b = f"{family.id}.{at}", f"{table.id}.{position}"
                    pairs.update(((a, b), (b, a)))
    return frozenset(pairs)


def prepare_catalog(catalog: Catalog, typed: dict[str, str] | None = None, linked: frozenset[tuple[str, str]] = frozenset(),
                    scales: dict[str, int] | None = None, groups: dict[str, dict[int, dict[str, float]]] | None = None) -> Prepared:
    """A compiled workbook's catalog ready for questions: the decoder warmed and each table's targets listed. typed: the
    text dates its compile read; linked: the column pairs its keys link (engine/program/connected.py), to which the
    pairs a family table shares with the tabs it merges are added (family_columns); scales: each table's unit of
    magnitude (scales_of); groups: the values its compile set apart as standing for several of their column's others
    (groups_of)."""
    with span("program_prepare"):
        decoder = Decoder(catalog)
        decoder.warm()
        targets = workbook_targets(catalog)
    return Prepared(catalog, decoder, targets, dict(typed or {}), linked | family_columns(catalog), dict(scales or {}), dict(groups or {}))


def convert_target(question: str, catalog: Catalog, targets: list[str], active_sheet: str | None = None) -> str | None:
    """The currency the question wants its answer in, among ``targets``, or None: one closed question, asked before the
    reading because it decides whether the reading is offered the money columns converted into it
    (engine/program/connected.py Conversion). Raises LLMUnavailable."""
    state, questions, criteria = convert_record(catalog, question, targets, active_sheet)
    with span("decisions_convert"):
        decision = decide(state, questions)
    return convert_choice(decision.fields["convert"], criteria)


def answer(question: str, prepared: Prepared, tables: RequestTables, active_sheet: str | None = None) -> Answer:
    """One question over a prepared workbook, its programs run on tables (the request's, over prepared.catalog).
    active_sheet: the tab the client has in view when the question is asked; on a workbook of several tabs both records
    name it. The answer comes back with its mark, from the reading's and the choice's own probabilities
    (closed.choose_answer, engine/program/mark.py): no other model is asked about it. Raises LLMUnavailable."""
    catalog = prepared.catalog
    in_view = active_sheet
    with span("program_read"):
        named = stock_reader().read(question, catalog, prepared.decoder, prepared.targets)
        record = reading_record(question, named, catalog, in_view)
    said_state, said_questions, said_words = said_record(question)
    order_state, order_questions = order_record(question)
    tie_state, tie_questions = tie_record(question, record, catalog)
    holds_state, holds_questions, held_texts = holds_record(question, named.reading.scores)
    with span("decisions_read"), ThreadPoolExecutor(max_workers=4) as beside:
        # the said, order, tie and holds calls read the question alone, so they run beside the reading call and the value-set call
        said_call = beside.submit(contextvars.copy_context().run, decide, said_state, said_questions) if said_questions else None
        holds_call = beside.submit(contextvars.copy_context().run, decide, holds_state, holds_questions) if holds_questions else None
        order_call = beside.submit(contextvars.copy_context().run, decide, order_state, order_questions)
        tie_call = beside.submit(contextvars.copy_context().run, decide, tie_state, tie_questions)
        reading = decide(record.state, record.questions)
        set_question, set_names = value_set_question(record, reading.fields)
        sets = decide(record.state, {"value_set": set_question}) if set_question else None
        said = said_call.result() if said_call is not None else None
        order = order_call.result()
        tie = tie_call.result()
        holds = holds_call.result() if holds_call is not None else None
    tokens = reading.tokens + (sets.tokens if sets else 0) + (said.tokens if said else 0) + order.tokens + tie.tokens + (holds.tokens if holds else 0)
    with span("program_pool"):
        record, fields = grouping_fields(record, reading.fields, tie.fields)
        fused = fused_reading(named, record, fields, set_names, sets.fields["value_set"] if sets else None,
                              said_words, said.fields if said else None, prepared.linked, {**order.fields, **tie.fields}, catalog,
                              set(prepared.scales.values()), held_texts, holds.fields["holds"] if holds else None)
        decoded = prepared.decoder.decode(fused.reading, k=DECODE_K, weights=DEFAULT_WEIGHTS)
        verified = verify(decoded.programs, tables, fused.expected, top=DECODE_K)
        listed = [candidate for candidate in score_candidates(verified, fused, catalog, PRIOR) if candidate.rows]
        programs = tuple(candidate.verified.scored.program for candidate in listed)
        alignment = align_programs(programs, [candidate.verified for candidate in listed], fused.reading, catalog)
        binding = verified_binding(programs[:CHOOSE_K], alignment, decoded.supported)
        order = scoped_order(question, programs[:CHOOSE_K], alignment)
        if binding:
            order.insert(0, order.pop(order.index(binding[0])))
        if order and order[0]:
            order.extend(range(len(order), len(listed)))
            listed = [listed[j] for j in order]
            programs = tuple(programs[j] for j in order)
            alignment = tuple(alignment[j] for j in order)
        lines = tuple(read_as(program, catalog) for program in programs)
        answers = tuple(answer_key(candidate.rows) for candidate in listed)
        observed = _observed_pool.get()
        if observed is not None:
            observed.update(catalog=catalog, programs=programs, rows=tuple(c.rows for c in listed),
                            decoded=len(decoded.programs), verified=len(verified),
                            search=decoded, checks=verified, fields=fields, options=record.options, alignment=alignment,
                            interpreted=fused.reading.scores, expected=fused.expected, offer_order=order,
                            bindings=fused.reading.intent.bindings, exclusions=fused.reading.intent.excluded,
                            source_constraint=binding[1] if binding else None)
    probabilities = None
    if listed:
        with span("decisions_choose"):
            choices = [(choice_words(program, catalog), candidate.rows)
                       for program, candidate in zip(programs, listed, strict=True)]
            state, questions = choice_record(catalog, question, choices, in_view, programs)
            choice = decide(state, questions)
        probabilities, tokens = choice.fields["reading"], tokens + choice.tokens
    worded = tuple(in_header_words(candidate.verified.scored.program, catalog) for candidate in listed)
    # a reading that leaves out lines the sheet states as summaries rests on the group question's reading of them
    rests_on = tuple(stated_probability(candidate.verified.scored.program, catalog) for candidate in listed)
    conflicts = count_conflicts(programs[:CHOOSE_K], answers, record.options, reading.fields)
    conflicts = semantic_conflicts(programs[:CHOOSE_K], answers, alignment, fused.reading, conflicts)
    # A complete, independently witnessed interval, scale or population has
    # a unique physical interpretation. Keep raw mass and mark disagreement.
    decision = choose_answer(probabilities, answers, worded, reading.fields, rests_on, conflicts,
                             required_pick=0 if binding else None)
    # Retain the source of each adjustment on the query record. It contains only indices and weights.
    traces = {i: {"summary_support": p} for i, p in enumerate(rests_on) if p != 1}
    # Identical answers can arise from different calculations. Prefer the one
    # supported by every binding only when a single role edit repairs the winner.
    # This never moves answer mass, changes the mark, or overrides a count check.
    at = decision.pick
    if binding and at == 0:
        traces.setdefault(at, {}).update(source_constraint=binding[1])
    elif at is not None and bound_population(programs[at], alignment[at]):
        traces.setdefault(at, {}).update(source_constraint="bound_population")
    if not binding and at is not None and at not in conflicts and alignment[at].missing and answers[:CHOOSE_K].count(answers[at]) > 1:
        repair = semantic_conflicts(programs[:CHOOSE_K], answers, alignment, fused.reading, {},
                                    representative=at).get(at)
        if repair and answers[repair.alternative] == answers[at] and repair.alternative not in conflicts:
            other = repair.alternative
            if (rests_on[other] >= rests_on[at] and probabilities.get(f"r{other:02d}", 0) > 0
                    and listed[at].rows == listed[other].rows):
                traces.setdefault(other, {}).update(replaced_reading=at, supported_role=repair.reason)
                decision = replace(decision, pick=other)
    for i, conflict in decision.adjustments:
        traces.setdefault(i, {}).update({conflict.reason + "_alternative": conflict.alternative,
                                         conflict.reason + "_margin": conflict.margin})
    if observed is not None:
        from engine.program.closed import answer_masses
        raw, first = answer_masses(probabilities, answers)
        raw_leader = min(raw, key=lambda a: (-raw[a], first[a]), default=None)
        observed.update(raw_group=first.get(raw_leader),
                        group_changed=decision.pick is not None and answers[decision.pick] != raw_leader,
                        pick=decision.pick, weighted=decision.scores, adjustments=traces,
                        choice=probabilities, mark=decision.mark, runner_up=decision.runner_up)
    chosen = listed[decision.pick] if decision.pick is not None else None
    uncertain: tuple[str, ...] = ()
    if decision.kind == WARNED and decision.runner_up is not None:
        theirs = set(coordinates(listed[decision.runner_up].verified.scored.program))
        uncertain = tuple(name for name in coordinates(chosen.verified.scored.program) if name not in theirs)
    return Answer(decision.kind, chosen.verified.scored.program if chosen else None, chosen.rows if chosen else (),
                  lines[decision.pick] if chosen else "", decision.mass, uncertain, lines,
                  tuple(candidate.rows for candidate in listed), answers, probabilities, tokens,
                  programs, decision.pick, decision.runner_up,
                  decision.alike is not None, decision.sure, decision.mark, decision.scores, traces)


__all__ = ["ANSWERED", "DECODE_K", "ERRED", "WARNED", "Answer", "Prepared", "answer", "convert_target", "observe_pool", "prepare", "prepare_catalog"]
