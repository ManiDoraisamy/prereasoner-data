"""A question over a workbook, answered or asked back: the program path with the Decisions API in its two places.

  prepare   the workbook compiled (engine/sheet), what its cells do not show by themselves asked of the API in calls beside
            one another (its text dates, engine/program/dates.py; the units, times, groups, lists, names, totals and
            headings of closed.py's loading calls), the tabs their answers touch compiled again with them, the decoder warmed
            and each table's targets listed for the stock reading: once per workbook content (engine/prepared.py
            prepared_workbook keeps it), so it holds nothing of one request. The other ways a person reads each small table
            are laid out where a question first reads them, and kept with it (ArrangedWays). A
            served request's links add the columns they reach (engine/program/connected.py), and the workbook so
            connected is prepared once per what it reaches (engine/prepared.py connected_workbook).
  convert   when the request's money columns can be read in other currencies, one closed question over the currencies:
            the one the question wants its answer in, if any, adds those columns converted.
  answer    how the question's own numbers are read (closed.numbers_record) and the day it says it is asked on
            (closed.asked_on_record), before all else; then over the sheet as it lies and, where that is not decided, over
            its other layouts (_in_any_layout),
            on the request's tables (store.py, on the request's database): the stock reading (stock.py) -> the reading
            record (closed.py) -> one decide call, and a second over the value sets when the value question has an answer; beside them the said call over the question's own words and the order call over
            the question alone (whether it takes the first or the last lines of a table), and the holds call when the reading
            proposes that a column's cells hold some of the question's words (which of them the question keeps rows by), and
            the calls that each read one more thing for the late and the kinds lists (_answered); after it the side call
            where it holds a day the question names both kept and left out (whether "since December 14" keeps December
            14) ->
            the fused reading -> the typed k-best decoder, top DECODE_K,
            every program verified on the request's tables -> the candidate order of the engine's prior chooser -> the
            candidates that returned rows -> the choice record -> one decide call -> the per-answer decision
            (closed.choose_answer): the answer and its mark, from the choice's own probability. Nothing waits for
            another model.

No model writes SQL or a program here: the API returns probabilities over options the engine built, the decoder builds
every program from the reading, and the verifier runs each one. Every external call goes through engine.llm.decide, and
LLMUnavailable reaches the caller: a question is not answered from a reading the API did not make. The calls that could
only mark a finished answer again leave it where they fail (_heard).
"""
from __future__ import annotations

import contextvars
import json
import math
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import cached_property, partial
from types import MappingProxyType

from engine.llm import Decision, LLMUnavailable, decide
from engine.named.chooser import PRIOR, score_candidates
from engine.named.names import NONE
from engine.named.units import Target
from engine.program.catalog import KIND_FAMILY, KIND_TABLE, Catalog, as_stored
from engine.program.closed import (ANSWERED, CONVERT_SURE, CURRENCY_ASKED_MOST, ERRED, KINDS_CLOCK, WARNED, AnswerChoice, AskedOn, asked_on, asked_on_record, answer_key, asked_rows, choice_record, clock_fields, clock_record, column_asked, choice_told, choose_answer, column_marks, column_records, CONVERT_OFFER, convert_record, cells_record, cells_way, figures_fields, figures_record, group_line_records, group_records, group_values, items_way, listing_marks, listing_records, own_lines, peer_records, peers_read,
                                   side_record, sided_fields, with_further_options, fused_reading, absence_record, amount_record, currencies_said, currency_days, currency_record, asked_part_record, asked_size_record, shared_record, shared_told, held_record, held_sheet, holds_record, unheld, kinds_record, lists_record, marked_beside, marked_fields, marked_kind, marks_record, names_read, names_record, none_record, other_scale_questions, note_line, note_record, says_note, stated_record, none_texts, order_record, reading_record, said_record, scale_record, suffix_powers, suffix_records, table_scales, column_units, unit_record, step_records, steps_read, time_records, times_said, tie_record, weekday_record, part_record, compared_record, COMPARED,
                                   left_record, left_text_record, left_texts, leftover_record, limited_record, changes_told, takes_several_columns, two_figures_stand, worked_record, formula_record, other_formulas_record, stands_record, each_column, several_record, heading_record, headings_read, lines_of_the_list, lines_that_add_up, says_denied, settled_as_asked, settled_by_currency, settled_by_table, signed_record, sorted_record, tables_record, tied_record, together_record, twins_record, whole_record, yes_record, yes_said, line_step_read, lines_record, numbers_record, numbers_said, written_record, value_set_question, units_record, held_units_record, api_scores, line_cells_record, among_record, without_other_years)
from engine.program.closed import ROLLED_WORTH, Gathered, Rolled, amounts_read, gathered_called, gathered_record, rolled_called, rolled_columns, rolled_line_record, rolled_lines, rolled_only, rolled_only_record, rolled_record
from engine.program.closed import money_codes, money_records, split_record, split_told, tallies_told, tally_records
from engine.program.dates import typed_dates
from engine.program.decoder import NOTHING_MOST, Decoded, Decoder, unstated
from engine.program.index import index_of, stated_probability, words_of
from engine.program.execute import run
from engine.program.language import Check, Col, Groups, Program, Stated, by_day, columns_of, coordinates, end_of_days, is_sound, other_ways, read_once, turned, with_columns, with_times
from engine.program.mark import EDGE, mark_formula
from engine.program.naming import with_names
from engine.program.units import holds_two_units, in_full
from engine.program.names import ANSWER_TYPES, KIND_SLOTS, NE, NO, OVER, SLOT_ANSWER_TYPE, SLOT_CALC_OP, SLOT_LINE, SLOT_QUANTIFIER, SLOT_SEVERAL_KEPT, SLOT_SORTED, SLOT_SPLIT, SLOT_UNIT, VERSUS, coordinate
from engine.program.output import in_header_words, read_as
from engine.program.rolled import adds_currencies, gathered
from engine.program.scoring import DEFAULT_WEIGHTS, compares, read_names
from engine.program.semantics import fold
from engine.program.stock import question_phrases, stock_reader, workbook_targets
from engine.program.store import RequestTables
from engine.program.verifier import takes_lines_for_cells, takes_one_of_several, verify, verify_one
from engine.program.words import WrittenNumbers, restated, without_day
from engine.request_timing import count, span
from engine.sheet import TimesRead, compile_tab, compile_workbook
from engine.sheet.arranged import ASKED_WAYS, BY_CELL, BY_CHANGE, BY_ITEM, BY_PAIR, LIST_WAYS, ORDER, Arranged, Steps, formats_of, tables_shown
from engine.sheet.grid import Grid
from engine.sheet.model import SheetModel, Table
from engine.sheet.names import TAB_NAME, V_NUMBER, V_TEXT
from engine.sheet.payload import WorkbookPayload

DECODE_K = 50              # programs the decoder lists and the verifier runs
KIND_PLACES = 25           # of them, the places the kinds list's own forms may take; the late list's programs keep the others (Decoder.decode_kinds)
STOCK, LATE, KINDS = "stock", "late", "kinds"     # the lists a question's candidates are chosen from, in the order they are built (answer)


@dataclass
class Prepared:
    """One workbook, ready for questions: its catalog (text dates typed), decoder, each table's targets, the text dates
    typed (cell text -> ISO day or month) and, for a workbook a request's links connect (engine/program/connected.py),
    the column pairs its keys link. Nothing in it belongs to one request: the request's tables are built on the
    request's database (RequestTables). scales: each table's power of ten, the unit of magnitude it writes its figures
    in (closed.table_scales; 0 written in full), which a number the question states under a magnitude is read in; units:
    {table id: {a number column's folded header: its own power of ten}} of the tables whose columns differ (closed.column_units).
    groups: {tab: {sheet column: {value: probability}}} of the key columns' values that stand for several of the others,
    each with the group question's probability (closed.group_values), whose lines the catalog holds as printed
    subtotals beside the lines they stand for; an answer leaving them out carries that probability. nones: {a column's
    folded header: its folded texts that say a line has none of what the column names} (closed.none_texts); leftovers:
    {it: its folded texts of lines for what is left over beside the things it names} (closed.left_texts)."""
    catalog: Catalog
    decoder: Decoder
    targets: dict[str, tuple[list[Target], list[tuple[str, ...]]]]
    typed: dict[str, str] = field(default_factory=dict)
    linked: frozenset[tuple[str, str]] = frozenset()
    scales: dict[str, int] = field(default_factory=dict)
    units: dict[str, dict[str, int]] = field(default_factory=dict)
    groups: dict[str, dict[int, dict[str, float]]] = field(default_factory=dict)
    nones: dict[str, tuple[str, ...]] = field(default_factory=dict)
    leftovers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    named: dict[str, int] = field(default_factory=dict)      # {table id: the position of the column that names its lines} (names_of)
    # the workbook's small tables laid out other ways, a preparation a way (ArrangedWays), each made where a question first
    # reads it (_in_any_layout); the tables of those it reads are then held in ``catalog`` by their ids
    arranged: Mapping[str, "Prepared"] = field(default_factory=dict)
    way: str = ""        # the way these tables are laid out anew (one of ``arranged``); none for a workbook as it lies
    tallies: dict[str, frozenset[str]] = field(default_factory=dict)     # {table id: the folded headers of its columns whose numbers are no money, where its lines name their currency} (tallies_of)

    @cached_property
    def powers(self) -> frozenset[int]:
        """The powers of ten the workbook's figures are written in, a table's or one of its columns'."""
        return frozenset({*self.scales.values(), *(power for held in self.units.values() for power in held.values())})

    @cached_property
    def holds(self) -> list[dict]:
        """What the holding call is shown of the workbook (closed.held_sheet): the same for every question, built with
        the first. Tables laid out anew are asked nothing of what they hold."""
        return held_sheet(self.catalog)


@dataclass(frozen=True)
class Instead:
    """The answer another list of the same reading chose instead of the one served, at its own mark (_instead_of)."""
    mark: float
    program: Program
    read_as: str
    rows: tuple[tuple, ...]
    answer: str


@dataclass(frozen=True)
class Stood:
    """How an answer stood once its lists had decided, as its mark read it (_likeliest, _as_held), kept as serving read
    it: an answer's level is of the mark these give (mark_stood), not of its list's, and the mark's fit reads it here and
    rebuilds none of it (training/marks/fit.py). alone: the mark before any of it, the best a list or a layout gave this
    answer; against: the answers other layouts of the sheet give that differ from it, each at its mark; instead: those its
    own lists chose instead, which stand against it where it is decided alone (set_against); missing: what the holding
    call was asked, each with the probability that the sheet does not hold it (heard_missing); laid: the way the tables
    were laid out for this answer, where it is not the sheet's own layout's. Every answer that has a mark keeps it."""
    alone: float | None
    against: tuple[Instead, ...] = ()
    instead: tuple[Instead, ...] = ()
    missing: tuple[tuple[str, float], ...] = ()
    laid: str = ""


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
    are of the list the answer was chosen from, which ``listing`` names (STOCK, LATE or KINDS); ``decided`` holds every
    list the choice was asked on of the sheet as it lies, the stock list first, each with its decision (Decided),
    whichever layout's answer is served: the mark's formula is fitted on them (training/marks/fit.py), and which other
    layouts are read hangs on the marks it gives (_in_any_layout), so with a served layout's in their place the formula
    chose what it was fitted on, and of one dev question each of two fits undid the other (FD-0266, 2026-12-28). The pick
    stands on its list as it is served, without a printed line the question does not ask for (_as_asked)."""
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
    listing: str = STOCK
    decided: tuple["Decided", ...] = ()
    steps: str = ""                                      # how the question asks a figure to move from one line to the next, if it does (closed.line_step_read)
    items: str | None = None                             # the way its tables are laid out by the items their cells list that the question is about (closed.items_way)
    instead: tuple[Instead, ...] = ()                    # the other answers its lists chose, the likeliest first (_likeliest)
    unheld: str = ""                                     # what the sheet seems not to hold, where that alone warns: "thing", "whose" or "when" (_as_held)
    stood: Stood | None = None                           # how it stood once its lists had decided: what its mark read then (_likeliest, _as_held)
    column: str = ""                                     # the column whose values its reading holds the question to ask for (closed.column_asked)
    thing: str = ""                                      # the type of thing the question asks for, as its reading has it
                                                         # (names.ANSWER_TYPES: "percent", "code"); "" where it has none

    def asked(self, name: str) -> "Decided | None":
        """The list ``name`` (STOCK, LATE or KINDS) of the sheet as it lies, as the choice was asked on it, or None where it
        was not."""
        return next((held for held in self.decided if held.listing == name), None)

    # What a later list held, read from ``decided``: the answer is that list's; the choice was asked on it too; its
    # answer there, its read-as lines and its rows, where asked.
    late = property(lambda self: self.listing == LATE)
    late_asked = property(lambda self: self.asked(LATE) is not None)
    late_probabilities = property(lambda self: held.probabilities if (held := self.asked(LATE)) else None)
    late_read_as = property(lambda self: held.lines if (held := self.asked(LATE)) else ())
    late_rows = property(lambda self: held.rows if (held := self.asked(LATE)) else ())
    kinds = property(lambda self: self.listing == KINDS)
    kinds_asked = property(lambda self: self.asked(KINDS) is not None)
    kinds_probabilities = property(lambda self: held.probabilities if (held := self.asked(KINDS)) else None)
    kinds_read_as = property(lambda self: held.lines if (held := self.asked(KINDS)) else ())
    kinds_rows = property(lambda self: held.rows if (held := self.asked(KINDS)) else ())


@dataclass(frozen=True)
class Decided:
    """One list the choice was asked on, and its decision. listing: STOCK, LATE or KINDS; choice: the decision over it
    (closed.AnswerChoice: its kind, pick, mass, its mark and the facts the mark read); programs, rows, answers and
    lines: its candidates in the choice's order, each one's rows as run, its answer's identity and its read-as line;
    probabilities: the choice's answer over them (None where nothing ran). What serving reads of its pick beside its
    mark: unstated, it keeps lines by a period the question alone does not state (decoder.unstated); over, the other
    lists whose pick gives way to it where the choice decided on both (_in_the_asked_unit, _passed_over). differs: another
    program than the stock list's pick, an answer of its own to the mark's fit (training/marks/fit.py)."""
    listing: str
    choice: AnswerChoice
    programs: tuple[Program, ...]
    rows: tuple[tuple[tuple, ...], ...]
    answers: tuple[str, ...]
    lines: tuple[str, ...]
    probabilities: dict[str, float] | None
    differs: bool = False
    unstated: bool = False
    over: tuple[str, ...] = ()


def prepare(workbook: WorkbookPayload) -> Prepared:
    """A workbook ready for questions. Raises LLMUnavailable when the date typing or a call beside it fails. What a
    column's numbers write is settled first of all, where nothing on the workbook says it (marks_of): every other call
    reads the columns it makes numbers. Typing dates moves nothing the calls beside it read, each a function of its own
    that says what it asks: the names the lines go by (names_of), the units of the figures (scales_of), the texts that
    say there is none and those for what is left over (nones_of, leftovers_of), the values that stand for several others
    (groups_of), the cells that list several things (listings_of), the letters after numbers (suffixes_of), the
    currencies a column's amounts are written in where they are several (money_of), the columns that hold one amount of
    each line between them (split_of), which numbers are no money where the lines name their currency (tallies_of), the
    headings that hold one sort of thing (peers_of), the times (times_of), and the lines that may be totals or headings
    (lines_of). A sheet that holds nothing of the kind asks nothing. Once all have answered, only the tabs of which
    something was read that the compile takes are compiled again (compile_workbook's before), once, and a tab compiled
    again for its columns alone keeps the line roles its first compile read (compile_workbook's roles). A time of day a
    word tells ("5:20 PM") is laid on the cells as they stand (Catalog.lay_clocks). The other ways its tables are laid
    out are made where a question reads them (ArrangedWays), but that by the cells of columns that hold one sort of
    thing each, whose headings and cells a call of every question shows (closed.cells_record): it is made here."""
    roles: dict[int, dict] = {}
    asked: dict[str, dict] = {}     # the group calls' answers by request body
    with span("program_compile"):
        model = compile_workbook(workbook, roles=roles)
        marks = marks_of(model)
        if marks:
            model = compile_workbook(workbook, before=model, marks=marks, roles=roles, release=True)
            count("columns_marked", sum(len(columns) for columns in marks.values()))
        catalog = Catalog.from_model(model)
    with ThreadPoolExecutor(max_workers=8) as beside:
        whose = beside.submit(contextvars.copy_context().run, names_of, catalog)
        scaled = beside.submit(contextvars.copy_context().run, scales_of, catalog)
        unnamed = beside.submit(contextvars.copy_context().run, nones_of, catalog)
        left_over = beside.submit(contextvars.copy_context().run, leftovers_of, catalog)
        grouped = beside.submit(contextvars.copy_context().run, groups_of, catalog, asked)
        listed = beside.submit(contextvars.copy_context().run, listings_of, catalog)
        suffixed = beside.submit(contextvars.copy_context().run, suffixes_of, catalog)
        paid = beside.submit(contextvars.copy_context().run, money_of, catalog)
        tallied = beside.submit(contextvars.copy_context().run, tallies_of, catalog)
        sorted_out = beside.submit(contextvars.copy_context().run, split_of, catalog)
        headed = beside.submit(contextvars.copy_context().run, peers_of, model)
        timed = beside.submit(contextvars.copy_context().run, times_of, catalog)
        doubtful = beside.submit(contextvars.copy_context().run, lines_of, workbook, model)
        with span("decisions_dates"):
            typed, clocks = typed_dates(catalog)
        (scales, units), groups, lists, suffixes, nones, leftovers, peers, times = (scaled.result(), grouped.result(), listed.result(), suffixed.result(), unnamed.result(),
                                                                    left_over.result(), headed.result(), timed.result())
        people, named = whose.result()
        kept, summed, headings = doubtful.result()
        money, tallies, split = paid.result(), tallied.result(), sorted_out.result()
    if typed or groups or lists or suffixes or people or times or kept or summed or headings or money or split:
        # its own span, apart from the first compile's: the [timing] line tells the first compile from the one again,
        # and counts the tabs compiled again and what made them (the texts typed as dates, the key columns grouped, the
        # columns read as lists, those whose numbers have letters after them, those of times). The first catalog is read
        # no more and the first model is given up to the compile again (compile_workbook's release), so a tab's first
        # model goes before its second is built.
        catalog = None
        with span("program_compile_again"):
            again = compile_workbook(workbook, typed, before=model, groups=groups, roles=roles, release=True, lists=lists, suffixes=suffixes, people=people, times=times, kept=kept, headings=headings, summed=summed, money=money, split=split)
            catalog = Catalog.from_model(again)
        count("program_compile_again_tabs", sum(1 for first in model.tabs if first is None))
        count("dates_typed", len(typed))
        count("group_columns", sum(len(columns) for columns in groups.values()))
        count("listing_columns", sum(len(columns) for columns in lists.values()))
        count("suffix_columns", sum(len(columns) for columns in suffixes.values()))
        count("full_names", sum(len(pairs) for pairs in people.values()))
        count("time_columns", sum(len(columns) for columns in times.values()))
        count("kept_line_tabs", len(kept))
        count("summed_line_tabs", len(summed))
        count("heading_tabs", len(headings))
        count("money_marks", len(money))
        count("split_amounts", len(split))
        model = again
    if clocks:
        catalog.lay_clocks(clocks)
    ways = ArrangedWays(workbook, model, catalog, typed, scales, asked, nones, leftovers, peers, units, clocks, tallies, split)
    if peers:
        ways.get(BY_CELL)
    return prepare_catalog(catalog, typed, scales=scales, groups=groups, nones=nones, leftovers=leftovers, lines_named=named, units=units, arranged=ways, tallies=tallies)


class ArrangedWays(Mapping):
    """{way: a preparation of the workbook's tables laid out that way (engine/sheet/arranged.py)}, in the order they are
    weighed in; a way no table takes is absent. Each is laid out, compiled and prepared when a question first reads it,
    and kept with the workbook for every later one, whichever request asks: most questions read none, the sheet's own
    layout deciding them, and none but one about the items its cells list reads those of the items. Made with the loading, the
    pairs of accounts that 1,039 users' cells list took 26 of its 41 seconds (DataBench 063_Influencers, 2026-12-27).
    A workbook is read by several questions at once, so one is made at a time (``_lock``); stored, it holds the ways
    made so far and what the others are made from.

    ``peers``: the columns that hold one sort of thing each (peers_of), laid out by their cells. A
    column of a sheet so laid out is asked which of its values stand for several of the others as any sheet's is
    (groups_of; ``asked``: the answers held already): the provinces' headings hold "All provinces" too, and stand in a column
    only there. Its figures are in the unit of the table it lays out, or of its column of that name (``units``), and what
    says there is none in one of the columns laid out by their cells (``nones``) says so in the column of the cells
    (CatalogTable.gaps). Its cells hold the times ``clocks`` gives them, and its numbers are as sure as the least sure of
    that table's (Column.sure). A way that keeps the columns that hold one amount of each line between them (``split``) has
    that amount beside them too. ``catalog``: the workbook's own, whose tables' ids ``scales`` and ``units`` are by. By
    change they run through the steps in time a call of its own reads (steps_of). Reading a way raises LLMUnavailable
    where a call of its own fails; the next question that reads it asks again."""

    def __init__(self, workbook: WorkbookPayload, model, catalog: Catalog, typed: dict[str, str], scales: dict[str, int], asked: dict[str, dict],
                 nones: dict[str, tuple[str, ...]], leftovers: dict[str, tuple[str, ...]], peers: dict[tuple[str, int], frozenset[int]], units: dict[str, dict[str, int]], clocks: Mapping[str, int],
                 tallies: dict[str, frozenset[str]], split: frozenset[tuple[str, ...]]):
        self._shown, self._formats, self._name = tables_shown(model), formats_of(workbook), workbook.name
        self._typed, self._scales, self._asked, self._nones, self._leftovers, self._peers, self._units, self._clocks, self._tallies, self._split = typed, scales, asked, nones, leftovers, peers, units, clocks, tallies, split
        self._sure = {(table.tab, table.index): min((column.sure for column in table.columns), default=1.0) for table in self._shown}
        self._ids = {(table.table.tab, table.table.index): table.id for table in catalog.tables if table.kind == KIND_TABLE}
        self._made: dict[str, Prepared] = {}
        self._lock = threading.Lock()

    def __getstate__(self) -> dict:
        return {name: value for name, value in as_stored(self.__dict__).items() if name not in ("_lock", "_sheets")}

    def __setstate__(self, state: dict) -> None:
        self.__dict__.update(state)
        self._lock = threading.Lock()

    @cached_property
    def _sheets(self) -> Arranged:
        """The tables laid out anew and compiled, before they are prepared."""
        apart = frozenset(place for place, table_id in self._ids.items() if len(set(self._units.get(table_id, {}).values())) > 1)
        return Arranged(self._shown, self._formats, lambda payload, **known: compile_workbook(payload, self._typed, split=self._split, **known), self._peers, apart, self._name, steps_of)

    def __contains__(self, way: object) -> bool:
        with self._lock:
            return way in self._made or way in self._sheets

    def __iter__(self) -> Iterator[str]:
        return (way for way in ORDER if way in self)

    def __len__(self) -> int:
        return sum(1 for _way in self)

    def __getitem__(self, way: str) -> Prepared:
        with self._lock:
            if way not in self._made:
                with span("program_arranged"):
                    self._made[way] = self._prepared(way)
            return self._made[way]

    def get(self, way: str, default=None):
        return self[way] if way in self else default

    def _prepared(self, way: str) -> Prepared:
        _laid, read, of = self._sheets[way]
        before = self._sheets.sheets_before(way)
        catalog = Catalog.from_model(read, before, of)
        groups = groups_of(catalog, self._asked)
        if groups:
            catalog = Catalog.from_model(self._sheets.grouped(way, groups), before, of)
        for table in catalog.tables:
            for column in table.columns:
                if column.kind == V_NUMBER:
                    column.sure = min(column.sure, self._sure[(table.layout.tab, table.layout.index)])
        if self._clocks:
            catalog.lay_clocks(self._clocks)
        unsaid = tuple(sorted({text for table in self._shown for column in table.columns if column.col in self._peers.get((table.tab, table.index), ())
                               for text in self._nones.get(fold(column.name), ())}))
        cells = {fold(table.columns[table.cell_column].name): unsaid for table in catalog.tables if unsaid and table.cell_column is not None}
        of_table = {table.id: self._ids[(table.layout.tab, table.layout.index)] for table in catalog.tables}
        return replace(prepare_catalog(catalog, self._typed, scales={at: self._scales.get(held, 0) for at, held in of_table.items()}, groups=groups, nones={**self._nones, **cells},
                                       leftovers=self._leftovers, units={at: self._units[held] for at, held in of_table.items() if held in self._units},
                                       tallies={at: self._tallies[held] for at, held in of_table.items() if held in self._tallies}), way=way)


def marks_of(model: SheetModel) -> dict[str, dict[int, tuple[str, float]]]:
    """{tab: {sheet column: (the mark before its numbers' decimals, or that its cells hold several numbers or one thing told
    by several; the probability of that reading)}} of the columns whose
    numbers nothing on the workbook says how to read (closed.column_records, column_marks): one Decisions call per table
    holding any, and one for those of whole numbers with a mark between them, LOADING_CALLS at a time, none on nearly every
    workbook. Raises LLMUnavailable."""
    records = column_records(model)
    if not records:
        return {}
    with span("decisions_columns"), ThreadPoolExecutor(max_workers=min(LOADING_CALLS, len(records))) as pool:
        calls = [pool.submit(contextvars.copy_context().run, decide, record.state, record.questions) for record in records]
        answers = [call.result().fields for call in calls]
    count("decisions_column_calls", len(records))
    return column_marks(records, answers)


def scales_of(catalog: Catalog) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    """Each data table's unit of magnitude (closed.scale_record), and each number column's own where a table's columns
    differ (closed.unit_record): two Decisions calls beside each other (closed.other_scale_questions is the second's), none when
    no table holds a number column, and one more where some table's columns differ. Raises LLMUnavailable."""
    state, questions, keys = scale_record(catalog)
    if not questions:
        return {}, {}
    with span("decisions_scales"), ThreadPoolExecutor(max_workers=1) as beside:
        others = beside.submit(contextvars.copy_context().run, decide, state, other_scale_questions(keys))
        fields = decide(state, questions).fields
        figures, apart, asked = unit_record(catalog, fields, keys)
        units = column_units(decide(figures, apart).fields, asked) if apart else {}
        return table_scales({**fields, **others.result().fields}, keys), units


def tallies_of(catalog: Catalog) -> dict[str, frozenset[str]]:
    """{table id: the folded headers of its columns whose numbers are no money} of the tables whose lines name their currency
    in a column of codes (closed.tally_records): one Decisions call of up to CURRENCY_ASKED_MOST columns, LOADING_CALLS at a
    time, none for a workbook with no such table. Raises LLMUnavailable."""
    records = tally_records(catalog)
    if not records:
        return {}
    with span("decisions_tallies"), ThreadPoolExecutor(max_workers=min(LOADING_CALLS, len(records))) as pool:
        calls = [pool.submit(contextvars.copy_context().run, decide, state, questions) for state, questions, _told in records]
        read = [tallies_told(call.result().fields, told) for call, (_state, _questions, told) in zip(calls, records)]
    return {table_id: frozenset().union(*(one.get(table_id, ()) for one in read)) for table_id in dict.fromkeys(table_id for one in read for table_id in one)}


def nones_of(catalog: Catalog) -> dict[str, tuple[str, ...]]:
    """The texts of each text column that say a line has none of what the column names, by the column's folded header
    (closed.none_record): one Decisions call, none where no column holds a text to ask of. Raises LLMUnavailable."""
    state, questions, keys = none_record(catalog)
    if not questions:
        return {}
    with span("decisions_nones"):
        return none_texts(decide(state, questions).fields, keys)


def leftovers_of(catalog: Catalog) -> dict[str, tuple[str, ...]]:
    """The texts of each text column that are of a line for what is left over beside the things it names, by the column's
    folded header: one Decisions call of every column (closed.left_record) and one of each text it finds
    (closed.left_text_record), none where there is nothing to ask of. Raises LLMUnavailable."""
    state, questions, keys = left_record(catalog)
    if not questions:
        return {}
    with span("decisions_leftovers"):
        state, questions, texts = left_text_record(catalog, decide(state, questions).fields, keys)
        return left_texts(decide(state, questions).fields, texts) if questions else {}


TIED_ROUNDS = 3     # a line kept may leave another that now adds up the lines beside it: asked of again, at most so often


def lines_of(workbook: WorkbookPayload, model) -> tuple[dict, dict, dict]:
    """What the lines of a workbook's tabs are where their figures and places leave it open: (kept_of's two, headings_of's of the
    tabs as those leave them). "Melon", 100 under apples, pears and plums that cost 100 together, was held for their total
    when the labels were asked of, and "Dairy" after it for no label at all: what the fruit cost was 500, the whole list's
    (a made-up list, 2026-12-26). Raises LLMUnavailable."""
    kept, summed, tabs = kept_of(workbook, model)
    headings, entries = headings_of(tabs)
    return {tab: kept.get(tab, frozenset()) | entries.get(tab, frozenset()) for tab in {**kept, **entries}}, summed, headings


def kept_of(workbook: WorkbookPayload, model) -> tuple[dict[str, frozenset[tuple[int, int]]], dict[str, dict[tuple[int, int], tuple[int, int]]], list]:
    """({tab: the places of the cells of its lines that are one more thing of their list, though a figure of theirs or a few
    add up the lines beside it}, {tab: those of its lines that stand for the few lines beside them, though the sheet lists
    them among those}, the tabs so read) (closed.tied_record): one Decisions call where the workbook holds a line so doubtful, none else. A tab
    with a line so read is compiled again and its other such lines are asked of, those seen aside: "Rent" kept, the four
    bills may add up to a fifth, and the totals of two teams known, the line under them is the whole list's. Raises
    LLMUnavailable."""
    kept: dict[str, set[tuple[int, int]]] = {}
    summed: dict[str, dict[tuple[int, int], tuple[int, int]]] = {}
    seen: set[tuple[str, tuple[int, int]]] = set()
    read = dict(enumerate(model.tabs))
    tabs = read
    for _round in range(TIED_ROUNDS):
        state, questions, keys = tied_record([table for tab in tabs.values() for table in tab.tables], seen)
        if not questions:
            break
        with span("decisions_tied"):
            fields = decide(state, questions).fields
        seen.update((tab, place) for tab, place, *_ in keys.values())
        found, adding = lines_of_the_list(fields, keys), lines_that_add_up(fields, keys)
        for tab, cells in found.items():
            kept.setdefault(tab, set()).update(cells)
        for tab, held in adding.items():
            summed.setdefault(tab, {}).update(held)
        tabs = {at: compile_tab(workbook.tabs[at], kept=held, summed=lines, grid=Grid(workbook.tabs[at], None, held, tab.marks, lines))      # its numbers read as they were
                for at, tab in tabs.items() if tab.name in found or tab.name in adding for held, lines in ((kept.get(tab.name, ()), summed.get(tab.name)),)}
        read = {**read, **tabs}
    return {tab: frozenset(cells) for tab, cells in kept.items()}, summed, list(read.values())


def headings_of(tabs: list) -> tuple[dict[str, frozenset[tuple[int, int]]], dict[str, frozenset[tuple[int, int]]]]:
    """({tab: the places of its lone labels that head the lines under them}, {tab: those of the texts right under a list, and of
    the lines of marks beside their number, that are lines of it}) (closed.heading_record): one Decisions call where a tab
    holds a label alone on its line over figures, which nothing else sets apart, or right under its list, or such a line of
    marks; none where no tab does. Raises LLMUnavailable."""
    state, questions, keys = heading_record(tabs)
    if not questions:
        return {}, {}
    with span("decisions_headings"):
        return headings_read(decide(state, questions).fields, keys)


LOADING_CALLS = 4     # column or group calls sent at a time
READ_CALLS = 30       # a question's calls that run side by side: no question asks every one


def groups_of(catalog: Catalog, asked: dict[str, dict]) -> dict[str, dict[int, dict[str, float]]]:
    """{tab: {sheet column: {value that stands for several of the column's others: its probability}}} (closed.group_records,
    group_values): one Decisions call per column asked, LOADING_CALLS at a time; a column none of whose values does is
    left out, and a workbook with no such column asks nothing. Where a value does, a line that holds it is asked of too,
    one call per table: a value naming several on a line of the table's own is left out (closed.group_line_records).
    asked: the answers held already, by request body, which takes the new ones: a sheet laid out anew holds the columns
    of the sheet it is of. Raises LLMUnavailable."""
    def fields_of(records: list[tuple]) -> list[Mapping[str, Mapping[str, float]]]:
        """Each record's answer, one header and one value list making one request body: asked once, applied to each
        column (a district column on six year tabs: one call, not six)."""
        bodies = [json.dumps([state, questions], sort_keys=True) for state, questions, *_ in records]
        new = {body: record[:2] for body, record in zip(bodies, records) if body not in asked}
        if new:
            with span("decisions_groups"), ThreadPoolExecutor(max_workers=min(LOADING_CALLS, len(new))) as pool:
                calls = {body: pool.submit(contextvars.copy_context().run, decide, *record) for body, record in new.items()}
                asked.update((body, call.result().fields) for body, call in calls.items())
            count("decisions_group_calls", len(new))
        return [asked[body] for body in bodies]

    out: dict[str, dict[int, dict[str, float]]] = {}
    standing: dict[tuple[str, int], list[tuple[str, ...]]] = {}
    records = group_records(catalog)
    for (_state, _questions, tab, col, keys), fields in zip(records, fields_of(records)):
        values = group_values(fields, keys)
        if values:
            out.setdefault(tab, {}).setdefault(col, {}).update(values)
            standing.setdefault((tab, col), []).extend(held for held in keys.values() if held and held[0] in values)
    # a value that stands for several others on a line that is one of the table's own marks no summary
    records = group_line_records(catalog, standing)
    own: dict[str, set[tuple[int, str]]] = {}
    summed: dict[str, set[tuple[int, str]]] = {}
    for (_state, _questions, tab, keys), fields in zip(records, fields_of(records)):
        lines = own_lines(fields, keys)
        own.setdefault(tab, set()).update(lines)
        summed.setdefault(tab, set()).update({(col, value) for col, held in keys.values() for value in held} - lines)
    for tab, lines in own.items():
        for col, value in lines - summed[tab]:
            out[tab][col].pop(value, None)
    return {tab: kept for tab, columns in out.items() if (kept := {col: values for col, values in columns.items() if values})}


def _columns_read(records: Sequence[tuple[dict, dict, Mapping]], name: str) -> list[tuple[Mapping, Mapping]]:
    """What a loading's calls about its columns answer, each beside the columns its questions are of (``records``: (STATE,
    questions, those columns)), LOADING_CALLS sent at a time; nothing where no column is in question."""
    if not records:
        return []
    with span(f"decisions_{name}s"), ThreadPoolExecutor(max_workers=min(LOADING_CALLS, len(records))) as pool:
        calls = [pool.submit(contextvars.copy_context().run, decide, state, questions) for state, questions, _keys in records]
        answers = [call.result() for call in calls]
    count(f"decisions_{name}_calls", len(records))
    return [(answer_.fields, keys) for answer_, (_state, _questions, keys) in zip(answers, records)]


def names_of(catalog: Catalog) -> tuple[dict[str, list[tuple[int, int]]], dict[str, int]]:
    """({tab: the pairs of its sheet columns that hold a person's first and last name}, {table id: the position of the
    column that names its lines}) (closed.names_record, names_read): one Decisions call, none where no column may hold a
    part of a name and no other table may point at a line. Raises LLMUnavailable."""
    state, questions, keys = names_record(catalog)
    if not questions:
        return {}, {}
    with span("decisions_names"):
        people, named = names_read(decide(state, questions).fields, keys)
    tabs: dict[str, list[tuple[int, int]]] = {}
    for table, pairs in people.items():
        held = tabs.setdefault(catalog.table(table).tab, [])
        held.extend(pair for pair in pairs if pair not in held)
    return tabs, named


def listings_of(catalog: Catalog) -> dict[str, dict[int, str]]:
    """{tab: {sheet column: mark}} of the text columns whose cells list several things and do not show it themselves
    (closed.listing_records, listing_marks); a workbook with no column in question asks nothing. Raises LLMUnavailable."""
    out: dict[str, dict[int, str]] = {}
    for fields, keys in _columns_read(listing_records(catalog), "listing"):
        for tab, col, mark in listing_marks(fields, keys):
            out.setdefault(tab, {})[col] = mark
    return out


def suffixes_of(catalog: Catalog) -> dict[str, dict[int, dict[str, int]]]:
    """{tab: {sheet column: {letters: the power of ten they are, 0 for a unit}}} of the columns whose numbers have letters
    after them that the cells do not explain ("€110.5M", "€565K": closed.suffix_records, suffix_powers); a workbook with
    no such column asks nothing. Raises LLMUnavailable."""
    out: dict[str, dict[int, dict[str, int]]] = {}
    for fields, keys in _columns_read(suffix_records(catalog), "suffix"):
        for tab, col, letters, power in suffix_powers(fields, keys):
            out.setdefault(tab, {}).setdefault(col, {})[letters] = power
    return out


def money_of(catalog: Catalog) -> dict[str, str]:
    """{a mark by which cells write a currency: the ISO 4217 code it stands for}, of a workbook a column of whose amounts is
    written in several (closed.money_records, money_codes); any other asks nothing. Raises LLMUnavailable."""
    return {mark: code for fields, keys in _columns_read(money_records(catalog), "currency_mark") for mark, code in money_codes(fields, keys).items()}


def split_of(catalog: Catalog) -> frozenset[tuple[str, ...]]:
    """The headers of the columns side by side that hold one amount of each line between them, "Money out" and "Money in"
    (closed.split_record, split_told): one Decisions call, none for a workbook whose lines fill no such columns. Raises
    LLMUnavailable."""
    state, questions, keys = split_record(catalog)
    if not questions:
        return frozenset()
    with span("decisions_split"):
        return split_told(decide(state, questions).fields, keys)


def peers_of(model) -> dict[tuple[str, int], frozenset[int]]:
    """{(tab, a table's place in it): the sheet columns that hold one sort of thing each, under headings that say whose or
    when it is} of the workbook's tables (closed.peer_records, peers_read); a workbook with no two columns of words in a
    table asks nothing. Raises LLMUnavailable."""
    out: dict[tuple[str, int], set[int]] = {}
    for fields, keys in _columns_read(peer_records(tables_shown(model)), "peer"):
        for tab, index, col in peers_read(fields, keys):
            out.setdefault((tab, index), set()).add(col)
    return {table: frozenset(columns) for table, columns in out.items()}


def steps_of(tables: Sequence[Table]) -> dict[tuple[str, int], Steps]:
    """{(tab, a table's place in it): what of it names the steps in time its figures follow one another by} of tables about to
    be laid out by change (closed.step_records, steps_read), a call a table that may name any: the one reading of a
    workbook's loading that waits for a question that needs it. Raises LLMUnavailable."""
    out: dict[tuple[str, int], Steps] = {}
    for fields, asked in _columns_read(step_records(tables), "step"):
        out.update(steps_read(fields, asked))
    return out


def times_of(catalog: Catalog) -> dict[str, dict[int, TimesRead]]:
    """{tab: {sheet column: what its times say, and the column they count from}} of the columns that write times whose
    cells do not tell (closed.time_records, times_said); a workbook with none asks nothing. Raises LLMUnavailable."""
    out: dict[str, dict[int, TimesRead]] = {}
    for fields, tables in _columns_read(time_records(catalog), "time"):
        for tab, columns in times_said(fields, tables).items():
            out.setdefault(tab, {}).update(columns)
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
                    scales: dict[str, int] | None = None, groups: dict[str, dict[int, dict[str, float]]] | None = None,
                    arranged: Mapping[str, Prepared] | None = None, nones: dict[str, tuple[str, ...]] | None = None,
                    leftovers: dict[str, tuple[str, ...]] | None = None, lines_named: dict[str, int] | None = None,
                    units: dict[str, dict[str, int]] | None = None, tallies: dict[str, frozenset[str]] | None = None) -> Prepared:
    """A compiled workbook's catalog ready for questions: the decoder warmed and each table's targets listed. typed: the
    text dates its compile read; linked: the column pairs its keys link (engine/program/connected.py), to which the
    pairs a family table shares with the tabs it merges are added (family_columns); scales: each table's unit of
    magnitude, and units each number column's own where they differ (scales_of); groups: the values its compile set apart as standing for several of their column's others
    (groups_of); arranged: the ways its tables are laid out anew (ArrangedWays), the same of every request's form of it;
    nones and leftovers: the texts that say there is none and those of what is left over, by their column's header
    (nones_of, leftovers_of), told of every column so headed; lines_named: the column that names each table's lines (names_of);
    tallies: the columns whose numbers are no money (tallies_of), which a column a key copies is as its own is."""
    for table in catalog.tables:
        table.scale = (scales or {}).get(table.id, table.scale)
        if own := (units or {}).get(table.id):
            table.units = {position: own[fold(column.name)] for position, column in enumerate(table.columns) if fold(column.name) in own}
        table.lines_named = (lines_named or {}).get(table.id, table.lines_named)
        for texts, told in ((nones, table.none_texts), (leftovers, table.leftovers)):
            for position, column in enumerate(table.columns) if texts and not told else ():
                if column.kind == V_TEXT and (named := texts.get(fold(column.name))):
                    held = set(table.folds[position])
                    if there := tuple(sorted(text for text in named if text in held)):
                        told[position] = there
    def written_in(table_id: str, position: int) -> int:
        """The unit a column's figures are written in: of a column a key reaches its own table's, of an amount read in
        another currency the amount's, of a line's one amount that of the columns it stands in, and of what another tab's
        rows come to those rows' own, whatever the tab it stands on is written in. "Amount (thousands)" in
        dollars stood in none, and in millions of dollars its total came out a thousandth of itself (read in the code,
        2026-12-28)."""
        if come_to(table_id, position):
            return sum(written_in(*added) for added in catalog.table(table_id).columns[position].adds_up)     # how many they are is in none; a quantity times a price in both's
        read, column = catalog.conversions.get((table_id, position)), catalog.table(table_id).columns[position]
        source = (table_id, read.amount if read is not None else column.of[0]) if read is not None or column.either and column.of else catalog.identities.get((table_id, position), (table_id, position))
        return catalog.table(table_id).scale_of(position) if source == (table_id, position) or source[0] not in catalog.by_id else written_in(*source)

    def come_to(table_id: str, position: int) -> bool:
        """Whether a column holds what the rows of another tab come to (engine/program/rolled.py)."""
        column = catalog.table(table_id).columns[position]
        return bool(column.rolled) and all(other != table_id for other, _at in column.adds_up)

    def roots(table_id: str, position: int) -> list[tuple[str, str]]:
        """The columns whose cells a column holds, each by its table and its folded header: its own, the one a key reaches,
        or those a line's one amount stands in one of."""
        root, at = catalog.identities.get((table_id, position), (table_id, position))
        columns = catalog.table(root).columns if root in catalog.by_id else []
        return [(root, fold(columns[of].name)) for of in (columns[at].of if columns[at].either else (at,))] if columns else []
    scaled = any(table.scale or table.units for table in catalog.tables)
    for table_id, position in (*catalog.conversions, *catalog.identities, *((table.id, position) for table in catalog.tables for position, column in enumerate(table.columns) if column.either or come_to(table.id, position))) if scaled else ():
        if table_id in catalog.by_id and (power := written_in(table_id, position)) != catalog.table(table_id).scale_of(position):
            catalog.table(table_id).units[position] = power
    for table in catalog.tables if tallies else ():
        table.tallies = frozenset(position for position in range(len(table.columns)) if any(header in tallies.get(root, ()) for root, header in roots(table.id, position)))
    with span("program_prepare"):
        decoder = Decoder(catalog)
        decoder.warm()
        targets = workbook_targets(catalog)
    return Prepared(catalog, decoder, targets, dict(typed or {}), linked | family_columns(catalog), dict(scales or {}), dict(units or {}), dict(groups or {}), dict(nones or {}), dict(leftovers or {}), dict(lines_named or {}), {} if arranged is None else arranged, tallies=dict(tallies or {}))


def convert_said(question: str, catalog: Catalog, targets: Sequence[str], active_sheet: str | None = None) -> dict[str, float]:
    """{currency: how likely the question wants amounts of money in it} of ``targets``: one closed question, asked before
    the reading because it decides whether the reading is offered the money columns converted into one
    (engine/program/connected.py Conversion). The question's phrases are read into vectors beside it, so the reading waits
    for one round and not for two. Raises LLMUnavailable."""
    state, questions, criteria = convert_record(catalog, question, targets, active_sheet)
    with span("decisions_convert"), ThreadPoolExecutor(max_workers=1) as beside:
        call = beside.submit(contextvars.copy_context().run, decide, state, questions)
        stock_reader().encode(sorted(set(question_phrases(question))))
        said = call.result().fields["convert"]
    return {code: said.get(option, 0.0) for option, code in criteria.items() if option != NONE}


def convert_target(said: Mapping[str, float]) -> str | None:
    """The currency the question wants its answer in, of what the convert question says (convert_said): the likeliest, the
    first among equals, or None where even that is less likely than closed.CONVERT_OFFER."""
    likeliest = max(sorted(said), key=said.__getitem__, default=None)
    return likeliest if likeliest is not None and said[likeliest] >= CONVERT_OFFER else None


@dataclass(frozen=True)
class Currencies:
    """The currency a question wants its answer in (``asked``, a code: convert_target), how likely it does (``share``:
    convert_said; ``sure`` where that is likely, and not only offered: closed.CONVERT_SURE) and what the sheet says of its
    own amounts (``currencies_of``): of each number column of the workbook, the code of the currency its figures are in, or what closed.currencies_said says of a column
    in no one of them; and of each table the column of days its amounts are of, None where they are of no day."""
    asked: str
    share: float
    said: Mapping[Col, str]
    days: Mapping[str, int | None]

    @property
    def sure(self) -> bool:
        return self.share >= CONVERT_SURE


def currencies_of(catalog: Catalog, columns: Iterable[Col], codes: Sequence[str]) -> tuple[dict[Col, str], dict[str, int | None]]:
    """(which currency the figures of each of ``columns`` are in as the sheet says it, one of ``codes`` or what
    closed.currencies_said says of a column in no one of them; which column of days each of their tables' amounts are of,
    closed.currency_days, None of a table without one). One Decisions call of up to CURRENCY_ASKED_MOST columns, a wide workbook's calls side by side;
    none where no column is asked of. Asked only of a question that wants its answer in a currency. Raises
    LLMUnavailable."""
    asked = sorted(columns)
    parts = [asked[at:at + CURRENCY_ASKED_MOST] for at in range(0, len(asked), CURRENCY_ASKED_MOST)]
    if not parts:
        return {}, {}

    def ask(part: list[Col]) -> tuple[dict[Col, str], dict[str, int | None]]:
        state, questions, of, options, days = currency_record(catalog, part, codes)
        fields = decide(state, questions).fields
        return currencies_said(fields, of, options), currency_days(fields, days)

    with span("decisions_currencies"), ThreadPoolExecutor(max_workers=min(READ_CALLS, len(parts))) as pool:
        running = [pool.submit(contextvars.copy_context().run, ask, part) for part in parts]
        read = [part.result() for part in running]
    days = {column.table: None for column in asked}
    for _said, told in reversed(read):     # of a table parted between two calls, the first one's word
        days.update(told)
    return {column: code for said, _days in read for column, code in said.items()}, days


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


def _says_nothing(candidate, decoder: Decoder) -> bool:
    """Whether a candidate that ran says that nothing is so: no line, or no group, meets what it reads, or the cells it
    shows or adds up are blank (execute.blank_cell_shown); or none of those that do lacks what an absence says it lacks
    ("which customers have never ordered" where each has). One that failed says nothing at all."""
    if candidate.verified.result is None:
        return False
    program = candidate.verified.scored.program
    return bool(candidate.rows) or isinstance(program, Groups) and program.listing or getattr(program, "absent", None) is not None or decoder.reads_no_line(program)


def _with_things_once(listed: Sequence, tables: RequestTables, expected, ran: dict) -> tuple:
    """A list's candidates and, behind each that works its figure out of what another tab holds of the things its lines name, the
    same of each thing once (language.read_once), where that is another answer. The right reading of "what is the total pay of
    those who took a holiday" stood on no list, two of them away twice, and the choice said none of them at 0.96
    (made-up sheets, 2026-12-29)."""
    catalog = tables.catalog
    scored = [candidate.verified.scored for candidate in listed]
    once = {held.program: twin for held in scored if (twin := read_once(held.program, catalog)) != held.program}
    if not once:
        return tuple(listed)
    ran_once = {verified.scored.program: verified for verified in verify([replace(held, program=once[held.program]) for held in scored if held.program in once], tables, expected, top=DECODE_K, ran=ran)}
    answer_of = lambda verified: answer_key(asked_rows(verified.scored.program, verified.result.rows, catalog))     # noqa: E731
    out = []
    for candidate in listed:
        out.append(candidate)
        twin = ran_once.get(once.get(candidate.verified.scored.program))
        if twin is not None and twin.result is not None and answer_of(twin) != answer_of(candidate.verified):
            out.append(replace(candidate, verified=twin))
    return tuple(out)


def _listing(question: str, prepared: Prepared, tables: RequestTables, fused, in_view: str | None, decoded: Decoded, ran: dict, late: bool = True, told: Mapping[str, str] | None = None) -> _Listing:
    """The list one reading builds of its decode: verified and scored. ran: each program's verification by its expected
    answer type, shared by the lists of one question. Of a sheet laid out by the items its cells list or by its cells,
    where a line stands once for each, no read of one cell that takes the first of several: "who starred with Ann Lee in
    Elm?" gave one of the two who did (2026-12-25); and by its cells, none that takes the sheet's lines for them
    (verifier.takes_lines_for_cells). The choice is told how its readings read the question where a reading of the kinds
    list needs it (closed.choice_told), beside what every call of this layout is (``told``). A candidate that says nothing is so (_says_nothing) stands on the late lists, the
    NOTHING_MOST first of them; the stock list (``late`` False) holds those that returned something."""
    catalog = prepared.catalog
    named = {}
    for scored in decoded.programs:     # a key with the name its own tab holds for it; two programs that then say one thing are one
        program = in_full(with_names(scored.program, catalog), catalog)
        if holds_two_units(program, catalog):
            continue
        named.setdefault(program, scored if program == scored.program else replace(scored, program=program))
    verified = verify(tuple(named.values()), tables, fused.expected, top=DECODE_K, ran=ran)
    listed, nothing = [], 0
    for candidate in score_candidates(verified, fused, catalog, PRIOR):
        program = candidate.verified.scored.program
        if prepared.way in ASKED_WAYS and takes_one_of_several(program, catalog) or takes_lines_for_cells(program, catalog):
            continue
        if all(cell is None for row in candidate.rows for cell in row):
            if not late or nothing == NOTHING_MOST or not _says_nothing(candidate, prepared.decoder):
                continue
            nothing += 1
        listed.append(candidate)
    listed = _with_things_once(listed, tables, fused.expected, ran)
    lines = tuple(read_as(candidate.verified.scored.program, catalog) for candidate in listed)
    asked = [asked_rows(candidate.verified.scored.program, candidate.rows, catalog) for candidate in listed]
    answers = tuple(map(answer_key, asked))
    state = questions = None
    if listed:
        filled = {term.coordinate for candidate in listed for term in candidate.verified.scored.contributions}
        state, questions = choice_record(catalog, question, list(zip(lines, asked)), in_view,
                                         [candidate.verified.scored.program for candidate in listed], {**choice_told(filled, fused.reading.scores, catalog, listed[0].verified.scored.program), **(told or {})})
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


def _asked_on(question: str, prepared: Prepared, reader) -> tuple[AskedOn | None, int]:
    """The day a question says it is asked on, with the periods it counts from that day (closed.asked_on), and the
    tokens of its call: one closed call before the reading, for a question that writes a day in digits alone. The
    question's phrases are read into vectors beside it, with the day and without, so the reading waits for one round
    and not for two. Raises LLMUnavailable."""
    state, questions, mapping = asked_on_record(question, prepared.catalog, _laid_out(prepared))
    if not questions:
        return None, 0
    phrases = sorted({phrase for said in (question, *(without_day(question, day) for day in mapping.values())) for phrase in question_phrases(said)})
    with span("decisions_asked_on"), ThreadPoolExecutor(max_workers=1) as beside:
        call = beside.submit(contextvars.copy_context().run, decide, state, questions)
        reader.encode(phrases)
        decision = call.result()
    return asked_on(mapping, decision.fields), decision.tokens


def totals_asked(question: str, prepared: Prepared, put_in: Mapping[Col, Col] = MappingProxyType({})) -> tuple[Gathered | None, tuple[Rolled, ...], int]:
    """What a question needs of one tab's rows for each row of another that they name, beside that row's own figures
    (closed.rolled_record), or for each line of a table no tab holds, a line for each thing or month several tabs name
    (closed.gathered_record): (that table, None where it needs none, the figures, the tokens spent). One closed call of each
    for a workbook whose tabs name each other, or the same things, so, both at once; and where one holds a figure likelier
    than none, which of the rows count, which figure of the other tab every single row is worked out with and, of a worth,
    what a row comes to, all at once. The question's phrases are read into vectors beside the first, so the reading waits
    for one round and not for two. A question whose calls the API leaves unanswered is read without (_heard). ``put_in``:
    the column that holds each amount in the currency the question wants, which is added up in its place
    (Catalog.amounts_put); empty where it wants none."""
    catalog = prepared.catalog
    (state, questions, keys), (gathered_state, gathered_questions, gathered_keys) = rolled_record(question, catalog, put_in), gathered_record(question, catalog, put_in)
    if not questions and not gathered_questions:
        return None, (), 0

    def heard(*records: tuple[dict, dict], phrases: Sequence[str] = ()) -> list[Decision | None]:
        """What each of the calls says, all asked at once, ``phrases`` read into vectors beside them; None of one with no
        question, and of one left unanswered."""
        with ThreadPoolExecutor(max_workers=len(records)) as pool:
            calls = [pool.submit(contextvars.copy_context().run, _heard, partial(decide, state, questions)) if questions else None for state, questions in records]
            if phrases:
                stock_reader().encode(phrases)
            return [call.result() if call is not None else None for call in calls]
    with span("decisions_rolled"):
        said, of_both = heard((state, questions), (gathered_state, gathered_questions), phrases=sorted(set(question_phrases(question))))
        called = [figure for figure in rolled_called(keys, said.fields) if not adds_currencies(catalog, figure)] if said is not None else []
        needed, figures = gathered_called(gathered_keys, of_both.fields) or (None, []) if of_both is not None else (None, [])
        over = gathered(catalog, needed) if needed is not None else catalog
        if any(adds_currencies(over, figure) for figure in figures):     # a line of it would add pounds to euros
            needed, figures, over = None, [], catalog
        called = list(dict.fromkeys((*called, *figures)))
        spent = sum(call.tokens for call in (said, of_both) if call is not None)
        if not called:
            return None, (), spent
        only_state, only_questions, asked = rolled_only_record(question, over, called)
        amount_state, amount_questions, columns = amount_record(question, catalog) if any(option == ROLLED_WORTH for _key, option, _column in called) else ({}, {}, {})
        line_state, line_questions, brought = rolled_line_record(question, catalog, called, put_in)
        only, amount, line = heard((only_state, only_questions), (amount_state, amount_questions), (line_state, line_questions))
    worth = [(term, with_columns(measure, put_in)) for term, measure in amounts_read(columns, amount.fields, catalog)] if amount is not None else ()
    lines = rolled_lines(brought, line.fields, put_in) if line is not None else {}
    return (needed, rolled_columns(called, rolled_only(asked, only.fields) if only is not None else {}, worth, over, lines),
            spent + sum(call.tokens for call in (only, amount, line) if call is not None))


def answer(question: str, prepared: Prepared, tables: RequestTables, active_sheet: str | None = None, currency: float | None = None, spent: int = 0) -> Answer:
    """One question over a prepared workbook: the answer its own layout gives (_answered), and where that is not decided,
    the likeliest of what its tables laid out other ways give (Prepared.arranged) and what it gave itself (_likeliest),
    each read as a workbook of its own on tables of its own, all at once. "In how many of the years did rifles kill more
    than 400 people?" counts columns of a sheet whose lines are weapons: read as it lies it had no such count, and 1 was
    served for 6; with each year a line it is a plain count. Of 371 questions over statistical tables asked of every
    layout, 41 whose answer was wrong came right so and 5 of 49 warned right ones were lost (the generated sweep,
    2026-12-25).

    Whether the sheet holds what is asked at all is read beside, of the question and the sheet alone (_as_held). The day a
    question says it is asked on is read before it, once for every layout (_asked_on). ``currency``: how likely the
    question wants its amounts of money in the currency the workbook reads them in beside their own (Currencies.share);
    None where it reads them in none. ``spent``: the tokens of the calls that read which form of the workbook it needs
    (totals_asked).

    A question about the steps from one line to the next ("did employment go up every single year?") is asked of the
    tables laid out by change too, and no other question is: no program reads a line against the one before it, and the
    sheet's own layout answered by whether every figure is above 0.

    A question about the items the cells of a column list ("who has worked with Ann Lee?") is asked of the tables laid out
    by them, and no other question is, the sheet's own layout decided or not: there a cell of several names is one value,
    and "Ann Lee, Bo Day" was the answer at likely correct (2026-12-25)."""
    asked, told = _asked_on(question, prepared, stock_reader())
    spent += told
    state, questions = held_record(question, prepared.holds)
    if not questions:
        said = _in_any_layout(question, prepared, tables, active_sheet, asked, currency)
        return replace(said, tokens=said.tokens + spent) if spent else said
    with ThreadPoolExecutor(max_workers=1) as aside:
        held_call = aside.submit(contextvars.copy_context().run, decide, state, questions)
        said = _in_any_layout(question, prepared, tables, active_sheet, asked, currency)
        held = _heard(held_call.result)
    if held is None:
        return replace(said, tokens=said.tokens + spent) if spent else said
    return replace(said if _of_a_note(said.program, prepared.catalog) else _as_held(said, unheld(held.fields)), tokens=said.tokens + held.tokens + spent)


def _laid_out(prepared: Prepared) -> Iterator[Catalog]:
    """The catalog of each way the workbook's tables are laid out anew, made as it is reached: for what asks of them only
    where the sheet as it lies does not say (closed.asked_on_record, words.WrittenNumbers). By change they hold no other
    cell or heading, and what names their steps in time is not asked for its sake (steps_of)."""
    return (way.catalog for name in ORDER if not name.endswith(BY_CHANGE) and (way := _heard(partial(prepared.arranged.get, name))) is not None)


def _heard(call: Callable):
    """What a call says, or None where the API left it unanswered: of the calls asked beside or after an answer that
    stands without them, the holding check's, another layout's and a yes or a no's, and those that follow another call
    only where it reads a kind of question that needs them (which columns a limit is held in, which figures are asked
    side by side, a figure's formula). A question whose own reading or choice the API did not make is not answered; one
    it did is not lost to a call that could only have marked its answer again, or read one more form of it (the
    reviews of 2026-12-25 and 26)."""
    try:
        return call()
    except LLMUnavailable:
        return None


def _of_a_note(program: Program | None, catalog: Catalog) -> bool:
    """Whether an answer gives what a title or a note says, or reads the notes a column's cells are signed with: the
    holding call is shown a table's first titles alone, no note, and of a note column's cells the first words, so what it
    finds missing the note may hold. "On what date was the replacement for" a senator who resigned "appointed?" is read
    from the note "Appointed April 27, 2011, to fill vacancy due to resignation of" the one named, of whom it was shown
    nothing, and the right answer was marked likely wrong for it (sa_12s0407, 2026-12-25)."""
    return program is not None and (says_note(program, catalog) or any(catalog.table(column.table).holds_notes(column.position) for column in columns_of(program)))


def _in_any_layout(question: str, prepared: Prepared, tables: RequestTables, active_sheet: str | None, asked: AskedOn | None, currency: float | None = None) -> Answer:
    """The sheet's own layout's answer, or where it is not decided the likeliest of every layout's (answer). Of a question
    about the items its cells list, or about what stands under several of its headings, the likeliest of what the sheet's
    own layout and the one by its items, or by its cells and by the items of those, decide, since the own one counts lines
    by their items too; of who stands beside whom, which no program reads there, the laid out one's, undecided too where
    the own answer is a cell that names the one asked about (_names_asked). A yes or a no the own layout settles is held
    against the other's, not replaced by it ("did Ralph Bell ever share an investigation" was No at 0.99, and Yes, every
    one of his lines has no other name on it, at 0.74), and a reading it lists and passes over for another is not brought
    back: "which producers produced the majority of songs" chose the cell "I.N.F.O. & NOVA" over its two names
    (2026-12-25). Of the sheet laid out by its cells the own layout lists no reading, and an answer alike there is
    another question's: those who work every day are just the three names of the Wednesday. ``currency``: as answer's."""
    own = _answered(question, prepared, tables, active_sheet, asked, currency=currency)
    decided = own.kind == ANSWERED
    read = [way for way in ORDER if own.items == way or own.items == BY_CELL and way == BY_ITEM or not decided and way not in LIST_WAYS and (own.steps or not way.endswith(BY_CHANGE))]
    ways = [laid for way in read if (laid := _heard(partial(prepared.arranged.get, way))) is not None and (way not in LIST_WAYS or own.items == way or any(table.first for table in laid.catalog.tables))]
    if not ways:
        return _likeliest(own, [])
    for way in ways:
        prepared.catalog.hold(way.catalog)
    with span("program_arranged_read"), ThreadPoolExecutor(max_workers=len(ways)) as beside:
        calls = [beside.submit(contextvars.copy_context().run, _answered, question, way, RequestTables(way.catalog), active_sheet, asked, changes_told(own.steps) if way.way.endswith(BY_CHANGE) else None, currency)
                 for way in ways]
        heard = [(way, replace(other, stood=Stood(other.mark, laid=way.way))) for way, call in zip(ways, calls) if (other := _heard(call.result)) is not None]
    count("arranged_reads", len(ways))
    if not heard:
        return _likeliest(own, [])
    ways, others = map(list, zip(*heard))
    tokens = own.tokens + sum(other.tokens for other in others)
    beside = next((other for way, other in zip(ways, others) if way.way == BY_PAIR and other.pick is not None), None)
    if beside is not None and not (decided and isinstance(own.program, Check)) and (beside.kind == ANSWERED or _names_asked(question, own.rows, prepared.catalog)):
        return replace(beside, tokens=tokens, decided=own.decided)
    kept = [way.way in ASKED_WAYS or not _of_another_column(own.column, other.rows, prepared.catalog) for way, other in zip(ways, others)]
    ways, others = ([held for held, stands in zip(of, kept) if stands] for of in (ways, others))
    if decided:
        others = [other for way, other in zip(ways, others) if other.kind == ANSWERED and (_one_answer(own.rows, other.rows) or any(table.first for table in way.catalog.tables)
                                                                                            or not any(_one_answer(rows, other.rows) for rows in own.listed_rows))]
    return replace(_likeliest(own, others), tokens=tokens, decided=own.decided)


def _of_another_column(asked: str, rows: tuple[tuple, ...], catalog: Catalog) -> bool:
    """Whether a layout's answer names things of another column of the sheet than ``asked``, the one its own reading holds the
    question to ask for: "which team has the best same-day solve rate" was answered by the agent Vic at very likely
    correct, read off the sheet with a column an agent, where Team is a line like any other (made-up sheets, 2026-12-27).
    None of them is a value of the column asked for, and one other column holds them all. Of a column of figures or of days
    the names are whose they are: "employed men and employed women among white, Black, Asian and Hispanic workers" asks for
    the numbers employed, and each group's two stand beside its name."""
    table_id, _, position = asked.rpartition(".")
    index = index_of(catalog.table(table_id)) if table_id else None
    if index is None or not rows or int(position) not in index.text_columns:
        return False
    held = index.value_lines
    named = [[fold(cell) for cell in row if isinstance(cell, str) and _as_number(cell) is None] for row in rows]
    if not all(named) or any(name in held.get(int(position), {}) for names in named for name in names):
        return False
    return any(at != int(position) and all(any(name in cells for name in names) for names in named) for at, cells in held.items())


def _names_asked(question: str, rows: tuple, catalog: Catalog) -> bool:
    """Whether an answer's cell lists several items, one of them named by the question: "Ann Lee, Bo Day" of who has worked
    with Ann Lee, the cell the sheet writes and no answer to who stands beside her."""
    said = f" {' '.join(words_of(question))} "
    listings = [cells for table in catalog.tables for cells in table.listings.values()]
    return any(f" {' '.join(words_of(item))} " in said for row in rows for cell in row if isinstance(cell, str) for cells in listings for item in cells.get(fold(cell), ()))


MISSING_HEARD = 0.5  # a probability of missing below it says nothing: at 0.1 it spoke against 44 of 1,171 generated questions
#                      their sheets answer, at one half against 8, and of 67 they do not it named 62 and 60 (2026-12-25)
MISSING_SURE = 0.9   # from here up its word alone sends an answer to its retry; under it, it warns (_warned_at_most): of 21
#                      right answers it was heard against on 2,576 dev and find questions it held one missing so surely, and of
#                      206 generated questions their sheets do not answer 187 are still retried at once, 197 before (2026-12-29)


def _marked(said: Answer, mark: float) -> Answer:
    """The answer at another mark, and at the level the mark formula's cuts give it."""
    formula = mark_formula()
    kind = marked_kind(formula, mark, said.alike)
    return replace(said, mark=mark, kind=kind, sure=kind == ANSWERED and mark >= formula.sure)


def set_against(formula, alone: float, alike: bool, against: Sequence, instead: Sequence) -> tuple:
    """What stands against an answer whose mark alone is ``alone`` (Stood): what the sheet's other layouts answer, and
    where it is decided at that mark what its own lists chose instead; an answer that is not decided keeps its own mark
    beside those, so none is retried for them (_likeliest)."""
    return (*against, *instead) if marked_kind(formula, alone, alike) == ANSWERED else tuple(against)


def heard_missing(missing: Mapping[str, float]) -> dict[str, float]:
    """What the holding call is heard on of what it was asked: each thing it holds missing at MISSING_HEARD or over."""
    return {name: p for name, p in missing.items() if p >= MISSING_HEARD}


def _warned_at_most(formula, mark: float, lowered: float) -> float:
    """What an answer's mark is lowered to by what is read beside it once its lists have decided: the other answers set
    against it, and the holding call's word under MISSING_SURE. An answer its lists hold likelier right than wrong
    (``mark`` at the formula's ``erred`` or over) is warned of at most: its retry is offered, not run, since a retry's
    answer takes its place unasked. Measured on all 94 answers of the 2,576 dev and find questions that were retried at
    once, each of them asked of the retry (2026-12-29): of the 52 their own lists hold likelier wrong 7 were right and 26
    are after the retry; of the 23 only other answers stood against 12 were right and 11 are; and of the 19 only the
    holding call spoke against 16 were right and 7 are."""
    return max(lowered, formula.erred) if mark >= formula.erred else lowered


def _odds_against(mark: float, others: Sequence[float]) -> float:
    """An answer's probability once ``others`` stand against it, each at its mark: its odds over 1 and the sum of its own
    and all of theirs."""
    odds = [p / (1.0 - p) for p in (min(max(one, EDGE), 1.0 - EDGE) for one in (mark, *others))]
    return odds[0] / (1.0 + sum(odds))


def mark_stood(formula, alone: float, alike: bool, against: Sequence[float], instead: Sequence[float], missing: Mapping[str, float]) -> float:
    """The mark of an answer from how it stood (Stood, as a record keeps it: marks and probabilities alone), under the
    cuts of ``formula``: its mark alone against what stands against it (set_against, _odds_against), times the probability
    that the sheet holds each thing the holding call is heard on (heard_missing). What _likeliest and then _as_held give
    an answer, by these very rules: the mark's fit reads every kept answer's level through it (training/marks/fit.py
    served), so what it counts is what is served."""
    beside = set_against(formula, alone, alike, against, instead)
    mark = _warned_at_most(formula, alone, _odds_against(alone, beside)) if beside else alone
    heard = heard_missing(missing)
    return _less_missing(formula, mark, heard) if heard else mark


def _less_missing(formula, mark: float, heard: Mapping[str, float]) -> float:
    """An answer's mark times the probability that the sheet holds each thing the holding call is heard on; warned of at
    most (_warned_at_most) where the call is not sure of one of them (MISSING_SURE)."""
    lowered = mark * math.prod(1.0 - p for p in heard.values())
    return lowered if max(heard.values()) >= MISSING_SURE else _warned_at_most(formula, mark, lowered)


def _as_held(said: Answer, missing: dict[str, float]) -> Answer:
    """The answer marked by whether the sheet holds what is asked (closed.held_record): an answer to a question whose
    thing, whose one or whose time the sheet does not hold is not right, however well it was read, so its probability is
    the mark times the probability that each is held, warned of at most where the call is not sure (_less_missing).
    ``unheld`` names the likeliest missing, the reason the mark then gives, unless the answer's lists alone hold it very
    likely wrong.
    What every sheet is given is left out: counted, it took the highest level off 81 of 82 right answers that had it.
    What the call said is kept with the answer (Answer.stood), heard or not."""
    if said.mark is None:
        return said
    said = replace(said, stood=replace(said.stood or Stood(said.mark), missing=tuple(missing.items())))
    heard = heard_missing(missing)
    if not heard:
        return said
    marked = _marked(said, _less_missing(mark_formula(), said.mark, heard))
    return replace(marked, unheld=max(heard, key=lambda name: (heard[name], name)) if said.kind != ERRED else "")


def _likeliest(own: Answer, others: list[Answer]) -> Answer:
    """The likeliest of the answers a sheet's layouts give, marked by its probability among them. Each mark says how
    likely that layout's answer is right read alone, and two answers that differ are not both right: against the others'
    odds o the probability of one is its own odds over 1 + the sum of o, an answer several layouts give counted once, at
    its best mark. Of "how many states produced more than 20 million short tons" three layouts counted 8, 6 and 7, each
    marked three quarters sure, and 6 was served with no warning. The sheet's own layout is served where it gives the
    answer too: what is shown of it is the sheet as it lies. It is not where it gives a figure alone and the other names
    whose it is (_says_more), nor for a yes or a no, which two readings give alike by chance: "has the fertility rate
    gone down every single year since 2008" was answered yes in the words of the undecided one, whether every line of the
    lines kept also has Year at least 2008. The likeliest of the others is listed after the served
    layout's own, as the reading the question may mean instead.

    What the served layout's own lists chose instead (Answer.instead) stands against a decided answer the same way: asked
    what share followed the "over three-quarters of all unincorporated businesses", the stock list chose 19.4 at 0.951
    and the late one 0.1 at 0.959, which was served as likely correct. Counted on 3,148 readable questions, 11 of 143
    wrong answers given with no warning get one so, and 21 of 2,555 right ones (2026-12-27). An answer that is not
    decided keeps its own mark beside those. What stands against an answer warns of it and sends none to its retry
    (_warned_at_most).

    What the mark read here is kept with the answer (Answer.stood): its mark alone, the other layouts' answers and what
    its own lists chose instead."""
    held: list[tuple[float, Answer]] = []
    for said in (own, *others):
        if said.mark is None or said.program is None:
            continue
        same = next((at for at, (_mark, one) in enumerate(held) if _one_answer(one.rows, said.rows)), None)
        if same is None:
            held.append((said.mark, said))
        else:
            best, one = held[same]
            likelier = said.mark > best
            shown = said if _says_more(said.rows, one.rows) or likelier and (one is not own or isinstance(own.program, Check)) and not _says_more(one.rows, said.rows) else one
            held[same] = (max(best, said.mark), shown)
    if not held:
        return own if own.mark is None else replace(own, stood=Stood(own.mark))
    held.sort(key=lambda one: -one[0])     # stable: of equal marks the earlier layout's, the sheet's own first
    mark, said = held[0]
    against = tuple(Instead(other_mark, other.program, other.read_as, other.rows, other.listed_answers[other.pick]) for other_mark, other in held[1:])
    stood = Stood(mark, against, tuple(one for one in said.instead if all(_differ(one.rows, other.rows) for other in against)), laid=said.stood.laid if said.stood else "")
    beside = set_against(mark_formula(), mark, said.alike, against, stood.instead)
    if beside:
        mark = _warned_at_most(mark_formula(), mark, _odds_against(mark, tuple(other.mark for other in beside)))
    elif not others:
        return replace(own, stood=stood)
    said = replace(_marked(said, mark), stood=stood)
    if said.kind == ANSWERED:
        return replace(said, uncertain=())
    if not beside or said.alike:
        return said
    other = max(beside, key=lambda one: one.mark)
    return replace(said, runner_up=len(said.listed_answers), listed_programs=(*said.listed_programs, other.program), listed_read_as=(*said.listed_read_as, other.read_as),
                   listed_rows=(*said.listed_rows, other.rows), listed_answers=(*said.listed_answers, other.answer))


def _instead_of(program: Program, rows: tuple[tuple, ...], others: Iterable[Decided]) -> tuple[Instead, ...]:
    """The other answers a layout's lists chose, of ``others`` (each list but the served one, as decided), the likeliest
    first and each once: none that is very likely wrong, that is the answer served (_differ), or that answer in another
    unit."""
    out: list[Instead] = []
    for held_so in sorted((held for held in others if held.choice.kind != ERRED), key=lambda held: -held.choice.mark):
        at = held_so.choice.pick
        theirs = Instead(held_so.choice.mark, held_so.programs[at], held_so.lines[at], held_so.rows[at], held_so.answers[at])
        if (all(_differ(theirs.rows, held) for held in (rows, *(one.rows for one in out)))
                and not _in_the_asked_unit(theirs.program, program) and not _in_the_asked_unit(program, theirs.program)):
            out.append(theirs)
    return tuple(out)


def _differ(rows: tuple[tuple, ...], others: tuple[tuple, ...]) -> bool:
    """Whether two lists' rows are two answers. They are one where they hold the same (_one_answer), a row given twice
    counted once, where one names what its figures are of (_says_more), and where they hold the same figures, line by
    line or side by side in one line: the hottest month is 2024-11 at 55.62 and November at 55.62."""
    mine, theirs = (tuple(dict.fromkeys(map(tuple, held))) for held in (rows, others))
    if _one_answer(mine, theirs) or _says_more(mine, theirs) or _says_more(theirs, mine):
        return False
    if len(mine) == len(theirs):
        figures = [[_as_number(row[-1]) if row else None for row in held] for held in (mine, theirs)]
        return None in figures[0] or not figures[0] or figures[0] != figures[1]
    one, more = sorted((mine, theirs), key=len)
    if len(one) != 1:
        return True
    beside = [number for number in map(_as_number, one[0]) if number is not None]
    return sorted(beside) != sorted(number for number in (_as_number(row[-1]) if row else None for row in more) if number is not None) or len(beside) != len(more)


def _says_more(rows: tuple[tuple, ...], others: tuple[tuple, ...]) -> bool:
    """Whether one of two answers alike names what its figures are of and the other holds the figures alone: "which
    outcome goes up instead of down?" is answered by "hours worked hours", 0.3, and not by 0.3; "in which fiscal year
    did the total first exceed 3 billion" by 2018, 3,180,148 and not by 3,180,148. A row's figure is its last cell. One
    figure among several is not the others' answer without the names: asked for the "average minutes per doctor", 35, the
    minutes a doctor has in all on average, is not Ray 17.5 and Sue 35."""
    return bool(rows) and len(rows) == len(others) and min(map(len, rows)) > max(map(len, others)) and _cells(others) <= _cells(tuple(row[-1:] for row in rows))


def _as_number(cell) -> float | None:
    try:
        return float(cell)
    except (TypeError, ValueError):
        return None


def _cells(rows: tuple[tuple, ...]) -> set[str]:
    """What the rows' cells say, a figure by its value however it is written."""
    out = set()
    for cell in (cell for row in rows for cell in row):
        number = _as_number(cell)
        out.add(" ".join(str(cell).casefold().split()) if number is None else f"{number:.9g}")
    return out


def _one_answer(rows: tuple[tuple, ...], others: tuple[tuple, ...]) -> bool:
    """Whether two layouts' rows give one answer: as many rows, and every cell of one among the other's; one may show
    beside each name the figure it was ranked by."""
    mine, theirs = _cells(rows), _cells(others)
    return len(rows) == len(others) and (mine <= theirs or theirs <= mine)


def _answered(question: str, prepared: Prepared, tables: RequestTables, active_sheet: str | None = None, asked: AskedOn | None = None, told: Mapping[str, str] | None = None,
              currency: float | None = None) -> Answer:
    """One question over a prepared workbook as its tables lie, its programs run on tables (the request's, over prepared.catalog).
    active_sheet: the tab the client has in view when the question is asked; on a workbook of several tabs both records
    name it. The answer comes back with its mark, from the reading's and the choice's own probabilities
    (closed.choose_answer, engine/program/mark.py): no other model is asked about it. told: what the sheet as it lies read
    of the question, that every call shown this layout of it is told (closed.changes_told). ``currency``: how likely it
    wants its amounts in the currency the workbook reads them in beside their own, which the choice between the two is
    weighed by (closed.settled_by_currency); None where it reads them in none. Raises LLMUnavailable.

    A question that says what day it is asked on ("Today is Saturday, 2026-12-26.", ``asked``: _asked_on) is read without
    that day, which is no date of its rows, and with the periods it counts from it ("last month", the 7 days up to it),
    on every list. It is no late form: without it the stock reading holds the day as a condition of the rows.

    Two lists, stock first and late second (owner, 2026-12-23). The stock list is built from the stock reading by the
    decoder without the late forms, and the choice is asked on it: no late form and no late evidence (the weekday, part
    and compared calls, a clock time, a two-digit ten, a number at a smaller unit) changes its programs, its order, the
    choice's body or its decision. The late list is built beside it from the late reading with the late forms; where it
    differs from the stock list the choice is asked on it too, in the same round. Until then every form's candidates
    entered the one list: a form re-asked, on another list, questions the engine had answered and marked (beat-frontier
    REVIEW2: of ten harmful events on the keep gate, seven were another candidate picked on a changed list, two a mark
    moved on an unchanged program).

    The kinds list is the third, one step on. It is built from the late reading with what the kinds call reads and the
    units, line-cells and among calls beside it, the late list's programs with the forms of the kinds list among them
    (Decoder.decode_kinds: its own forms take at most KIND_PLACES places); where it holds such a form the choice is asked
    on it too, in the same round: so no form of it changes the stock list or the late list by a program, a score, a place
    or a choice's body. Entered on the late list, a kind's forms took every place of it: "which three states each had more
    than one million enrollees" lost the answer the late list had decided (fresh dev, 2026-12-23).

    Of the answers the choice decides (ANSWERED), on whichever list, the one the engine marks the likeliest is served,
    with that mark, an earlier list's among equals (serving), but in two cases: where the kinds choice decided on what its
    list alone reads, its choice stands over the earlier answers it had before it (_passed_over); and the figure of a stock
    answer in the unit of time the question asks for stands over the figure alone (_in_the_asked_unit). An answer that
    keeps lines by a period the question alone does not state is no list's (decoder.unstated,
    closed.stated_period_scores): the reading took it from the sheet's own names.
    Held to what the earlier lists said, a decided answer was passed over: "how many players have an
    age greater than 21 and less than 28" was served the stock list's inclusive range (8,326, likely correct; 6,310 is
    right) over the late list's "above 21 and below 28" (2026-12-23); "are there any duplicate names" (Airbnb) False,
    where the kinds choice had decided at 0.996 on True (2026-12-24); and "Gesamtbetrag der Bestellungen im Sommer 2023"
    the third quarter's 1,901, likely wrong, where the kinds choice had decided at 0.96 on June to August, 1,437: the
    late choice had decided on the program the stock choice doubted, which barred the kinds answer and left the doubt
    (2026-12-25; over 1,342 recorded benchmark questions, 3 right answers so freed of a warning and 12 more very likely
    correct, no wrong answer marked higher and no retry lost).

    Where no choice decides, the stock answer is served with its warning, unless a later list's is likelier and not very
    likely wrong itself: then that one, the likelier of the two lists'. "In what year did per capita availability of
    boneless chicken first exceed that of beef" was the stock list's 2005 at 0.03 over the late list's 2010 at 0.68, its
    form no form of the stock list (fresh dev FD-0169), and "customers ranked by how many orders they placed" the stock
    list's unordered counts at 0.19 over the kinds list's ranking at 0.56 (2026-12-25; of 240 generated questions that no
    choice decides, a likely wrong stock answer giving its place too turns three right and one wrong)."""
    catalog = prepared.catalog
    in_view = active_sheet
    reader = stock_reader()
    # the day a question is asked on is no word of what it asks its rows for: the reading is given the rest of it
    said_of_rows = without_day(question, asked.day) if asked is not None else question

    def beside_call(pool, state, questions):
        return pool.submit(contextvars.copy_context().run, decide, state, questions) if questions else None

    def stock_read(**late):
        held = reader.read(said_of_rows, catalog, prepared.decoder, prepared.targets, digits=digits, **late)
        return held if asked is None else without_other_years(held, said_of_rows, catalog, asked)

    with span("program_read"):
        written_numbers = WrittenNumbers(said_of_rows, catalog, _laid_out(prepared))
        asked_numbers = numbers_record(said_of_rows, written_numbers, catalog)
        said_numbers: dict[str, str] = {}
        tokens = 0
        if asked_numbers is not None:     # beside the encoding of the question's phrases, which its reading takes from the cache
            with ThreadPoolExecutor(max_workers=1) as beside:
                numbers_call = beside_call(beside, asked_numbers.state, asked_numbers.questions)
                reader.encode(question_phrases(said_of_rows))
                numbers = numbers_call.result()
            said_numbers, tokens = numbers_said(asked_numbers, numbers.fields), numbers.tokens
        digits = written_numbers.plain(said_numbers)
        question, said_of_rows = (written_numbers.in_years(text, said_numbers) for text in (question, said_of_rows))     # "the 80s" as "the 1980s", to every call from here on
        named = stock_read()
        record = reading_record(question, named, catalog, in_view, asked, told)
        # the late reading's own words, where it reads a number another way: its reading call is its own too
        late_named = stock_read(late=True) if restated(digits, catalog) else named
        own_words = late_named.reading.scores != named.reading.scores
        late_record = reading_record(question, late_named, catalog, in_view, asked, told) if own_words else record
    # a question whose magnitude its plain digits hold ("5万" is 50,000) is asked in those of the magnitudes of its numbers: read
    # again, the sign multiplied another number of it ("top 3" of those over 5万 was a top 3,000)
    shown = digits if written_numbers.sized(said_numbers) else question
    said_state, said_questions, said_words = said_record(question)
    order_state, order_questions = order_record(shown)
    tie_state, tie_questions = tie_record(question)
    holds_state, holds_questions, held_texts = holds_record(question, named.reading.scores)
    late_holds_state, late_holds_questions, late_held_texts = holds_record(question, late_named.reading.scores) if own_words else (holds_state, holds_questions, held_texts)
    weekday_state, weekday_questions = weekday_record(question, catalog)
    compared_state, compared_questions, compared_numbers = compared_record(shown, late_named.reading.scores, digits)
    part_state, part_questions, part_spans = part_record(question, catalog)

    def settled(asked_record, reading: Decision):
        """A record's reading as its side call settled it and, beside that call, the value-set call, with the values each of
        its options holds."""
        side_state, side_questions, sides = side_record(question, asked_record, reading.fields)
        side_call = beside_call(beside, side_state, side_questions)
        set_question, asked_sets = value_set_question(asked_record, reading.fields)
        sets = decide(asked_record.state, {"value_set": set_question}) if set_question else None
        if side_call is not None:
            side = side_call.result()
            reading = Decision(sided_fields(reading.fields, sides, side.fields), reading.tokens + side.tokens)
        return reading, asked_sets, sets

    def heard(asked_record):
        """The reading call over one record and, beside it, the call of what its questions have no room for: the record and
        its answers with those options among theirs."""
        further_call = beside_call(beside, asked_record.state, {one.name: one.asked for one in asked_record.further})
        reading = decide(asked_record.state, asked_record.questions)
        further = _heard(further_call.result) if further_call is not None else None
        if further is None:
            return asked_record, reading
        asked_record, fields = with_further_options(asked_record, reading.fields, further.fields)
        return asked_record, Decision(fields, reading.tokens + further.tokens)

    def read(asked_record):
        """The reading of one record (heard), with its side call and its value-set call."""
        asked_record, reading = heard(asked_record)
        return asked_record, *settled(asked_record, reading)

    def read_units(asked_units):
        """The units call, and its second round where the question writes a unit: the units the sheet's columns count in."""
        first = decide(asked_units.state, asked_units.questions)
        second = held_units_record(question, named.reading.scores, catalog, first.fields)
        return first, second, _heard(lambda: decide(second.state, second.questions)) if second is not None and second.questions else None

    kinds_state, kinds_questions = kinds_record(question, catalog, prepared.way == BY_CELL)
    lists_state, lists_questions, items_named = lists_record(question, catalog)
    marks_state, marks_questions, marks_asked = marks_record(question, catalog)
    figures_state, figures_questions, figures_asked = figures_record(question, catalog)
    clock_state, clock_questions, clock_numbers = clock_record(question, catalog, late_named.reading.scores, digits)
    wrote = written_record(shown, named.reading.scores, catalog, digits, asked)
    asked_units = units_record(shown, named.reading.scores, catalog, digits, asked)
    lined = lines_record(question, record, named.reading.scores)
    asked_shared = shared_record(record, catalog)
    by_cell = _heard(partial(prepared.arranged.get, BY_CELL))
    cells_state, cells_questions = cells_record(question, by_cell.catalog) if by_cell else ({}, {})
    absence_state, absence_questions, absence_tables = absence_record(question, catalog)
    amount_state, amount_questions, amount_columns = amount_record(question, catalog)
    whole_state, whole_questions, whole_columns = whole_record(question, catalog)
    signed_state, signed_questions = signed_record(question, late_named.reading.scores, catalog)
    leftover_state, leftover_questions, leftover_lines = leftover_record(question, catalog)
    sorted_state, sorted_questions = sorted_record(question)
    size_state, size_questions = asked_size_record(question)
    day_part_state, day_part_questions = asked_part_record(question, catalog)
    note_state, note_questions, notes = note_record(question, catalog)

    def read_limits() -> tuple[Decision, Decision | None, dict]:
        """The sorted call, and where it holds several figures of one thing to one limit the call that says which of the
        sheet's columns they stand in, with the columns each of its questions is of."""
        read = decide(sorted_state, sorted_questions)
        limited_state, limited_questions, limited_columns = limited_record(question, catalog, read.fields)
        return read, _heard(lambda: decide(limited_state, limited_questions)) if limited_questions else None, limited_columns

    def read_several(sorts, lines) -> tuple[Decision | None, dict, float]:
        """Which figures of which columns the question asks for side by side, asked once the sorted call reads several of
        them or the lines call one of each of several items no column names, with the columns each of its questions is of."""
        each = each_column(lines.result().fields)
        several_state, several_questions, several_columns = several_record(question, catalog, sorts.result()[0].fields["several"], each)
        return _heard(lambda: decide(several_state, several_questions)) if several_questions else None, several_columns, each

    def read_note() -> tuple[tuple[str, int] | None, int]:
        """The line of what the titles and notes state that the question asks for, if any, and the tokens its two calls
        took: the note call, and of the note it names the stated call."""
        named = decide(note_state, note_questions)
        line = note_line(named.fields["note"], notes)
        stated_state, stated_questions, things = stated_record(question, catalog, line) if line is not None else ({}, {}, {})
        stated = _heard(lambda: decide(stated_state, stated_questions)) if stated_questions else None
        if stated is None:
            return line, named.tokens
        return note_line(stated.fields["stated"], things) or line, named.tokens + stated.tokens

    def read_worked(read: Mapping) -> tuple[tuple | None, tuple | None, int]:
        """The formula a figure no column holds is worked out by, over the columns the worked call says it is worked out
        from: the formulas offered with what the question's is; how two figures of a line stand, one of them worked out:
        the ways offered with the calls' answers; and the tokens the calls took. The formula is asked where the lines call
        holds that the question is about a figure several columns make, and how two stand where it holds one against another
        of their line; of the tables the reading call (``read``, its answers) holds likely to answer. Where none of the
        formulas offered is likelier than none, those there was no room for are asked, and the question least likely none
        is the one that holds it."""
        kept_by = lines_call.result().fields
        figure, two = takes_several_columns(kept_by), two_figures_stand(kept_by)
        state, questions, columns = worked_record(question, catalog, record, read, two) if figure or two else ({}, {}, {})
        named = _heard(lambda: decide(state, questions)) if questions else None
        if named is None:
            return None, None, 0
        formula_state, formula_question, formulas = formula_record(question, catalog, named.fields, columns) if figure else ({}, {}, {})
        stands_state, stands_questions, ways = stands_record(question, catalog, named.fields, columns) if two else ({}, {}, {})
        told = _heard(lambda: decide(formula_state or stands_state, {**formula_question, **stands_questions})) if formula_question or stands_questions else None
        if told is None:
            return None, None, named.tokens
        held, tokens = told.fields.get("formula") or {}, named.tokens + told.tokens
        if formula_question and max(held.values(), default=0.0) == held.get(NONE):
            left_state, left_questions, left = other_formulas_record(question, catalog, named.fields, columns)
            more = _heard(lambda: decide(left_state, left_questions)) if left_questions else None
            if more is not None:
                likeliest = min(left, key=lambda name: more.fields[name].get(NONE, 0.0))
                formulas, held, tokens = left[likeliest], more.fields[likeliest], tokens + more.tokens
        return (formulas, held) if formula_question else None, (ways, told.fields) if stands_questions else None, tokens

    with span("decisions_read"), ThreadPoolExecutor(max_workers=READ_CALLS) as beside:
        # the said, order, tie, sorted, holds, weekday, part, compared, kinds, written, units, absence, asked-size and asked-part calls read the question alone,
        # the lines and the shared call the state the reading call reads, and the others the columns they ask of beside the question: the
        # amount call the number columns, the whole call those that hold a total, the signed call those with figures on
        # both sides of zero, the leftover call those with a line for what is left over, the lists call those of lists, the
        # marks call those of marked cells and the figures call those of joined figures, the cells call the
        # headings of columns that hold one sort of thing each, the clock call the columns of times (the question
        # alone on a workbook that holds days and no times), and the note call the titles and notes; so all of them run beside the reading call and its value-set call
        note_call = beside.submit(contextvars.copy_context().run, read_note) if note_questions else None
        lines_call = beside_call(beside, lined.state, lined.questions)
        shared_call = beside_call(beside, asked_shared.state, asked_shared.questions) if asked_shared is not None else None
        absence_call = beside_call(beside, absence_state, absence_questions)
        size_call = beside_call(beside, size_state, size_questions)
        day_part_call = beside_call(beside, day_part_state, day_part_questions)
        amount_call = beside_call(beside, amount_state, amount_questions)
        whole_call = beside_call(beside, whole_state, whole_questions)
        signed_call = beside_call(beside, signed_state, signed_questions)
        leftover_call = beside_call(beside, leftover_state, leftover_questions)
        sorted_call = beside.submit(contextvars.copy_context().run, read_limits)
        kinds_call = beside_call(beside, kinds_state, kinds_questions)
        lists_call = beside_call(beside, lists_state, lists_questions)
        marks_call = beside_call(beside, marks_state, marks_questions)
        figures_call = beside_call(beside, figures_state, figures_questions)
        cells_call = beside_call(beside, cells_state, cells_questions)
        clock_call = beside_call(beside, clock_state, clock_questions)
        written_call = beside_call(beside, wrote.state, wrote.questions)
        units_call = beside.submit(contextvars.copy_context().run, read_units, asked_units) if asked_units is not None else None
        part_call = beside_call(beside, part_state, part_questions)
        weekday_call = beside_call(beside, weekday_state, weekday_questions)
        compared_call = beside_call(beside, compared_state, compared_questions)
        said_call = beside_call(beside, said_state, said_questions)
        holds_call = beside_call(beside, holds_state, holds_questions)
        late_holds_call = beside_call(beside, late_holds_state, late_holds_questions) if own_words else None
        late_read_call = beside.submit(contextvars.copy_context().run, read, late_record) if own_words else None
        several_call = beside.submit(contextvars.copy_context().run, read_several, sorted_call, lines_call)     # waits for the two calls before it
        order_call = beside_call(beside, order_state, order_questions)
        tie_call = beside_call(beside, tie_state, tie_questions)
        record, reading = heard(record)
        # the line-cells and among calls offer columns as the reading call ranks them, the together call asks where it names
        # no one column and the worked call where it holds a figure worked out of two, so they run beside the value-set call
        ranked = api_scores(named.reading.scores, record, reading.fields)
        asked_line_cells = line_cells_record(question, ranked, catalog)
        line_cells_call = beside_call(beside, asked_line_cells.state, asked_line_cells.questions) if asked_line_cells is not None else None
        asked_among = among_record(question, ranked, record, reading.fields, catalog)
        among_call = beside_call(beside, asked_among.state, asked_among.questions) if asked_among is not None else None
        together_state, together_questions, together_columns = together_record(question, catalog, record, reading.fields)
        together_call = beside_call(beside, together_state, together_questions)     # beside the value-set call: both follow the reading
        worked_call = beside.submit(contextvars.copy_context().run, read_worked, reading.fields)
        reading, asked_sets, sets = settled(record, reading)
        late_record, late_reading, late_asked_sets, late_sets = late_read_call.result() if late_read_call is not None else (record, reading, asked_sets, sets)
        units, held_units, held_said = (_heard(units_call.result) if units_call is not None else None) or (None, None, None)
        said, order, tie, holds, weekday, compared, part, kinds, lists, marks, figures, cells, clock, written, lines_read, absence, amount, whole, signed, left_over = (
            call.result() if call is not None else None for call in (
                said_call, order_call, tie_call, holds_call, weekday_call, compared_call, part_call, kinds_call, lists_call, marks_call, figures_call, cells_call, clock_call, written_call, lines_call,
                absence_call, amount_call, whole_call, signed_call, leftover_call))
        line_cells, among, together = (_heard(call.result) if call is not None else None for call in (line_cells_call, among_call, together_call))     # what is asked once the reading has answered
        in_order, limited, limited_columns = sorted_call.result()
        several, several_columns, each = several_call.result()
        late_holds = late_holds_call.result() if late_holds_call is not None else holds
        worked, stands, worked_tokens = worked_call.result()
        note, note_tokens = note_call.result() if note_call is not None else (None, 0)
        size = _heard(size_call.result)
        day_part = _heard(day_part_call.result) if day_part_call is not None else None
        shared = _heard(shared_call.result) if shared_call is not None else None
    tokens += note_tokens + worked_tokens + sum(call.tokens for call in (
        reading, sets, said, order, tie, holds, weekday, compared, part, kinds, lists, marks, figures, cells, clock, written, lines_read, absence, amount,
        whole, signed, left_over, in_order, limited, several, line_cells, among, together, units, held_said, size, day_part, shared) if call is not None)
    if own_words:
        tokens += sum(call.tokens for call in (late_reading, late_sets, late_holds if late_holds is not holds else None) if call is not None)
    ordered = {**order.fields, **tie.fields}
    wholes = (whole_columns, whole.fields) if whole else None
    leftover = (leftover_lines, left_over.fields) if left_over else None
    with span("program_pool"):
        ran: dict = {}
        # what each number the question states says there: its bounds are the late reading's, what bounds nothing every reading's
        stated = {COMPARED + compared_numbers[field]: held for field, held in compared.fields.items() if field in compared_numbers} if compared else {}
        fused = fused_reading(named, record, reading.fields, asked_sets, sets.fields["value_set"] if sets else None,
                              said_words, said.fields if said else None, prepared.linked, {**ordered, **stated}, catalog,
                              prepared.powers, held_texts, holds.fields["holds"] if holds else None, whole=wholes, leftover=leftover, shares=(lined, lines_read.fields), asked=asked)
        stock = _listing(question, prepared, tables, fused, in_view, prepared.decoder.decode(fused.reading, k=DECODE_K, weights=DEFAULT_WEIGHTS), ran, late=False, told=told)

        # the unit a length of time is asked in, the stretch of a year and what each stated number says as a time are the
        # late reading's; the part of the day, as the hours it states are, and the time between two dates the kinds list's
        clocked = clock_fields(clock.fields, clock_numbers) if clock else {}
        timed = {field: held for field, held in clocked.items() if field not in KINDS_CLOCK}

        def late_fused_with(read: dict, units=None, cells=None, among=None, size=None, shared=None, day_part=None):
            """The late reading, with what the kinds, the lists, the marks and the figures calls read where ``read`` holds
            it, a line's two columns the lines call names, the table the absence call names, what a line comes to by the
            amount call, the columns the limited call holds to one limit, and what the units, the line-cells, the among,
            the asked-size, the shared and the asked-part calls read."""
            return fused_reading(late_named, late_record, late_reading.fields, late_asked_sets, late_sets.fields["value_set"] if late_sets else None,
                                 said_words, said.fields if said else None, prepared.linked,
                                 {**ordered, **read, **timed, **stated},
                                 catalog, prepared.powers, late_held_texts, late_holds.fields["holds"] if late_holds else None,
                                 weekday.fields["weekday"] if weekday else None, part_spans, part.fields if part else None, late=True, written=(wrote, written.fields),
                                 lines=(lined, lines_read.fields, bool(read)), absence=(absence_tables, absence.fields["absence"]) if read and absence else None,
                                 amount=(amount_columns, amount.fields) if read and amount else None, worked=worked if read else None, stands=stands if read else None, limited=(limited.fields, limited_columns) if read and limited else None,
                                 several=(several.fields, several_columns, each) if read and several else None,
                                 together=(together.fields, together_columns) if together else None, items=(items_named, lists.fields) if lists else None,
                                 whole=wholes, leftover=leftover,
                                 signed=signed.fields["signed"] if signed else None, units=units, cells=cells, among=among, asked=asked, size=size, shared=shared, day_part=day_part)

        shares = (asked_shared, shared.fields) if shared else None
        late_fused = late_fused_with({})
        late = _listing(question, prepared, tables, late_fused, in_view, prepared.decoder.decode(late_fused.reading, k=DECODE_K, weights=DEFAULT_WEIGHTS, late=True), ran, told=told)
        kinds_fused = late_fused_with({**kinds.fields, "whole_order": in_order.fields["whole_order"], "limit": in_order.fields["limit"], "several": in_order.fields["several"], **(lists.fields if lists else {}), **(marked_fields(marks.fields, marks_asked) if marks else {}),
                                       **(figures_fields(figures.fields, figures_asked) if figures else {}), **clocked},
                                      units=(asked_units, units.fields, held_units, held_said.fields if held_said else {}) if units else None,
                                      cells=(asked_line_cells, line_cells.fields) if line_cells else None, among=(asked_among, among.fields) if among else None,
                                      size=size.fields["asked_size"] if size else None, shared=shares, day_part=day_part.fields["asked_part"] if day_part else None)
        with_kinds = prepared.decoder.decode_kinds(kinds_fused.reading, late.decoded, k=DECODE_K, weights=DEFAULT_WEIGHTS, places=KIND_PLACES, note=note)
        kinded = _listing(question, prepared, tables, kinds_fused, in_view, with_kinds, ran, told={**(told or {}), **shared_told(shares, catalog)}) if with_kinds is not None else late
    # a later list is asked about only where it is another list than those before it
    asked_of = lambda listing: (listing.state, listing.questions)     # noqa: E731
    ask_late = late.questions is not None and asked_of(late) != asked_of(stock)
    ask_kinds = kinded is not late and kinded.questions is not None and kinded.questions not in (stock.questions, late.questions)
    probabilities = late_probabilities = kinds_probabilities = None
    if stock.questions is not None or ask_late or ask_kinds:
        divides = any(held.reading.scores.get(coordinate(SLOT_CALC_OP, OVER), 0.0) > 0 for held in (fused, late_fused))
        twins_state, twins_questions, pairs = twins_record(question, [(listing.programs, listing.lines) for listing in (stock, late, kinded)], catalog, divides)
        tables_state, tables_questions, readings = tables_record(question, [listing.programs for listing in (stock, late, kinded)], catalog, in_view)
        with span("decisions_choose"), ThreadPoolExecutor(max_workers=4) as beside:
            twins_call = beside_call(beside, twins_state, twins_questions)
            tables_call = beside_call(beside, tables_state, tables_questions)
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
            if twins_call is not None:
                twins = twins_call.result()
                tokens += twins.tokens
                for name, held_so in pairs.items():
                    probabilities, late_probabilities, kinds_probabilities = (settled_as_asked(held, listing.programs, held_so, twins.fields[name])
                                                                              for held, listing in ((probabilities, stock), (late_probabilities, late), (kinds_probabilities, kinded)))
            if tables_call is not None:
                whose = tables_call.result()
                tokens += whose.tokens
                probabilities, late_probabilities, kinds_probabilities = (settled_by_table(held, listing.programs, readings, whose.fields["whose_lines"])
                                                                          for held, listing in ((probabilities, stock), (late_probabilities, late), (kinds_probabilities, kinded)))
            if currency is not None:
                probabilities, late_probabilities, kinds_probabilities = (settled_by_currency(held, listing.programs, catalog, currency)
                                                                          for held, listing in ((probabilities, stock), (late_probabilities, late), (kinds_probabilities, kinded)))
        if ask_late:
            count("decisions_late_choices", 1)
        if ask_kinds:
            count("decisions_kinds_choices", 1)
    built = [(STOCK, stock, probabilities, reading.fields)]
    if ask_late:
        built.append((LATE, late, late_probabilities, late_reading.fields))
    if ask_kinds:
        built.append((KINDS, kinded, kinds_probabilities, late_reading.fields))
    decided = _decided(built, kinds_fused.reading if ask_kinds else None, catalog)
    at = serving(decided)
    held = decided[at]
    decision, chosen, program = held.choice, None, None
    if decision.pick is not None:
        chosen = built[at][1].listed[decision.pick]
        program = _as_asked(chosen, prepared, tables, record if at == 0 else late_record, built[at][3])
        if program != held.programs[decision.pick]:     # the pick stands on its list as it is served
            held = replace(held, programs=(*held.programs[:decision.pick], program, *held.programs[decision.pick + 1:]),
                           lines=(*held.lines[:decision.pick], read_as(program, catalog), *held.lines[decision.pick + 1:]))
            decided = (*decided[:at], held, *decided[at + 1:])
    uncertain: tuple[str, ...] = ()
    if decision.kind == WARNED and decision.runner_up is not None:
        # its coordinates as the reading its list was built from scores them
        theirs = set(coordinates(held.programs[decision.runner_up]))
        read_as_built = {STOCK: fused, LATE: late_fused}[held.listing].reading if held.listing != KINDS else kinds_fused.reading
        uncertain = tuple(name for name in read_names(program, read_as_built) if name not in theirs)
    # what the other lists that stand chose
    mark, elsewhere = decision.mark, [decided[other] for other in standing(decided) if other != at and decided[other].choice.pick is not None]
    instead = _instead_of(program, chosen.rows, elsewhere) if chosen else ()
    if instead and decision.kind == ANSWERED:     # it stands against them at the best mark a list gave it, as one of several layouts does (_likeliest)
        mark = max([mark, *(other.choice.mark for other in elsewhere if not _differ(other.rows[other.choice.pick], chosen.rows))])
    said = Answer(decision.kind, program, chosen.rows if chosen else (),
                  held.lines[decision.pick] if chosen else "", decision.mass, uncertain, held.lines,
                  held.rows, held.answers, held.probabilities, tokens, held.programs, decision.pick, decision.runner_up,
                  decision.alike is not None, decision.sure, mark, held.listing, decided,
                  line_step_read(lines_read.fields), (items_way(lists.fields) if lists else None) or (cells_way(cells.fields) if cells else None), instead)
    types = {kind: late_fused.reading.scores.get(coordinate(SLOT_ANSWER_TYPE, kind), 0.0) for kind in ANSWER_TYPES}
    said = replace(said, thing=max(types, key=types.get) if max(types.values()) > 0 else "", column=column_asked(record, reading.fields))
    none_asked = late_fused.reading.scores.get(coordinate(SLOT_QUANTIFIER, NO), 0.0) > 0
    return _as_yes_says(question, said, says_denied(in_order.fields) or none_asked, not compares(late_fused.reading), catalog, tables)


# the choice's share of a served check over its share of another way of it, from which the two are told apart: "did poor
# fathers receive more child support on average than poor mothers did" was answered Yes, by whether theirs is below,
# at 0.73 with whether it is above at 0.05 beside it (sa_12s0568, 2026-12-25). Of 190 yes/no questions of the
# generated sweep the choice left more than a twentieth to the other way in five, the other four of them right, and
# asked by itself (closed.yes_record) each of the five came out right
WAY_SURE = 20.0


def _as_yes_says(question: str, said: Answer, denies: bool, unread: bool, catalog: Catalog, tables: RequestTables) -> Answer:
    """A yes or a no answered as the question puts it (closed.yes_record), asked only where the question may deny
    something (``denies``): it asks by a denial, or the reading holds that it asks whether there is none; of a check of
    whether there is none, of two figures the reading holds no way of comparing (``unread``: "did Oxford beat Cambridge"),
    or of whether they differ ("do software publishers beat the rest" read so, ht_189_89_tab2); and where the choice did not tell the served check from another way of it (WAY_SURE). "Hasn't
    anyone in IT taken time off?" was answered No by whether the days off are 0, very likely correct, and "Does anyone in
    the MSA plans get drug coverage through them?" Yes by whether the enrollees are 0
    (gv_cms_ma_part_d_monthly_contract_summary, 2026-12-25; on the live engine too). The answer its ways give that is
    likelier is served, by the likeliest way to it, and the mark is the choice's times how likely that is."""
    program = said.program
    if not isinstance(program, Check) or said.mark is None:
        return said
    ways = (program, *(way for way in other_ways(program) if is_sound(way)))
    choice = said.probabilities or {}
    beside = [choice.get(f"r{at:02d}", 0.0) for at, listed in enumerate(said.listed_programs) if isinstance(listed, Check) and (listed in ways[1:] or turned(listed) in ways[1:])]
    wavers = max(beside, default=0.0) * WAY_SURE > choice.get(f"r{said.pick:02d}", 0.0)
    of_two = program.quantifier == VERSUS and program.right is not None
    if len(ways) < 2 or not (denies or program.quantifier == NO or of_two and (unread or program.op == NE) or wavers):
        return said
    state, questions = yes_record(question, [read_as(way, catalog) for way in ways])
    with span("decisions_yes"):
        yes = _heard(lambda: decide(state, questions))
    if yes is None:
        return _marked(said, said.mark / 2)     # which way round it is asked is unheard: this one or the other
    said = replace(said, tokens=said.tokens + yes.tokens)
    if not (held := yes_said(yes.fields, len(ways))):
        return said
    given = {at: said.rows if at == 0 else tuple(map(tuple, run(ways[at], tables).rows)) for at, share in enumerate(held) if at == 0 or share * WAY_SURE > max(held)}
    share = {at: sum(held[other] for other, rows in given.items() if rows == given[at]) for at in given}
    at = max(given, key=lambda way: (share[way], held[way], -way))
    if at:
        rows, line = given[at], read_as(ways[at], catalog)
        put = lambda listed, one: (*listed[:said.pick], one, *listed[said.pick + 1:])     # noqa: E731
        said = replace(said, program=ways[at], rows=rows, read_as=line, listed_programs=put(said.listed_programs, ways[at]), listed_rows=put(said.listed_rows, rows),
                       listed_read_as=put(said.listed_read_as, line), listed_answers=put(said.listed_answers, answer_key(asked_rows(ways[at], rows, catalog))))
        # the list it stands on, among those the choice was asked on, holds it as it is served
        said = replace(said, decided=tuple(replace(held_so, programs=said.listed_programs, rows=said.listed_rows, lines=said.listed_read_as, answers=said.listed_answers)
                                           if held_so.listing == said.listing else held_so for held_so in said.decided))
    return _marked(said, said.mark * share[at] / sum(held))


def _in_the_asked_unit(later: Program, earlier: Program) -> bool:
    """Whether a program is another's figure as a number of the unit of time the question asks for, or its figures told in
    the size the question names. The stock reading reads no such unit, so its list holds the figure alone, as the cells
    write it, and the two marks say which list is surer and nothing of the unit: "how many minutes of Pim's songs are
    there?" was answered 17:02 at 0.970, the late list's 17.03 minutes standing at 0.967 (made-up sheets, 2026-12-25); of
    "views of Moon landing in millions, to one decimal" it holds the views rounded to one place. So is a day said as the
    part of it the question asks for ("what year was it released"), which the stock reading reads as little."""
    if isinstance(later, Stated) and later.time is not None:
        return later.figure == earlier
    return bool(getattr(later, "power", 0) or getattr(later, "parts", ())) and later != earlier and _as_it_stands(later) == _as_it_stands(earlier)


def _as_it_stands(program: Program) -> Program:
    """A program's figures as the sheet writes them, in no size and not rounded: a stated figure's own, a list's with none;
    and its days whole."""
    if isinstance(program, Stated):
        return program.figure if program.time is None and program.per is None else program
    if getattr(program, "parts", ()):
        return end_of_days(program) or replace(program, parts=())
    return replace(program, power=0, written=0) if getattr(program, "power", 0) else program


def _passed_over(kinded: _Listing, pick: int, listing: _Listing, held: int, catalog: Catalog) -> bool:
    """Whether the kinds list's choice weighed an earlier list's answer (``held`` of ``listing``) and passed it over, for its
    ``pick``, for what the kinds list alone reads. Where its pick rests on such a reading (a coordinate of names.KIND_SLOTS,
    a time of day its cells write) no earlier reading was asked for it, and an earlier list that holds the same rows holds
    them for another reason, while the kinds choice had the earlier answer before it, or the same program read by its
    times: it alone was between the two as read, and the marks of choices over different lists do not
    say which is right. "How many movies have the word love somewhere in the original title" was served the titles with the
    letters of love, "Clover" among them (172, at 0.975), where the kinds choice had both and decided at 0.96 on the word
    (118); "biggest order of every month" each month's highest amount at 0.958, over the order that holds it at 0.949;
    "first entry logged on September 29" every entry of that day at 0.956, over the earliest of them at 0.900. Of 407
    made-up questions whose lists were kept six so went from wrong to right and none the other way; of 1,342 recorded
    benchmark questions one moved, between two wrong answers. A key's groups the question asks a figure for each of
    (names.SLOT_SPLIT) are such a reading where they are the sheets alike; any other key the earlier readings read too. A
    pick that rests on no such reading (a form of the kinds
    list alone) is no better read than the earlier answers, and the likeliest is served: held to what it chose too, a
    right benchmark answer of the 1,342 was lost and none won. That a ranking of several answers with a list
    (names.SLOT_SEVERAL_KEPT) is the earlier reading's own evidence (2026-12-25).

    A pick that puts its lines in the order the question asks for (names.SLOT_SORTED) stands over the same names as the
    sheet lists them, a list the kinds choice need not have before it: no earlier reading holds that order. "List the
    workers of May 7 in the order they clocked in" was served Tess, Wes and Uma, as the sheet lists them, at 0.957, Uma,
    Tess and Wes standing at 0.813 (made-up punches, 2026-12-26)."""
    picked, answer = kinded.listed[pick].verified.scored, listing.answers[held]

    def alone(term) -> bool:
        if term.slot == SLOT_SPLIT:
            return term.coordinate.partition(":")[2] in catalog.tab_columns
        if term.slot == SLOT_UNIT:     # a size this list's reading alone holds: the earlier ones are asked of billions and trillions only
            return term.score > 0 >= listing.decoded.reading.score(term.coordinate)
        return term.slot in KIND_SLOTS and term.slot != SLOT_SEVERAL_KEPT
    if by_day(picked.program) == picked.program and not any(map(alone, picked.contributions)):
        return False
    if _in_the_asked_order(kinded.listed[pick], listing.listed[held].rows):
        return True
    return answer != kinded.answers[pick] and (answer in kinded.answers or with_times(listing.programs[held], catalog.writes_times) in kinded.programs)


def _in_the_asked_order(picked, rows) -> bool:
    """Whether a list's pick is an answer's lines (``rows``) put in the order the question asks for (names.SLOT_SORTED)."""
    return any(term.slot == SLOT_SORTED for term in picked.verified.scored.contributions) and _in_two_orders(picked.rows, rows)


def _in_two_orders(rows, others) -> bool:
    """Whether two answers name the same things, each by its line's first cell, in two orders."""
    first, second = ([str(row[0]).casefold() for row in lines if row] for lines in (rows, others))
    return len(first) > 1 and first != second and sorted(first) == sorted(second)


def _decided(lists, kinds_reading, catalog: Catalog) -> tuple[Decided, ...]:
    """Each list the choice was asked on with its decision, the stock list first. lists: (name, list, the choice's
    probabilities over it, the fields of the reading call it was read by); kinds_reading: the reading the kinds list was
    built from, where the choice was asked on it."""
    chosen = [(name, listing, probabilities, _decision(listing, probabilities, reading_fields, catalog)) for name, listing, probabilities, reading_fields in lists]
    picks = {name: (listing, choice.pick) for name, listing, _probabilities, choice in chosen if choice.pick is not None}
    programs = {name: listing.programs[pick] for name, (listing, pick) in picks.items()}

    def as_asked(name: str, other: str) -> bool:
        """Whether a list's pick is another's put as the question asks: in its unit of time, or in its order."""
        (listing, pick), (earlier, held) = picks[name], picks[other]
        return _in_the_asked_unit(programs[name], programs[other]) or _in_the_asked_order(listing.listed[pick], earlier.listed[held].rows)

    def over(name: str) -> tuple[str, ...]:
        """The other lists whose pick gives way to this one's."""
        return tuple(other for other, (listing, held) in picks.items() if name in picks and other != name and (
            _in_the_asked_unit(programs[name], programs[other]) or name == KINDS and _passed_over(*picks[KINDS], listing, held, catalog)))

    def contested(name: str) -> bool:
        """Whether another list's choice gives another answer than this one's."""
        given = {one: listing.answers[pick] for one, (listing, pick) in picks.items()}
        return any(given[other] != given[name] and not as_asked(name, other) and not as_asked(other, name) for other in picks if other != name)

    decided = tuple(Decided(name, choice, listing.programs, tuple(candidate.rows for candidate in listing.listed), listing.answers, listing.lines, probabilities,
                            name != STOCK and name in picks and programs[name] != programs.get(STOCK),
                            name != KINDS and name in picks and kinds_reading is not None and unstated(listing.listed[choice.pick].verified.scored, kinds_reading), over(name))
                    for name, listing, probabilities, choice in chosen)
    return tuple(replace(held, choice=marked_beside(held.choice, held.differs, contested(held.listing))) if held.listing in picks else held for held in decided)


def standing(decided) -> list[int]:
    """The places in ``decided`` (each list asked, the stock list first) of the lists whose answer stands: none that keeps
    lines by a period the question alone does not state (Decided.unstated), and none that gives way to a decided one
    (Decided.over), the last list's word first."""
    stand = [at for at, held in enumerate(decided) if not held.unstated]
    for at in reversed(tuple(stand)):
        if at in stand and decided[at].choice.kind == ANSWERED:
            stand = [other for other in stand if decided[other].listing not in decided[at].over]
    return stand


def serving(decided) -> int:
    """The place in ``decided`` of the list whose answer is served: of those that stand (standing) the likeliest its choice
    decided (ANSWERED), an earlier list's among equals. Where none is decided the stock list's, with its warning, unless a
    later one is likelier and not very likely wrong itself. It reads each list's kind, its mark and two facts alone, so
    the mark's fit weighs a candidate formula by this very rule (training/marks/fit.py)."""
    stand = standing(decided)
    left = [at for at in stand if decided[at].choice.kind == ANSWERED] or [stand[0], *(at for at in stand[1:] if decided[at].choice.kind == WARNED)]
    return max(left, key=lambda at: decided[at].choice.mark or 0.0)


def _decision(listing: _Listing, probabilities, reading_fields, catalog: Catalog):
    """The choice's decision over one list (closed.choose_answer)."""
    worded = tuple(in_header_words(program, catalog) for program in listing.programs)
    # a reading that leaves out lines the sheet states as summaries rests on the group question's reading of them
    rests_on = tuple(stated_probability(program, catalog) for program in listing.programs)
    return choose_answer(probabilities, listing.answers, worded, reading_fields, rests_on)


__all__ = ["ANSWERED", "DECODE_K", "ERRED", "KINDS", "LATE", "STOCK", "WARNED", "Answer", "Decided", "Prepared", "Stood", "answer", "convert_target", "mark_stood", "prepare", "prepare_catalog", "serving"]
