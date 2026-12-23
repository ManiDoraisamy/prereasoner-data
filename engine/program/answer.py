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
from dataclasses import dataclass, field

from engine.llm import decide
from engine.named.chooser import PRIOR, score_candidates
from engine.named.units import Target
from engine.program.catalog import KIND_FAMILY, KIND_TABLE, Catalog
from engine.program.closed import (ANSWERED, ERRED, WARNED, answer_key, choice_record, choose_answer, convert_choice, convert_record, group_records, group_values,
                                   fused_reading, holds_record, order_record, reading_record, said_record, scale_record, table_scales, tie_record, weekday_record, part_record, compared_record, COMPARED,
                                   value_set_question)
from engine.program.dates import typed_dates
from engine.program.decoder import Decoder
from engine.program.index import stated_probability
from engine.program.language import Program, coordinates
from engine.program.output import in_header_words, read_as
from engine.program.scoring import DEFAULT_WEIGHTS
from engine.program.stock import stock_reader, workbook_targets
from engine.program.store import RequestTables
from engine.program.verifier import verify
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
    r00, r01, ...): its program, read-as line, rows and its answer's identity (closed.answer_key); pick is the likeliest
    answer's first listing (None when nothing ran) and runner_up the next answer's; probabilities is the choice's answer
    (None when nothing ran); tokens are the input tokens the calls billed."""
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
    if typed or groups:
        # its own span, apart from the first compile's: the [timing] line tells the first compile from the one again,
        # and counts the tabs compiled again and what made them (the texts typed as dates, the key columns grouped). The
        # first catalog is read no more and the first model is given up to the compile again (compile_workbook's
        # release), so a tab's first model goes before its second is built.
        catalog = None
        with span("program_compile_again"):
            again = compile_workbook(workbook, typed, before=model, groups=groups, roles=roles, release=True)
            catalog = Catalog.from_model(again)
        count("program_compile_again_tabs", sum(1 for first in model.tabs if first is None))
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
    tie_state, tie_questions = tie_record(question)
    holds_state, holds_questions, held_texts = holds_record(question, named.reading.scores)
    weekday_state, weekday_questions = weekday_record(question, catalog)
    compared_state, compared_questions, compared_numbers = compared_record(question, named.reading.scores)
    part_state, part_questions, part_spans = part_record(question)
    with span("decisions_read"), ThreadPoolExecutor(max_workers=7) as beside:
        # the said, order, tie, holds, weekday, part and compared calls read the question alone, so they run beside the reading call and the value-set call
        part_call = beside.submit(contextvars.copy_context().run, decide, part_state, part_questions) if part_questions else None
        weekday_call = beside.submit(contextvars.copy_context().run, decide, weekday_state, weekday_questions) if weekday_questions else None
        compared_call = beside.submit(contextvars.copy_context().run, decide, compared_state, compared_questions) if compared_questions else None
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
        weekday = weekday_call.result() if weekday_call is not None else None
        compared = compared_call.result() if compared_call is not None else None
        part = part_call.result() if part_call is not None else None
    tokens = (reading.tokens + (sets.tokens if sets else 0) + (said.tokens if said else 0) + order.tokens + tie.tokens + (holds.tokens if holds else 0)
              + (weekday.tokens if weekday else 0) + (part.tokens if part else 0) + (compared.tokens if compared else 0))
    with span("program_pool"):
        fused = fused_reading(named, record, reading.fields, set_names, sets.fields["value_set"] if sets else None,
                              said_words, said.fields if said else None, prepared.linked, {**order.fields, **tie.fields, **({COMPARED + compared_numbers[field]: held for field, held in compared.fields.items() if field in compared_numbers} if compared else {})}, catalog,
                              set(prepared.scales.values()), held_texts, holds.fields["holds"] if holds else None,
                              weekday.fields["weekday"] if weekday else None, part_spans, part.fields if part else None)
        decoded = prepared.decoder.decode(fused.reading, k=DECODE_K, weights=DEFAULT_WEIGHTS)
        verified = verify(decoded.programs, tables, fused.expected, top=DECODE_K)
        listed = [candidate for candidate in score_candidates(verified, fused, catalog, PRIOR) if candidate.rows]
        lines = tuple(read_as(candidate.verified.scored.program, catalog) for candidate in listed)
        answers = tuple(answer_key(candidate.rows) for candidate in listed)
    probabilities = None
    if listed:
        with span("decisions_choose"):
            state, questions = choice_record(catalog, question, [(line, candidate.rows) for line, candidate in zip(lines, listed)], in_view,
                                             [candidate.verified.scored.program for candidate in listed])
            choice = decide(state, questions)
        probabilities, tokens = choice.fields["reading"], tokens + choice.tokens
    worded = tuple(in_header_words(candidate.verified.scored.program, catalog) for candidate in listed)
    # a reading that leaves out lines the sheet states as summaries rests on the group question's reading of them
    rests_on = tuple(stated_probability(candidate.verified.scored.program, catalog) for candidate in listed)
    decision = choose_answer(probabilities, answers, worded, reading.fields, rests_on)
    chosen = listed[decision.pick] if decision.pick is not None else None
    uncertain: tuple[str, ...] = ()
    if decision.kind == WARNED and decision.runner_up is not None:
        theirs = set(coordinates(listed[decision.runner_up].verified.scored.program))
        uncertain = tuple(name for name in coordinates(chosen.verified.scored.program) if name not in theirs)
    return Answer(decision.kind, chosen.verified.scored.program if chosen else None, chosen.rows if chosen else (),
                  lines[decision.pick] if chosen else "", decision.mass, uncertain, lines,
                  tuple(candidate.rows for candidate in listed), answers, probabilities, tokens,
                  tuple(candidate.verified.scored.program for candidate in listed), decision.pick, decision.runner_up,
                  decision.alike is not None, decision.sure, decision.mark)


__all__ = ["ANSWERED", "DECODE_K", "ERRED", "WARNED", "Answer", "Prepared", "answer", "convert_target", "prepare", "prepare_catalog"]
