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
            proposes that a column's cells hold some of the question's words (which of them the question keeps rows by);
            after it the side call where it holds a day the question names both kept and left out (whether "since
            December 14" keeps December 14) ->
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
from dataclasses import dataclass, field, replace

from engine.llm import Decision, decide
from engine.named.chooser import PRIOR, score_candidates
from engine.named.names import NONE
from engine.named.units import Target
from engine.program.catalog import KIND_FAMILY, KIND_TABLE, Catalog
from engine.program.closed import (ANSWERED, ERRED, WARNED, AskedOn, asked_on, asked_on_record, answer_key, choice_record, choose_answer, convert_choice, convert_record, group_records, group_values,
                                   fused_reading, holds_record, kinds_record, order_record, reading_record, said_record, scale_record, table_scales, tie_record, weekday_record, part_record, compared_record, COMPARED,
                                   side_record, sided_fields, value_set_question, without_other_years)
from engine.program.dates import typed_dates
from engine.program.decoder import Decoded, Decoder
from engine.program.index import stated_probability
from engine.program.language import Program, coordinates
from engine.program.names import SLOT_LINE
from engine.program.output import in_header_words, read_as
from engine.program.scoring import DEFAULT_WEIGHTS, read_names
from engine.program.stock import question_phrases, stock_reader, workbook_targets
from engine.program.store import RequestTables
from engine.program.verifier import verify, verify_one
from engine.program.words import restated, without_day
from engine.request_timing import count, span
from engine.sheet import compile_workbook
from engine.sheet.names import TAB_NAME
from engine.sheet.payload import WorkbookPayload

DECODE_K = 50              # programs the decoder lists and the verifier runs
KIND_PLACES = 25           # of them, the places the kinds list's own forms may take; the late list's programs keep the others (Decoder.decode_kinds)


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
    (None when nothing ran); tokens are the input tokens the calls billed. The listed_* fields, pick and probabilities
    are of the list the answer was chosen from: the stock list, the late list where late, or the kinds list where
    kinds. The pick stands there as it is served, without a printed line the question does not ask for (_as_asked)."""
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
    late: bool = False                                   # the answer is the late list's (answer)
    late_asked: bool = False                             # the choice was asked on the late list too
    late_probabilities: dict[str, float] | None = None   # its answer there, where asked
    late_read_as: tuple[str, ...] = ()                   # the late list's read-as lines and rows, where asked
    late_rows: tuple[tuple[tuple, ...], ...] = ()
    kinds: bool = False                                  # the answer is the kinds list's (answer)
    kinds_asked: bool = False                            # the choice was asked on the kinds list too
    kinds_probabilities: dict[str, float] | None = None  # its answer there, where asked
    kinds_read_as: tuple[str, ...] = ()                  # the kinds list's read-as lines and rows, where asked
    kinds_rows: tuple[tuple[tuple, ...], ...] = ()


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


@dataclass(frozen=True)
class _Listing:
    """One list of candidates that ran, as the choice is asked about it: the candidates in decoder order, each one's
    read-as line and its answer's identity, the choice call's state and questions (None where nothing ran), and the
    decode the list was verified from."""
    listed: tuple
    lines: tuple[str, ...]
    answers: tuple[str, ...]
    state: dict | None
    questions: dict | None
    decoded: Decoded

    @property
    def programs(self) -> tuple[Program, ...]:
        return tuple(candidate.verified.scored.program for candidate in self.listed)


def _listing(question: str, prepared: Prepared, tables: RequestTables, fused, in_view: str | None, decoded: Decoded, ran: dict) -> _Listing:
    """The list one reading builds of its decode: verified and scored. ran: each program's verification by its expected
    answer type, shared by the lists of one question."""
    catalog = prepared.catalog
    verified = verify(decoded.programs, tables, fused.expected, top=DECODE_K, ran=ran)
    listed = tuple(candidate for candidate in score_candidates(verified, fused, catalog, PRIOR) if candidate.rows)
    lines = tuple(read_as(candidate.verified.scored.program, catalog) for candidate in listed)
    answers = tuple(answer_key(candidate.rows) for candidate in listed)
    state = questions = None
    if listed:
        state, questions = choice_record(catalog, question, [(line, candidate.rows) for line, candidate in zip(lines, listed)], in_view,
                                         [candidate.verified.scored.program for candidate in listed])
    return _Listing(listed, lines, answers, state, questions, decoded)


def _as_asked(chosen, prepared: Prepared, tables: RequestTables, record, fields) -> Program:
    """The chosen candidate's program as it is served: without a printed line that its other conditions keep alone
    already and that the reading call holds no likelier than no line. "How many orders came in today?", one order that
    day, was read as "Submitted at falls in 2026-12-26 and on the line 'b10 2026-12-26 requested jonas berg ...'". The
    line question offers every line of a short sheet, and its answer is read against an even share of the options
    (closed.api_scores): of 57, a line at 0.028 joined the reading though none stood at 0.967 (2026-12-26). It is left
    out here, after the choice, so no list, call, answer or mark changes; the shorter program is run, and served only
    where it returns the same rows."""
    program = chosen.verified.scored.program
    held, options = fields.get(SLOT_LINE) or {}, {name: option for option, name in (record.options.get(SLOT_LINE) or {}).items()}
    if NONE not in held:
        return program
    plain = prepared.decoder.without_unasked_lines(program, lambda name: name in options and held.get(options[name], 0.0) <= held[NONE])
    if plain == program:
        return program
    again = verify_one(replace(chosen.verified.scored, program=plain), tables, None).result
    return plain if again is not None and again.rows == chosen.verified.result.rows else program


def _asked_on(question: str, catalog: Catalog, reader) -> tuple[AskedOn | None, int]:
    """The day a question says it is asked on, with the periods it counts from that day (closed.asked_on), and the
    tokens of its call: one closed call before the reading, for a question that writes a day in digits alone. The
    question's phrases are read into vectors beside it, with the day and without, so the reading waits for one round
    and not for two. Raises LLMUnavailable."""
    state, questions, mapping = asked_on_record(question, catalog)
    if not questions:
        return None, 0
    phrases = sorted({phrase for said in (question, *(without_day(question, day) for day in mapping.values())) for phrase in question_phrases(said)})
    with span("decisions_asked_on"), ThreadPoolExecutor(max_workers=1) as beside:
        call = beside.submit(contextvars.copy_context().run, decide, state, questions)
        reader.encode(phrases)
        decision = call.result()
    return asked_on(mapping, decision.fields), decision.tokens


def answer(question: str, prepared: Prepared, tables: RequestTables, active_sheet: str | None = None) -> Answer:
    """One question over a prepared workbook, its programs run on tables (the request's, over prepared.catalog).
    active_sheet: the tab the client has in view when the question is asked; on a workbook of several tabs both records
    name it. The answer comes back with its mark, from the reading's and the choice's own probabilities
    (closed.choose_answer, engine/program/mark.py): no other model is asked about it. Raises LLMUnavailable.

    A question that says what day it is asked on ("Today is Saturday, 2026-12-26.") is read without that day, which is
    no date of its rows, and with the periods it counts from it ("last month", the 7 days up to it), on every list
    (_asked_on). It is no late form: without it the stock reading holds the day as a condition of the rows.

    Two lists, stock first and late second (owner, 2026-12-23). The stock list is built from the stock reading by the
    decoder without the late forms, and the choice is asked on it: no late form and no late evidence (the weekday, part
    and compared calls, a clock time, a two-digit ten, a number at a smaller unit) changes its programs, its order, the
    choice's body, the answer or its mark. The late list is built beside it from the late reading with the late forms;
    where it differs from the stock list the choice is asked on it too, in the same round. The late answer is served,
    with its own mark, where the stock choice did not decide (its answer is not ANSWERED) and the late choice decides
    on another program. Until then every form's candidates entered the one list: a form re-asked, on another list,
    questions the engine had answered and marked (beat-frontier REVIEW2: of ten harmful events on the keep gate, seven
    were another candidate picked on a changed list, two a mark moved on an unchanged program).

    Where both choices decide, the likelier answer is served: the late one if it is another answer, of a form the
    stock list does not hold, and its mark is the higher. A decided stock answer stood whatever the late choice said,
    and "how many players have an age greater than 21 and less than 28" was served the stock list's inclusive range
    (8,326, marked likely correct; 6,310 is right) over the late list's "above 21 and below 28", which the late choice
    decided at a higher mark: of 862 generated questions over nine training tables, the two lists lost 16 the one list
    had right and won one (2026-12-23). The stock list, its choice's body and its decision are computed as before, and no call is
    added.

    The kinds list is the third, by the same rule one step on. It is built from the late reading with what the kinds
    call reads, the late list's programs with the forms of the kinds list among them (Decoder.decode_kinds: its own
    forms take at most KIND_PLACES places); where it holds such a form the choice is asked on it too, in the same
    round. Its answer is served, with its own mark, only where neither the stock choice nor the late one decided and
    its choice decides on a form of its own, a program neither earlier list held: so no form of it changes the stock
    list or the late list by a program, a score, a place or a choice's body, nor an answer either of them decides.
    Entered on the late list, a kind's forms took every place of it: "which three states each had more than one million
    enrollees" lost the answer the late list had decided (fresh dev, 2026-12-23)."""
    catalog = prepared.catalog
    in_view = active_sheet
    reader = stock_reader()
    asked, asked_tokens = _asked_on(question, catalog, reader)
    # the day a question is asked on is no word of what it asks its rows for: the reading is given the rest of it
    said_of_rows = without_day(question, asked.day) if asked is not None else question

    def stock_read(**late):
        held = reader.read(said_of_rows, catalog, prepared.decoder, prepared.targets, **late)
        return held if asked is None else without_other_years(held, said_of_rows, catalog, asked)

    with span("program_read"):
        named = stock_read()
        record = reading_record(question, named, catalog, in_view, asked)
        # the late reading's own words, where it reads a number another way: its reading call is its own too
        late_named = stock_read(late=True) if restated(said_of_rows) else named
        own_words = late_named.reading.scores != named.reading.scores
        late_record = reading_record(question, late_named, catalog, in_view, asked) if own_words else record
    said_state, said_questions, said_words = said_record(question)
    order_state, order_questions = order_record(question)
    tie_state, tie_questions = tie_record(question)
    holds_state, holds_questions, held_texts = holds_record(question, named.reading.scores)
    late_holds_state, late_holds_questions, late_held_texts = holds_record(question, late_named.reading.scores) if own_words else (holds_state, holds_questions, held_texts)
    weekday_state, weekday_questions = weekday_record(question, catalog)
    compared_state, compared_questions, compared_numbers = compared_record(question, late_named.reading.scores)
    part_state, part_questions, part_spans = part_record(question)

    def read(asked_record):
        """The reading call over one record and, beside each other, its side call and its value-set call; the reading's
        answers are those the side call settled."""
        reading = decide(asked_record.state, asked_record.questions)
        side_state, side_questions, sides = side_record(question, asked_record, reading.fields)
        side_call = beside_call(beside, side_state, side_questions)
        set_question, set_names = value_set_question(asked_record, reading.fields)
        sets = decide(asked_record.state, {"value_set": set_question}) if set_question else None
        if side_call is not None:
            side = side_call.result()
            reading = Decision(sided_fields(reading.fields, sides, side.fields), reading.tokens + side.tokens)
        return reading, set_names, sets

    kinds_state, kinds_questions = kinds_record(question, catalog)

    def beside_call(pool, state, questions):
        return pool.submit(contextvars.copy_context().run, decide, state, questions) if questions else None

    with span("decisions_read"), ThreadPoolExecutor(max_workers=12) as beside:
        # the said, order, tie, holds, weekday, part, compared and kinds calls read the question alone, so they run beside the reading call and the value-set call
        kinds_call = beside_call(beside, kinds_state, kinds_questions)
        part_call = beside_call(beside, part_state, part_questions)
        weekday_call = beside_call(beside, weekday_state, weekday_questions)
        compared_call = beside_call(beside, compared_state, compared_questions)
        said_call = beside_call(beside, said_state, said_questions)
        holds_call = beside_call(beside, holds_state, holds_questions)
        late_holds_call = beside_call(beside, late_holds_state, late_holds_questions) if own_words else None
        late_read_call = beside.submit(contextvars.copy_context().run, read, late_record) if own_words else None
        order_call = beside.submit(contextvars.copy_context().run, decide, order_state, order_questions)
        tie_call = beside.submit(contextvars.copy_context().run, decide, tie_state, tie_questions)
        reading, set_names, sets = read(record)
        said = said_call.result() if said_call is not None else None
        order = order_call.result()
        tie = tie_call.result()
        holds = holds_call.result() if holds_call is not None else None
        weekday = weekday_call.result() if weekday_call is not None else None
        compared = compared_call.result() if compared_call is not None else None
        part = part_call.result() if part_call is not None else None
        late_reading, late_set_names, late_sets = late_read_call.result() if late_read_call is not None else (reading, set_names, sets)
        late_holds = late_holds_call.result() if late_holds_call is not None else holds
        kinds = kinds_call.result()
    tokens = (asked_tokens + reading.tokens + (sets.tokens if sets else 0) + (said.tokens if said else 0) + order.tokens + tie.tokens + (holds.tokens if holds else 0)
              + (weekday.tokens if weekday else 0) + (part.tokens if part else 0) + (compared.tokens if compared else 0) + kinds.tokens)
    if own_words:
        tokens += late_reading.tokens + (late_sets.tokens if late_sets else 0) + (late_holds.tokens if late_holds is not None and late_holds is not holds else 0)
    ordered = {**order.fields, **tie.fields}
    with span("program_pool"):
        ran: dict = {}
        fused = fused_reading(named, record, reading.fields, set_names, sets.fields["value_set"] if sets else None,
                              said_words, said.fields if said else None, prepared.linked, ordered, catalog,
                              set(prepared.scales.values()), held_texts, holds.fields["holds"] if holds else None, asked=asked)
        stock = _listing(question, prepared, tables, fused, in_view, prepared.decoder.decode(fused.reading, k=DECODE_K, weights=DEFAULT_WEIGHTS), ran)

        def late_fused_with(read: dict):
            """The late reading, with what the kinds call reads where ``read`` holds it."""
            return fused_reading(late_named, late_record, late_reading.fields, late_set_names, late_sets.fields["value_set"] if late_sets else None,
                                 said_words, said.fields if said else None, prepared.linked,
                                 {**ordered, **read, **({COMPARED + compared_numbers[field]: held for field, held in compared.fields.items() if field in compared_numbers} if compared else {})},
                                 catalog, set(prepared.scales.values()), late_held_texts, late_holds.fields["holds"] if late_holds else None,
                                 weekday.fields["weekday"] if weekday else None, part_spans, part.fields if part else None, late=True, asked=asked)

        late_fused = late_fused_with({})
        late = _listing(question, prepared, tables, late_fused, in_view, prepared.decoder.decode(late_fused.reading, k=DECODE_K, weights=DEFAULT_WEIGHTS, late=True), ran)
        kinds_fused = late_fused_with(kinds.fields)
        with_kinds = prepared.decoder.decode_kinds(kinds_fused.reading, late.decoded, k=DECODE_K, weights=DEFAULT_WEIGHTS, places=KIND_PLACES)
        kinded = _listing(question, prepared, tables, kinds_fused, in_view, with_kinds, ran) if with_kinds is not None else late
    # a later list is asked about only where it is another list than those before it
    asked_of = lambda listing: (listing.state, listing.questions)     # noqa: E731
    ask_late = late.questions is not None and asked_of(late) != asked_of(stock)
    ask_kinds = kinded is not late and kinded.questions is not None and asked_of(kinded) not in (asked_of(stock), asked_of(late))
    probabilities = late_probabilities = kinds_probabilities = None
    if stock.questions is not None or ask_late or ask_kinds:
        with span("decisions_choose"), ThreadPoolExecutor(max_workers=2) as beside:
            late_call = beside.submit(contextvars.copy_context().run, decide, late.state, late.questions) if ask_late else None
            kinds_call = beside.submit(contextvars.copy_context().run, decide, kinded.state, kinded.questions) if ask_kinds else None
            if stock.questions is not None:
                choice = decide(stock.state, stock.questions)
                probabilities, tokens = choice.fields["reading"], tokens + choice.tokens
            if late_call is not None:
                late_choice = late_call.result()
                late_probabilities, tokens = late_choice.fields["reading"], tokens + late_choice.tokens
            if kinds_call is not None:
                kinds_choice = kinds_call.result()
                kinds_probabilities, tokens = kinds_choice.fields["reading"], tokens + kinds_choice.tokens
        if ask_late:
            count("decisions_late_choices", 1)
        if ask_kinds:
            count("decisions_kinds_choices", 1)
    decision = _decision(stock, probabilities, reading.fields, catalog)
    served, served_probabilities = stock, probabilities
    late_decision = _decision(late, late_probabilities, late_reading.fields, catalog) if ask_late else None
    if decision.kind == ANSWERED:
        # both choices decided: the late answer where it is another answer, of a form the stock list does not hold,
        # and the engine marks it the likelier of the two
        if (late_decision is not None and late_decision.kind == ANSWERED and late.programs[late_decision.pick] not in stock.programs
                and late.answers[late_decision.pick] != stock.answers[decision.pick] and late_decision.mark > decision.mark):
            decision, served, served_probabilities = late_decision, late, late_probabilities
    else:
        stock_program = stock.programs[decision.pick] if decision.pick is not None else None
        if late_decision is not None and late_decision.kind == ANSWERED:
            # decided on the late list: its answer where it is another program than the stock pick, and no later list's
            if late.programs[late_decision.pick] != stock_program:
                decision, served, served_probabilities = late_decision, late, late_probabilities
        elif ask_kinds:
            kinds_decision = _decision(kinded, kinds_probabilities, late_reading.fields, catalog)
            if kinds_decision.kind == ANSWERED and kinded.programs[kinds_decision.pick] not in {*stock.programs, *late.programs}:
                decision, served, served_probabilities = kinds_decision, kinded, kinds_probabilities
    listed, lines = served.listed, served.lines
    chosen = listed[decision.pick] if decision.pick is not None else None
    programs, program = served.programs, None
    if chosen is not None:
        program = _as_asked(chosen, prepared, tables, *((record, reading.fields) if served is stock else (late_record, late_reading.fields)))
        if program != programs[decision.pick]:
            programs = (*programs[:decision.pick], program, *programs[decision.pick + 1:])
            lines = (*lines[:decision.pick], read_as(program, catalog), *lines[decision.pick + 1:])
    uncertain: tuple[str, ...] = ()
    if decision.kind == WARNED and decision.runner_up is not None:
        # a warned answer is the stock list's: its coordinates as the stock reading scores them (no kind's among them)
        theirs = set(coordinates(listed[decision.runner_up].verified.scored.program))
        uncertain = tuple(name for name in read_names(program, fused.reading) if name not in theirs)
    return Answer(decision.kind, program, chosen.rows if chosen else (),
                  lines[decision.pick] if chosen else "", decision.mass, uncertain, lines,
                  tuple(candidate.rows for candidate in listed), served.answers, served_probabilities, tokens,
                  programs, decision.pick, decision.runner_up,
                  decision.alike is not None, decision.sure, decision.mark, served is late and late is not stock,
                  ask_late, late_probabilities if ask_late else None, late.lines if ask_late else (),
                  tuple(candidate.rows for candidate in late.listed) if ask_late else (),
                  served is kinded and kinded is not late, ask_kinds, kinds_probabilities if ask_kinds else None,
                  kinded.lines if ask_kinds else (), tuple(candidate.rows for candidate in kinded.listed) if ask_kinds else ())


def _decision(listing: _Listing, probabilities, reading_fields, catalog: Catalog):
    """The choice's decision over one list (closed.choose_answer)."""
    worded = tuple(in_header_words(program, catalog) for program in listing.programs)
    # a reading that leaves out lines the sheet states as summaries rests on the group question's reading of them
    rests_on = tuple(stated_probability(program, catalog) for program in listing.programs)
    return choose_answer(probabilities, listing.answers, worded, reading_fields, rests_on)


__all__ = ["ANSWERED", "DECODE_K", "ERRED", "WARNED", "Answer", "Prepared", "answer", "convert_target", "prepare", "prepare_catalog"]
