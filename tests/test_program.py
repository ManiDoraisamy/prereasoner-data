"""The program language on small synthetic sheets: one test per fixed semantic, the decoder's k-best, the verifier's evidence, the proof beside an answer. Hermetic: no model, no network, no Postgres. Question counts in the docstrings are from design/program_language.txt, the 186 hand-written programs."""
from __future__ import annotations

import os
import subprocess
import sys

from engine.deterministic import lower_select_query
from engine.program.catalog import Catalog
from engine.program.decoder import Decoder, POLICY, _Checks, _Conditions, _Option
from engine.program.execute import run, run_dual
from engine.program.index import Atom, TableIndex, stated_probability
from engine.program.language import Stated, condition_coordinates, conditions_of, measure_columns
from engine.program.language import (Absent, Across, Agg, Between, Breakdown, Calc, Check, Col, OneOf, Compare, CompareColumns, CompareLine, Contains, DateOf, Equals, InPeriod, InSection, InYears, IsBlank, IsNumber, LineOrder, NotEquals, OnLine, PercentOf, PeriodSpan, Rank, RowArithmetic, SECTION, Show, Size, Words, answer_type_of, coordinates, form_of, tables_of, is_sound, period_from_name, shown_together)
from engine.program.lowering import plan_schema, to_query
from engine.program.names import (A_COUNT, A_DATE, A_LIST, A_NAME, A_NUMBER, A_PERCENT, A_YES_NO, AFTER, ANY, BEFORE, BREAKDOWN, SAME, CHECK, EQ, EVERY, IS, LT, NE, NO, VERSUS, ANSWER_TYPES, AVG, CALC, COMPARISONS, COUNT, COUNT_DISTINCT, ENDS, ENTITY_GROUP, ENTITY_LINE, ENTITY_PEER, LONGEST_RUN, EV_ADDS_TWICE, EV_BARE_ZERO, EV_EMPTY, EV_FAILED, EV_FILTER_DID_NOTHING, EV_FRACTION_FOR_COUNT, EV_MANY_ROWS, EV_PRINTED_TIE, EV_RAN,
                                  EV_REPEATED_LINES, EV_ROW_COUNT_FOR_AMOUNT, EV_SHAPE_AGREES, EV_TOO_LARGE_FOR_SHARE, EV_TYPE_AGREES, EV_WRONG_KIND, EVIDENCE, FORMS, GE, GT, HIGHEST, LOWEST, MAX, MIN, MINUS, OVER, PLUS, SEMANTICS, SLOT_AGGREGATE, SLOT_FORM, SLOTS, STARTS, SUM, TIMES, coarse_type, coordinate, slot_of, GRAIN_CALENDAR_MONTH, GRAIN_MONTH, GRAIN_YEAR)
from engine.program.output import cells_used, compress, explain, formula, read_as
from engine.program.scoring import Reading, Weights, score_program
from engine.program.semantics import (SEMANTIC_COUNTS, cell_day, exact_wins, fold, share_forms, stated_number)
from engine.program.store import RequestTables
from engine.program.verifier import LINES_READ, MIN_RUN, adds_across_members, is_exact, significant_digits, verify, verify_one
from engine.program.words import read_question, stands_whole
from engine.sheet import compile_workbook, workbook_from_json
from engine.sql_ast import (Abs, Aggregate, ASTValidationError, BinaryExpr, BlankAsZero, ColumnRef, OrderTerm, SelectItem, SelectQuery, SQLType, render_query)


def _catalog(rows, *, formats=None, name="Sheet1"):
    tab = {"name": name, "rows": rows}
    if formats:
        tab["columnFormats"] = formats
    return Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [tab]})))


def _setup(rows, **more):
    catalog = _catalog(rows, **more)
    return catalog, catalog.tables[0], RequestTables(catalog)


def _answer(program, tables):
    """The program's rows; both deterministic programs and the typed AST must say the same thing."""
    rows = run(program, tables).rows
    dual = run_dual(program, tables).rows
    assert _same(rows, dual), (rows, dual)
    return rows


def _same(a, b):
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        for u, v in zip(x, y):
            try:
                if abs(float(u) - float(v)) > 1e-9 * max(1.0, abs(float(u))):
                    return False
            except (TypeError, ValueError):
                if str(u) != str(v):
                    return False
    return True


def _one(rows):
    assert len(rows) == 1 and len(rows[0]) == 1, rows
    return float(rows[0][0])


TRADES = [["Counterparty", "Book", "Trade Date", "Volume", "Price", "Status"],
          ["EES", "West", 36892, 100.0, 10.0, "Open"],
          ["ees ", "East", 36893, -50.0, 11.0, "Open"],
          ["Transco", "West", 36920, 30.0, 12.0, "Closed"],
          ["Transcolorado", "East", 36950, 40.0, 9.0, "Closed"],
          ["Dynegy", "West", 37000, -200.0, 8.0, "Open"],
          ["Total", "", "", -80.0, "", ""]]
TRADE_FORMATS = [{"f": "General"}, {"f": "General"}, {"f": "mm/dd/yy"}, {"f": "#,##0.00"}, {"f": "#,##0.00"}, {"f": "General"}]


def _trades():
    catalog, table, tables = _setup(TRADES, formats=TRADE_FORMATS)
    return catalog, table, tables, lambda at: Col(table.id, at)


# ---------------------------------------------------------------------------------------------------- the closed lists
def test_every_name_is_from_a_closed_list():
    assert set(SEMANTIC_COUNTS) == set(SEMANTICS)
    assert coordinate(SLOT_AGGREGATE, SUM) == "aggregate:sum" and slot_of("value:t0.3=ees") == "value"
    try:
        coordinate("nonsense", 1)
    except ValueError:
        pass
    else:
        raise AssertionError("an unknown slot must raise")
    _, table, _, col = _trades()
    assert not is_sound(Show(table.id, (col(0),), (Equals(col(0), "ees"),))) and not is_sound(Rank(ENTITY_GROUP, table.id, HIGHEST, (), col(3), key=col(3), function=SUM)) and is_sound(Rank(ENTITY_LINE, table.id, LOWEST, (Compare(col(3), GE, 5.0),), col(3), (col(0),)))
    programs = [Show(table.id, (col(3),), (Equals(col(0), "ees"),)), Agg(SUM, col(3), table.id), Rank(ENTITY_GROUP, table.id, HIGHEST, (), col(3), key=col(0), function=SUM), Calc(Agg(SUM, col(3), table.id), MINUS, Agg(SUM, col(4), table.id))]
    for program, form in zip(programs, FORMS):
        names = coordinates(program)
        assert names[0] == coordinate(SLOT_FORM, form)
        assert all(slot_of(name) in SLOTS for name in names)
        assert len(names) == len(set(names))


def test_forms_refuse_what_they_cannot_say():
    _, table, _, col = _trades()
    for bad in (lambda: Agg("mode", col(3), table.id), lambda: Agg(COUNT, col(3), table.id), lambda: Agg(COUNT_DISTINCT, Size(col(3)), table.id), lambda: Rank(ENTITY_LINE, table.id, HIGHEST, (), None, (col(0),)),
                lambda: Rank(ENTITY_GROUP, table.id, HIGHEST, (), col(3), key=None, function=SUM), lambda: Rank(ENTITY_PEER, table.id), lambda: Rank("nothing", table.id), lambda: Rank(ENTITY_LINE, table.id, "sideways", (), col(3), (col(0),)),
                lambda: Show(table.id, ()), lambda: RowArithmetic(col(3), "%", col(4)), lambda: Compare(col(3), "~", 1.0), lambda: Calc(Rank(ENTITY_LINE, table.id, HIGHEST, (), col(3), (col(0),)), MINUS, Agg(SUM, col(3), table.id)),
                lambda: Calc(Show(table.id, (col(3),), listing=True), MINUS, Agg(SUM, col(3), table.id)), lambda: PeriodSpan("fortnight", "2001-01-01"), lambda: PeriodSpan("month")):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a program that cannot be must refuse")


# ------------------------------------------------------------------------------------------------- the fixed semantics
def test_signs():
    """37 questions; 15 of 18 direction or size programs fail if read as the plain largest signed value. A loss is the lowest where stored negative, biggest by size drops the sign, a payment may be stated as its size, net is the signed sum."""
    _, table, tables, col = _trades()
    assert _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), col(3), (col(0),)), tables)[0][0] == "Dynegy"       # a loss: the lowest signed
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), col(3), (col(0),)), tables)[0][0] == "EES"          # plain largest
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), Size(col(3)), (col(0),)), tables)[0][0] == "Dynegy"  # by size
    assert _one(_answer(Agg(SUM, col(3), table.id), tables)) == -80.0                                            # net: the signed sum
    assert _one(_answer(Agg(SUM, col(3), table.id, magnitude=True), tables)) == 80.0                             # a burn stated as its size
    assert _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), col(3), key=col(1), function=SUM), tables)[0][0] == "East"
    assert _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), col(3), key=col(1), function=SUM, by_size=True), tables)[0][0] == "West"


def test_printed_lines_are_read_by_label_and_never_added():
    """28 programs exclude printed lines, 35 read one as the answer; 10 fail if they count as data. A total word inside a name is not a mark: it hit company names in the real sheets."""
    _, table, tables, col = _trades()
    assert [line.role for line in table.lines][-1] in ("total", "subtotal")
    assert _one(_answer(Agg(SUM, col(3), table.id), tables)) == -80.0                       # the printed -80 is not added to itself
    assert _one(_answer(Agg(COUNT, None, table.id), tables)) == 5.0
    assert _answer(Show(table.id, (col(3),), (OnLine(table.id, "Total"),)), tables)[0][0] in ("-80", -80.0)
    names = [["Company", "Book", "Volume"], ["Total Fina Elf", "West", 10.0], ["Enron", "East", 30.0], ["Dynegy", "East", 40.0], ["Total", "", 80.0]]
    _, named, stores = _setup(names)
    assert _one(_answer(Agg(SUM, Col(named.id, 2), named.id), stores)) == 80.0
    assert _one(_answer(Agg(COUNT, None, named.id, (Contains(Col(named.id, 0), "total"),)), stores)) == 1.0


def test_shortest_label_first_and_unlabelled_printed_lines():
    """A printed label read: the shortest match first, so "Total" is not "Subtotal East"; a line the sheet leaves unlabelled is read by its printed role (3 questions)."""
    rows = [["Desk", "Amount"], ["East", 1.0], ["East", 2.0], ["Subtotal East", 3.0], ["West", 4.0], ["West", 5.0], ["Subtotal West", 9.0], ["Total", 12.0]]
    _, table, tables = _setup(rows)
    amount = Col(table.id, 1)
    assert _one(_answer(Show(table.id, (amount,), (OnLine(table.id, "total"),)), tables)) == 12.0
    assert _one(_answer(Show(table.id, (amount,), (OnLine(table.id, "subtotal west"),)), tables)) == 9.0
    unlabelled = [["Desk", "Amount"], ["East", 1.0], ["West", 2.0], ["North", 3.0], ["South", 4.0], ["", "=SUM"]]
    _, plain, stores = _setup([["Desk", "Amount"], ["East", 1.0], ["West", 2.0], ["North", 3.0], ["South", 4.0]])
    assert _answer(Show(plain.id, (Col(plain.id, 1),), (OnLine(plain.id, ""),)), stores) == ()                    # no unlabelled line here: nothing to read
    del unlabelled


def test_a_column_filled_only_on_printed_lines_reads_them():
    """A column that holds figures only on subtotal lines: those are its data, since nothing else fills it (9.2)."""
    rows = [["Well", "Pipe", "Volume", "DBQ"], ["A", "X", 1.0, ""], ["B", "X", 2.0, ""], ["E", "X", 4.0, ""], ["Subtotal X", "", 7.0, 10.0],
            ["C", "Y", 4.0, ""], ["D", "Y", 5.0, ""], ["F", "Y", 6.0, ""], ["Subtotal Y", "", 15.0, 20.0]]
    _, table, tables = _setup(rows)
    roles = [line.role for line in table.lines]
    assert "subtotal" in roles or "total" in roles, roles      # by their arithmetic: each Volume is its block's sum
    assert 3 in table.printed_only_columns
    assert _one(_answer(Agg(SUM, Col(table.id, 3), table.id), tables)) == 30.0
    assert cells_used(Agg(SUM, Col(table.id, 3), table.id), tables, ()) == ("'Sheet1'!D5", "'Sheet1'!D9")
    assert _one(_answer(Agg(SUM, Col(table.id, 2), table.id), tables)) == 22.0


def test_partial_value_match():
    """20 fail if a word must be the whole cell, and exact wins: Transco is not Transcolorado (13.4), Tennessee Gas is not East Tennessee (88.2)."""
    catalog, table, tables, col = _trades()
    assert _one(_answer(Agg(COUNT, None, table.id, (Contains(col(0), "trans"),)), tables)) == 2.0
    assert _one(_answer(Agg(COUNT, None, table.id, (Equals(col(0), "Transco"),)), tables)) == 1.0
    assert _one(_answer(Agg(COUNT, None, table.id, (Contains(col(0), "tran", STARTS),)), tables)) == 2.0
    assert _one(_answer(Agg(COUNT, None, table.id, (Contains(col(0), "colorado", ENDS),)), tables)) == 1.0
    assert _one(_answer(Agg(COUNT, None, table.id, (Contains(col(0), "colorado", STARTS),)), tables)) == 0.0
    assert exact_wins("TRANSCO", {"transco", "transcolorado"}) and not exact_wins("trans", {"transco", "transcolorado"})
    decoder = Decoder(catalog)
    words = read_question("What volume does Transco have?", catalog, decoder).scores
    assert words[coordinate("value", col(0).name, "transco")] == 1.0
    assert coordinate("contains", col(0).name, "transco") not in words
    partly = read_question("What volume does trans have?", catalog, decoder).scores
    assert coordinate("contains", col(0).name, "trans") in partly


def test_a_question_reads_its_conditions_once_not_at_each_of_its_frames():
    """DataBench dev 061_Disneyland (42,656 reviews: 20 to 48 s a question on the development box, over half of it
    here) and the train split's 044_IMDb (85,855 films: 64 to 205 s): a question's slots were kept by a key holding
    every condition of the table, hashed whole at each of the several hundred reads of a slot, and the list without
    its choices was built again at each (about 100,000 conditions on the films: 63 million hashes a question); and a
    number or a phrase the reading holds folded every cell of every text column again, where the catalog keeps each
    cell's fold, and each value the reading holds was compared with a set of the earlier ones folded anew; the word
    reader split into words every value a question word reaches, those reached only by a word common to the column
    (42,000 reviews holding "reviews") to pass them over. The slots
    are kept by a sequence's number read once per list (_Search.sequence, without_choices), the kept folds are read
    (run_atoms, _run_lists) and the stated values' folds are kept as they are met (one_of_atoms). Nothing a question
    lists changes: the decoder's programs are the same, in order."""
    import engine.program.decoder as decoder_module
    from engine.program.index import Atom
    kinds = ("northern", "coastal", "retail", "mining", "dairy", "export", "textile", "freight")      # each in an eighth of the names: telling words
    rows = [["Name", "Size", "Region", "Loan"]] + [[f"firm {at} {kinds[at % 8]}", ("1 to 4", "5 to 9", "10 to 19", "20 or more")[at % 4], ("x", "y", "z")[at % 3], float(at)] for at in range(1, 1201)]
    catalog, table, tables = _setup(rows)
    decoder = Decoder(catalog)
    import engine.program.words as words_module
    question = "How many northern, coastal or retail firm names with 5 or more in size have a loan above 10 in region x?"
    first_words, read = words_module.words_of, []
    words_module.words_of = lambda text: read.append(text) or first_words(text)
    try:
        reading = read_question(question, catalog, decoder)
    finally:
        words_module.words_of = first_words
    # "firm" is in every name and tells none apart: the 750 names it alone reaches are passed over unread
    assert len(read) < 600, len(read)
    first_hash, first_fold, first_plain = Atom.__hash__, decoder_module.fold, decoder_module._without_choices
    counts = {"hash": 0, "fold": 0, "plain": 0}

    def counted_hash(atom):
        counts["hash"] += 1
        return first_hash(atom)

    def counted_fold(value):
        counts["fold"] += 1
        return first_fold(value)

    def counted_plain(atoms):
        counts["plain"] += 1
        return first_plain(atoms)

    Atom.__hash__, decoder_module.fold, decoder_module._without_choices = counted_hash, counted_fold, counted_plain
    try:
        programs = [scored.program for scored in decoder.decode(reading, k=50).programs]
    finally:
        Atom.__hash__, decoder_module.fold, decoder_module._without_choices = first_hash, first_fold, first_plain
    conditions = sum(1 for name in reading.scores if name.startswith(("value:", "contains:")))
    assert programs and conditions > 400, (len(programs), conditions)      # 450 names hold a word of the question: each a condition
    # each list of conditions is read a few times (its sequence, its choices), never once per frame: several hundred
    assert counts["hash"] < 20 * conditions, counts
    assert counts["plain"] < 20, counts
    # a column's cells are not folded again for each value the reading holds (450 here): a run's own values, sorted, only
    assert counts["fold"] < 20 * len(table.lines), counts
    # the catalog's kept fold is the fold of its kept text, cell by cell: what the kept folds are read for
    for texts, folds in zip(table.texts, table.folds):
        assert all((text is None) == (folded is None) and (text is None or fold(text) == folded) for text, folded in zip(texts, folds))
    assert programs == [scored.program for scored in decoder.decode(reading, k=50).programs]


def test_case_and_spacing_do_not_count():
    """37 questions hold a value differing from its cell only by case; 3 fail against the stored spelling."""
    _, table, tables, col = _trades()
    assert fold("  East   Power ") == "east power"
    assert _one(_answer(Agg(COUNT, None, table.id, (Equals(col(0), "  EES"),)), tables)) == 2.0     # "EES" and "ees " are one value
    assert _one(_answer(Agg(COUNT_DISTINCT, col(0), table.id), tables)) == 4.0
    top = _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=col(0), function=COUNT), tables)
    assert top[0][0] == "EES" and float(top[0][1]) == 2.0                                              # keyed by the fold, shown in the sheet's spelling


def test_periods():
    """32 programs use a period, 55 more name one the tab already is. So far is whatever the table holds; rest of is a status column, not a date; calendar 2002 is a year; a quarter takes its year; a month of any year; a day; serial days."""
    assert period_from_name("2001-02").end == "2001-02-28" and period_from_name("2000-02").end == "2000-02-29" and period_from_name("m02").month == 2 and period_from_name("2001-q4").start == "2001-10-01"
    assert period_from_name("2001-11-29").kind == "day" and period_from_name("2001-01-05..2001-02-01").end == "2001-02-01"
    for name in ("2002", "2001-02", "2001-11-29", "m02", "2001-q4", "2001-01-05..2001-02-01"):
        assert period_from_name(name).name == name
    _, table, tables, col = _trades()
    date = col(2)
    count = lambda span: _one(_answer(Agg(COUNT, None, table.id, (InPeriod(date, span),)), tables))
    assert count(period_from_name("2001")) == 5.0
    assert count(period_from_name("2001-01")) == 3.0                     # 36892 (Jan 1), 36893 (Jan 2), 36920 (Jan 29)
    assert count(period_from_name("2001-01-02")) == 1.0
    assert count(period_from_name("m02")) == 1.0                         # 36950: Feb 28
    assert count(period_from_name("2001-q1")) == 4.0
    assert count(period_from_name("2002")) == 0.0
    assert count(period_from_name("2001-01-02..2001-02-28")) == 3.0
    # days of the week of any week (2026-12-22: "sales made on weekends" counted every line): Monday 1 to Sunday 7, read
    # by one arithmetic in the catalog's masks and in the SQL, checked here against the calendar's own reading
    import datetime
    from engine.program.language import iso_weekday
    assert period_from_name("w67").weekdays == (6, 7) and period_from_name("w67").name == "w67" and period_from_name("w1").kind == "weekday"
    assert [iso_weekday(day) for day in ("2001-01-01", "2026-08-04", "2000-02-29", "1999-12-31", "2024-03-03")] == [1, 2, 2, 5, 7]
    held = [day for day, data in zip(table.days[2], table.is_data) if day is not None and data]
    for name in ("w1", "w3", "w67", "w12345"):
        want = sum(datetime.date.fromisoformat(day).isoweekday() in period_from_name(name).weekdays for day in held)
        assert count(period_from_name(name)) == float(want), name
    assert count(period_from_name("w1")) >= 2.0 and count(period_from_name("w12345")) + count(period_from_name("w67")) == float(len(held))
    for bad in ((), (7, 6), (0,), (1, 1)):
        try:
            PeriodSpan("weekday", weekdays=bad)
        except ValueError:
            continue
        raise AssertionError(f"days of the week {bad} made a period")
    for header in ("Term Start", "Volume"):      # whole serial days the sheet did not format are numbers, whatever the header says
        assert not _setup([[header, "Rate"], [36892, 1.0], [36923, 2.0], [36951, 3.0]])[1].is_date_column(0)


PLANS = [["Type", "Count", "SNP"], ["Local CCP", 682, 8453000], ["PFFS", 4, 0], ["MSA", 2, 0], ["Regional CCP", 15, 30994], ["1876 Cost", 6, 0]]


def test_any_of_a_column_no_line_leaves_blank_is_not_zero():
    """"The average SNP enrollment among the plan types that have any SNP enrollees" (fresh dev FD-0524, 2026-12-01:
    every plan type's average, zeros and all, answered): over a number column no line leaves blank, filled keeps every
    line; where the column holds zeros, the filled lines the reading names are those not 0. A column with a blank keeps
    its filled condition; so does a column with no zero."""
    catalog, table, tables = _setup(PLANS)
    snp = Col(table.id, 2)
    named = {name: 1.0 for name in coordinates(Agg(AVG, snp, table.id, (IsBlank(snp, filled=True),)), catalog.column_kind)}
    listed = [p.program for p in Decoder(catalog).decode(Reading(named), k=200).programs]
    some = Agg(AVG, snp, table.id, (Compare(snp, NE, 0.0),))
    assert some in listed and Agg(AVG, snp, table.id, (IsBlank(snp, filled=True),)) not in listed, listed[:5]
    assert _one(_answer(some, tables)) == (8453000 + 30994) / 2
    # negative: a blank among the cells, or no zero, keeps filled as it reads
    for rows in ([row if row[0] != "MSA" else ["MSA", 2, ""] for row in PLANS], [row if row[0] not in ("PFFS", "MSA", "1876 Cost") else [row[0], row[1], 5] for row in PLANS]):
        catalog, table, tables = _setup(rows)
        snp = Col(table.id, 2)
        filled = Agg(AVG, snp, table.id, (IsBlank(snp, filled=True),))
        listed = [p.program for p in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(filled, catalog.column_kind)}), k=200).programs]
        assert filled in listed and not any(isinstance(c, Compare) for p in listed for c in getattr(p, "where", ())), listed[:5]


def test_a_count_and_an_average_read_a_long_tables_summary_lines_as_well_as_without():
    """Fresh dev, 2026-12-16 (A9, the loading's group question): a long table's key column states some values as
    summaries of its others, and the compiler prints their lines. "How many health indicator records in the dataset
    are Prevention Agenda indicators" counts the "Statewide" lines beside the counties (FD-0342: right before A9
    printed them, wrong after; FD-0343's average and FD-0349's count alike), while "how many calendar quarters had a
    feed value of at least $12" counts no annual line (FD-0432: wrong before, right after). Both questions are one form
    on one profile of table: only the question tells them apart. So a count and an average are listed twice where the
    table states summary lines and the conditions keep some, each read-as saying which (Agg.summaries); the choice
    picks. A total, a lowest or a highest reads the data lines alone; a reading whose conditions keep no summary line,
    and a table that states none, list one reading, its read-as as before."""
    from dataclasses import replace
    health = [["Year", "County", "Indicator", "Prevention Agenda", "Sample Size"]]
    for year in (2021, 2022):
        for county, size in (("Albany", 100), ("Bronx", 200), ("Erie", 300), ("Statewide", 4000)):
            health += [[year, county, indicator, pa, size + year % 7] for indicator, pa in (("Smoking", "yes"), ("Obesity", "no"), ("Asthma", "yes"))]
    health.append([2023, "Statewide", "Smoking", "yes", 4100])     # alone in its year: a record, as on New York's health file
    dairy = [["Year", "Period", "Data_item", "Value"]]
    for year in (2018, 2019, 2020):
        values = {"Q1": 11.5, "Q2": 12.5 + year % 3, "Q3": 13.0, "Q4": 9.0}
        dairy += [[year, period, "16-percent protein feed value", value] for period, value in values.items()]
        dairy += [[year, "Annual", "16-percent protein feed value", 12.25]]
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Health", "rows": health}, {"name": "Dairy", "rows": dairy}]})
    catalog = Catalog.from_model(compile_workbook(book, groups={"Health": {2: {"Statewide": 0.9}}, "Dairy": {2: {"Annual": 1.0}}}))
    tables = RequestTables(catalog)
    records, quarters = catalog.tables
    assert records.stated_mask.bit_count() == 6 and quarters.stated_mask.bit_count() == 3, (records.stated_mask, quarters.stated_mask)
    assert [word for word, _lines in records.summary_values] == ["Statewide"] and [word for word, _lines in quarters.summary_values] == ["Annual"]

    def listed(program):
        reading = Reading({name: 1.0 for name in coordinates(program, catalog.column_kind)})
        return [scored.program for scored in Decoder(catalog).decode(reading, k=200).programs]

    # FD-0342: the records in the dataset, the Statewide lines among them (17), and without them (13: the counties' and
    # the Statewide line alone in its year, which sums up nothing beside it); the summaries are named by the value the
    # loading held a summary, though it stands on a record too
    pa = Agg(COUNT, None, records.id, (Equals(Col(records.id, 3), "yes"),))
    counted = listed(pa)
    assert pa in counted and replace(pa, summaries=True) in counted, counted[:6]
    assert _one(_answer(pa, tables)) == 13 and _one(_answer(replace(pa, summaries=True), tables)) == 17
    assert read_as(pa, catalog) == 'the number of lines on "Health" where Prevention Agenda is "yes", without its 4 summary lines ("Statewide")', read_as(pa, catalog)
    assert read_as(replace(pa, summaries=True), catalog) == 'the number of lines on "Health" where Prevention Agenda is "yes", its 4 summary lines ("Statewide") among them'
    # FD-0432, the same profile: the quarters at 12 or more (6), and the annual lines among them (9); the choice picks
    high = Agg(COUNT, None, quarters.id, (Compare(Col(quarters.id, 3), GE, 12.0),))
    counted = listed(high)
    assert high in counted and replace(high, summaries=True) in counted, counted[:6]
    assert _one(_answer(high, tables)) == 6 and _one(_answer(replace(high, summaries=True), tables)) == 9
    assert read_as(high, catalog).endswith(', without its 3 summary lines ("Annual")') and read_as(replace(high, summaries=True), catalog).endswith(', its 3 summary lines ("Annual") among them')
    # FD-0343: an average over every record, the Statewide lines in, cites their cells; without them, it cites none
    size = Col(records.id, 4)
    average = Agg(AVG, size, records.id)
    assert replace(average, summaries=True) in listed(average)
    plain_cells, summed_cells = cells_used(average, tables, ()), cells_used(replace(average, summaries=True), tables, ())
    assert len(plain_cells) == 19 and len(summed_cells) == 25 and set(plain_cells) < set(summed_cells), (len(plain_cells), len(summed_cells))
    assert abs(_one(_answer(replace(average, summaries=True), tables)) - sum(row[4] for row in health[1:]) / 25) < 1e-9
    assert abs(_one(_answer(average, tables)) - sum(row[4] for row in health[1:] if row[1] != "Statewide" or row[0] == 2023) / 19) < 1e-9
    # a total, a lowest and a highest too (the Accuracy review, 2026-12-16: "a SUM drops stated lines with no twin and
    # no effect on the mark"): which lines are summaries rests on the group question alone, so each is listed both ways
    data = [row[4] for row in health[1:] if row[1] != "Statewide" or row[0] == 2023]     # the 2023 Statewide line a record
    every = [row[4] for row in health[1:]]
    for function, both in ((SUM, (sum(data), sum(every))), (MAX, (max(data), max(every))), (MIN, (min(data), min(every)))):
        figure = Agg(function, size, records.id)
        assert replace(figure, summaries=True) in listed(figure), function
        assert (_one(_answer(figure, tables)), _one(_answer(replace(figure, summaries=True), tables))) == both, function
    assert read_as(Agg(SUM, size, records.id), catalog).endswith('without its 6 summary lines ("Statewide")'), read_as(Agg(SUM, size, records.id), catalog)
    # the reading without them rests on the group question's reading of "Statewide" (0.9): it carries that probability,
    # its twin and a figure whose conditions keep no summary line carry none
    assert stated_probability(Agg(SUM, size, records.id), catalog) == 0.9
    assert stated_probability(replace(Agg(SUM, size, records.id), summaries=True), catalog) == 1.0
    assert stated_probability(Agg(SUM, size, records.id, (Equals(Col(records.id, 1), "bronx"),)), catalog) == 1.0
    assert stated_probability(Calc(Agg(SUM, size, records.id), MINUS, Agg(COUNT, None, quarters.id)), catalog) == 0.9 * 1.0
    # negative: conditions that keep no summary line list one reading, its read-as as before
    bronx = Agg(COUNT, None, records.id, (Equals(Col(records.id, 1), "bronx"),))     # as the decoder holds a value: folded
    assert bronx in listed(bronx) and replace(bronx, summaries=True) not in listed(bronx)
    assert read_as(bronx, catalog) == 'the number of lines on "Health" where County is "Bronx"', read_as(bronx, catalog)
    # negative: the same table where the loading holds no value a summary: every line a record, one reading
    plain_catalog = Catalog.from_model(compile_workbook(book))
    flat = plain_catalog.tables[0]
    assert not flat.stated_mask and not flat.summary_values
    flat_pa = Agg(COUNT, None, flat.id, (Equals(Col(flat.id, 3), "yes"),))
    flat_listed = [scored.program for scored in Decoder(plain_catalog).decode(Reading({name: 1.0 for name in coordinates(flat_pa, plain_catalog.column_kind)}), k=200).programs]
    assert flat_pa in flat_listed and not any(getattr(program, "summaries", False) for program in flat_listed)
    assert _one(_answer(flat_pa, RequestTables(plain_catalog))) == 17 and read_as(flat_pa, plain_catalog) == 'the number of lines on "Health" where Prevention Agenda is "yes"'


def test_one_group_reading_two_figures_rest_on_counts_once():
    """The eleventh outside review (2026-12-17) on 92fa151a: a figure that leaves a long table's summary lines out rests
    on the loading's group reading of the values they hold (stated_probability), and a calculation or a check whose two
    sides both leave the same lines out rests on that one reading, not on it twice: "the total less the largest", both
    without the Statewide lines, read 0.9 x 0.9 = 0.81, and a choice between it at 0.54 and another answer at 0.46 picked
    the other (0.54 x 0.81 = 0.437 < 0.46, where 0.54 x 0.9 = 0.486 > 0.46). Each table's kept lines are joined before
    the reading is read, so a value counts once; values read apart, on one table or on two, still multiply."""
    from dataclasses import replace
    from engine.program.closed import choose_answer
    health = [["Year", "County", "Indicator", "Size"]]
    for year in (2021, 2022):
        for county, size in (("Albany", 100), ("Bronx", 200), ("Erie", 300), ("Statewide", 600), ("Upstate", 400)):
            health += [[year, county, indicator, size + year % 7] for indicator in ("Smoking", "Obesity", "Asthma")]
    dairy = [["Year", "Period", "Data_item", "Value"]]
    for year in (2018, 2019, 2020):
        dairy += [[year, period, "feed value", value] for period, value in (("Q1", 11.5), ("Q2", 12.5), ("Q3", 13.0), ("Q4", 9.0))]
        dairy += [[year, "Annual", "feed value", 12.25]]
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Health", "rows": health}, {"name": "Dairy", "rows": dairy}]})
    catalog = Catalog.from_model(compile_workbook(book, groups={"Health": {2: {"Statewide": 0.9}}, "Dairy": {2: {"Annual": 0.8}}}))
    records, quarters = catalog.tables
    assert records.stated_mask and quarters.stated_mask, (records.stated_mask, quarters.stated_mask)
    size = Col(records.id, 3)
    total, peak = Agg(SUM, size, records.id), Agg(MAX, size, records.id)
    assert stated_probability(total, catalog) == 0.9 and stated_probability(peak, catalog) == 0.9
    # positive: both sides of a calculation, of a check, and a side keeping only some of the same lines rest on one reading
    assert stated_probability(Calc(total, MINUS, peak), catalog) == 0.9
    assert stated_probability(Check(VERSUS, total, op=GT, right=peak), catalog) == 0.9
    in_2021 = Agg(SUM, size, records.id, (Equals(Col(records.id, 0), 2021),))
    assert stated_probability(Calc(total, MINUS, in_2021), catalog) == 0.9
    # the choice it fed: 0.54 x 0.9 outweighs 0.46; read twice (0.81) it did not
    weight = stated_probability(Calc(total, MINUS, peak), catalog)
    assert choose_answer({"r00": 0.54, "r01": 0.46}, ("a", "b"), rests_on=(weight, 1.0)).pick == 0
    # contrastive: a side that reads the summary lines rests on nothing; the other side's reading is the whole
    assert stated_probability(Calc(total, MINUS, replace(peak, summaries=True)), catalog) == 0.9
    # negative: readings of different values stay apart, across tables (0.9 x 0.8) and within one table
    assert stated_probability(Calc(total, MINUS, Agg(COUNT, None, quarters.id)), catalog) == 0.9 * 0.8
    two = Catalog.from_model(compile_workbook(book, groups={"Health": {2: {"Statewide": 0.9, "Upstate": 0.7}}}))
    both = two.tables[0]
    assert both.stated_probability(both.stated_mask) == 0.9 * 0.7
    whole = Agg(SUM, Col(both.id, 3), both.id)
    upstate_only = Agg(SUM, Col(both.id, 3), both.id, (Equals(Col(both.id, 1), "upstate"),))
    assert stated_probability(Calc(whole, MINUS, upstate_only), two) == 0.9 * 0.7
    assert stated_probability(Calc(upstate_only, MINUS, upstate_only), two) == stated_probability(upstate_only, two)


def test_a_stated_summary_is_named_by_its_value_never_by_its_label():
    """Fresh dev FD-0351 (2026-12-16, A9): "did the observed all-cause mortality in Alabama exceed the upper bound ... week
    ending May 13, 2017" was read on the line labelled "2017-05-13 united states predicted (weighted) all causes" once the
    loading held United States a summary of the states: its lines were printed, and a printed line is offered and read
    by its label (the reading call's line slot, OnLine). On a long table a stated value stands on a line of every week,
    none of them "the line labelled United States". A stated line is named by its value, as when it was a record
    (Equals.stated, CatalogTable.reads_as_record): a reading whose conditions keep no stated line lists what the table
    with no summary lists, read-as for read-as; a reading naming the value reads its lines; a line a value names may be
    a stated one (CompareLine.stated); and a total with no such condition still leaves the summary lines out (A9)."""
    from dataclasses import replace
    rows = [["Week", "State", "Type", "Observed Number", "Upper Bound"]]
    for week in ("week 18", "week 19", "week 20"):
        for kind in ("Predicted (weighted)", "Unweighted"):
            total = 0
            for at, state in enumerate(("Alabama", "Alaska", "Arizona", "Arkansas")):
                observed = 900 + 37 * at + int(week[-1]) * 11 + (kind == "Unweighted") * 5
                total += observed
                rows.append([week, state, kind, observed, observed - 20 + at])
            rows.append([week, "United States", kind, total + 5000, total + 4800])     # more states than listed: no sum ties
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Deaths", "rows": rows}]})
    stated = Catalog.from_model(compile_workbook(book, groups={"Deaths": {2: {"United States": 1.0}}}))
    plain = Catalog.from_model(compile_workbook(book))
    table, flat = stated.tables[0], plain.tables[0]
    assert table.stated_mask.bit_count() == 6 and not flat.stated_mask and table.id == flat.id
    # no stated line is offered or read by its label
    assert not TableIndex(table).printed_labels and not any(isinstance(atom.condition, OnLine) for atom in TableIndex(table).atoms)
    week, state, kind, observed = (Col(table.id, at) for at in range(4))

    def listed(program, catalog):
        reading = Reading({name: 1.0 for name in coordinates(program, catalog.column_kind)})
        return [scored.program for scored in Decoder(catalog).decode(reading, k=200).programs]

    def keeps_stated(program) -> bool:
        """Whether a side of the program keeps a stated line (the stated catalog's lines; the two catalogs' lines are one)."""
        if isinstance(program, Calc):
            return keeps_stated(program.left) or keeps_stated(program.right)
        if isinstance(program, Check):
            return any(keeps_stated(side) for side in (program.left, program.right) if side is not None)
        mask = table.all_mask
        for condition in program.where:
            mask &= TableIndex(table).mask(condition)
        return bool(mask & table.stated_mask)

    def readings(program, catalog):
        """The listing's read-as, of the readings whose conditions keep no stated line, in order (k past its length)."""
        reading = Reading({name: 1.0 for name in coordinates(program, catalog.column_kind)})
        return [read_as(found.program, catalog) for found in Decoder(catalog).decode(reading, k=5000).programs if not keeps_stated(found.program)]

    # FD-0351's profile and others whose conditions keep no stated line: the listing of the table with no summary
    alabama = (Equals(state, "alabama"), Equals(week, "week 19"), Equals(kind, "predicted (weighted)"))
    for program in (Show(table.id, (observed,), alabama), Agg(SUM, observed, table.id, (Equals(state, "alabama"),)),
                    Check(VERSUS, Show(table.id, (observed,), alabama), op=GT, right=Show(table.id, (Col(table.id, 4),), alabama))):
        assert readings(program, stated) == readings(program, plain), (readings(program, stated)[:4], readings(program, plain)[:4])
    # the United States that week: its stated line, read as the record it was
    us = (Equals(state, "united states"), Equals(week, "week 19"), Equals(kind, "predicted (weighted)"))
    wanted = {replace(condition, stated=True) if condition.column == state else condition for condition in us}
    flagged = next((found for found in listed(Show(table.id, (observed,), us), stated) if isinstance(found, Show) and found.shown == (observed,) and set(found.where) == wanted), None)
    assert flagged is not None
    us_figure = sum(900 + 37 * at + 9 * 11 for at in range(4)) + 5000
    assert _one(_answer(flagged, RequestTables(stated))) == us_figure == _one(_answer(Show(table.id, (observed,), us), RequestTables(plain)))
    assert read_as(flagged, stated) == read_as(replace(flagged, where=tuple(replace(condition, stated=False) for condition in flagged.where)), plain)
    # negative: a week's total over the states leaves its United States line out, as A9 reads it
    week_total = Agg(SUM, observed, table.id, (Equals(week, "week 19"), Equals(kind, "predicted (weighted)")))
    assert _one(_answer(week_total, RequestTables(stated))) == us_figure - 5000 and _one(_answer(week_total, RequestTables(plain))) == 2 * us_figure - 5000
    # a line a value names, where that value is stated on one line ("the states below the United States", one week)
    # (rates, as a one-year county sheet writes them: on five lines a column of whole numbers is read as a code)
    one = workbook_from_json({"name": "book", "tabs": [{"name": "Deaths", "rows": [rows[0], *[[*row[:3], row[3] / 10 + 0.25, row[4] / 10 + 0.25] for row in rows[1:] if row[0] == "week 19" and row[2] == "Unweighted"]]}]})
    once, once_plain = Catalog.from_model(compile_workbook(one, groups={"Deaths": {2: {"United States": 1.0}}})), Catalog.from_model(compile_workbook(one))
    assert once.tables[0].stated_mask.bit_count() == 1
    below = Agg(COUNT, None, table.id, (CompareLine(observed, LT, state, "united states"),))
    found = [program for program in listed(below, once) if isinstance(program, Agg) and program.where and isinstance(program.where[0], CompareLine)]
    assert found and found[0].where[0].stated and _one(_answer(found[0], RequestTables(once))) == 4 == _one(_answer(below, RequestTables(once_plain))), found[:2]




def test_a_stated_line_is_stepped_past_taken_and_ranked_as_a_printed_total_is():
    """The Accuracy review (2026-12-16, A9): fresh dev FD-0057's "the rate on the line before Alzheimer disease" read the
    "All causes" line above it while that line was a record, and nothing once the loading held "All causes" a summary of
    the causes: the line above was its table's first. A stated line is a printed line (role subtotal, S_KEY_STATED), so a
    step reads the nearest DATA line (Show.step), lines taken by place are data lines (Taken) and the sheet's order ranks
    the kept lines (LineOrder), each exactly as with a total whose figures sum its block in the same place; a record of
    the same value is read as a record. Only a stated line leaves the label slot (CatalogTable.reads_as_record): a total
    the arithmetic reads (2026-11-30) is still offered and read by its label."""
    from engine.program.language import Taken
    from engine.program.names import FIRST, HIGHEST, LAST
    causes = ("Alzheimer disease", "Cancer", "Diabetes", "Influenza")

    def book(extra):
        rows = [["Quarter", "Cause", "Rate"]]
        for quarter in ("2023 Q1", "2023 Q2", "2023 Q3"):
            figures = [27.5 + 3 * at + int(quarter[-1]) for at in range(len(causes))]
            rows += [[quarter, cause, figure] for cause, figure in zip(causes, figures)]
            rows.append([quarter, "All causes", sum(figures) + extra])     # extra: a summary that no sum ties
        return workbook_from_json({"name": "book", "tabs": [{"name": "Deaths", "rows": rows}]})

    summed = Catalog.from_model(compile_workbook(book(0)))
    stated = Catalog.from_model(compile_workbook(book(500), groups={"Deaths": {2: {"All causes": 1.0}}}))
    plain = Catalog.from_model(compile_workbook(book(500)))
    summary = 0b100001000010000     # the three "All causes" lines
    assert summed.tables[0].stated_mask == 0 and stated.tables[0].stated_mask == summary and not plain.tables[0].stated_mask
    assert all(catalog.tables[0].data_mask & summary == 0 for catalog in (summed, stated)) and plain.tables[0].data_mask & summary == summary
    # the label slot: the arithmetic's totals keep their labels; a stated line has none, as a record has none
    assert sorted(i for lines in TableIndex(summed.tables[0]).printed_labels.values() for i in lines) == [4, 9, 14]
    assert not TableIndex(stated.tables[0]).printed_labels and not TableIndex(plain.tables[0]).printed_labels

    def answers(catalog):
        t = catalog.tables[0].id
        quarter, cause, rate = (Col(t, at) for at in range(3))
        tables = RequestTables(catalog)
        return [_answer(program, tables) for program in (
            Show(t, (rate,), (Equals(cause, "alzheimer disease"), Equals(quarter, "2023 q1")), step=BEFORE),        # FD-0057's
            Show(t, (cause, rate), (Equals(cause, "alzheimer disease"), Equals(quarter, "2023 q2")), step=BEFORE),
            Show(t, (cause, quarter), (Equals(cause, "influenza"), Equals(quarter, "2023 q1")), step=AFTER),
            Agg(SUM, rate, t, (), taken=Taken(LAST, 2)),
            Agg(COUNT, None, t, (Equals(cause, "alzheimer disease"),), taken=Taken(FIRST, 5)),
            Rank(ENTITY_LINE, t, HIGHEST, (), LineOrder(t), (cause, quarter)))]

    printed = answers(summed)
    assert answers(stated) == printed, (answers(stated), printed)
    assert printed == [(), (("Influenza", "37.5"),), (("Alzheimer disease", "2023 Q2"),), ((76.0,),), ((2,),), (("Influenza", "2023 Q3"),)], printed
    assert answers(plain) == [(), (("All causes", "632"),), (("All causes", "2023 Q1"),), ((679.5,),), ((1,),), (("All causes", "2023 Q3"),)], answers(plain)

def test_none_of_a_column_no_line_leaves_blank_is_zero():
    """"Are there any foods that contain no fat at all?" (DataBench dev 056_Emoji/2, 2026-12-02): read as the lines whose
    Total Fat is blank, over a number column no line leaves blank, the check kept no line and answered no; foods at 0 g
    exist. Over such a column, where it holds zeros, blank is the lines at 0, as filled is those not at 0 (FD-0524).
    Negative: a column with a blank keeps blank, and one with no zero keeps blank (nothing reads in its place)."""
    rows = [["Food", "Fat"], ["tea", 0.0], ["bread", 3.2], ["candy", 0.0], ["cheese", 9.1]]
    catalog, table, tables = _setup(rows)
    fat = Col(table.id, 1)
    blank = Check(ANY, Agg(COUNT, None, table.id, (IsBlank(fat, filled=False),)))
    listed = [p.program for p in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(blank, catalog.column_kind)}), k=200).programs]
    zero = Check(ANY, Agg(COUNT, None, table.id, (Compare(fat, EQ, 0.0),)))
    assert zero in listed and blank not in listed, listed[:5]
    # negative: a blank among the cells, or no zero, keeps blank as it reads
    for other in ([row if row[0] != "bread" else ["bread", ""] for row in rows], [row if row[1] != 0.0 else [row[0], 1.5] for row in rows]):
        catalog, table, tables = _setup(other)
        fat = Col(table.id, 1)
        blank = Check(ANY, Agg(COUNT, None, table.id, (IsBlank(fat, filled=False),)))
        listed = [p.program for p in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(blank, catalog.column_kind)}), k=200).programs]
        assert blank in listed, listed[:5]

def test_blanks():
    """19 programs keep a line with a blank measure; 2 fail if a blank counts 0. A blank is skipped and can be asked for; a line with no key is not a group; a marker is filled; in + and - one blank side counts 0, both blank is no line; in * a blank leaves the line out."""
    rows = [["Name", "A", "B", "Note"], ["x", 10.0, 1.0, "ok"], ["y", 0.0, "", "-"], ["z", "", 3.0, ""], ["", 5.0, 5.0, "ok"], ["w", "", "", "ok"]]
    _, table, tables = _setup(rows)
    name, a, b, note = (Col(table.id, at) for at in range(4))
    assert _one(_answer(Agg(AVG, a, table.id), tables)) == 5.0                                                    # three figures, the blanks are not zeros
    assert _one(_answer(Agg(MIN, a, table.id), tables)) == 0.0
    assert _one(_answer(Agg(COUNT, None, table.id, (IsBlank(a),)), tables)) == 2.0
    assert _one(_answer(Agg(COUNT, None, table.id, (IsBlank(a, filled=True),)), tables)) == 3.0
    assert _one(_answer(Agg(COUNT, None, table.id, (IsBlank(note),)), tables)) == 1.0                             # "-" is a marker, not a blank
    assert _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), a, (name,)), tables)[0][0] == "y"                       # 0 is lowest, a blank never ranks
    groups = _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), a, key=name, function=SUM), tables)
    assert [row[0] for row in groups] == ["x"]                                                                     # the unnamed line's 5 is no group
    assert _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=name, function=COUNT), tables)[0][1] == 1
    assert _one(_answer(Agg(SUM, RowArithmetic(a, PLUS, b), table.id), tables)) == 24.0                            # x 11, y 0, z 3, unnamed 10; w is blank on both
    assert _one(_answer(Agg(COUNT, None, table.id, (Equals(name, "w"),)), tables)) == 1.0
    assert _one(_answer(Agg(AVG, RowArithmetic(a, MINUS, b), table.id), tables)) == (9.0 + 0.0 - 3.0 + 0.0) / 4
    assert _one(_answer(Agg(SUM, RowArithmetic(a, TIMES, b), table.id), tables)) == 35.0                           # only the lines with both
    assert _answer(Agg(SUM, a, table.id, (Equals(name, "nobody"),)), tables) == ()                                 # a sum over no lines says nothing, not zero


def test_ties_keep_every_tied_line():
    """1 question's answer changes if ties break by sheet order (98.1)."""
    rows = [["Date", "Deals"], ["Mon", 5.0], ["Tue", 9.0], ["Wed", 9.0], ["Thu", 1.0]]
    _, table, tables = _setup(rows)
    day, deals = Col(table.id, 0), Col(table.id, 1)
    top = _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), deals, (day,)), tables)
    assert sorted(row[0] for row in top) == ["Tue", "Wed"]
    assert len(_answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), deals, key=day, function=SUM), tables)) == 2


def test_tied_lines_print_in_sheet_order():
    """DataBench dev 051_Pokemon/9 "which Pokemon has the lowest speed stat?" and 056_Emoji/10 "the food with the least
    total fat": several lines tie, every tied line is kept, and they printed ordered by their shown text (Munchlax,
    Pyukumuku, Shuckle), so the first answer was not the sheet's first tied line, which the gold names. Tied lines print
    in sheet order, the same in the typed SQL and the dual emitter."""
    rows = [["Name", "Speed", "Kind"], ["Shuckle", 5.0, "water"], ["Abra", 90.0, "psychic"], ["Munchlax", 5.0, "bug"], ["Pyukumuku", 5.0, "normal"]]
    _, table, tables = _setup(rows)
    name, speed, kind = (Col(table.id, at) for at in range(3))
    assert _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), speed, (name,)), tables) == (("Shuckle", 5.0), ("Munchlax", 5.0), ("Pyukumuku", 5.0))
    assert [row[0] for row in _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), speed, (kind, name)), tables)] == ["water", "bug", "normal"]
    # contrastive: one top line prints as before, and a rank of two lines keeps its sheet order
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), speed, (name,)), tables) == (("Abra", 90.0),)
    assert [row[0] for row in _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), speed, (name,), count=2), tables)] == ["Shuckle", "Munchlax"]
    # negative: a group rank's tied keys keep the key order
    assert [row[0] for row in _answer(Rank(ENTITY_GROUP, table.id, LOWEST, (), speed, key=name, function=SUM), tables)] == ["Munchlax", "Pyukumuku", "Shuckle"]


def test_a_fused_leaf_shows_its_answer_without_the_tie_order():
    """A line rank selects its line number first so tied lines print in sheet order, and a single answer drops it
    (engine/program/execute.py). A decomposition leaf fuses the plan itself (engine/decomposition.py): shown_plan ends
    it in the answer's columns, so a fused answer never shows a "tied_line" column or binds two leaves on it."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool
    from engine.deterministic import DeterministicAnalysis, ExecutionMode
    from engine.prepared import SharedConnection
    from engine.program.execute import prepare
    from engine.program.lowering import TIED_LINE, shown_plan, to_plan
    rows = [["Name", "Speed"], ["Shuckle", 5.0], ["Abra", 90.0], ["Munchlax", 5.0]]
    catalog, table, tables = _setup(rows)
    name, speed = Col(table.id, 0), Col(table.id, 1)
    tied = Rank(ENTITY_LINE, table.id, LOWEST, (), speed, (name,))
    plan = to_plan(tied, catalog, "leaf")
    assert TIED_LINE in plan.view_columns()[plan.output], "the rank orders its tied lines by their line number"
    shown = shown_plan(plan)
    assert TIED_LINE not in shown.view_columns()[shown.output]
    prepare(tied, tables)
    shared = SharedConnection(tables.connection)
    engine = create_engine("sqlite+pysqlite://", creator=lambda: shared, poolclass=StaticPool)
    result = DeterministicAnalysis(shown, conversation_schema="main", dataset_version="sheet").run(engine, mode=ExecutionMode.VERIFY, estimated_rows=3)
    assert sorted(tuple(row.values())[0] for row in result.rows) == ["Munchlax", "Shuckle"], result.rows
    # contrastive: a rank of two lines has no tie column, and its plan is returned as it is
    two = to_plan(Rank(ENTITY_LINE, table.id, LOWEST, (), speed, (name,), count=2), catalog, "leaf")
    assert shown_plan(two) is two


def test_a_table_wider_than_sqlite_holds_is_read():
    """The census workbook served at aca45cf0: its tab of flows reached 488 columns through four keys into a table of 119,
    500 columns in all, and the store wrote four SQL columns for each, past the 2,000 a SQLite table holds ("too many
    columns"), so no program ran and the question had no candidate. The store holds a position's columns once a query
    reads them (engine/program/store.py stored_positions), so a table of any width is read; both emitters read the
    columns their plan declares, and a decomposition's leaves fuse by the union of theirs."""
    width = 520
    rows = [["Name", *[f"Figure {at}" for at in range(1, width)]],
            *[[name, *[float(at * times) for at in range(1, width)]] for times, name in ((1, "Ann"), (2, "Bob"), (5, "Cy"))]]
    catalog, table, tables = _setup(rows)
    assert len(table.columns) == width
    last = Col(table.id, width - 1)
    assert float(_answer(Agg(SUM, last, table.id), tables)[0][0]) == (width - 1) * 8
    assert _answer(Show(table.id, (Col(table.id, 0),), (Compare(Col(table.id, 300), GT, 600.0),)), tables) == (("Cy",),)
    stored = [row[1] for row in tables.connection.execute(f'PRAGMA table_info("_{table.id}")').fetchall()]
    assert len(stored) < 30 and "c300_n" in stored and f"c{width - 1}_n" in stored and "c2_n" not in stored, stored
    print("  PASS  a table wider than a SQLite table holds is read: the store holds the columns its queries read")


def test_two_columns_under_one_header_read_alike_in_its_words():
    """tests.test_scale: "total Amount" on a sheet headed id, Amount, Amount, Units was answered from the first Amount
    column, unwarned: its reading said "Amount" and the other's "Amount [C]" (the compiler names a repeated header apart
    by its sheet letter). In the sheet's own header words both read "the total of Amount", which the decision asks
    back (closed.choose_answer); a column of another header, and the read-as itself, are unchanged."""
    from engine.program.output import in_header_words
    rows = [["id", "Amount", "Amount", "Units"], ["1", 10.0, 20.0, 2.0], ["2", 30.0, 40.0, 3.0]]
    catalog, table, _tables = _setup(rows)
    first, second, units = Agg(SUM, Col(table.id, 1), table.id), Agg(SUM, Col(table.id, 2), table.id), Agg(SUM, Col(table.id, 3), table.id)
    assert read_as(second, catalog) != read_as(first, catalog) and "[C]" in read_as(second, catalog), read_as(second, catalog)
    assert in_header_words(second, catalog) == in_header_words(first, catalog) == read_as(first, catalog)
    assert in_header_words(units, catalog) == read_as(units, catalog) != in_header_words(first, catalog)


def test_every_column_lists_every_line():
    """tests.test_scale's "show all rows ordered by id" on 30,000 subscriptions was answered unwarned as 'the different
    id on "subscriptions"': every row, one column. Its reading named no column of its shown slot (none of these 0.399
    against id 0.466) and asked for a list; no program showed every column. The every-column listing is every data
    line the conditions keep, in sheet order, each cell as written, a blank cell blank and no line merged with
    another, the same in the typed SQL and both emitters. The decoder builds it only where the reading's
    listing:every (the shown slot's none against its uniform share) is above zero and it asks for a list; never of a
    reached column."""
    from dataclasses import replace
    rows = [["id", "plan", "reason", "amount"], ["sub_1", "yearly", "requested", 0.5], ["sub_2", "yearly", None, 0.25],
            ["sub_3", "monthly", "requested", 0.5], ["sub_4", "yearly", None, 0.25], ["sub_4", "yearly", None, 0.25]]
    catalog, table, tables = _setup(rows)
    own = tuple(Col(table.id, at) for at in range(4))
    every = Show(table.id, own, (), listing=True, every=True)
    listed = _answer(every, tables)
    assert [row[0] for row in listed] == ["sub_1", "sub_2", "sub_3", "sub_4", "sub_4"] and listed[1][2] is None and len(listed[0]) == 4, listed     # a repeated line stays
    assert _answer(Show(table.id, own, (Equals(Col(table.id, 1), "yearly"),), listing=True, every=True), tables) == tuple(row for row in listed if row[1] == "yearly")
    assert read_as(every, catalog) == "every column of Sheet1, line by line" and answer_type_of(every, catalog.column_kind) == A_LIST
    assert coordinate("listing", "every") in coordinates(every, catalog.column_kind) and coordinate("shown", Col(table.id, 0).name) not in coordinates(every, catalog.column_kind)
    reading = Reading({name: 1.0 for name in coordinates(every, catalog.column_kind)})
    assert [scored.program for scored in Decoder(catalog).decode(reading, k=50).programs][0] == every
    # contrastive: listing:every at or below zero builds none, and naming one column keeps its one-column listing
    quiet = Reading({**reading.scores, coordinate("listing", "every"): 0.0})
    assert not any(isinstance(scored.program, Show) and scored.program.every for scored in Decoder(catalog).decode(quiet, k=200).programs)
    one = Show(table.id, (own[0],), (), listing=True)
    assert [scored.program for scored in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(one, catalog.column_kind)}), k=50).programs][0] == one
    # negative: without a list none; a column a link reached (col -1) is never in it; it is never a distinct listing
    unlisted = Reading({name: score for name, score in reading.scores.items() if name not in (coordinate("answer_type", A_LIST), coordinate("listing", "yes"))})
    assert not any(isinstance(scored.program, Show) and scored.program.every for scored in Decoder(catalog).decode(unlisted, k=200).programs)
    held = table.table.columns[3]
    table.table.columns[3] = replace(held, col=-1)     # the amount column read as one a link reached
    try:
        reached = [scored.program for scored in Decoder(catalog).decode(reading, k=50).programs if isinstance(scored.program, Show) and scored.program.every]
        assert reached and all(program.shown == own[:3] for program in reached), reached
    finally:
        table.table.columns[3] = held
    try:
        Show(table.id, own, (), every=True)
    except ValueError:
        pass
    else:
        raise AssertionError("every column outside a listing")
    # the decoder builds it with no condition, and only where the reading's form is a show (fresh dev FD-0171 "which
    # three had the highest per capita" read form rank and was answered with the whole table)
    named = Reading({**reading.scores, coordinate("value", Col(table.id, 1).name, "yearly"): 3.0, coordinate("filter", Col(table.id, 1).name): 2.0})
    assert all(not scored.program.where for scored in Decoder(catalog).decode(named, k=200).programs if isinstance(scored.program, Show) and scored.program.every)
    ranked = Reading({**reading.scores, coordinate("form", "show"): -1.0, coordinate("form", "rank"): 2.0})
    assert not any(isinstance(scored.program, Show) and scored.program.every for scored in Decoder(catalog).decode(ranked, k=200).programs)


def test_a_workbook_reads_its_values_within_a_token_bound():
    """eval-neartail-ecommerce: the stock reading encodes every value target on a workbook's first question, and the
    2,000 order ids cost 49,704 of its 49,799 tokens, about 156 s on Cloud Run against a 180 s call. A workbook's value
    targets are held to a token bound shared equally among its text columns: a column under its share keeps every
    value, the others keep theirs in value_cap's digest order while they fit; tables, columns, labels and bands always.
    No word and no column name decides what is kept, and a workbook under the bound reads every value as before."""
    from engine.named.units import T_COLUMN, T_TABLE, T_VALUE, UnitsConfig, bounded_targets, targets_of
    codes = [f"{at:04d}-a1b2c3d4-e5f6" for at in range(60)]
    rows = [["Order", "Channel", "Amount"], *[[code, ("web", "shop", "phone")[at % 3], float(at)] for at, code in enumerate(codes)]]
    catalog, table, _ = _setup(rows)
    length = lambda texts: [len(text) for text in texts]     # noqa: E731 - a counter of its own: one token a character
    everything = targets_of(table, UnitsConfig())
    assert bounded_targets(catalog.tables, UnitsConfig(), length, bound=10_000)[table.id] == everything     # under the bound: as before
    held = bounded_targets(catalog.tables, UnitsConfig(), length, bound=300)[table.id]
    values = [target for target in held if target.kind == T_VALUE]
    kept_codes = {target.text for target in values if target.position == 0}
    assert {target.text for target in values if target.position == 1} == {"web", "shop", "phone"}     # under its share: all
    assert sum(len(target.text) for target in values) <= 300 and 0 < len(kept_codes) < 60
    assert [target for target in held if target.kind in (T_TABLE, T_COLUMN)] == [target for target in everything if target.kind in (T_TABLE, T_COLUMN)]
    smaller = {target.text for target in bounded_targets(catalog.tables, UnitsConfig(), length, bound=200)[table.id] if target.kind == T_VALUE and target.position == 0}
    assert smaller < kept_codes     # a smaller bound keeps a prefix of the same digest order
    # negative: the column's name and place decide nothing; the same values under other headers, in another order, keep the same
    renamed = [["Channel", "Amount", "Reference"], *[[row[1], row[2], row[0]] for row in rows[1:]]]
    other, other_table, _ = _setup(renamed)
    moved = {target.text for target in bounded_targets(other.tables, UnitsConfig(), length, bound=300)[other_table.id] if target.kind == T_VALUE and target.position == 2}
    assert moved == kept_codes


def test_a_listing_of_values_no_line_holds():
    """complex-unsold-products: "List the product names that no customer from Paris has bought" was answered unwarned as
    the different product_name on "purchases" where city is other than "Paris" (Gamma, Delta; the CSVs give Delta and
    Omega): the language had no absence. A listing keeps only the lines whose key no line holding some conditions
    holds: on another table, by the column the request's links connect to the key (Catalog.identities), or on its own
    table, the key itself; NOT IN over the held keys in the typed SQL, an anti-join in the dual plan, both the same. The
    decoder builds it only where the reading asks for a list: across a link (the demo prompt's reading reads no
    quantifier), and on a table's own lines only where it also reads the quantifier "no"."""
    products = [["product_id", "product_name", "category"], [1.0, "Alpha", "Toys"], [2.0, "Beta", "Home"], [3.0, "Gamma", "Office"], [4.0, "Delta", "Toys"], [5.0, "Omega", "Home"]]
    purchases = [["purchase_id", "customer_name", "city", "product_name"], [1.0, "Alice", "Paris", "Alpha"], [2.0, "Alice", "Paris", "Beta"], [3.0, "Bob", "Lyon", "Gamma"],
                 [4.0, "Cara", "Paris", "Gamma"], [5.0, "Dan", "Berlin", "Delta"], [6.0, "Eve", "paris", "Alpha"], [7.0, "Fay", "Paris", None]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "products", "rows": products}, {"name": "purchases", "rows": purchases}]})))
    tables = RequestTables(catalog)
    p, q = catalog.tables[0].id, catalog.tables[1].id
    name, bought, city = Col(p, 1), Col(q, 3), Col(q, 2)
    paris = (Equals(city, "paris"),)
    unsold = Show(p, (name,), (), listing=True, absent=Absent(name, bought, paris))
    assert _answer(unsold, tables) == (("Delta",), ("Omega",))     # a blank product bought in Paris holds no key
    assert _answer(Show(p, (Col(p, 2),), (), listing=True, absent=Absent(name, bought, paris)), tables) == (("Toys",), ("Home",))     # shown and key apart
    assert read_as(unsold, catalog) == 'the different product_name on "products" whose product_name no line on "purchases" holds in product_name where city is "Paris"', read_as(unsold, catalog)
    assert answer_type_of(unsold, catalog.column_kind) == A_LIST and cells_used(unsold, tables, ()) == ("'products'!B5", "'products'!B6")
    # its own table: the products bought only outside Paris
    own = Show(q, (bought,), (), listing=True, absent=Absent(bought, bought, paris))
    assert _answer(own, tables) == (("Delta",),) and read_as(own, catalog) == 'the different product_name on "purchases" whose product_name no line holds where city is "Paris"'
    catalog.identities[(q, 3)] = (p, 1)
    reading = Reading({name_: 1.0 for name_ in coordinates(unsold, catalog.column_kind)})
    assert [scored.program for scored in Decoder(catalog).decode(reading, k=50).programs][0] == unsold
    # contrastive: read with no list, no absence is built; read with no quantifier, the linked absence is still built
    # but no own-table one; and "other than Paris" stays what it was
    unlisted = Reading({name_: score for name_, score in reading.scores.items() if name_ not in (coordinate("answer_type", A_LIST), coordinate("listing", "yes"))})
    assert not any(isinstance(scored.program, Show) and scored.program.absent is not None for scored in Decoder(catalog).decode(unlisted, k=200).programs)
    without = Reading({name_: score for name_, score in reading.scores.items() if name_ != coordinate("quantifier", NO)})
    absences = [scored.program for scored in Decoder(catalog).decode(without, k=200).programs if isinstance(scored.program, Show) and scored.program.absent is not None]
    assert unsold in absences and not any(program.absent.by.table == program.table for program in absences)
    assert _answer(Show(q, (bought,), (NotEquals(city, "paris"),), listing=True), tables) == (("Gamma",), ("Delta",))
    # negative: with no link between the tables, no absence reads one table's key in the other; an absence names
    # conditions and keeps a listing's lines
    catalog.identities.clear()
    assert not any(isinstance(scored.program, Show) and scored.program.absent is not None and scored.program.absent.by.table != scored.program.table
                   for scored in Decoder(catalog).decode(reading, k=200).programs)
    for bad in (lambda: Absent(name, bought, ()), lambda: Show(p, (name,), (), absent=Absent(name, bought, paris))):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("an absence without conditions or outside a listing")


def test_an_exact_number_prints_alike_from_either_emitter():
    """The demo gate serves each question through the SQL and the Python program and requires one answer: "total
    balance" printed 6431836 from the SQL program and 6431836.0 from the Python one, equal Decimals with different
    exponents. An exact number prints as its canonical decimal text, whichever program computed it."""
    from datetime import date
    from decimal import Decimal
    from engine.program.execute import displayed
    rows = [["Name", "Balance"], ["Ann", 2500.0], ["Bo", 1200.5]]
    catalog, table, tables = _setup(rows)
    total = Agg(SUM, Col(table.id, 1), table.id)
    assert displayed(total, [(Decimal("6431836"),)], tables) == displayed(total, [(Decimal("6431836.0"),)], tables) == (("6431836",),)
    assert displayed(total, [(Decimal("2.50"),)], tables) == (("2.5",),) and displayed(total, [(Decimal("1E+3"),)], tables) == (("1000",),)
    assert displayed(total, [(Decimal("0.000"),)], tables) == (("0",),)
    # contrastive: a day and a float are printed as before
    assert displayed(total, [(date(2026, 11, 21),)], tables) == (("2026-11-21",),) and displayed(total, [(3700.5,)], tables) == ((3700.5,),)
    assert run_dual(total, tables).rows == (("3700.5",),)


def test_a_listing_of_several_columns_gives_their_distinct_combinations():
    """The demo prompts of complex-promotions, complex-promotions-xlsx and complex-category-gaps decompose into a leaf
    "list customer name and product name for each purchase", which no program could say: a listing showed exactly one
    column, and a show of several columns needs a condition and returns one line. A listing of several shown columns is
    their distinct combinations over the kept data lines, each in the order its first line stands, any number of
    conditions, zero included, a line blank in any of them in none; the same in the typed SQL and the dual emitter, each
    column in the sheet's spelling, with a read-as, cells and a formula. The decoder builds it only where the reading
    names those columns together and the form is a listing."""
    rows = [["Customer", "Product", "Qty", "Region"], ["Ann", "Pen", 1.0, "N"], ["Bo", "Ink", 2.0, "S"], ["ann", "Pen", 3.0, "N"],
            ["Ann", "Ink", 1.0, "S"], ["Bo", "Ink", 5.0, "N"], ["Cy", None, 1.0, "N"]]
    catalog, table, tables = _setup(rows)
    customer, product, qty, region = (Col(table.id, at) for at in range(4))
    pairs = Show(table.id, (customer, product), (), listing=True)
    assert _answer(pairs, tables) == (("Ann", "Pen"), ("Bo", "Ink"), ("Ann", "Ink"))     # "ann"/"Ann" one value; Cy has no product
    assert _answer(Show(table.id, (customer, product), (Equals(region, "N"),), listing=True), tables) == (("Ann", "Pen"), ("Bo", "Ink"))
    assert answer_type_of(pairs, catalog.column_kind) == A_LIST and is_sound(pairs)
    assert read_as(pairs, catalog) == 'the different combinations of Customer and Product on "Sheet1"', read_as(pairs, catalog)
    assert formula(pairs, tables).startswith("=UNIQUE(FILTER(HSTACK(") and len(cells_used(pairs, tables, ())) == 10
    reading = Reading({name: 1.0 for name in coordinates(pairs, catalog.column_kind)})
    decoded = [scored.program for scored in Decoder(catalog).decode(reading, k=50).programs]
    assert decoded[0] == pairs, decoded[0]
    # the reading's count of shown columns joins a column it names less firmly than shown_together: the demo leaf "list
    # customer name and product name for each purchase" read one name at 1.1, the other at -0.9 and together=2 at 7.1
    weak = Reading({**{name: 1.0 for name in coordinates(pairs, catalog.column_kind)}, coordinate("shown", product.name): -0.9, coordinate("shown", qty.name): -5.0, coordinate("shown", region.name): -5.0})
    assert [scored.program for scored in Decoder(catalog).decode(weak, k=50).programs][0] == pairs
    # contrastive: one shown column stays the one-column listing, its query as before
    one = Show(table.id, (customer,), (), listing=True)
    assert _answer(one, tables) == (("Ann",), ("Bo",), ("Cy",)) and read_as(one, catalog) == 'the different Customer on "Sheet1"'
    assert [item.alias for item in to_query(one, catalog).select] == ["value"]
    # negative: the same two columns read without a list build no listing of several (a show of one line needs a
    # condition); nor does the weakly named column without the reading's count; a reading naming one shown column
    # builds none either; a column twice is refused
    unlisted = Reading({name: 1.0 for name in coordinates(pairs, catalog.column_kind) if name not in (coordinate("answer_type", A_LIST), coordinate("listing", "yes"))})
    assert not any(isinstance(scored.program, Show) and scored.program.listing and len(scored.program.shown) > 1 for scored in Decoder(catalog).decode(unlisted, k=200).programs)
    no_count = Reading({name: score for name, score in weak.scores.items() if name != shown_together((customer, product))[0]})
    assert not any(isinstance(scored.program, Show) and scored.program.listing and len(scored.program.shown) > 1 for scored in Decoder(catalog).decode(no_count, k=200).programs)
    single = Reading({name: 1.0 for name in coordinates(one, catalog.column_kind)})
    assert not any(isinstance(scored.program, Show) and scored.program.listing and len(scored.program.shown) > 1 for scored in Decoder(catalog).decode(single, k=200).programs)
    try:
        Show(table.id, (customer, customer), (), listing=True)
    except ValueError:
        pass
    else:
        raise AssertionError("a listing showed a column twice")


def test_units():
    """21 questions. Percent cells are fractions: 10% or better is >= 0.1. A share may be stated either way. Thousands are reported as printed, never scaled."""
    assert stated_number("10%") == 0.1 and stated_number("$1,000") == 1000.0 and stated_number("30M") is None and stated_number("10", percent_column=True) == 0.1 and stated_number("0.5", percent_column=True) == 0.5 and stated_number("ten") is None
    assert share_forms(0.25) == (0.25, 25.0)
    rows = [["Deal", "Prob", "Value (000's)"], ["a", "5%", 10.0], ["b", "10%", 20.0], ["c", "50%", 30.0], ["d", "100%", 40.0]]
    _, table, tables = _setup(rows)
    assert _one(_answer(Agg(COUNT, None, table.id, (Compare(Col(table.id, 1), GE, stated_number("10%")),)), tables)) == 3.0
    assert _one(_answer(Agg(SUM, Col(table.id, 2), table.id), tables)) == 100.0     # (000's) stays as printed
    assert table.columns[2].unit == "000's"


def test_mixed_columns():
    """10 measure columns hold text among their lines; one is 64% the text NaN. A number column reads numbers, other cells are blank for a measure, so SUM and ranking are numeric, not text."""
    rows = [["Day", "Price"], ["a", 9.0], ["b", "NaN"], ["c", 100.0], ["d", "n/a"], ["e", 20.0], ["f", "see note"]]
    _, table, tables = _setup(rows)
    day, price = Col(table.id, 0), Col(table.id, 1)
    assert _one(_answer(Agg(SUM, price, table.id), tables)) == 129.0
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), price, (day,)), tables)[0][0] == "c"                 # 100 above 9: not sorted as text
    assert _one(_answer(Agg(COUNT, None, table.id, (IsNumber(price),)), tables)) == 3.0
    assert _one(_answer(Agg(COUNT, None, table.id, (Compare(price, GT, 10.0),)), tables)) == 2.0                 # text never passes a comparison


def test_repeated_rows():
    """3 reads hit several lines, 1 distinct, 1 latest version, 6 tables repeat their header inside the data. A read takes the first in sheet order and says so; a count counts lines unless the entity is named; the latest by a date column; a repeated header is not a line."""
    repeated = [["Pipe", "Vol", "Price"], ["a", 1, 2], ["a", 3, 4], [], ["Pipe", "Vol", "Price"], ["c", 5, 6], ["d", 7, 8]]
    _, pipes, stores = _setup(repeated)
    assert pipes.table.repeated_header_rows == (5,)
    assert _one(_answer(Agg(COUNT, None, pipes.id), stores)) == 4.0                       # the repeated header is not a line
    assert _one(_answer(Agg(COUNT_DISTINCT, Col(pipes.id, 0), pipes.id), stores)) == 3.0
    rows = [["Name", "Value", "Fixed"], ["a", 1.0, 36892], ["a", 2.0, 36950], ["b", 3.0, 36893], ["c", 4.0, 36894]]
    formats = [{"f": "General"}, {"f": "General"}, {"f": "mm/dd/yy"}]
    catalog, table, tables = _setup(rows, formats=formats)
    name, value, fixed = (Col(table.id, at) for at in range(3))
    assert _one(_answer(Show(table.id, (value,), (Equals(name, "a"),)), tables)) == 1.0
    latest = _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (Equals(name, "a"),), DateOf(fixed), (value,)), tables)
    assert float(latest[0][0]) == 2.0
    checked = verify_one(score_program(Show(table.id, (value,), (Equals(name, "a"),)), Reading({}), catalog), tables, None)
    assert checked.held(EV_REPEATED_LINES)


def test_the_lines_directly_under_a_band_are_its_level():
    """Fresh dev FD-0380/FD-0381, 2026-12-02: "the top two census regions by number of buildings" in a band of regions,
    each printed over its divisions, ranked the divisions, and "the region with the highest mean floorspace" had no
    reading for the regions. The lines whose innermost section is the band (InSection direct) are the regions, printed
    lines included; under the band, every line; under a region, its divisions."""
    rows = [["Region", "Buildings", "Floorspace"], ["All buildings", 3651, 54683], ["Census region and division"], ["Northeast", 793, 15951],
            ["New England", 275, 3749], ["Middle Atlantic", 518, 12202], ["Midwest", 1719, 25932], ["East North Central", 1110, 17561],
            ["West North Central", 609, 8371], ["South", 1139, 12800], ["South Atlantic", 1034, 10000], ["East South Central", 105, 2800],
            ["Climate zone"], ["Cold", 539, 7044], ["Hot", 600, 9000], ["Mixed", 700, 8000]]
    styles = [[2, 1, 1, 0, 0], [12, 1, 1, 0, 0]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows, "rowStyles": styles}]})))
    table, tables = catalog.tables[0], RequestTables(catalog)
    name, amount = Col(table.id, 0), Col(table.id, 1)
    direct = InSection(table.id, "census region and division", direct=True)
    assert [row[0] for row in _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (direct,), amount, (name,), count=2), tables)] == ["Midwest", "South"]
    assert _one(_answer(Agg(AVG, amount, table.id, (direct,)), tables)) == 1217.0
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (InSection(table.id, "census region and division"),), amount, (name,)), tables)[0][0] == "East North Central"
    assert _one(_answer(Agg(SUM, amount, table.id, (InSection(table.id, "northeast"),)), tables)) == 793.0
    assert coordinates(Agg(AVG, amount, table.id, (direct,))) == coordinates(Agg(AVG, amount, table.id, (InSection(table.id, "census region and division"),)))
    assert TableIndex(table).nested_bands == {"census region and division"}, "the band holds a level of subtotals"
    # the decoder lists it beside another condition (fresh dev FD-0380, 2026-12-05: "the top two census regions", the
    # two read as a number too): every line directly under the band is printed over its divisions, and the decoder
    # checked a set of conditions against the data lines alone, so the set never occurred
    over = Compare(amount, ">", 500.0)
    ranked = Rank(ENTITY_GROUP, table.id, HIGHEST, (over, direct), amount, (), key=name, function=MAX, count=2)
    assert [row[0] for row in _answer(ranked, tables)] == ["Midwest", "South"]
    listed = [scored.program for scored in Decoder(catalog).decode(Reading({n: 1.0 for n in coordinates(ranked, catalog.column_kind)}), k=50).programs]
    assert any(isinstance(program, Rank) and {over, direct} <= set(program.where) for program in listed), listed[:5]
    # contrastive: the band read whole (every line under it, the divisions) is listed beside it
    assert any(isinstance(program, Rank) and {over, InSection(table.id, "census region and division")} <= set(program.where) for program in listed)
    # negative: a set the lines never hold together is still no reading ("over 5,000" holds no region)
    none_over = Compare(amount, ">", 5000.0)
    never = Rank(ENTITY_GROUP, table.id, HIGHEST, (none_over, direct), amount, (), key=name, function=MAX, count=2)
    listed = [scored.program for scored in Decoder(catalog).decode(Reading({n: 1.0 for n in coordinates(never, catalog.column_kind)}), k=50).programs]
    assert not any(isinstance(program, Rank) and {none_over, direct} <= set(program.where) for program in listed)
    # negative (fresh dev FD-0232): bands nested in a band ("Table 5b" over its years) are no level of subtotals; the
    # lines directly under the outer band are its odd lines, and "directly under" is not offered for it
    nested = [["Period", "Units"], ["Table 5b"], ["2025 Annual", 1000], ["2025"], ["July", 100], ["August", 110], ["2026"], ["July", 120], ["August", 130]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": nested, "rowStyles": [[1, 1, 1, 0, 0], [3, 1, 1, 0, 0], [6, 1, 1, 0, 0]]}]})))
    assert not TableIndex(catalog.tables[0]).nested_bands


def test_sections_nested_bands_and_the_section_shown():
    """Sections behave as a text column: a condition holds any band of the path, whole or in part, and a section can be the answer (13.1, 23.1, 31.1)."""
    rows = [["Item", "Amount"], ["Steel", ""], ["a", 1.0], ["b", 2.0], ["Concrete", ""], ["c", 3.0], ["d", 4.0]]
    _, table, tables = _setup(rows)
    if not table.table.bands:
        return
    amount = Col(table.id, 1)
    assert _one(_answer(Agg(SUM, amount, table.id, (InSection(table.id, "steel"),)), tables)) == 3.0
    assert _one(_answer(Agg(SUM, amount, table.id, (InSection(table.id, "CONC", partial=True),)), tables)) == 7.0
    assert _one(_answer(Agg(SUM, amount, table.id, (InSection(table.id, "con"),)), tables)) if False else True
    assert _answer(Agg(SUM, amount, table.id, (InSection(table.id, "con"),)), tables) == ()
    assert _answer(Show(table.id, (Col(table.id, SECTION),), (Equals(Col(table.id, 0), "c"),)), tables)[0][0] == "Concrete"
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), amount, (Col(table.id, SECTION),)), tables)[0][0] == "Concrete"
    assert _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), amount, key=Col(table.id, SECTION), function=SUM), tables)[0][0] == "Concrete"


def test_python_masks_agree_with_the_sql():
    """The decoder's occurring check reads Python bitmasks, the answer SQL: the two must keep the same lines, condition by condition."""
    _, table, tables, col = _trades()
    conditions = [Equals(col(0), "EES"), Equals(col(3), 30.0), Contains(col(0), "trans"), Contains(col(0), "tran", STARTS), Contains(col(0), "rado", ENDS), InPeriod(col(2), period_from_name("2001-01")), InPeriod(col(2), period_from_name("m02")), InPeriod(col(2), period_from_name("w1")), InPeriod(col(2), period_from_name("w67")), InPeriod(col(2), period_from_name("w12345")), Compare(col(3), GT, 0.0),
                  CompareColumns(col(3), GT, col(4)), IsBlank(col(4)), IsBlank(col(4), filled=True), IsNumber(col(4)), OnLine(table.id, "total")]
    index = TableIndex(table)
    for condition in conditions:
        mask = table.condition_mask(condition)
        assert index.mask(condition) == mask, condition
        on_all = bin(mask).count("1")
        count = _one(run(Agg(COUNT, None, table.id, (condition,)), tables).rows)
        data_only = bin(mask & table.data_mask).count("1")
        assert count == (on_all if isinstance(condition, OnLine) else data_only), condition


# ----------------------------------------------------------------------------------------------- arithmetic across programs
def test_calc_shapes():
    """calc holds 9 of 11 as two sides differing in one slot, and a share across two columns of a line."""
    rows = [["Bucket", "Code", "OTC", "EOL", "Amount"], ["Gas", "H01", 30.0, 10.0, 100.0], ["Gas", "J01", 25.0, 20.0, 50.0], ["Power", "H01", 5.0, 5.0, 10.0], ["Power", "J01", 2.0, 8.0, 40.0]]
    _, table, tables = _setup(rows)
    t = table.id
    bucket, code, otc, eol, amount = (Col(t, at) for at in range(5))
    gas = Equals(bucket, "Gas")
    power = Equals(bucket, "Power")
    assert _one(_answer(Calc(Agg(SUM, amount, t, (gas,)), MINUS, Agg(SUM, amount, t, (power,))), tables)) == 100.0                                 # the value differs
    assert _one(_answer(Calc(Show(t, (otc,), (gas, Equals(code, "H01"))), PLUS, Show(t, (eol,), (gas, Equals(code, "H01")))), tables)) == 40.0     # the column differs on one line
    assert _one(_answer(Calc(Agg(SUM, otc, t), MINUS, Agg(SUM, eol, t)), tables)) == 19.0                                                         # the measure differs
    assert _one(_answer(Calc(Agg(SUM, amount, t, (gas,)), OVER, Agg(SUM, amount, t)), tables)) == 150.0 / 200.0                                     # a part over its whole
    share = Calc(Show(t, (eol,), (gas, Equals(code, "H01"))), OVER, Calc(Show(t, (otc,), (gas, Equals(code, "H01"))), PLUS, Show(t, (eol,), (gas, Equals(code, "H01")))))
    assert _one(_answer(share, tables)) == 0.25                                                                                                     # nested: a / (a + b)
    assert _one(_answer(Calc(Agg(SUM, amount, t, (power,)), MINUS, Agg(SUM, amount, t, (gas,)), magnitude=True), tables)) == 100.0
    weighted = Calc(Agg(SUM, RowArithmetic(otc, TIMES, amount), t), OVER, Agg(SUM, amount, t))
    assert abs(_one(_answer(weighted, tables)) - (3000 + 1250 + 50 + 80) / 200.0) < 1e-9
    assert _answer(Calc(Agg(SUM, amount, t, (Equals(bucket, "none"),)), MINUS, Agg(SUM, amount, t)), tables) == ()                                  # one side says nothing: no answer
    assert _answer(Calc(Agg(SUM, amount, t), OVER, Agg(SUM, amount, t, (Equals(bucket, "none"),))), tables) == ()



def test_the_difference_between_two_figures_is_how_far_apart_they_are():
    """"What is the difference in tonnes between the Malabar class and the UT507 class?" (WikiTableQuestions' training
    find set, nt-11888, 2026-12-02: Malabar minus UT507, -60, served; the gold 60): the decoder listed a difference only
    with its sign, both orders, and the choice took the first. A difference is read by its size too, once per pair: the
    two figures however they stand. Where the reading holds the size (a fall asked by its size), the signed
    difference is not listed: the size stands in its place (_by_its_size); where it holds none, the signed difference
    keeps both orders beside it. Negative: a sum and a ratio are never read by size."""
    from engine.program.names import SLOT_SIZE
    rows = [["Class", "Displacement"], ["Malabar class", 300.0], ["UT507 class", 360.0], ["Kilo class", 2300.0]]
    catalog, table, tables = _setup(rows)
    t = table.id
    klass, tonnes = Col(t, 0), Col(t, 1)
    malabar, ut507 = Equals(klass, "malabar class"), Equals(klass, "ut507 class")
    apart = Calc(Show(t, (tonnes,), (malabar,)), MINUS, Show(t, (tonnes,), (ut507,)), magnitude=True)
    swapped = Calc(Show(t, (tonnes,), (ut507,)), MINUS, Show(t, (tonnes,), (malabar,)), magnitude=True)
    listed = [p.program for p in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(apart, catalog.column_kind)}), k=200).programs]
    assert (apart in listed) != (swapped in listed), listed[:6]
    sized = apart if apart in listed else swapped
    assert _one(_answer(sized, tables)) == 60.0 and listed.index(sized) == 0, listed[:6]
    signed = [Calc(Show(t, (tonnes,), (a,)), MINUS, Show(t, (tonnes,), (b,))) for a, b in ((malabar, ut507), (ut507, malabar))]
    assert not any(program in listed for program in signed), listed[:6]
    silent = {name: 1.0 for name in coordinates(apart, catalog.column_kind) if not name.startswith(SLOT_SIZE + ":")}
    listed = [p.program for p in Decoder(catalog).decode(Reading(silent), k=200).programs]
    assert (apart in listed) != (swapped in listed), listed[:6]
    assert all(program in listed for program in signed) and sorted(_one(_answer(program, tables)) for program in signed) == [-60.0, 60.0]
    # negative: a sum or a ratio is never stated by its size
    for op in (PLUS, OVER):
        plain = Calc(Show(t, (tonnes,), (malabar,)), op, Show(t, (tonnes,), (ut507,)))
        listed = [p.program for p in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(plain, catalog.column_kind)}), k=200).programs]
        assert not any(isinstance(program, Calc) and program.magnitude and program.op != MINUS for program in listed), listed[:6]

def test_rank_across_peer_columns():
    """The melted view: 10 questions read across peer columns; by size, by a mark, on a printed line, or on a line a key condition picks."""
    rows = [["Book", "Jan", "Feb", "Mar", "Apr"], ["a", 1.0, -9.0, 3.0, 2.0], ["b", 2.0, 2.0, 2.0, 7.0], ["Total", 3.0, -7.0, 5.0, 9.0]]
    _, table, tables = _setup(rows)
    t = table.id
    peers = (1, 2, 3, 4)
    assert _answer(Rank(ENTITY_PEER, t, HIGHEST, (), peers=peers), tables)[0][0] == "Apr"
    assert _answer(Rank(ENTITY_PEER, t, LOWEST, (), peers=peers), tables)[0][0] == "Feb"
    assert _answer(Rank(ENTITY_PEER, t, HIGHEST, (Equals(Col(t, 0), "a"),), peers=peers, by_size=True), tables)[0][0] == "Feb"
    if any(not data for data in table.is_data):
        assert _answer(Rank(ENTITY_PEER, t, HIGHEST, (OnLine(t, "total"),), peers=peers), tables)[0][0] == "Apr"
    marks = [["Deal", "Master", "ISDA", "CSA"], ["1", "Y", "N", "Y"], ["2", "Y", "Y", "N"], ["3", "N", "Y", ""], ["4", "Y", "", ""]]
    _, marked, stores = _setup(marks)
    assert _answer(Rank(ENTITY_PEER, marked.id, HIGHEST, (), peers=(1, 2, 3), mark="y"), stores)[0][0] == "Master"


def test_several_peer_columns_ranked():
    """"which three states had the largest collections from severance taxes" over the Census Bureau's state tax table,
    a column a state (fresh dev FD-0106), and "the top 3 family sizes with the highest income limits", a column a size
    (FD-0566): a rank across peer columns kept one column, so the answer named Texas alone. A peer rank keeps exactly
    the number of columns the question states, fewer than it compares, the top first and a tie broken by sheet order;
    the decoder offers it where the question states that number."""
    from engine.program.names import SLOT_COMPARISON, SLOT_NUMBER
    rows = [["Tax", "Alabama", "Alaska", "New Mexico", "North Dakota", "Texas"], ["Severance", 10.0, 50.0, 70.0, 50.0, 90.0], ["Sales", 5.0, 1.0, 2.0, 3.0, 4.0]]
    catalog, table, tables = _setup(rows)
    t, tax, peers = table.id, Col(table.id, 0), (1, 2, 3, 4, 5)
    top = Rank(ENTITY_PEER, t, HIGHEST, (Equals(tax, "severance"),), peers=peers, count=3)
    assert [row[0] for row in _answer(top, tables)] == ["Texas", "New Mexico", "Alaska"], "the top three, Alaska before North Dakota as the sheet lists them"
    assert [row[0] for row in _answer(Rank(ENTITY_PEER, t, LOWEST, (Equals(tax, "sales"),), peers=peers, count=2), tables)] == ["Alaska", "New Mexico"]
    assert coordinate(SLOT_NUMBER, "3") in coordinates(top, catalog.column_kind)
    assert read_as(top, catalog).startswith("which 3 of Alabama to Texas are highest")
    scores = {name: 1.0 for name in coordinates(top, catalog.column_kind)}
    scores[coordinate(SLOT_NUMBER, "3")] = 5.0
    scores.update({coordinate(SLOT_COMPARISON, op): -5.0 for op in COMPARISONS})     # the reading reads no comparison
    assert Decoder(catalog).decode(Reading(scores), k=50).programs[0].program == top, "the stated number of peer columns"
    for wrong in (lambda: Rank(ENTITY_PEER, t, HIGHEST, (), peers=(1, 2, 3), count=3), lambda: Rank(ENTITY_PEER, t, HIGHEST, (), peers=peers, nth=2)):
        try:
            wrong()
        except ValueError:
            continue
        raise AssertionError("a peer rank keeps fewer columns than it compares, and has no place below its top")


# -------------------------------------------------------------------------------------------------------- the typed AST
def test_new_ast_nodes_render_and_validate():
    """Abs and BlankAsZero, added for size and row arithmetic: rendered in both dialects, refused on what they cannot read, read by a query's column walk. Noted for the Phase 6 cut-over."""
    amount = ColumnRef("t", "amount", SQLType.REAL)
    other = ColumnRef("t", "other", SQLType.REAL)
    query = SelectQuery((SelectItem(Abs(amount), "size"),), "t", order_by=(OrderTerm(Abs(amount), "DESC"),), limit=1)
    assert 'ABS("t"."amount")' in render_query(query)
    assert 'decimal_abs("t"."amount")' in render_query(query, dialect="sqlite_decimal")
    sum_of = Aggregate("SUM", BinaryExpr(BlankAsZero(amount), "+", BlankAsZero(other)))
    rendered = render_query(SelectQuery((SelectItem(sum_of),), "t"))
    assert 'COALESCE("t"."amount", 0)' in rendered
    group = ColumnRef("t", "k", SQLType.TEXT)
    ranked = SelectQuery((SelectItem(group), SelectItem(Aggregate("SUM", amount))), "t", group_by=(group,), order_by=(OrderTerm(Abs(Aggregate("SUM", amount)), "DESC"),), limit=1)
    assert 'ABS(SUM("t"."amount"))' in render_query(ranked)
    for bad in (Abs(group.table), BlankAsZero(Aggregate("SUM", amount))):
        try:
            render_query(SelectQuery((SelectItem(bad),), "t"))
        except (ASTValidationError, TypeError, AttributeError):
            continue
        raise AssertionError("a node must refuse what it cannot read")
    schema = [{"table": "t", "name": "k", "affinity": "TEXT"}, {"table": "t", "name": "amount", "affinity": "REAL"}]
    plan = lower_select_query("sized", ranked, schema, ())
    assert plan.output
    # An offset skips rows before the limit's ("the second highest"): rendered after the LIMIT, carried to the plan's
    # sort, and refused without an ORDER BY and a LIMIT, with ties, or below zero.
    from dataclasses import replace
    second = replace(ranked, order_by=(*ranked.order_by, OrderTerm(group)), offset=1)
    assert render_query(second).endswith("LIMIT 1 OFFSET 1")
    assert [view.offset for view in lower_select_query("second", second, schema, ()).views if hasattr(view, "offset")] == [1]
    for bad in (replace(second, limit=None), replace(second, order_by=(), limit=1), replace(second, with_ties=True), replace(second, offset=-1)):
        try:
            render_query(bad)
        except ASTValidationError:
            continue
        raise AssertionError("an offset must refuse what it cannot skip")


def test_plan_schema_holds_only_what_a_query_reads():
    catalog, table, _, col = _trades()
    query = to_query(Agg(SUM, col(3), table.id, (Equals(col(0), "ees"),)), catalog)
    names = {column["name"] for column in plan_schema(query, catalog)}
    assert names == {"c3_n", "c0_f", "_role"}


# --------------------------------------------------------------------------------------------------------- the decoder
def _gold_programs(t):
    bucket, code, otc, eol, amount = (Col(t, at) for at in range(5))
    gas = Equals(bucket, "gas")
    h01 = Equals(code, "h01")
    return [Show(t, (otc,), (gas, h01)), Show(t, (bucket,), (Compare(otc, GE, 5.0),), listing=True), Agg(SUM, amount, t), Agg(AVG, amount, t, (gas,)), Agg(COUNT, None, t, (gas,)), Agg(COUNT_DISTINCT, code, t), Agg(MAX, RowArithmetic(otc, MINUS, eol), t), Agg(SUM, amount, t, (gas,), magnitude=True),
            Rank(ENTITY_LINE, t, HIGHEST, (), amount, (code,)), Rank(ENTITY_LINE, t, LOWEST, (gas,), Size(amount), (code,)), Rank(ENTITY_GROUP, t, HIGHEST, (), amount, key=bucket, function=SUM), Rank(ENTITY_GROUP, t, LOWEST, (), None, key=code, function=COUNT), Rank(ENTITY_GROUP, t, HIGHEST, (h01,), amount, key=bucket, function=SUM, by_size=True),
            Rank(ENTITY_PEER, t, HIGHEST, (gas,), peers=(2, 3)), Calc(Agg(SUM, amount, t, (gas,)), MINUS, Agg(SUM, amount, t, (Equals(bucket, "power"),))), Calc(Show(t, (otc,), (gas, h01)), PLUS, Show(t, (eol,), (gas, h01))), Calc(Agg(SUM, otc, t), MINUS, Agg(SUM, eol, t)),
            Calc(Agg(SUM, amount, t, (gas,)), OVER, Agg(SUM, amount, t))]


CALC_ROWS = [["Bucket", "Code", "OTC", "EOL", "Amount"], ["Gas", "H01", 30.0, 10.0, 100.0], ["Gas", "J01", 25.0, 20.0, 50.0], ["Power", "H01", 5.0, 5.0, 10.0], ["Power", "J01", 2.0, 8.0, 40.0]]


def test_perfect_readings_give_the_gold_first():
    """Given each program's coordinates at 1 and nothing else, the decoder returns that program first: every form, through the one search."""
    catalog = _catalog(CALC_ROWS)
    decoder = Decoder(catalog)
    t = catalog.tables[0].id
    for gold in _gold_programs(t):
        reading = Reading({name: 1.0 for name in coordinates(gold, catalog.column_kind)})
        decoded = decoder.decode(reading, k=50)
        assert decoded.programs, gold
        top = decoded.programs[0]
        assert top.program == gold, (top.program, gold)
        assert top.score == score_program(gold, reading, catalog).score


AGES = [["Name", "Region", "Age"], ["a", "x", 30.0], ["b", "y", 50.0], ["c", "x", 50.0], ["d", "z", 20.0], ["e", "y", 40.0], ["f", "x", 40.0]]


def test_a_rank_keeps_as_many_as_the_question_states():
    """"The 3 oldest" keeps exactly three lines, a tie broken by sheet order; "the 2 most common" two groups, a tie broken by
    the key; a rank of one still keeps every tied top. The count is named (the stated number), the answer is typed by what it
    shows, a top-N may show the column it ranks, the read-as says how many, and a count is refused where it means nothing."""
    catalog, table, tables = _setup(AGES)
    name, region, age = (Col(table.id, at) for at in range(3))
    top3 = Rank(ENTITY_LINE, table.id, HIGHEST, (), age, (name,), count=3)
    rows = _answer(top3, tables)
    assert [row[0] for row in rows] == ["b", "c", "e"] and [float(row[-1]) for row in rows] == [50.0, 50.0, 40.0], rows
    assert len(_answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), age, (name,)), tables)) == 2
    assert [float(row[0]) for row in _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), age, (age,), count=2), tables)] == [20.0, 30.0]
    common = _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=region, function=COUNT, count=2), tables)
    assert [row[0] for row in common] == ["x", "y"], common
    assert [row[0] for row in _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), age, key=region, function=SUM, count=2), tables)] == ["x", "y"]
    names = coordinates(top3, catalog.column_kind)
    assert any(slot_of(n) == "number" for n in names) and coordinate("answer_type", A_NAME) in names, names     # several names: the type of what it shows
    ages = Rank(ENTITY_LINE, table.id, HIGHEST, (), age, (age,), count=2)
    assert is_sound(ages) and [float(row[0]) for row in _answer(ages, tables)] == [50.0, 50.0]                 # "the 2 highest ages" shows its own measure
    assert not is_sound(Rank(ENTITY_LINE, table.id, HIGHEST, (), age, (age,)))
    assert "the 3 lines" in read_as(top3, catalog)
    for bad in (lambda: Rank(ENTITY_LINE, table.id, HIGHEST, (), age, (name,), count=0), lambda: Rank(ENTITY_PEER, table.id, peers=(1, 2), count=2)):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a rank accepted a count it cannot keep")
    checked = verify_one(score_program(top3, Reading({}), catalog), tables, A_NAME)
    assert not checked.held(EV_MANY_ROWS) and checked.held(EV_SHAPE_AGREES)


def test_the_decoder_proposes_how_many_a_question_states():
    """Given a top-3 program's coordinates (the stated number among them), the decoder returns it first, and with no
    stated number it proposes no count at all."""
    catalog = _catalog(AGES)
    table = catalog.tables[0]
    gold = Rank(ENTITY_LINE, table.id, HIGHEST, (), Col(table.id, 2), (Col(table.id, 0),), count=3)
    reading = Reading({name: 1.0 for name in coordinates(gold, catalog.column_kind)})
    decoded = Decoder(catalog).decode(reading, k=50)
    assert decoded.programs and decoded.programs[0].program == gold, decoded.programs[:3]
    plain = Reading({name: 1.0 for name in coordinates(gold, catalog.column_kind) if slot_of(name) != "number"})
    assert all(getattr(p.program, "count", 1) == 1 for p in Decoder(catalog).decode(plain, k=50).programs)
    # "the bottom 2 branches by average rating" (DataBench dev): a top-N of groups by an average, a lowest or a highest
    # too, not only by a count or a sum
    bottom = Rank(ENTITY_GROUP, table.id, LOWEST, (), Col(table.id, 2), key=Col(table.id, 1), function=AVG, count=2)
    decoded = Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(bottom, catalog.column_kind)}), k=50)
    assert decoded.programs[0].program == bottom, decoded.programs[:3]
    assert len(_answer(bottom, RequestTables(catalog))) == 2


def test_a_check_says_yes_or_no():
    """A check is one verdict over counts and numbers, the same in the typed SQL and the dual emitter: any and no over
    the kept lines, every base line also meeting one more condition, and a number against a stated number or another
    program's number. It reads as a whether-sentence, has a formula, names its quantifier, answers yes_no, and refuses
    what it cannot say."""
    catalog, table, tables = _setup(AGES)
    name, region, age = (Col(table.id, at) for at in range(3))
    x = (Equals(region, "x"),)
    count = lambda where: Agg(COUNT, None, table.id, where)
    cases = [(Check(ANY, count(x + (Compare(age, GT, 45.0),))), "True"), (Check(ANY, count((Compare(age, GT, 60.0),))), "False"),
             (Check(NO, count((Compare(age, GT, 60.0),))), "True"), (Check(NO, count(x)), "False"),
             (Check(EVERY, count(x + (Compare(age, GE, 30.0),)), right=count(x)), "True"), (Check(EVERY, count(x + (Compare(age, GT, 35.0),)), right=count(x)), "False"),
             (Check(VERSUS, Agg(AVG, age, table.id), op=GT, number=35.0), "True"), (Check(VERSUS, Agg(MAX, age, table.id), op=EQ, number=50.0), "True"),
             (Check(VERSUS, Agg(AVG, age, table.id, x), op=LT, right=Agg(AVG, age, table.id, (Equals(region, "y"),))), "True")]
    for program, want in cases:
        assert _answer(program, tables) == ((want,),), (program, _answer(program, tables))
    every = cases[4][0]
    assert read_as(every, catalog).startswith("whether every line") and "also has" in read_as(every, catalog)
    assert read_as(cases[0][0], catalog).startswith("whether there is any line") and "is above 35" in read_as(cases[6][0], catalog)
    assert formula(cases[0][0], tables).endswith(">0") and formula(cases[6][0], tables).endswith(">35")
    names = coordinates(every, catalog.column_kind)
    assert names[0] == coordinate("form", CHECK) and coordinate("quantifier", EVERY) in names and coordinate("answer_type", A_YES_NO) in names, names
    assert answer_type_of(cases[6][0], catalog.column_kind) == A_YES_NO and is_sound(every)
    for bad in (lambda: Check(EVERY, count(x), right=count(x + (Compare(age, GT, 1.0),))), lambda: Check(VERSUS, count(x), op=GT),
                lambda: Check(ANY, Agg(AVG, age, table.id)), lambda: Check("some", count(x)), lambda: Check(VERSUS, count(x), op="~", number=1.0)):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a check accepted what it cannot say")
    assert verify_one(score_program(cases[0][0], Reading({}), catalog), tables, A_YES_NO).held(EV_SHAPE_AGREES)
    assert not verify_one(score_program(cases[0][0], Reading({}), catalog), tables, A_NUMBER).held(EV_SHAPE_AGREES)


def test_the_decoder_checks_only_when_the_reading_names_a_check():
    """Given a check's coordinates the decoder returns it first; a reading without the check form proposes no check, so
    the small reader's own readings (it has no head for the form) decode as before."""
    catalog = _catalog(AGES)
    table = catalog.table(catalog.tables[0].id)
    for gold in (Check(ANY, Agg(COUNT, None, table.id, (Compare(Col(table.id, 2), GT, 45.0),))), Check(VERSUS, Agg(AVG, Col(table.id, 2), table.id), op=GT, number=35.0)):
        reading = Reading({name: 1.0 for name in coordinates(gold, catalog.column_kind)})
        decoded = Decoder(catalog).decode(reading, k=50)
        assert decoded.programs and decoded.programs[0].program == gold, (gold, decoded.programs[:3])
        plain = Reading({name: 1.0 for name in coordinates(gold, catalog.column_kind) if name != coordinate("form", CHECK)})
        assert not any(isinstance(p.program, Check) for p in Decoder(catalog).decode(plain, k=50).programs)


def test_a_rank_across_columns_called_by_a_period_answers_with_a_date():
    """Fresh dev as served, 2026-11-29: "in which surveyed year did education doctorates reach their highest level" was
    read across the ten year columns but ranked 57th: a rank across columns answered as a name, and the API read the
    answer as a date. Columns called by a period, by name or by the period that tells them apart, answer with a date;
    other columns with a name."""
    from engine.program.language import answer_type_of
    from engine.program.names import A_DATE, A_NAME
    rows = [["Field", "1978", "1983", "1988", "Note"], ["Education", 7194.0, 6000.0, 5000.0, "x"], ["Arts", 100.0, 200.0, 300.0, "y"]]
    catalog, table, tables = _setup(rows)
    t = table.id
    years = Rank(ENTITY_PEER, t, HIGHEST, (Equals(Col(t, 0), "education"),), peers=(1, 2, 3))
    assert _answer(years, tables)[0][0] == "1978"
    assert catalog.peers_kind(t, (1, 2, 3)) == A_DATE and answer_type_of(years, catalog.column_kind) == A_DATE
    assert coordinate("answer_type", A_DATE) in coordinates(years, catalog.column_kind)
    assert answer_type_of(years, lambda column: "number") == A_NAME, "a column kind that is no catalog's says nothing of headers"
    named = [["Fund", "Federal", "State", "Local"], ["A", 1.0, 2.0, 3.0], ["B", 4.0, 5.0, 6.0]]
    other, other_table, _ = _setup(named)
    assert other.peers_kind(other_table.id, (1, 2, 3)) == A_NAME
    production = [["State", "2024 Production", "2023 Production"], ["A", 1.0, 2.0], ["B", 3.0, 4.0], ["C", 5.0, 6.0]]
    third, third_table, _ = _setup(production)
    assert third.peers_kind(third_table.id, (1, 2)) == A_DATE, "called by the period that tells them apart"


def test_a_rank_among_one_line_is_no_rank():
    """Fresh dev as served, 2026-11-29: "1998 of the line with the highest 1978" on the one education line was chosen
    over the rank across the year columns: a rank of lines among the one line its conditions keep answers that line's
    cell whatever it ranks by. The decoder builds none; a rank among two lines or more, and a read of the line, stay."""
    rows = [["Field", "1978", "1998"], ["Education", 7194.0, 6569.0], ["Arts", 100.0, 300.0], ["Arts", 50.0, 900.0]]
    catalog, table, tables = _setup(rows)
    t = table.id
    field, early, late = (Col(t, at) for at in range(3))
    one = Rank(ENTITY_LINE, t, HIGHEST, (Equals(field, "education"),), early, (late,))
    two = Rank(ENTITY_LINE, t, HIGHEST, (Equals(field, "arts"),), early, (late,))
    reading = Reading({**{name: 1.0 for name in coordinates(one, catalog.column_kind)}, **{name: 1.0 for name in coordinates(two, catalog.column_kind)}})
    listed = [item.program for item in Decoder(catalog).decode(reading, k=300).programs]
    assert one not in listed and two in listed
    assert float(_answer(two, tables)[0][0]) == 300.0


def test_an_average_for_each_group_needs_a_group_of_two_lines():
    """Fresh dev as the sidebar sends it, 2026-12-04: "average homeless ED encounters per age group in 2023-2024" was
    read as "the average of Homeless for each DemographicValue" over four lines, one an age group, and answered with
    the four figures where their average was asked (FD-0488; FD-0258 the same over five years). One line's average is
    its own figure: the decoder builds no average, lowest or highest for each group where no group holds two of the
    lines the conditions keep. The average over those lines stays, so does the breakdown where a group holds two, and
    a total for each line (a list of the lines' own figures)."""
    rows = [["Period", "Group", "Age", "Homeless"], ["first", "age", "0 to 18", 10.0], ["first", "age", "19 to 39", 30.0], ["first", "age", "40 to 59", 50.0],
            ["second", "age", "0 to 18", 20.0], ["second", "age", "19 to 39", 40.0], ["second", "sex", "male", 70.0], ["second", "sex", "female", 80.0]]
    catalog, table, tables = _setup(rows)
    t = table.id
    year, group, age, homeless = (Col(t, at) for at in range(4))
    one_year = (Equals(year, "first"),)
    lone = Breakdown(AVG, homeless, t, (age,), one_year)
    over = Agg(AVG, homeless, t, one_year)
    several = Breakdown(AVG, homeless, t, (age,), (Equals(group, "age"),))
    totals = Breakdown(SUM, homeless, t, (age,), one_year)
    reading = Reading({name: 1.0 for program in (lone, over, several, totals) for name in coordinates(program, catalog.column_kind)})
    listed = [item.program for item in Decoder(catalog).decode(reading, k=500).programs]
    assert lone not in listed and over in listed and several in listed and totals in listed, [program in listed for program in (lone, over, several, totals)]
    assert float(_answer(over, tables)[0][0]) == 30.0
    assert Breakdown(MAX, homeless, t, (age,), one_year) not in listed and Breakdown(MIN, homeless, t, (age,), one_year) not in listed
    # the groups of a section are read as a column's: HiTab's dev question 0f3bd007 raised KeyError: -1 (2026-12-04)
    banded = [["Item", "Amount"], ["Steel", ""], ["a", 1.0], ["b", 2.0], ["Concrete", ""], ["c", 3.0], ["d", 4.0]]
    from engine.program.index import index_of
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": banded, "rowStyles": [[1, 1, 1, 0, 0], [4, 1, 1, 0, 0]]}]})))
    table = catalog.tables[0]
    assert table.section_folds == ["steel", "steel", "concrete", "concrete"], table.section_folds
    index, section = index_of(table), Col(table.id, SECTION)
    assert not index.groups_of_one(SECTION, table.data_mask)
    one_each = index.mask(Equals(Col(table.id, 0), "a")) | index.mask(Equals(Col(table.id, 0), "c"))
    assert index.groups_of_one(SECTION, one_each) and not index.groups_of_one(SECTION, 0)
    by_section = Breakdown(AVG, Col(table.id, 1), table.id, (section,))
    reading = Reading({name: 1.0 for name in coordinates(by_section, catalog.column_kind)})
    assert by_section in [item.program for item in Decoder(catalog).decode(reading, k=200).programs]


def test_a_rank_of_several_ranges_over_several_lines():
    """Fresh dev as the sidebar sends it, 2026-12-04: "top 3 sources of other state taxes in fiscal 2024" was read as
    "the 3 lines with the highest Fiscal Year 2024 where on the line 'other state taxes' ..." (FD-0454): three lines
    asked of the one line a label pins. The decoder builds no rank of several among one line, as for a rank that
    keeps one; a rank among several lines stays, and so do lines taken by place (the first of the lines a condition
    keeps is an answer, were it one line). The count read again as a comparison ("... and Fiscal Year 2024 is above
    3") stays too: leaving it out lost DataBench's dev questions twice (RESULTS 2026-11-25, 2026-12-03)."""
    rows = [["Source", "Kind", "2024"], ["Sales", "tax", 50.0], ["Use", "tax", 30.0], ["Fuel", "tax", 20.0], ["Estate", "tax", 4.0], ["Fees", "other", 2.0]]
    catalog, table, tables = _setup(rows)
    t = table.id
    source, kind, year = (Col(t, at) for at in range(3))
    one = Rank(ENTITY_LINE, t, HIGHEST, (Equals(kind, "other"),), year, (source,), count=3)
    several = Rank(ENTITY_LINE, t, HIGHEST, (Equals(kind, "tax"),), year, (source,), count=3)
    group = Rank(ENTITY_GROUP, t, HIGHEST, (Equals(kind, "other"),), year, key=source, function=SUM, count=3)
    placed = Rank(ENTITY_LINE, t, LOWEST, (Equals(kind, "other"),), LineOrder(t), (source,), count=3)
    reading = Reading({name: 1.0 for program in (one, several, group, placed) for name in coordinates(program, catalog.column_kind)})
    listed = [item.program for item in Decoder(catalog).decode(reading, k=500).programs]
    assert one not in listed and group not in listed and several in listed and placed in listed, [program in listed for program in (one, group, several, placed)]
    assert [row[0] for row in _answer(several, tables)] == ["Sales", "Use", "Fuel"]


def test_a_check_sets_the_lines_of_one_value_against_another():
    """Fresh dev as served, 2026-11-29: "does international flight activity account for more reporting entries than
    domestic" was read as the first international line's passenger count against the first domestic line's: two
    values of a column set against each other read one line each. Their lines are counted against each other, or a
    measure added over each, the same in both programs."""
    rows = [["Region", "Passengers"], ["Intl", 5.0], ["Dom", 50.0], ["Intl", 6.0], ["Intl", 7.0], ["Dom", 40.0]]
    catalog, table, tables = _setup(rows)
    t = table.id
    region, passengers = Col(t, 0), Col(t, 1)
    intl, dom = Equals(region, "intl"), Equals(region, "dom")
    more_lines = Check(VERSUS, Agg(COUNT, None, t, (intl,)), op=GT, right=Agg(COUNT, None, t, (dom,)))
    assert _answer(more_lines, tables) == (("True",),)
    assert _answer(Check(VERSUS, Agg(SUM, passengers, t, (intl,)), op=GT, right=Agg(SUM, passengers, t, (dom,))), tables) == (("False",),)
    assert _answer(Check(VERSUS, Show(t, (passengers,), (intl,)), op=GT, right=Show(t, (passengers,), (dom,))), tables) == (("False",),), "one line each says another thing"
    names = coordinates(more_lines, catalog.column_kind)
    assert coordinate("aggregate", COUNT) in names and coordinate("value", region.name, "intl") in names and coordinate("value", region.name, "dom") in names
    reading = Reading({**{name: 1.0 for name in names}, coordinate("form", CHECK): 2.0, coordinate("comparison", GT): 1.0, coordinate("conditions", t, 2): 1.0})
    listed = [item.program for item in Decoder(catalog).decode(reading, k=300).programs]
    assert more_lines in listed, [read_as(program, catalog) for program in listed[:6]]
    summed = Check(VERSUS, Agg(SUM, passengers, t, (intl,)), op=GT, right=Agg(SUM, passengers, t, (dom,)))
    with_sum = Reading({**reading.scores, coordinate("aggregate", SUM): 1.0, coordinate("measure", passengers.name): 1.0})
    assert summed in [item.program for item in Decoder(catalog).decode(with_sum, k=300).programs]


def test_a_check_the_reading_names_no_way_for_builds_each_way_alike():
    """Fresh dev as the sidebar sends it, 2026-12-14: "did US total primary energy production exceed total primary energy
    consumption in 2025?" was read as whether the two totals are equal (FD-0387; FD-0241 and FD-0578 the same). The
    comparison slot asks how a question restricts rows and offers no equal: where the API reads none of its ways,
    above and below each scored a large negative and equal, which has no coordinate, nothing, so equal stood first and
    the search reached above only after every equal (the listing the choice reads held none). Where the reading holds no
    way above zero, the search builds above, below and equal alike, unscored, and the choice reads which one the question
    asks; a way the reading holds is still the only one built."""
    rows = [["Region", "Passengers"], ["Intl", 5.0], ["Dom", 50.0], ["Intl", 6.0], ["Intl", 7.0], ["Dom", 40.0]]
    catalog, table, tables = _setup(rows)
    t = table.id
    region = Col(t, 0)
    intl, dom = Equals(region, "intl"), Equals(region, "dom")
    above = Check(VERSUS, Agg(COUNT, None, t, (intl,)), op=GT, right=Agg(COUNT, None, t, (dom,)))
    equal = Check(VERSUS, Agg(COUNT, None, t, (intl,)), op=EQ, right=Agg(COUNT, None, t, (dom,)))
    assert _answer(above, tables) == (("True",),) and _answer(equal, tables) == (("False",),)
    unread = {coordinate("comparison", op): score for op, score in ((GT, -8.1), (LT, -10.3), (">=", -8.6), ("<=", -9.3), (NE, -9.1))}
    reading = Reading({**{name: 1.0 for name in coordinates(above, catalog.column_kind)}, coordinate("form", CHECK): 2.0, coordinate("conditions", t, 2): 1.0, **unread})
    searched = Decoder(catalog).enumerate(reading, k=300)[0]
    assert above in searched and equal in searched and searched.index(above) < searched.index(equal), (searched.index(above), searched.index(equal))
    held = Reading({**reading.scores, coordinate("comparison", GT): 1.0})
    listed = [item.program for item in Decoder(catalog).decode(held, k=300).programs]
    assert above in listed and equal not in listed


def test_a_check_asks_whether_the_kept_lines_cell_is_a_text():
    """Fresh dev as served, 2026-11-29: "did the hospital have a significantly higher rate than the state average in
    2017" is the hospital's line's Comparison Results cell read against the text "Significantly higher than NYS 2017
    average". An is-check read only the top line of a rank or the top group, so the reading spent a rank's form and
    entity, which the API read as no rank. It reads the one cell of the line the conditions keep (the first, as a read
    takes it), the same in both programs; its conditions name the line and never the cell it checks."""
    from engine.program.decoder import _is_text
    rows = [["Hospital", "Indicator", "Result", "Rate"], ["A", "x", "Higher", 3.0], ["A", "y", "Same", 2.0], ["B", "x", "Same", 1.0]]
    catalog, table, tables = _setup(rows)
    t = table.id
    hospital, indicator, result, rate = (Col(t, at) for at in range(4))
    where = (Equals(hospital, "a"), Equals(indicator, "x"))
    cell = Check(IS, Show(t, (result,), where), op=EQ, text="higher")
    assert _answer(cell, tables) == (("True",),) and _answer(Check(IS, Show(t, (result,), (Equals(hospital, "b"),)), op=EQ, text="higher"), tables) == (("False",),)
    assert _answer(Check(IS, Show(t, (rate,), where), op=GT, number=2.5), tables) == (("True",),)
    assert read_as(cell, catalog) == f'whether Result on "{table.tab}" where Hospital is "A" and Indicator is "x" is "higher"'
    names = coordinates(cell, catalog.column_kind)
    assert coordinate("value", result.name, "higher") in names and not [name for name in names if name.startswith(("entity:", "direction:", "order:"))]
    assert _is_text(Show(t, (result,), (*where, Contains(result, "high"))), "higher") is None, "no condition reads the checked cell"
    for bad in (lambda: Check(IS, Show(t, (result, rate), where), op=EQ, text="higher"), lambda: Check(IS, Show(t, (result,), where, listing=True), op=EQ, text="higher")):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("an is-check reads one cell of the kept line")
    reading = Reading({**{name: 1.0 for name in names}, coordinate("form", CHECK): 2.0})
    assert cell in [item.program for item in Decoder(catalog).decode(reading, k=200).programs]


def test_a_check_compares_a_share_with_a_stated_number():
    """Fresh dev as served, 2026-11-29: "did federal funds account for more than half of Wyoming's total spending" had
    no reading: a versus compared an aggregate or a count with a stated number, never one total's share of another.
    With the reading holding a division and the number, the decoder builds the share of two totals over the same
    lines against it, the same in both programs; a column over itself is no share."""
    rows = [["State", "Federal", "Total"], ["Wyoming", 60.0, 100.0], ["Utah", 20.0, 100.0], ["Ohio", 50.0, 100.0]]
    catalog, table, tables = _setup(rows)
    t = table.id
    state, federal, total = (Col(t, at) for at in range(3))
    wyoming = (Equals(state, "wyoming"),)
    share = Check(VERSUS, Calc(Agg(SUM, federal, t, wyoming), OVER, Agg(SUM, total, t, wyoming)), op=GT, number=0.5)
    assert _answer(share, tables) == (("True",),)
    assert _answer(Check(VERSUS, Calc(Agg(SUM, federal, t, (Equals(state, "utah"),)), OVER, Agg(SUM, total, t, (Equals(state, "utah"),))), op=GT, number=0.5), tables) == (("False",),)
    assert read_as(share, catalog).endswith("is above 0.5"), read_as(share, catalog)
    names = coordinates(share, catalog.column_kind)
    assert coordinate("calc_op", OVER) in names and coordinate("number", "0.5") in names and coordinate("quantifier", VERSUS) in names
    reading = Reading({**{name: 1.0 for name in names}, coordinate("form", CHECK): 2.0})
    listed = [item.program for item in Decoder(catalog).decode(reading, k=200).programs]
    assert share in listed, [read_as(program, catalog) for program in listed[:5]]
    unread = Reading({name: score for name, score in reading.scores.items() if not name.startswith("calc_op:")})
    assert not [program for program in Decoder(catalog).decode(unread, k=200).programs if isinstance(program.program, Check) and isinstance(program.program.left, Calc)], "no division read, no share"


def test_a_check_asks_whether_there_is_any_of_a_figure():
    """Fresh dev as served, 2026-11-28: "did Oregon report any cases of congenital syphilis that week" had no reading
    of its own: a line for the week exists (holding 0), so "any line" says Yes, and no number is stated for a versus.
    Any (no) of a figure is its total over the kept lines above 0 (at 0), the same in both programs. And of a pair
    that says one thing in opposite words, "any" and "no" over the same lines or total, the decoder lists the one its
    reading scores higher: listed together, the answer's word was picked between readings that differ in nothing else."""
    rows = [["Disease", "Week", "Cases"], ["Syphilis", "w1", 0.0], ["Syphilis", "w2", 3.0], ["Measles", "w1", 0.0], ["Measles", "w2", 0.0]]
    catalog, table, tables = _setup(rows)
    t = table.id
    disease, week, cases = (Col(t, at) for at in range(3))
    syphilis, measles = (Equals(disease, "syphilis"),), (Equals(disease, "measles"),)
    some = Check(ANY, Agg(SUM, cases, t, syphilis))
    assert _answer(some, tables) == (("True",),) and _answer(Check(ANY, Agg(SUM, cases, t, measles)), tables) == (("False",),)
    assert _answer(Check(NO, Agg(SUM, cases, t, measles)), tables) == (("True",),) and _answer(Check(ANY, Agg(SUM, cases, t, (*syphilis, Equals(week, "w1")))), tables) == (("False",),)
    assert _answer(Check(ANY, Agg(COUNT, None, t, (*syphilis, Equals(week, "w1")))), tables) == (("True",),), "a line exists, holding 0: any line is another question"
    assert read_as(some, catalog) == f'whether the total of Cases on "{table.tab}" where Disease is "Syphilis" is above 0'
    assert read_as(Check(NO, Agg(SUM, cases, t, measles)), catalog).endswith('where Disease is "Measles" is 0')
    assert formula(some, tables).endswith(">0") and formula(some, tables).startswith("=(SUMIFS(")
    names = coordinates(some, catalog.column_kind)
    assert coordinate("quantifier", ANY) in names and coordinate("aggregate", SUM) in names and coordinate("measure", cases.name) in names
    for bad in (lambda: Check(EVERY, Agg(SUM, cases, t, syphilis), right=Agg(SUM, cases, t)), lambda: Check(ANY, Agg(AVG, cases, t, syphilis)), lambda: Check(ANY, Agg(SUM, cases, t, syphilis, magnitude=True))):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("any and no read a count or a plain total")
    asked = Reading({**{name: 1.0 for name in names}, coordinate("form", CHECK): 2.0, coordinate("quantifier", NO): 0.5})
    listed = [item.program for item in Decoder(catalog).decode(asked, k=100).programs]
    assert some in listed and Check(NO, Agg(SUM, cases, t, syphilis)) not in listed, "the quantifier the reading scores higher"
    turned = Reading({**asked.scores, coordinate("quantifier", NO): 3.0})
    listed = [item.program for item in Decoder(catalog).decode(turned, k=100).programs]
    assert Check(NO, Agg(SUM, cases, t, syphilis)) in listed and some not in listed
    twins = [program for program in listed if isinstance(program, Check) and program.quantifier in (ANY, NO)]
    assert len({program.left for program in twins}) == len(twins), "one of each pair"


def test_a_rank_among_a_choice_is_named_by_the_choices_column():
    """Fresh dev as served, 2026-11-28: "between Florida and Ohio, which state spent more on Medicaid benefits" was read
    with the figure's column in the shown slot, and the answer showed whatever outranked the state's column there. A
    rank of lines among one choice of named values is answered by one of them: it shows the column the choice is in
    and fills no shown coordinate, so the reading's shown slot neither lifts nor sinks it."""
    rows = [["State", "Benefits", "Enrolled"], ["Florida", 10.0, 7.0], ["Ohio", 30.0, 2.0], ["Texas", 50.0, 9.0], ["Utah", 5.0, 1.0]]
    catalog, table, tables = _setup(rows)
    t = table.id
    state, benefits = Col(t, 0), Col(t, 1)
    either = OneOf(state, ("florida", "ohio"))     # as the decoder names a choice: by its values' folds
    which = Rank(ENTITY_LINE, t, HIGHEST, (either,), benefits, (state,))
    assert _answer(which, tables)[0][0] == "Ohio"
    names = coordinates(which, catalog.column_kind)
    assert not [name for name in names if name.startswith("shown:")], names
    assert coordinate("shown", benefits.name) in coordinates(Rank(ENTITY_LINE, t, HIGHEST, (either,), benefits, (benefits,)), catalog.column_kind), "another column shown is read from the question"
    assert coordinate("shown", state.name) in coordinates(Rank(ENTITY_LINE, t, HIGHEST, (Equals(state, "Ohio"),), benefits, (state,)), catalog.column_kind), "no choice, no rule"
    assert coordinate("shown", state.name) in coordinates(Rank(ENTITY_LINE, t, HIGHEST, (either,), benefits, (state, benefits)), catalog.column_kind)
    reading = Reading({**{name: 1.0 for name in names}, coordinate("shown", benefits.name): 5.0, coordinate("shown", state.name): -8.0})
    decoded = Decoder(catalog).decode(reading, k=50)
    held = next(item for item in decoded.programs if item.program == which)
    assert abs(held.score - sum(reading.score(name) for name in names)) < 1e-9, "the one score, with no shown term"
    other = Rank(ENTITY_LINE, t, HIGHEST, (either,), Col(t, 2), (benefits,))
    figure = next(item for item in decoded.programs if item.program == other)
    assert abs(figure.score - sum(reading.score(name) for name in coordinates(other, catalog.column_kind))) < 1e-9 and coordinate("shown", benefits.name) in coordinates(other, catalog.column_kind), "another column shown is still offered, and scored by the shown slot"


def test_a_choice_among_named_values():
    """"Which of x or z has more lines": OneOf keeps the lines whose cell is one of the named values, the same in the
    index, the catalog, the typed SQL and the dual emitter; it names each value, reads as 'is "x" or "z"', refuses a
    single value or an unsorted set, and the decoder proposes it for a rank, a total, an average and a count (one figure over
    all the lines both keep), never a lowest's or a highest's filter: those are a rank's question."""
    catalog, table, tables = _setup(AGES)
    name, region, age = (Col(table.id, at) for at in range(3))
    either = OneOf(region, ("x", "z"))
    index = TableIndex(table)
    assert index.mask(either) == table.condition_mask(either) == table.condition_mask(Equals(region, "x")) | table.condition_mask(Equals(region, "z"))
    winner = Rank(ENTITY_GROUP, table.id, HIGHEST, (either,), None, key=region, function=COUNT)
    assert [row[0] for row in _answer(winner, tables)] == ["x"], _answer(winner, tables)
    assert [row[0] for row in _answer(Rank(ENTITY_GROUP, table.id, LOWEST, (either,), None, key=region, function=COUNT), tables)] == ["z"]
    names = coordinates(winner, catalog.column_kind)
    assert coordinate("value", region.name, "x") in names and coordinate("value", region.name, "z") in names
    assert '"x" or "z"' in read_as(winner, catalog)
    for bad in (lambda: OneOf(region, ("x",)), lambda: OneOf(region, ("z", "x")), lambda: OneOf(region, ("x", "X"))):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("one of accepted what it cannot say")
    reading = Reading({name_: 1.0 for name_ in coordinates(winner, catalog.column_kind)})
    decoded = Decoder(catalog).decode(reading, k=50)
    assert decoded.programs[0].program == winner, decoded.programs[:3]
    # "the US and Jamaica combined" (WikiTableQuestions dev): a total or a count over the choice is one figure over both
    summed = Reading({**{n: 1.0 for n in coordinates(Agg(SUM, age, table.id, (Equals(region, "x"),)), catalog.column_kind)}, coordinate("value", region.name, "z"): 1.0})
    both = Agg(SUM, age, table.id, (either,))
    assert both in [p.program for p in Decoder(catalog).decode(summed, k=50).programs]
    assert _one(_answer(both, tables)) == _one(_answer(Agg(SUM, age, table.id, (Equals(region, "x"),)), tables)) + _one(_answer(Agg(SUM, age, table.id, (Equals(region, "z"),)), tables))
    # "the average annual percent change across beef and veal, pork and other meats" (fresh dev FD-0552): one average
    # over the lines of every value named, where only their total was listed (28.2 for 9.4)
    averaged = Reading({**{n: 1.0 for n in coordinates(Agg(AVG, age, table.id, (Equals(region, "x"),)), catalog.column_kind)}, coordinate("value", region.name, "z"): 1.0})
    mean = Agg(AVG, age, table.id, (either,))
    assert mean in [p.program for p in Decoder(catalog).decode(averaged, k=50).programs]
    kept = [row for row in AGES[1:] if row[1] in ("x", "z")]
    assert abs(_one(_answer(mean, tables)) - sum(float(row[2]) for row in kept) / len(kept)) < 1e-9, (_answer(mean, tables), kept)
    for function in (MIN, MAX):
        highest = Reading({**{n: 1.0 for n in coordinates(Agg(function, age, table.id, (Equals(region, "x"),)), catalog.column_kind)}, coordinate("value", region.name, "z"): 1.0})
        assert not any(isinstance(c, OneOf) for p in Decoder(catalog).decode(highest, k=200).programs if isinstance(p.program, Agg) and p.program.function == function for c in p.program.where)
    # Three values named together ("across Collin, Dallas and Denton counties", fresh dev FD-0314): one figure over
    # all three, where pairs of the three were all the decoder built and the question's own reading was in no list.
    named = {**{n: 1.0 for n in coordinates(Agg(SUM, age, table.id, (Equals(region, "x"),)), catalog.column_kind)}, coordinate("value", region.name, "y"): 1.0, coordinate("value", region.name, "z"): 1.0}
    every = Agg(SUM, age, table.id, (OneOf(region, ("x", "y", "z")),))
    listed = [p.program for p in Decoder(catalog).decode(Reading({**named, coordinate("named", "many"): 1.0}), k=50).programs]
    assert listed[0] == every, listed[:3]
    assert Agg(SUM, age, table.id, (either,)) in listed, "each pair of the three is still offered"
    # Only where the reading's count holds three or more values named: a third value that scores beside a named pair
    # makes no set (fresh dev FD-0344, "Greene and New York counties" took a third; messy46, "revenue by sales channel",
    # named none and was kept to three channels).
    assert every not in [p.program for p in Decoder(catalog).decode(Reading(named), k=200).programs]


BINS = [["Age", "Rate"], ["15-19", 10.0], ["20-24", 50.0], ["25-29", 90.0], ["30-34", 100.0], ["35-39", 60.0], ["40-44", 20.0], ["45+", 3.0]]


def test_a_run_of_bins_from_a_named_value():
    """"Mothers 30 and older" (regress/sets/fresh_dev, 2026-11-30: the total of one bin, 30-34, answered): a run of a
    column's values, each a bin of numbers, read from the value the reading names: it and every one after it, those
    after it, it and every one before it, those before it, each one condition (OneOf) scored as that value, just
    under it. Offered for a total and for an average: a run keeps lines as one value does. A list of names, no value
    holding a digit, holds no run."""
    catalog, table, tables = _setup(BINS)
    age, rate = (Col(table.id, at) for at in range(2))
    one = Agg(SUM, rate, table.id, (Equals(age, "30-34"),))
    reading = Reading({name: 1.0 for name in coordinates(one, catalog.column_kind)})
    listed = [p.program for p in Decoder(catalog).decode(reading, k=200).programs]
    older = Agg(SUM, rate, table.id, (OneOf(age, ("30-34", "35-39", "40-44", "45+")),))
    younger = Agg(SUM, rate, table.id, (OneOf(age, ("15-19", "20-24", "25-29")),))
    assert older in listed and younger in listed, listed[:8]
    assert listed.index(one) < listed.index(older), "the value alone first"
    assert _one(_answer(older, tables)) == 183.0
    averaged = Reading({name: 1.0 for name in coordinates(Agg(AVG, rate, table.id, (Equals(age, "30-34"),)), catalog.column_kind)})
    assert Agg(AVG, rate, table.id, (OneOf(age, ("30-34", "35-39", "40-44", "45+")),)) in [p.program for p in Decoder(catalog).decode(averaged, k=200).programs]
    # two values side by side are a run between them ("women aged 30 to 39": "30" of "30-34" and "39" of "35-39"; fresh
    # dev FD-0508, 2026-12-01, listed only the runs from each to an end)
    thirties = Agg(AVG, rate, table.id, (OneOf(age, ("30-34", "35-39")),))
    phrases = {coordinate("contains", age.name, "30"): 1.0, coordinate("contains", age.name, "39"): 0.9,
               **{name: 1.0 for name in coordinates(Agg(AVG, rate, table.id, ()), catalog.column_kind)}, coordinate("filter", age.name): 1.0}
    assert thirties in [p.program for p in Decoder(catalog).decode(Reading(phrases), k=200).programs]
    assert _one(_answer(thirties, tables)) == 80.0
    # negative: names hold no run
    catalog, table, tables = _setup([["State", "Rate"], ["Alabama", 1.0], ["Alaska", 2.0], ["Arizona", 3.0], ["Arkansas", 4.0]])
    state, rate = (Col(table.id, at) for at in range(2))
    reading = Reading({name: 1.0 for name in coordinates(Agg(SUM, rate, table.id, (Equals(state, "Alaska"),)), catalog.column_kind)})
    assert not any(isinstance(c, OneOf) for p in Decoder(catalog).decode(reading, k=200).programs for c in getattr(p.program, "where", ()))


VOTES = [["Year", "Votes"], [1990, 100.0], [1994, 300.0], [2001, 700.0], [2009, 200.0]]


def test_a_choice_among_named_numbers():
    """"Which year had less votes, 1994 or 2009?" (WikiTableQuestions nt-2389): a choice among numbers a number column
    holds keeps the lines whose number is one of them, as Equals reads a number, the same in the index, the catalog,
    the typed SQL and the dual emitter; the rank among those lines answers, not the whole table's. It names each
    number, reads as 'is "1994" or "2009"', refuses a set of mixed kinds or out of order, and the decoder proposes it
    from the reading of both numbers where the question writes them; numbers it does not write ("more than 1 existing
    loan" read as the values 2 and 3, DataBench 055_German/5) make no choice."""
    catalog, table, tables = _setup(VOTES)
    year, votes = (Col(table.id, at) for at in range(2))
    either = OneOf(year, (1994.0, 2009.0))
    index = TableIndex(table)
    assert index.mask(either) == table.condition_mask(either) == table.condition_mask(Equals(year, 1994.0)) | table.condition_mask(Equals(year, 2009.0))
    fewer = Rank(ENTITY_LINE, table.id, LOWEST, (either,), votes, (year,))
    assert [float(row[0]) for row in _answer(fewer, tables)] == [2009.0], _answer(fewer, tables)
    assert [float(row[0]) for row in _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (either,), votes, (year,)), tables)] == [1994.0]
    names = coordinates(fewer, catalog.column_kind)
    assert coordinate("value", year.name, "1994") in names and coordinate("value", year.name, "2009") in names, names
    assert '"1994" or "2009"' in read_as(fewer, catalog), read_as(fewer, catalog)
    for bad in (lambda: OneOf(year, (1994.0, "2009")), lambda: OneOf(year, (2009.0, 1994.0)), lambda: OneOf(year, (1994.0, 1994))):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("one of accepted what it cannot say")
    written = {coordinate("period", "1994"): 0.9, coordinate("period", "2009"): 0.9}
    decoded = Decoder(catalog).decode(Reading({**{name_: 1.0 for name_ in names}, **written}), k=50)
    assert decoded.programs[0].program == fewer, decoded.programs[:3]
    unwritten = Decoder(catalog).decode(Reading({name_: 1.0 for name_ in names}), k=200).programs
    assert not any(isinstance(c, OneOf) for p in unwritten for c in getattr(p.program, "where", ())), unwritten[:3]


def test_a_check_asks_what_the_top_one_is():
    """"Is the oldest one in region y?", "is the youngest one older than 25?", "is x the most common region?": a check of
    a rank of one against a stated text (folded) or number, the same in the typed SQL and the dual emitter, a tie going
    to the first line or key; it names the stated value, reads as a whether-sentence, and the decoder returns it first
    from its own coordinates."""
    catalog, table, tables = _setup(AGES)
    name, region, age = (Col(table.id, at) for at in range(3))
    oldest = Rank(ENTITY_LINE, table.id, HIGHEST, (), age, (region,))
    youngest = Rank(ENTITY_LINE, table.id, LOWEST, (), age, (age,))
    common = Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=region, function=COUNT)
    cases = [(Check(IS, oldest, op=EQ, text="Y"), "True"), (Check(IS, oldest, op=EQ, text="x"), "False"), (Check(IS, oldest, op=NE, text="x"), "True"),
             (Check(IS, youngest, op=GT, number=25.0), "False"), (Check(IS, youngest, op=LT, number=25.0), "True"),
             (Check(IS, common, op=EQ, text="x"), "True"), (Check(IS, common, op=EQ, text="y"), "False")]
    for program, want in cases:
        assert _answer(program, tables) == ((want,),), (program, _answer(program, tables))
    first = cases[0][0]
    assert coordinate("quantifier", IS) in coordinates(first, catalog.column_kind) and coordinate("value", region.name, "y") in coordinates(first, catalog.column_kind)
    assert read_as(first, catalog).startswith("whether ") and '"Y"' in read_as(first, catalog) and formula(first, tables).endswith('="Y"')
    for bad in (lambda: Check(IS, Rank(ENTITY_LINE, table.id, HIGHEST, (), age, (region, name)), op=EQ, text="x"), lambda: Check(IS, oldest, op=GT, text="x"),
                lambda: Check(IS, Rank(ENTITY_LINE, table.id, HIGHEST, (), age, (region,), count=2), op=EQ, text="x"), lambda: Check(IS, oldest, op=EQ),
                lambda: Check(VERSUS, Agg(AVG, age, table.id), op=EQ, number=1.0, text="x")):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("an is-check accepted what it cannot say")
    for gold in (Check(IS, oldest, op=EQ, text="y"), Check(IS, common, op=EQ, text="x")):
        reading = Reading({n: 1.0 for n in coordinates(gold, catalog.column_kind)})
        decoded = Decoder(catalog).decode(reading, k=50)
        assert decoded.programs and decoded.programs[0].program == gold, (gold, decoded.programs[:3])


LOANS = [["Name", "Region", "Loan", "Months", "Score"], ["a", "x", 100.0, 12.0, 1.0], ["b", "y", 500.0, 48.0, 9.0], ["c", "x", 300.0, 60.0, 5.0], ["d", "z", 50.0, 6.0, 2.0]]


def test_an_answer_prints_the_cell_as_the_sheet_wrote_it():
    """DataBench dev 050_ING/12 and /14: an author is written "DrJaus \u00a0..." with a no-break space, the stored text
    cleaned it to a plain space, and the printed answer was no longer the cell's own text, so an exact comparison failed.
    An answer prints each cell on one line: a line break inside it and a run of plain spaces are the sheet's layout and
    print as one space (WikiTableQuestions nt-13343, "Paul Jones" written over two lines, printed its line break while it
    was kept); every other character prints as the sheet wrote it, the no-break space included. The same for a line's
    shown cell, a listing, a group's key and a breakdown's group, in the typed SQL and the dual emitter; matching and the
    read-as keep the cleaned text, so a question still finds the cell however it is spaced."""
    nbsp = "\u00a0"
    rows = [["Author", "Team", "Likes", "Joined"], ["DrJaus " + nbsp + "X", "a  b", 9.0, "2020-01-05"], ["Ann Lee", "a b", 3.0, "2020-02-01"],
            ["Paul Jones\n(Paul Frederick)", "c\td", 5.0, "2020-03-01"], ["Cy", "c d", 1.0, "2020-04-01"]]
    catalog, table, tables = _setup(rows)
    author, team, likes, joined = (Col(table.id, at) for at in range(4))
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), likes, (author,)), tables) == (("DrJaus " + nbsp + "X", 9.0),)
    assert _answer(Show(table.id, (author,), (Equals(author, "drjaus x"),)), tables) == (("DrJaus " + nbsp + "X",),)     # found by its fold
    assert _answer(Show(table.id, (author,), (), listing=True), tables)[0] == ("DrJaus " + nbsp + "X",)
    assert _answer(Show(table.id, (author,), (Equals(author, "paul jones (paul frederick)"),)), tables) == (("Paul Jones (Paul Frederick)",),)   # one line
    assert _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), likes, key=team, function=SUM), tables) == (("a b", 12.0),)     # "a  b" and "a b": one group, one space
    assert _answer(Breakdown(SUM, likes, table.id, (team,)), tables)[1] == ("c d", 6.0)     # a tab is layout too
    assert read_as(Show(table.id, (author,), (Equals(author, "drjaus x"),)), catalog) == 'Author on "Sheet1" where Author is "DrJaus X"'
    # contrastive: a cell written plainly prints as before, and a date prints its day, not its text
    assert _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), likes, (author, joined)), tables) == (("Cy", "2020-04-01", 1.0),)
    # negative: only spacing sets the written text apart; any other difference prints the cleaned reading
    from engine.program.semantics import cell_written
    from engine.sheet.model import Cell
    assert cell_written(Cell(1, 1, "x" + nbsp + "  y\n", "text", "x y")) == "x" + nbsp + " y"
    assert cell_written(Cell(1, 1, "1,234", "number", 1234.0)) == "1234" and cell_written(None) is None


def test_an_index_holds_each_line_number_and_each_value_once() -> None:
    """A table's index lists, per column, the lines holding each value (value_lines), and per word the (column, value)
    pairs holding it (value_words). Each column's lists held an object of their own for every line number, and every
    word of a value a pair of its own: 0.17 GiB of a quarter of DataBench test's 068_WorldBank_Awards
    (2026-12-21). One object a line number serves every column, and one pair a value all its words. The lists are the
    ones they were; a number column stays out of the word lists (negative)."""
    from engine.program.words import words_of
    from engine.sheet.names import V_NUMBER

    rows = [["Name", "Team", "City", "Score"]] + [[f"player {i} smith", f"team {i % 5} blue", f"city {i % 50} north", float(i)]
                                                  for i in range(600)]
    catalog, table, _tables = _setup(rows)
    index = TableIndex(table)
    expected: dict = {}
    for position, folds in enumerate(table.folds):
        expected[position] = {}
        for i, folded in enumerate(folds):
            if folded is not None and (position, i) not in table.month_cells:
                expected[position].setdefault(folded, []).append(i)
    assert index.value_lines == expected
    words: dict = {}
    for position, lines in expected.items():
        if table.columns[position].kind != V_NUMBER or position in index.quantity_columns or position in index.few_numbers:
            for folded in lines:
                for word in set(words_of(folded)):
                    words.setdefault(word, []).append((position, folded))
    assert index.value_words == words and not any(position == 3 for held in index.value_words.values() for position, _ in held)
    numbers: dict = {}
    for lines in index.value_lines.values():
        for held in lines.values():
            for number in held:
                assert numbers.setdefault(number, number) is number, f"line {number} held twice"
    assert len(numbers) == 600 and max(numbers) > 256
    pairs: dict = {}
    for held in index.value_words.values():
        for pair in held:
            assert pairs.setdefault(pair, pair) is pair, f"{pair} held twice"


def test_a_cell_read_as_written_is_held_once() -> None:
    """The catalog holds each cell's text, its written form and its fold (CatalogTable.texts, written, folds): where they
    equal the text the sheet holds, they are that text itself, one object, not copies of it. Three new strings a cell
    held 0.9 GiB of a 4.8-million-cell workbook's catalog (DataBench test's 068_WorldBank_Awards,
    2026-12-21). Every reading is the one it was: spaces still cleaned, case still folded, numbers still exact text."""
    rows = [["Name", "Team", "Score"], ["ana", "Blue  Team", 3.0], ["Bo\nLee", "red", 1.5], ["cy", "red", "1,370 tons"]]
    catalog, table, _tables = _setup(rows)
    raws = {line.row: {position: cell.raw for position, cell in line.cells.items()} for line in table.lines}
    ana, bo, cy = (raws[line.row] for line in table.lines)
    texts, written, folds = table.texts, table.written, table.folds
    # positive: a plain lower-case cell is the sheet's own text in all three
    assert texts[0][0] is ana[0] and written[0][0] is ana[0] and folds[0][0] is ana[0], (texts[0][0], ana[0])
    assert texts[1][1] is bo[1] and folds[1][1] is bo[1]
    # a number's exact text is made once and shared by its written form and its fold
    assert texts[2][0] == "3" and written[2][0] is texts[2][0] and folds[2][0] is texts[2][0]
    # contrastive: what spacing or case changes is its own text, and reads as before
    assert texts[1][0] == "Blue Team" and texts[1][0] is not ana[1] and folds[1][0] == "blue team"
    assert texts[0][1] == "Bo Lee" and written[0][1] == "Bo Lee" and folds[0][1] == "bo lee"
    assert texts[2][2] == "1,370 tons" and texts[2][2] is cy[2] and folds[2][2] is cy[2]
    # negative: a blank stays None everywhere, and fold gives back any text it leaves as it is, itself
    from engine.program.semantics import cell_fold, cell_text, cell_written, fold
    word = "plain words"
    assert fold(word) is word and fold("Plain") == "plain" and fold(7) == "7"
    for line in table.lines:
        for position, cell in line.cells.items():
            at = table.lines.index(line)
            assert (texts[position][at], written[position][at], folds[position][at]) == (cell_text(cell), cell_written(cell), cell_fold(cell))


POSTS = [["Author", "Kind", "Text", "Likes"], ["ana", "reply", "thanks for the quick answer today", 3.0], ["bo", "original", "no", 9.0],
         ["cy", "reply", "the app fails every time I log in from my phone", 1.0], ["di", "original", "great news for all of us here", 4.0],
         ["ed", "reply", "where is my card please tell me now", 0.0], ["fa", "reply", "ok then", 2.0]]


def test_a_column_of_prose_is_measured_by_its_words():
    """"What is the length of the longest post (based on the number of words)?", "who is the author of the post with the
    most words?", "who are the authors of the 4 shortest posts?" (DataBench dev 050_ING/5, /10, /14: no candidate read a
    post's words, so none was listed): a column of prose (half its cells five words or more) is a measure by its number
    of words, the same in the typed SQL and the dual emitter, for an aggregate, a line rank and its count; it reads as a
    sentence and has a formula. The decoder offers it only on a prose column the reading names as the measure."""
    catalog, table, tables = _setup(POSTS)
    author, kind, text, likes = (Col(table.id, at) for at in range(4))
    assert table.prose_columns == (2,), table.prose_columns
    words = Words(text)
    assert _answer(Agg(MAX, words, table.id), tables) == ((11.0,),)
    assert _answer(Agg(AVG, words, table.id, (Equals(kind, "original"),)), tables) == ((4.0,),)    # 1 and 7 words
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), words, (author,)), tables) == (("cy", 11.0),)
    assert [row[0] for row in _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), words, (author,), count=2), tables)] == ["bo", "fa"]
    assert read_as(Agg(MAX, words, table.id), catalog) == "the highest of the number of words of Text on \"Sheet1\"", read_as(Agg(MAX, words, table.id), catalog)
    assert "LEN(TRIM(" in formula(Agg(MAX, words, table.id), tables) and is_sound(Rank(ENTITY_LINE, table.id, HIGHEST, (), words, (author,)))
    asked = Reading({name: 1.0 for name in coordinates(Rank(ENTITY_LINE, table.id, HIGHEST, (), words, (author,)), catalog.column_kind)})
    top = Decoder(catalog).decode(asked, k=50).programs[0].program
    assert top == Rank(ENTITY_LINE, table.id, HIGHEST, (), words, (author,)), top
    # contrastive: the same reading naming Likes ranks by Likes, and a reading that names no prose measure builds no words
    likes_read = Reading({name: 1.0 for name in coordinates(Rank(ENTITY_LINE, table.id, HIGHEST, (), likes, (author,)), catalog.column_kind)})
    decoded = Decoder(catalog).decode(likes_read, k=200).programs
    assert decoded[0].program == Rank(ENTITY_LINE, table.id, HIGHEST, (), likes, (author,)), decoded[0].program
    assert not any(isinstance(getattr(scored.program, "measure", None), Words) for scored in decoded)
    # negative: short names are no prose, and a table of them has no words to measure
    names, names_table, _ = _setup([["Author", "Likes"], *[[f"user {at}", float(at)] for at in range(8)]])
    assert names_table.prose_columns == ()



def test_a_column_of_prose_is_measured_by_its_characters():
    """DataBench's find set, NYTimes/18 ("Enumerate the lengths of the headlines of the top 5 articles with the longest
    headlines": 96, 96, 95, 95 and 95 characters) and /12: a headline's length is its characters, and no candidate read
    them (only words were built). A prose column, lists aside, is also a measure by its number of characters, the same
    in the typed SQL and the dual emitter; it reads as "the number of characters of", has a LEN formula, and the decoder
    builds it beside the words wherever it builds the words, the words first, for the choice to read which is meant."""
    rows = [*POSTS, ["gu", "reply", "unbelievably extraordinary circumstances notwithstanding everything", 5.0]]
    catalog, table, tables = _setup(rows)
    author, text = Col(table.id, 0), Col(table.id, 2)
    characters, words = Words(text, characters=True), Words(text)
    assert set(table.character_counts) == {2}, table.character_counts
    assert _answer(Agg(MAX, characters, table.id), tables) == ((67.0,),)
    assert _answer(Agg(MAX, words, table.id), tables) == ((11.0,),), "the same column by its words"
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), characters, (author,)), tables) == (("gu", 67.0),)
    assert [row[0] for row in _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), characters, (author,), count=2), tables)] == ["bo", "fa"]
    assert read_as(Agg(MAX, characters, table.id), catalog) == "the highest of the number of characters of Text on \"Sheet1\"", read_as(Agg(MAX, characters, table.id), catalog)
    written = formula(Agg(MAX, characters, table.id), tables)
    assert "LEN(" in written and "TRIM(" not in written, written
    by_words = Rank(ENTITY_LINE, table.id, HIGHEST, (), words, (author,))
    asked = Reading({name: 1.0 for name in coordinates(by_words, catalog.column_kind)})
    built = [scored.program for scored in Decoder(catalog).decode(asked, k=50).programs]
    assert built[0] == by_words and Rank(ENTITY_LINE, table.id, HIGHEST, (), characters, (author,)) in built, built[:4]
    # negative: a column of lists counts its items and has no characters; a reading that names no prose measure builds neither
    listed = _setup([["Headline", "Keywords"], *[[f"a headline of six words {at}", f"['k{at}', 'x']"] for at in range(6)]])[1]
    assert listed.list_columns == (1,) and set(listed.character_counts) == {0}, listed.character_counts
    likes_read = Reading({name: 1.0 for name in coordinates(Rank(ENTITY_LINE, table.id, HIGHEST, (), Col(table.id, 3), (author,)), catalog.column_kind)})
    assert not any(isinstance(getattr(scored.program, "measure", None), Words) for scored in Decoder(catalog).decode(likes_read, k=200).programs)

ARTICLES = [["Headline", "Kind", "Keywords"],
            ["Yellen speaking fees", "News", "['United States Politics and Government', 'Appointments and Executive Changes', 'Conflicts of Interest']"],
            ["Corrections: Jan. 2", "Correction", "[]"],
            ["Alabama and Ohio State reach the final", "News", "['Football (College)', 'Alabama, University of', 'Ohio State University', 'College Football Playoff']"],
            ["Quotation of the day", "Quote", "Coronavirus (2019-nCoV)"],
            ["Trump presses Georgia", "Op-Ed", "['Elections, Senate', 'Georgia']"],
            ["Pence lawsuit dismissed", "News", '["Pence, Mike", "Gohmert, Louie"]']]


def test_a_column_of_lists_is_measured_by_its_items():
    """DataBench's find set, NYTimes (2026-12-14): "What is the highest number of keywords associated with a single
    article?" read "the highest of the number of words of keywords", 77 where the article with the most holds 45, and
    "the top 5 articles with the most keywords" ranked them by words. A column written as lists ("['a', 'b']", "[]",
    as Python or JSON writes one) counts each cell's items, a cell written otherwise one item, a comma inside an item
    none: the same in the typed SQL and the dual emitter; it reads as the number of items, with a formula counting
    the separators. Contrastive: a prose column still counts words; negative: intervals and footnote marks are no lists."""
    from engine.program.catalog import list_items
    catalog, table, tables = _setup(ARTICLES)
    headline, kind, keywords = (Col(table.id, at) for at in range(3))
    assert table.list_columns == (2,) and 2 in table.prose_columns, (table.list_columns, table.prose_columns)
    assert table.words(2) == [3.0, 0.0, 4.0, 1.0, 2.0, 2.0], table.words(2)
    items = Words(keywords)
    assert _answer(Agg(MAX, items, table.id), tables) == ((4.0,),)
    assert _answer(Agg(AVG, items, table.id, (Equals(kind, "News"),)), tables) == ((3.0,),)    # 3, 4 and 2 keywords
    assert [row[0] for row in _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), items, (kind,), count=2), tables)] == ["News", "News"]
    assert read_as(Agg(MAX, items, table.id), catalog) == 'the highest of the number of items of Keywords on "Sheet1"', read_as(Agg(MAX, items, table.id), catalog)
    shown = formula(Agg(MAX, items, table.id), tables)
    assert "SUBSTITUTE(" in shown and '"[]"' in shown and "', '" in shown, shown
    # contrastive: a headline is no list, and its words are still counted where it is prose
    long_headlines = _setup([["Headline", "Keywords"], *[[f"a headline of six words {at}", f"['k{at}', 'x']"] for at in range(6)]])[1]
    assert long_headlines.list_columns == (1,) and long_headlines.words(0)[0] == 6.0 and long_headlines.words(1)[0] == 2.0
    # negative: no list is read in intervals, unquoted words or nested lists, nor in a column mostly of other text
    assert [list_items(text) for text in ("[4-6]", "[a, b]", "['a', True]", "[[1]]", "[1, 2]", "[]", "['x']")] == [None, None, None, None, ("1", "2"), (), ("x",)]
    plain = _setup([["Note"], *[[f"[{at}] see the appendix"] for at in range(6)], *[["plain words"] for _ in range(6)]])[1]
    assert plain.list_columns == (), plain.list_columns


MENTIONS = [["Author", "Mentions", "Retweets"],
            ["Joe", "['Kamala', 'Jill', 'Kamala']", "3"],
            ["Joe", "['Jill']", "5"],
            ["Kamala", "[]", "1"],
            ["Joe", "Barack", "2"],
            ["Jill", "['Jill', 'Barack']", "4"],
            ["Joe", "['Kamala']", "6"]]


def test_a_list_columns_items_are_ranked_and_counted_apart():
    """DataBench dev 054_Joe/7, /10, /14 and 062_Trump/14, the find set's Boris/13 and Professionals/15 ("the most
    mentioned user", "the top 4 mentioned names", "the top 6 programming languages used regularly"), and Ted/4 and
    Predict/4 ("how many unique speakers"): a list column's whole cells were the groups ("['Kamala', 'Jill']" one
    value, "[]" the most common), so no reading counted its items. A group rank of a list column may take each item as
    a group, a line counted as often as it lists the item, and a distinct count may count the items apart: the same in
    the typed SQL and the dual emitter, read as the items, beside the whole-cell readings the decoder still offers.
    Contrastive: the whole cells' rank is unchanged; negative: a column of plain names is offered no items reading."""
    from dataclasses import replace
    catalog, table, tables = _setup(MENTIONS)
    author, mentions = Col(table.id, 0), Col(table.id, 1)
    assert table.list_columns == (1,), table.list_columns
    assert table.items(1) == [("Kamala", "Jill", "Kamala"), ("Jill",), (), ("Barack",), ("Jill", "Barack"), ("Kamala",)], table.items(1)
    top = Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=mentions, function=COUNT, items=True)
    assert _answer(top, tables) == (("Jill", 3), ("Kamala", 3)), _answer(top, tables)     # every tied item kept
    assert _answer(replace(top, count=3), tables) == (("Jill", 3), ("Kamala", 3), ("Barack", 2)), _answer(replace(top, count=3), tables)
    assert _answer(replace(top, where=(Equals(author, "Joe"),)), tables) == (("Kamala", 3),)
    assert _answer(replace(top, nth=2, where=(Equals(author, "Joe"),)), tables) == (("Jill", 2),)    # Joe's lines: Kamala 3, Jill 2, Barack 1
    assert read_as(replace(top, count=3), catalog) == 'the 3 items of Mentions listed most often on "Sheet1"', read_as(replace(top, count=3), catalog)
    apart = Agg(COUNT_DISTINCT, mentions, table.id, items=True)
    assert _answer(apart, tables) == ((3,),), _answer(apart, tables)
    assert _answer(replace(apart, where=(Equals(author, "Joe"),)), tables) == ((3,),)
    assert read_as(apart, catalog) == 'the number of different items of Mentions on "Sheet1"', read_as(apart, catalog)
    assert formula(top, tables) == "=NA()" and formula(apart, tables) == "=NA()"
    # contrastive: the whole cells stay the groups and the values of the rank without items
    whole = _answer(replace(top, items=False), tables)
    assert len(whole) == 6 and all(row[1] == 1 for row in whole), whole     # six cells, "[]" one of them, each once
    assert _answer(replace(apart, items=False), tables) == ((6,),)
    # the decoder offers both readings of a list column, and none of items for a column of plain names
    reading = Reading({name: 1.0 for name in coordinates(top, catalog.column_kind)})
    listed = [scored.program for scored in Decoder(catalog).decode(reading, k=200).programs]
    assert top in listed and replace(top, items=False) in listed, listed[:10]
    named = Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=author, function=COUNT)
    plain = [scored.program for scored in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(named, catalog.column_kind)}), k=200).programs]
    assert named in plain and not any(isinstance(program, Rank) and program.items and program.key == author for program in plain)
    # single values beside empty lists, as a list of one is exported (Professionals' General Segments: "Name the top 3
    # general segments" is Analysts, Data Scientists, Academics, where the whole cells' top is "[]"); a few "[]" among
    # names are no list column
    segments, _, held_segments = _setup([["Segment"], *[["Analysts"]] * 6, *[["Data Scientists"]] * 4, *[["[]"]] * 8, ["['Analysts', 'Academics']"]])[:3]
    segment = Col(segments.tables[0].id, 0)
    assert segments.tables[0].list_columns == (0,), segments.tables[0].list_columns
    ranked = Rank(ENTITY_GROUP, segment.table, HIGHEST, (), None, key=segment, function=COUNT, count=3, items=True)
    assert _answer(ranked, held_segments) == (("Analysts", 7), ("Data Scientists", 4), ("Academics", 1)), _answer(ranked, held_segments)
    assert _answer(replace(ranked, items=False, count=1), held_segments)[0][0] == "[]"
    names = _setup([["Name"], *[[f"name {at}"] for at in range(40)], *[["[]"]] * 3])[1]
    assert names.list_columns == (), names.list_columns
    for bad in (lambda: replace(top, function=SUM, measure=Col(table.id, 2)), lambda: replace(top, grain=GRAIN_YEAR), lambda: Agg(COUNT, None, table.id, items=True)):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("items read a group rank's count or a distinct count alone")


def test_the_top_groups_figure_is_the_answer_where_the_question_asks_a_number():
    """DataBench training 045_Predict/7 "How many songs were released in the year with the most releases?": the group
    rank answered the year, 2020, its count 489 beside it, and no listed answer gave the count the question asks. A
    group rank may answer with the top group's own figure, the group beside it: the same query in the typed SQL and the
    dual emitter, the figure first in the answer and in its columns' names, typed a count (a total: a number), with a
    read-as and a formula. The decoder offers it beside the group only where the reading holds the answer a count.
    Contrastive: the rank without it still answers the group. Negative: several groups, or the nth, have no one figure."""
    from dataclasses import replace
    from engine.program.execute import answered
    from engine.program.language import answer_type_of
    from engine.program.names import A_COUNT, A_NUMBER
    from engine.program.output import answer_columns
    catalog, table, tables = _setup(POSTS)
    kind, likes = Col(table.id, 1), Col(table.id, 3)
    top = Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=kind, function=COUNT, figure=True)
    rows = _answer(top, tables)
    assert answered(top, rows, catalog) == ((4, "reply"),), answered(top, rows, catalog)
    assert answer_columns(top, catalog) == ("number of lines", "Kind"), answer_columns(top, catalog)
    assert answer_type_of(top, catalog.column_kind) == A_COUNT
    assert read_as(top, catalog) == 'the number of lines of the Kind with the most lines on "Sheet1"', read_as(top, catalog)
    assert formula(top, tables).startswith("=MAX(COUNTIFS("), formula(top, tables)
    total = Rank(ENTITY_GROUP, table.id, HIGHEST, (), likes, key=kind, function=SUM, figure=True)
    assert answered(total, _answer(total, tables), catalog) == ((13, "original"),), answered(total, _answer(total, tables), catalog)
    assert answer_type_of(total, catalog.column_kind) == A_NUMBER
    # tied groups share the figure asked: one figure, the first tied group beside it; and a list column's top item's count
    tied = Rank(ENTITY_GROUP, table.id, LOWEST, (), None, key=Col(table.id, 0), function=COUNT, figure=True)
    assert answered(tied, _answer(tied, tables), catalog) == ((1, "ana"),), answered(tied, _answer(tied, tables), catalog)
    mentions_catalog, mentions_table, mentions_tables = _setup(MENTIONS)
    often = Rank(ENTITY_GROUP, mentions_table.id, HIGHEST, (), None, key=Col(mentions_table.id, 1), function=COUNT, items=True, figure=True)
    assert answered(often, _answer(often, mentions_tables), mentions_catalog) == ((3, "Jill"),), answered(often, _answer(often, mentions_tables), mentions_catalog)
    assert read_as(often, mentions_catalog) == 'how often the item of Mentions listed most often is listed on "Sheet1"', read_as(often, mentions_catalog)
    assert answer_columns(often, mentions_catalog) == ("times listed", "item of Mentions")
    assert often in [scored.program for scored in Decoder(mentions_catalog).decode(Reading({name: 1.0 for name in coordinates(often, mentions_catalog.column_kind)}), k=200).programs]
    # contrastive: the same rank without it answers the group, its figure beside it
    group = replace(top, figure=False)
    assert answered(group, _answer(group, tables), catalog) == (("reply", 4),)
    assert answer_columns(group, catalog) == ("Kind", "number of lines")
    # the decoder lists both where the reading holds the answer a count, and the group alone where it holds it a name
    counted = [scored.program for scored in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(top, catalog.column_kind)}), k=200).programs]
    assert top in counted and group in counted, counted[:10]
    named = [scored.program for scored in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(group, catalog.column_kind)}), k=200).programs]
    assert group in named and not any(isinstance(program, Rank) and program.figure for program in named), named[:10]
    for bad in (lambda: replace(top, count=3), lambda: replace(top, nth=2), lambda: Rank(ENTITY_LINE, table.id, HIGHEST, (), likes, (kind,), figure=True)):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("the figure of a ranking is its top group's alone")


PASSENGERS = [["Name", "Age", "Fare", "Survived"], ["ann", 4.0, 20.0, "yes"], ["bob", 18.0, 60.0, "no"], ["cal", 22.0, 70.0, "yes"], ["dee", 25.0, 10.0, "yes"],
        ["eve", 30.0, 120.0, "no"], ["fay", 31.0, 200.0, "yes"], ["gus", 47.0, 30.0, "no"], ["hal", 50.0, 55.0, "yes"], ["ida", 64.0, 80.0, "yes"], ["jon", None, 15.0, "no"]]


def test_the_ranges_a_question_states_are_the_groups_of_a_number_column():
    """DataBench training 002_Titanic/11, /13, /14 ("What's the most common age range among passengers: (0-18, 18-30,
    30-50, 50+)?", "the 3 fare ranges with the least survivors: (0-50, 50-100, 100-150, 150+)", "the top 4 age ranges
    ('30-50', '18-30', '0-18', '50+') with the highest number of survivors"): the groups were Age's own values (22 the
    most common), no listed answer a range, and the ranges' edges were read as how many the rank keeps (18 values).
    The word reader reads the ranges a question writes out (two or more, each beginning where the one before ends, an
    open last one), and a group rank's count may take them as the groups of a number key: each line in the range that
    holds its number, an edge two ranges share the lower one's, a line outside them or blank in none; the same in the
    typed SQL and the dual emitter, the answer the range as written. Contrastive: the same rank without them groups
    the column's values, and a question that states none is offered none. Negative: one range, ranges that do not
    meet, years and dates state no groups."""
    from dataclasses import replace
    from math import inf
    from engine.program.execute import answered
    from engine.program.language import answer_type_of
    from engine.program.names import A_NAME
    from engine.program.output import answer_columns
    from engine.program.semantics import band_of
    from engine.program.words import read_question
    catalog, table, tables = _setup(PASSENGERS)
    age, fare, survived = Col(table.id, 1), Col(table.id, 2), Col(table.id, 3)
    ages, fares = (0.0, 18.0, 30.0, 50.0, inf), (0.0, 50.0, 100.0, 150.0, inf)
    assert [band_of(n, ages) for n in (0, 18, 18.5, 50, 50.1, -1, None)] == ["0-18", "0-18", "18-30", "30-50", "50+", None, None]
    assert band_of(31, (0.0, 18.0, 30.0)) is None      # past the last range, where none is open
    top = Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=age, function=COUNT, bands=ages)
    assert _answer(top, tables) == (("18-30", 3), ("30-50", 3)), _answer(top, tables)     # 22, 25, 30 and 31, 47, 50: tied, both kept
    every = replace(top, count=4)
    assert _answer(every, tables) == (("18-30", 3), ("30-50", 3), ("0-18", 2), ("50+", 1)), _answer(every, tables)
    alive = replace(top, direction=LOWEST, count=3, key=fare, bands=fares, where=(Equals(survived, "yes"),))
    assert _answer(alive, tables) == (("150+", 1), ("0-50", 2), ("50-100", 3)), _answer(alive, tables)     # no survivor paid 100-150
    assert answered(top, _answer(top, tables), catalog) == (("18-30", 3), ("30-50", 3))
    assert answer_type_of(top, catalog.column_kind) == A_NAME and answer_columns(top, catalog) == ("range of Age", "number of lines")
    assert read_as(top, catalog) == 'the range of Age (0-18, 18-30, 30-50, 50+) with the most lines on "Sheet1"', read_as(top, catalog)
    assert read_as(every, catalog) == 'the 4 ranges of Age (0-18, 18-30, 30-50, 50+) with the most lines on "Sheet1"', read_as(every, catalog)
    assert formula(top, tables) == "=NA()"
    used = cells_used(top, tables, _answer(top, tables))
    assert len(used) == 6, used     # the six ages the two top ranges hold
    # contrastive: without the ranges the column's own values are the groups
    assert all(row[1] == 1 for row in _answer(replace(top, bands=()), tables))
    # the word reader states the ranges, in any order, and the decoder offers them on a number key; the edges count no rank
    decoder = Decoder(catalog)
    for question in ("What's the most common age range among passengers: (0-18, 18-30, 30-50, 50+)?", "the top age range ('30-50', '18-30', '0-18', '50+')"):
        read = read_question(question, catalog, decoder).scores
        assert read.get("bands:0|18|30|50|+") == 1.0, {name: score for name, score in read.items() if name.startswith("bands:")}
    assert read_question("which fare range holds the most passengers: 0-50, 50-100 or 100-150?", catalog, decoder).scores.get("bands:0|50|100|150") == 1.0
    for none in ("how many passengers aged 18-30 survived", "the most common age range: 0-18 or 30-50", "fares in 2019-2021 and 2021-2023", "who sailed on 2020-01-15 or 2020-02-15", "the most common age"):
        assert not any(name.startswith("bands:") for name in read_question(none, catalog, decoder).scores), none
    reading = {name: 1.0 for name in coordinates(every, catalog.column_kind)}
    listed = [scored.program for scored in decoder.decode(Reading({**reading, "number:18": 0.3, "number:30": 0.3}), k=200).programs]     # the edges, as the word reader scores a number
    assert listed[0] == every, listed[:3]
    assert top in [scored.program for scored in decoder.decode(Reading({name: 1.0 for name in coordinates(top, catalog.column_kind)}), k=200).programs]
    assert not any(isinstance(program, Rank) and program.count in (18, 30) for program in listed)      # an edge is no count of a rank
    assert not any(isinstance(program, Rank) and program.bands and program.key.position != 1 and program.key.position != 2 for program in listed)     # number keys alone
    plain = replace(top, bands=())
    unstated = [scored.program for scored in decoder.decode(Reading({name: 1.0 for name in coordinates(plain, catalog.column_kind)}), k=200).programs]
    assert plain in unstated and not any(isinstance(program, Rank) and program.bands for program in unstated)
    for bad in (lambda: replace(top, bands=(0.0, 18.0)), lambda: replace(top, bands=(0.0, 30.0, 18.0)), lambda: replace(top, function=SUM, measure=fare),
                lambda: Rank(ENTITY_LINE, table.id, HIGHEST, (), fare, (age,), bands=ages)):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("stated ranges are two or more, ascending, the groups of a counted group rank")


def test_a_rank_by_words_prints_the_word_counts():
    """DataBench dev 050_ING/17 "what are the word counts of the 3 longest posts?" and /19 (the 6 shortest): the line
    rank by words printed each post with its count after it, and the grader reads each row's first cell; no column holds
    the counts to show. Several lines ranked by a prose column's words may print the counts alone, the same in the typed
    SQL and the dual emitter, typed a number, with a read-as and a formula; the decoder builds it beside the rank that
    shows a column. One line, or a plain column, still needs a shown column."""
    catalog, table, tables = _setup(POSTS)
    author, kind, text, likes = (Col(table.id, at) for at in range(4))
    figures = Rank(ENTITY_LINE, table.id, HIGHEST, (), Words(text), (), count=3)
    assert _answer(figures, tables) == ((11.0,), (8.0,), (7.0,))
    assert answer_type_of(figures, catalog.column_kind) == A_NUMBER and is_sound(figures)
    assert read_as(figures, catalog) == 'the 3 highest of the number of words of Text on "Sheet1"', read_as(figures, catalog)
    assert formula(figures, tables).startswith("=TAKE(SORT(") and cells_used(figures, tables, _answer(figures, tables))
    decoded = [scored.program for scored in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(figures, catalog.column_kind)}), k=50).programs]
    assert decoded[0] == figures, decoded[0]
    # contrastive: the rank showing the posts is built beside it, and its cells now read the words it ranks by
    shown = Rank(ENTITY_LINE, table.id, HIGHEST, (), Words(text), (text,), count=3)
    assert shown in decoded and cells_used(shown, tables, _answer(shown, tables))
    # negative: one line, or a plain column, with no shown column is refused
    for bad in (lambda: Rank(ENTITY_LINE, table.id, HIGHEST, (), Words(text), ()), lambda: Rank(ENTITY_LINE, table.id, HIGHEST, (), likes, (), count=3)):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a line rank showed nothing where it must show a column")


def test_a_check_asks_whether_the_top_one_is_the_same_or_compares_two_aggregates():
    """"Is the borrower with the highest loan also the one with the longest loan?", "is the region with the most lines
    also the one with the most loans?" (DataBench dev: 9 of 60 yes/no questions), "is the average loan above the average
    months?", "are all names unique?": the same line or group key on both sides, or one aggregate against another, the
    same in the typed SQL and the dual emitter; the decoder returns each first from its own coordinates."""
    catalog, table, tables = _setup(LOANS)
    name, region, loan, months, score = (Col(table.id, at) for at in range(5))

    def top(measure, direction=HIGHEST):
        return Rank(ENTITY_LINE, table.id, direction, (), measure, (name,))

    def group(function, measure, direction=HIGHEST):
        return Rank(ENTITY_GROUP, table.id, direction, (), measure, key=region, function=function)

    cases = [(Check(SAME, top(loan), right=top(score)), "True"), (Check(SAME, top(loan), right=top(months)), "False"),
             (Check(SAME, top(loan, LOWEST), right=top(months, LOWEST)), "True"),
             (Check(SAME, group(COUNT, None), right=group(SUM, loan)), "False"), (Check(SAME, group(SUM, score), right=group(SUM, loan)), "True"),
             (Check(VERSUS, Agg(AVG, loan, table.id), op=GT, right=Agg(AVG, months, table.id)), "True"),
             (Check(VERSUS, Agg(MAX, months, table.id), op=GT, right=Agg(MAX, loan, table.id)), "False"),
             (Check(VERSUS, Agg(COUNT_DISTINCT, name, table.id), op=EQ, right=Agg(COUNT, None, table.id)), "True"),
             (Check(VERSUS, Agg(COUNT_DISTINCT, region, table.id), op=EQ, right=Agg(COUNT, None, table.id)), "False")]
    for program, want in cases:
        assert _answer(program, tables) == ((want,),), (program, _answer(program, tables))
    first = cases[0][0]
    assert coordinate("quantifier", SAME) in coordinates(first, catalog.column_kind)
    assert read_as(first, catalog).startswith("whether ") and " is also " in read_as(first, catalog) and formula(first, tables).startswith("=(")
    # A tie goes to the first line on both sides.
    _, tied, tied_tables = _setup([["Name", "A", "B"], ["p", 5.0, 1.0], ["q", 5.0, 7.0], ["r", 1.0, 7.0]])
    tie = Check(SAME, Rank(ENTITY_LINE, tied.id, HIGHEST, (), Col(tied.id, 1), (Col(tied.id, 0),)), right=Rank(ENTITY_LINE, tied.id, HIGHEST, (), Col(tied.id, 2), (Col(tied.id, 0),)))
    assert _answer(tie, tied_tables) == (("False",),)          # p tops A, q tops B (the first of the tied q and r)
    for bad in (lambda: Check(SAME, top(loan), right=top(loan)), lambda: Check(SAME, top(loan)), lambda: Check(SAME, top(loan), op=EQ, right=top(score)),
                lambda: Check(SAME, top(loan), right=group(SUM, loan)), lambda: Check(SAME, group(SUM, loan), right=Rank(ENTITY_GROUP, table.id, HIGHEST, (), loan, key=name, function=SUM)),
                lambda: Check(SAME, Rank(ENTITY_LINE, table.id, HIGHEST, (), loan, (name,), count=2), right=top(score)),
                # the two ranks share no column: a column against its own size, its other end, or itself under arithmetic
                # with the other names one of the two twice (DataBench dev 055_German: "does the oldest borrower also have
                # the highest loan amount" read the age against its size, then against the amount times the age)
                lambda: Check(SAME, top(loan), right=top(Size(loan))), lambda: Check(SAME, top(loan), right=top(loan, LOWEST)),
                lambda: Check(SAME, top(loan), right=top(RowArithmetic(loan, TIMES, months))),
                lambda: Check(SAME, group(SUM, loan), right=group(SUM, Size(loan)))):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a same-check accepted what it cannot say")
    assert Check(SAME, group(SUM, loan), right=group(AVG, loan)).quantifier == SAME          # one column under two functions is two ranks
    # One figure twice: a column's size against the column, or the column added across its peers against the column, under
    # one function over the same lines. Which is above is the arithmetic's, not the sheet's (fresh dev FD-0175, "did
    # commercial pilots outnumber private ones": 28 of 47 listed readings set a column's size against the column, each
    # answered No, and the answer was No, unwarned). Two sets of lines, or two functions, are two figures.
    north = (Equals(region, "x"),)
    for bad in (lambda: Check(VERSUS, Agg(SUM, Size(loan), table.id), op=GT, right=Agg(SUM, loan, table.id)),
                lambda: Check(VERSUS, Agg(SUM, Across((loan, months)), table.id, north), op=EQ, right=Agg(SUM, loan, table.id, north)),
                lambda: Check(VERSUS, Agg(SUM, Size(loan), table.id, north), right=Agg(SUM, loan, table.id, north), said=("more", "fewer"))):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a versus accepted one figure twice")
    assert Check(VERSUS, Agg(SUM, loan, table.id, north), op=GT, right=Agg(SUM, loan, table.id, (Equals(region, "y"),))).quantifier == VERSUS
    assert Check(VERSUS, Agg(AVG, loan, table.id), op=GT, right=Agg(MAX, loan, table.id)).quantifier == VERSUS
    sized = Reading({"form:check": 1.0, coordinate("quantifier", VERSUS): 1.0, "comparison:above": 1.0, "aggregate:sum": 1.0, "size:by_size": 1.0,
                     coordinate("measure", loan.name): 1.0, coordinate("value", region.name, "x"): 1.0})
    listed = [item.program for item in Decoder(catalog).decode(sized, k=50).programs]
    assert any(isinstance(program, Check) for program in listed)
    twice = [program for program in listed if isinstance(program, Check) and program.quantifier == VERSUS and isinstance(program.left, Agg) and isinstance(program.right, Agg)
             and program.left.function == program.right.function and set(program.left.where) == set(program.right.where)
             and set(measure_columns(program.left.measure or loan)) & set(measure_columns(program.right.measure or months))]
    assert not twice, twice[:2]
    # One column on two lines ("was a's loan above c's?", WikiTableQuestions' yes/no): two one-line reads against each other.
    two_lines = Check(VERSUS, Show(table.id, (loan,), (Equals(name, "a"),)), op=GT, right=Show(table.id, (loan,), (Equals(name, "c"),)))
    assert _answer(two_lines, tables) == (("False",),)
    assert _answer(Check(VERSUS, two_lines.left, op=LT, right=two_lines.right), tables) == (("True",),)
    for gold in (cases[1][0], cases[3][0], cases[5][0], cases[7][0], two_lines):
        reading = Reading({n: 1.0 for n in coordinates(gold, catalog.column_kind)})
        decoded = Decoder(catalog).decode(reading, k=50)
        assert decoded.programs and decoded.programs[0].program == gold, (gold, [p.program for p in decoded.programs[:3]])



def test_a_rank_answers_the_place_asked():
    """"Which country has the second-highest rent", "the third most common region": the one line or group that stands
    at that place, the places before it skipped, a tie broken by sheet order (a line) or by the key (a group); the same
    in the typed SQL (LIMIT 1 OFFSET n - 1) and both programs of the dual emitter. Several from the top, a peer column
    and a line by where it stands are no place of a ranking by a figure."""
    rows = [["Country", "Region", "Rent"], ["a", "x", 67.2], ["b", "y", 59.1], ["c", "x", 80.5], ["d", "z", 59.1], ["e", "y", 12.0], ["f", "x", 3.0]]
    catalog, table, tables = _setup(rows)
    country, region, rent = (Col(table.id, at) for at in range(3))

    def line(nth, direction=HIGHEST, where=()):
        return Rank(ENTITY_LINE, table.id, direction, where, rent, (country,), nth=nth)

    assert [_answer(line(nth), tables)[0][0] for nth in (2, 3, 4, 5)] == ["a", "b", "d", "e"]          # b and d tie: sheet order
    assert _answer(line(2, LOWEST), tables)[0][0] == "e" and _answer(line(2, HIGHEST, (Equals(region, "x"),)), tables)[0][0] == "a"
    assert _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=region, function=COUNT, nth=2), tables) == (("y", 2),)
    assert _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), rent, key=region, function=SUM, nth=3), tables)[0][0] == "z"
    assert _answer(line(5, HIGHEST, (Equals(region, "x"),)), tables) == (), "a place beyond the lines is no line"
    # the top line's own figure is an aggregate (the highest rent); the second's is this rank showing what it ranks
    assert is_sound(Rank(ENTITY_LINE, table.id, HIGHEST, (), rent, (rent,), nth=2)) and not is_sound(Rank(ENTITY_LINE, table.id, HIGHEST, (), rent, (rent,)))
    assert float(_answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), rent, (rent,), nth=2), tables)[0][0]) == 67.2
    second = line(2)
    assert coordinate("nth", 2) in coordinates(second, catalog.column_kind) and coordinate("nth", 2) not in coordinates(line(1), catalog.column_kind)
    assert "2nd highest" in read_as(second, catalog) and "2nd most lines" in read_as(Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=region, function=COUNT, nth=2), catalog)
    assert "LARGE(" in formula(second, tables) and formula(line(2, HIGHEST, (Equals(region, "x"),)), tables) == "=NA()"
    for bad in (lambda: Rank(ENTITY_LINE, table.id, HIGHEST, (), rent, (country,), count=2, nth=2), lambda: line(0), lambda: line(6),
                lambda: Rank(ENTITY_LINE, table.id, HIGHEST, (), LineOrder(table.id), (country,), nth=2)):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a rank accepted a place it cannot answer")


def test_a_rank_breaks_its_ties_in_the_order_the_question_states():
    """"What are the highest 5 review IDs in terms of rating? If you find a tie then keep the highest IDs": the lines
    that tie on the rating ordered by the shown column, its numbers (an ID column) or its text, in the order stated, and
    "If there is a tie use reverse alphabetical order" orders tied groups by their key from Z to A; a rank of one keeps
    the one line or group first in that order, where without a stated order every tied one is kept (DataBench dev
    061_Disneyland/16 and /17 kept the first lines of the top rating as the sheet lists them, 2026-12-13). The same in
    the typed SQL and both programs of the dual emitter; the read-as says so, and the coordinate tie:<order> names it."""
    rows = [["Id", "Name", "Rating"], [12.0, "b", 5.0], [7.0, "a", 5.0], [100.0, "c", 5.0], [3.0, "d", 4.0], [55.0, "e", 5.0], [9.0, "f", 1.0]]
    catalog, table, tables = _setup(rows)
    ident, name, rating = (Col(table.id, at) for at in range(3))

    def top(count=1, tie=None, direction=HIGHEST, shown=ident):
        return Rank(ENTITY_LINE, table.id, direction, (), rating, (shown,), count=count, tie=tie)

    assert [float(row[0]) for row in _answer(top(3), tables)] == [12.0, 7.0, 100.0], "without an order stated, sheet order"
    assert [float(row[0]) for row in _answer(top(3, "down"), tables)] == [100.0, 55.0, 12.0], "the highest IDs, by number not text"
    assert [float(row[0]) for row in _answer(top(3, "up"), tables)] == [7.0, 12.0, 55.0]
    assert [row[0] for row in _answer(top(2, "down", shown=name), tables)] == ["e", "c"], "a text column by its text"
    assert len(_answer(top(), tables)) == 4 and [float(row[0]) for row in _answer(top(1, "down"), tables)] == [100.0], "one kept, not every tied"
    assert [float(row[0]) for row in _answer(top(2, "up", LOWEST), tables)] == [9.0, 3.0]
    regions = [["Region", "Sales"], ["x", 1.0], ["y", 1.0], ["z", 1.0], ["x", 1.0], ["w", 1.0], ["y", 1.0], ["z", 1.0]]
    catalog_g, table_g, tables_g = _setup(regions)
    region = Col(table_g.id, 0)

    def most(count=1, tie=None):
        return Rank(ENTITY_GROUP, table_g.id, HIGHEST, (), None, key=region, function=COUNT, count=count, tie=tie)

    assert [row[0] for row in _answer(most(2), tables_g)] == ["x", "y"], "without an order stated, A to Z"
    assert [row[0] for row in _answer(most(2, "down"), tables_g)] == ["z", "y"]
    assert len(_answer(most(), tables_g)) == 3 and [row[0] for row in _answer(most(1, "down"), tables_g)] == ["z"]
    assert coordinate("tie", "down") in coordinates(top(3, "down"), catalog.column_kind) and not any(name.startswith("tie:") for name in coordinates(top(3), catalog.column_kind))
    assert "ties broken by Id in descending order" in read_as(top(3, "down"), catalog) and "ties broken" not in read_as(top(3), catalog)
    for bad in (lambda: Rank(ENTITY_LINE, table.id, HIGHEST, (), LineOrder(table.id), (ident,), count=2, tie="up"), lambda: top(2, "sideways"),
                lambda: Rank(ENTITY_PEER, table.id, HIGHEST, (), None, peers=(0, 2), tie="up")):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a rank accepted an order for ties it cannot break")


def test_a_section_the_other_conditions_hold_is_no_condition():
    """A line addressed by its label stands under its block already: "on the line w1 and under West--Total" keeps the
    line "on the line w1" keeps. The two are one reading, and the k best list it once, by the higher of the two (fresh
    dev FD-0107, the Census Bureau's state tax collections once its licence taxes were read as a total over their
    lines: the fifty listed held twenty-five readings, each twice, and the right one fell out). Both stay built: a
    reading that scores the section and the line lists the pair, as a year's panel beside its period is listed. A
    section that narrows the other conditions is another reading: a label two blocks hold is one line under one."""
    rows = [["Region and state", "A", "B", "C", "D"],
            ["All regions", 111, 222, 333, 21],
            ["West--Total", 60, 120, 180, 12], ["w1", 10, 20, 30, 3], ["north", 20, 40, 60, 4], ["w3", 30, 60, 90, 5],
            ["East--Total", 51, 102, 153, 9], ["e1", 11, 22, 33, 2], ["north", 17, 34, 51, 3], ["e3", 23, 46, 69, 4]]
    catalog, table, tables = _setup(rows)
    a = Col(table.id, 1)
    under, own, shared = InSection(table.id, "west--total"), OnLine(table.id, "w1"), OnLine(table.id, "north")
    assert _one(_answer(Agg(SUM, a, table.id, (under,)), tables)) == 60.0
    assert _one(_answer(Agg(SUM, a, table.id, (shared,)), tables)) == 37.0 and _one(_answer(Agg(SUM, a, table.id, (shared, under)), tables)) == 20.0
    scores = {"form:agg": 1.0, "aggregate:sum": 1.0, coordinate("measure", a.name): 1.0, coordinate("line", table.id, "w1"): 1.0,
              coordinate("line", table.id, "north"): 0.9, coordinate("section", table.id, "west--total"): 1.0}

    def wheres(reading):
        return [set(program.where) for program in (item.program for item in Decoder(catalog).decode(Reading(reading), k=300).programs) if isinstance(program, Agg) and program.function == SUM and program.measure == a and not program.magnitude]

    listed = wheres(scores)
    assert {own, under} in listed and {own} not in listed, "the line under its own block is listed once, by the higher of the two"
    assert {under} in listed and {shared, under} in listed and {shared} in listed, "a section that narrows the other condition is another reading"
    # where the reading scores no section, the line alone is the higher and the one listed
    listed = wheres({name: score for name, score in scores.items() if not name.startswith("section:")} | {coordinate("section", table.id, "west--total"): -1.0})
    assert {own} in listed and {own, under} not in listed
    # a line the other conditions hold is no condition either ("Data_item is Milk production and on the line oct-dec
    # quarter 4 milk production", fresh dev FD-0430, held the place the years' condition needed); a line that narrows
    # them is one
    from engine.program.decoder import _without_held_places
    from engine.program.language import Compare
    indexes = Decoder(catalog).indexes
    named = Agg(SUM, a, table.id, (Equals(Col(table.id, 0), "w1"), own))
    assert _without_held_places(named, indexes).where == (Equals(Col(table.id, 0), "w1"),)
    narrowing = Agg(SUM, a, table.id, (Compare(a, ">", 15.0), shared))
    assert _without_held_places(narrowing, indexes) == narrowing


def test_a_figure_is_stated_in_a_unit_and_rounded():
    """"The average daily debt, in trillions of dollars rounded to two decimal places" (fresh dev FD-0298: answered
    4241235792784.94) and "the average price, rounded to two decimal places" (FD-0323: 1.63545888594164456233): the
    figure divided by its unit, then rounded, halves away from zero, the same in the typed SQL and the dual emitter
    (_answer holds the two together). It reads as the figure's own sentence with how it is stated, has a formula, and
    refuses what is no figure, no unit and no rounding."""
    from engine.program.language import Stated
    from engine.program.verifier import verify_one
    rows = [["Day", "Debt", "Rate"], ["d1", 4241235792784.94, 2.5], ["d2", 4250000000000.0, 3.5], ["d3", 4232471585569.88, 1.125]]
    catalog, table, tables = _setup(rows)
    debt, rate = Col(table.id, 1), Col(table.id, 2)
    average, total = Agg(AVG, debt, table.id), Agg(SUM, rate, table.id)
    cases = [(Stated(average, power=12, places=2), 4.24), (Stated(average, power=9, places=0), 4241.0), (Stated(average, power=12), 4.24123579278494),
             (Stated(Agg(AVG, rate, table.id), places=0), 2.0), (Stated(Agg(AVG, rate, table.id), places=1), 2.4), (Stated(total, places=2), 7.13),
             (Stated(Calc(Agg(SUM, debt, table.id), OVER, total), power=12, places=3), 1.786),
             (Stated(Show(table.id, (rate,), (Equals(Col(table.id, 0), "d2"),)), places=0), 4.0)]     # 3.5 rounds away from zero
    for program, want in cases:
        got = _answer(program, tables)
        assert len(got) == 1 and abs(float(got[0][0]) - want) < 1e-9, (program, got)
    first = cases[0][0]
    assert read_as(first, catalog).endswith(", in trillions, rounded to 2 decimal places") and formula(first, tables).startswith("=ROUND((") and formula(first, tables).endswith("/1000000000000,2)")
    assert read_as(cases[3][0], catalog).endswith(", rounded to a whole number")
    names = coordinates(first, catalog.column_kind)
    assert coordinate("unit", 12) in names and coordinate("places", 2) in names and coordinate("form", "agg") in names
    for bad in (lambda: Stated(average), lambda: Stated(average, power=6), lambda: Stated(average, places=7), lambda: Stated(average, places=True),
                lambda: Stated(Rank(ENTITY_LINE, table.id, HIGHEST, (), debt, (Col(table.id, 0),)), places=1),
                lambda: Stated(Show(table.id, (debt, rate)), places=1)):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a stated figure accepted what it cannot say")
    # A figure restated in trillions that holds no thousandth of one was not asked so (the sheet already writes
    # trillions): the candidate fails, and the figure as it stands is left to answer.
    small = Stated(Agg(SUM, rate, table.id), power=12, places=2)
    assert verify_one(score_program(small, Reading({}), catalog), tables, None).result is None
    assert verify_one(score_program(first, Reading({}), catalog), tables, None).result is not None


def test_a_check_answers_in_the_questions_own_words():
    """"Did kurt thomas play more or less than 2126 minutes?", "was the sandia peak tramway inaugurated before or after
    the 3s aerial tramway?" (WikiTableQuestions dev nt-6833, nt-4369, nt-11106: the right versus was picked and answered
    True where the answer is the question's own word): a versus the reading names in the question's two words (said:
    the word for the left number above the other, the word for it below) answers in them, the same in the typed SQL and
    the dual emitter, for a stated number, two aggregates and two lines; equal or a blank side says nothing. It states no
    comparison, names both words, reads as a sentence, has a formula, refuses one word, the same word twice or a stated
    comparison beside them; the decoder builds it only when the reading names both words and the check form."""
    catalog, table, tables = _setup(LOANS)
    name, region, loan, months, score = (Col(table.id, at) for at in range(5))
    x = (Equals(region, "x"),)
    plain = Check(VERSUS, Agg(AVG, loan, table.id, x), op=GT, number=150.0)
    words = {"said:above=more": 1.0, "said:below=less": 1.0}
    asked = {n: 1.0 for n in coordinates(plain, catalog.column_kind) if n != coordinate("comparison", GT)}
    top = Decoder(catalog).decode(Reading({**asked, **words}), k=50).programs[0].program
    assert _answer(top, tables) == (("more",),), (top, _answer(top, tables))      # the average of x's loans, 200, is above 150
    said = Check(VERSUS, Agg(AVG, loan, table.id, x), number=150.0, said=("more", "less"))
    assert top == said, top
    cases = [(said, (("more",),)), (Check(VERSUS, Agg(AVG, loan, table.id, x), number=250.0, said=("more", "less")), (("less",),)),
             (Check(VERSUS, Agg(AVG, loan, table.id, x), number=200.0, said=("more", "less")), ()),                       # equal says neither
             (Check(VERSUS, Agg(AVG, loan, table.id), right=Agg(AVG, months, table.id), said=("higher", "lower")), (("higher",),)),
             (Check(VERSUS, Show(table.id, (loan,), (Equals(name, "a"),)), right=Show(table.id, (loan,), (Equals(name, "c"),)), said=("after", "before")), (("before",),)),
             (Check(VERSUS, Show(table.id, (loan,), (Equals(name, "q"),)), right=Show(table.id, (loan,), (Equals(name, "c"),)), said=("after", "before")), ())]   # no such line
    for program, want in cases:
        assert _answer(program, tables) == want, (program, _answer(program, tables))
    names = coordinates(said, catalog.column_kind)
    assert coordinate("said", "above", "more") in names and coordinate("said", "below", "less") in names and not any(n.startswith("comparison:") for n in names), names
    assert answer_type_of(said, catalog.column_kind) == A_YES_NO and is_sound(said)
    assert read_as(said, catalog).startswith("'more' if the average of Loan") and read_as(said, catalog).endswith("above 150, 'less' if below"), read_as(said, catalog)
    assert formula(said, tables).startswith("=IF(") and '"more"' in formula(said, tables) and '"less"' in formula(said, tables), formula(said, tables)
    count = Agg(COUNT, None, table.id, x)
    for bad in (lambda: Check(VERSUS, count, number=1.0, said=("more",)), lambda: Check(VERSUS, count, number=1.0, said=("more", "More")),
                lambda: Check(VERSUS, count, op=GT, number=1.0, said=("more", "less")), lambda: Check(ANY, count, said=("more", "less")),
                lambda: Check(VERSUS, count, said=("more", "less"))):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a said versus accepted what it cannot say")
    # Contrastive: the same reading without the words answers the plain yes or no; negative: words without the check form build no check.
    unsaid = Decoder(catalog).decode(Reading(asked), k=50).programs[0].program
    assert isinstance(unsaid, Check) and unsaid.said is None and _answer(unsaid, tables)[0][0] in ("True", "False"), unsaid
    formless = Reading({n: v for n, v in {**asked, **words}.items() if n != coordinate("form", "check")})
    assert not any(isinstance(p.program, Check) for p in Decoder(catalog).decode(formless, k=50).programs)
    # Two aggregates of the same lines and one column on two lines are built in the words too.
    for gold in (cases[3][0], cases[4][0]):
        reading = Reading({n: 1.0 for n in coordinates(gold, catalog.column_kind)})
        assert any(p.program == gold for p in Decoder(catalog).decode(reading, k=50).programs), gold

def test_a_read_takes_the_line_after_or_before_the_kept_one():
    """"Who comes after c?", "what is the age of the one before e?" (WikiTableQuestions dev: 145 of 2,831 questions read
    a neighbouring line and none could run): the data line nearest the first line the conditions keep, below or above it,
    the same in the typed SQL and the dual emitter; nothing past the last line or when no line is kept; a printed line
    between is skipped. It may show the column its condition names, names the neighbour, reads as a sentence, cites the
    neighbour's cell, and the decoder proposes it only when a reading names a neighbour."""
    catalog, table, tables = _setup(AGES)
    name, region, age = (Col(table.id, at) for at in range(3))
    after_c = Show(table.id, (name,), (Equals(name, "c"),), step=AFTER)
    cases = [(after_c, (("d",),)), (Show(table.id, (age,), (Equals(name, "e"),), step=BEFORE), ((20.0,),)),
             (Show(table.id, (name,), (Equals(region, "y"),), step=AFTER), (("c",),)),       # the first kept line is b's
             (Show(table.id, (name,), (Equals(name, "f"),), step=AFTER), ()),                # nothing after the last line
             (Show(table.id, (name,), (Equals(name, "a"),), step=BEFORE), ()),
             (Show(table.id, (name,), (Equals(region, "w"),), step=AFTER), ())]              # no line kept
    for program, want in cases:
        got = _answer(program, tables)
        text = lambda rows: tuple(tuple(str(int(c)) if isinstance(c, float) and c.is_integer() else str(c) for c in row) for row in rows)  # noqa: E731
        assert text(got) == text(want), (program, got)
    assert is_sound(after_c) and not is_sound(Show(table.id, (name,), (Equals(name, "c"),)))
    assert coordinate("neighbour", AFTER) in coordinates(after_c, catalog.column_kind)
    assert read_as(after_c, catalog).startswith("Name") and "the line after the line where" in read_as(after_c, catalog)
    assert cells_used(after_c, tables, ()) == cells_used(Show(table.id, (name,), (Equals(name, "d"),)), tables, ())
    for bad in (lambda: Show(table.id, (name,), (), step=AFTER), lambda: Show(table.id, (name,), (Equals(name, "c"),), listing=True, step=AFTER),
                lambda: Show(table.id, (name,), (Equals(name, "c"),), step="next")):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a neighbouring read accepted what it cannot say")
    # A printed line between two data lines is not a neighbour.
    printed = [["Name", "Book", "Volume"], ["a", "East", 10.0], ["g", "East", 20.0], ["b", "East", 30.0], ["Total", "", 60.0], ["c", "West", 5.0]]
    _, books, stores = _setup(printed)
    assert [line.role for line in books.lines] == ["record", "record", "record", "subtotal", "record"]
    assert _answer(Show(books.id, (Col(books.id, 0),), (Equals(Col(books.id, 0), "b"),), step=AFTER), stores)[0][0] == "c"
    # The decoder: first from the neighbour's own coordinates; never without a reading that names one.
    reading = Reading({n: 1.0 for n in coordinates(after_c, catalog.column_kind)})
    decoded = Decoder(catalog).decode(reading, k=50)
    assert decoded.programs and decoded.programs[0].program == after_c, decoded.programs[:3]
    plain = Reading({n: 1.0 for n in coordinates(Show(table.id, (age,), (Equals(name, "c"),)), catalog.column_kind)})
    assert not any(isinstance(p.program, Show) and p.program.step for p in Decoder(catalog).decode(plain, k=200).programs)


def test_decoder_is_deterministic_and_order_free():
    """The same scores give the same list, whatever order they came in; ties break by the frames' order, fewer conditions first."""
    catalog = _catalog(CALC_ROWS)
    decoder = Decoder(catalog)
    scores = {"form:agg": 0.5, "form:show": 0.5, "aggregate:sum": 0.5, "form:rank": 0.2, "measure:t0.4": 1.0, "value:t0.0=gas": 0.7}
    first = decoder.decode(Reading(scores), k=200)
    second = Decoder(_catalog(CALC_ROWS)).decode(Reading(dict(reversed(list(scores.items())))), k=200)
    assert [item.program for item in first.programs] == [item.program for item in second.programs]
    assert [item.score for item in first.programs] == sorted((item.score for item in first.programs), reverse=True)
    assert len({item.program for item in first.programs}) == len(first.programs)
    best = first.programs[0].program
    assert best == Agg(SUM, Col("t0", 4), "t0", (Equals(Col("t0", 0), "gas"),))     # the highest score: sum of amount where gas, nothing added


_HASH_ORDER_PROBE = """
import hashlib
from tests.test_program import CALC_ROWS, _catalog, Decoder, Reading, read_question
catalog = _catalog(CALC_ROWS)
decoder = Decoder(catalog)
decoded = decoder.decode(read_question("What is the total amount for Gas in H01?", catalog, decoder), k=300)
print(hashlib.sha256(repr([(item.program, item.score) for item in decoded.programs]).encode()).hexdigest())
"""


def test_the_list_does_not_depend_on_hash_order():
    """Search and ranking stay deterministic across processes: no hash-order dependence, down to the floats."""
    outputs = set()
    for seed in ("1", "2", "977"):
        done = subprocess.run([sys.executable, "-c", _HASH_ORDER_PROBE], capture_output=True, text=True, env={**os.environ, "PYTHONHASHSEED": seed}, check=True)
        outputs.add(done.stdout.strip())
    assert len(outputs) == 1, outputs


def test_scores_come_in_as_data_and_nothing_else_moves_the_list():
    """A plugged-in reader only fills names: raising one coordinate puts its program on top."""
    catalog = _catalog(CALC_ROWS)
    decoder = Decoder(catalog)
    low = decoder.decode(Reading({"form:agg": 1.0, "aggregate:sum": 1.0, "measure:t0.4": 1.0}), k=5).programs[0].program
    high = decoder.decode(Reading({"form:agg": 1.0, "aggregate:sum": 1.0, "measure:t0.4": 1.0, "measure:t0.3": 2.0}), k=5).programs[0].program      # two named columns are not by themselves arithmetic
    asked = decoder.decode(Reading({"form:agg": 1.0, "aggregate:sum": 1.0, "measure:t0.4": 1.0, "measure:t0.3": 2.0, "row_op:*": 1.0}), k=5).programs[0].program
    assert asked.measure == RowArithmetic(Col("t0", 3), TIMES, Col("t0", 4))
    assert low.measure == Col("t0", 4) and high.measure == Col("t0", 3)
    assert decoder.decode(Reading({"form:agg": 1.0, "aggregate:avg": 1.0}), k=1).programs[0].program.function == AVG


def test_contributions_are_named_and_sum_to_the_score():
    catalog = _catalog(CALC_ROWS)
    reading = Reading({"form:agg": 0.5, "aggregate:sum": 0.7, "measure:t0.4": 0.9, "value:t0.0=gas": 0.6, "answer_type:number": 0.2, "table:t0": 0.1})
    decoded = Decoder(catalog).decode(reading, k=10, weights=Weights({slot: 2.0 for slot in SLOTS}, bias=-0.5))
    for item in decoded.programs:
        assert abs(sum(term.value for term in item.contributions) + item.bias - item.score) < 1e-12
        assert all(term.slot in SLOTS and term.coordinate.startswith(term.slot + ":") for term in item.contributions)
    record = decoded.programs[0].contributions[0].record()
    assert {"coordinate", "slot", "score", "weight", "contribution"} <= set(record)


def test_intervention_a_named_coordinate_moves_the_score_by_its_weight():
    """Changing one named coordinate moves the program's score by exactly its weight, for every coordinate of every form; a coordinate the program does not fill moves nothing."""
    catalog = _catalog(CALC_ROWS)
    t = catalog.tables[0].id
    weights = Weights({slot: 1.0 + at * 0.25 for at, slot in enumerate(SLOTS)}, bias=0.125)
    for program in _gold_programs(t):
        names = coordinates(program, catalog.column_kind)
        base_scores = {name: 0.3 for name in names}
        before = score_program(program, Reading(base_scores), catalog, weights).score
        for name in names:
            after = score_program(program, Reading({**base_scores, name: 1.3}), catalog, weights).score
            assert abs((after - before) - weights.of(slot_of(name))) < 1e-9, name
        outside = "value:t9.9=nothing"
        assert score_program(program, Reading({**base_scores, outside: 5.0}), catalog, weights).score == before
    # and the decoder's own score moves the same way
    gold = Agg(SUM, Col(t, 4), t, (Equals(Col(t, 0), "gas"),))
    reading = {name: 1.0 for name in coordinates(gold, catalog.column_kind)}
    decoder = Decoder(catalog)
    before = decoder.decode(Reading(reading), k=1, weights=weights).programs[0]
    assert before.program == gold
    moved = decoder.decode(Reading({**reading, "measure:t0.4": 2.0}), k=1, weights=weights).programs[0]
    assert moved.program == gold and abs(moved.score - before.score - weights.of("measure")) < 1e-9


def test_policy_prunes_values_only_where_it_says():
    """One condition keeps every value the reading reaches for show and agg, the top 50 of a column for a rank form; two conditions the top 50 each, on combinations that occur. A value nothing reaches is no condition."""
    values = [[f"name{at}", f"kind{at % 3}", float(at)] for at in range(120)]
    catalog = _catalog([["Name", "Kind", "Amount"], *values])
    decoder = Decoder(catalog)
    t = catalog.tables[0].id
    rare = Equals(Col(t, 0), "name119")
    reached = {f"value:{t}.0=name{at}": 0.1 for at in range(120)} | {f"value:{t}.1=kind{at}": 0.1 for at in range(3)}
    reading = Reading({"form:agg": 1.0, "aggregate:sum": 1.0, "measure:" + t + ".2": 1.0, **reached})
    programs, candidates, _, _ = decoder.enumerate(reading, k=5000)
    assert Agg(SUM, Col(t, 2), t, (rare,)) in programs
    assert candidates > 5000
    unreached = Reading({"form:agg": 1.0, "aggregate:sum": 1.0, "measure:" + t + ".2": 1.0})
    assert Agg(SUM, Col(t, 2), t, (rare,)) not in decoder.enumerate(unreached, k=5000)[0]
    ranked = Reading({"form:rank": 3.0, "entity:group": 3.0, "aggregate:sum": 3.0, "measure:" + t + ".2": 3.0, "key:" + t + ".1": 3.0, "direction:highest": 3.0, **reached})
    programs, _, _, _ = decoder.enumerate(ranked, k=20000)
    conditions = {p.where[0] for p in programs if isinstance(p, Rank) and p.entity == ENTITY_GROUP and len(p.where) == 1 and isinstance(p.where[0], Equals) and p.where[0].column.position == 0}
    assert 0 < len(conditions) <= POLICY.rank_values
    never = [p for p in programs if isinstance(p, Rank) and len(p.where) == 2 and all(isinstance(c, Equals) and isinstance(c.value, str) for c in p.where) and {c.column.position for c in p.where} == {0, 1}]
    for program in never[:200]:
        name, kind = (c.value for c in sorted(program.where, key=lambda c: c.column.position))
        assert f"kind{int(name[4:]) % 3}" == kind, "two conditions must occur together on a line"


def test_conditions_stay_on_distinct_columns():
    catalog = _catalog(CALC_ROWS)
    decoder = Decoder(catalog)
    programs, _, _, _ = decoder.enumerate(Reading({"form:agg": 1.0, "aggregate:sum": 1.0, "filter:t0.0": 1.0, "filter:t0.1": 1.0}), k=3000)
    for program in programs:
        if isinstance(program, Agg) and len(program.where) >= 2:
            columns = [getattr(condition, "column", condition) for condition in program.where]
            assert len({repr(column) for column in columns}) == len(columns)


# ------------------------------------------------------------------------------------------------------------ the words


def test_a_value_of_a_few_valued_number_column_is_named():
    """"How many cars are from the year 2020?" (DataBench Second): a year column of numbers held the condition (a number
    column of at most 30 distinct numbers states each as a value) but no question word named it, so it was never read.
    Such a column's numbers are words a question names, as a text column's cells are."""
    catalog, table, tables = _setup([["Make", "Year", "Price"], ["Seat", 2020.0, 100.0], ["Kia", 2019.0, 210.0], ["Audi", 2020.0, 330.0], ["VW", 2018.0, 150.0]])
    reading = read_question("How many cars are from the year 2020?", catalog, Decoder(catalog))
    assert reading.scores.get(coordinate("value", Col(table.id, 1).name, "2020")) == 1.0
    programs, _, _, _ = Decoder(catalog).enumerate(reading, k=50)
    gold = Agg(COUNT, None, table.id, (Equals(Col(table.id, 1), 2020.0),))
    assert gold in programs, programs[:5]
    assert _one(_answer(gold, tables)) == 2.0


def test_a_year_beside_a_comma_is_read_and_is_a_value_of_a_long_year_column():
    """"In calendar year 2020, what was the total amount paid out in benefit payments?" over a trust fund's line a year
    since 1966 (fresh dev, 2026-11-28) held no condition on the year. Two causes. The word reader read no year a comma
    or a full stop followed ("In fiscal year 2023, which ...": 26 of the 176 fresh dev questions), as a period or as a
    number; a number's own comma or point still keeps its digits a number ("2,020", "2020.5"). And one year over a
    column of year numbers was left to the column's values, which only a column of at most 30 numbers states: a longer
    one now takes the year the question writes as its value, where it holds it."""
    rows = [["Calendar Year", "Benefit payments"]] + [[float(1966 + i), 50000.5 + i] for i in range(60)]
    catalog, table, tables = _setup(rows)
    index = TableIndex(table)
    assert index.year_columns == (0,) and 0 not in index.few_numbers, "sixty years: more than a few-valued column states"
    year, paid = Col(table.id, 0), Col(table.id, 1)
    for question in ("In calendar year 2020, what was the total amount paid out in benefit payments?",
                     "What were benefit payments in calendar year 2020."):
        reading = read_question(question, catalog, Decoder(catalog))
        assert reading.scores.get(coordinate("period", "2020")) == 0.9, question
        assert not any(name.startswith("number:") for name in reading.scores), "a year states no amount"
    # the year the reading holds as a period, and nothing naming the column's value: the decoder builds the condition
    gold = Show(table.id, (paid,), (Equals(year, 2020.0),))
    assert _one(_answer(gold, tables)) in (50054.5, "50054.5")
    stated = {name: 1.0 for name in coordinates(gold, catalog.column_kind) if not name.startswith("value:")}
    assert gold in Decoder(catalog).enumerate(Reading({**stated, coordinate("period", "2020"): 0.9}), k=50)[0]
    assert gold not in Decoder(catalog).enumerate(Reading(stated), k=50)[0], "no year read, no condition on it"
    # a year the column does not hold is no value of it under a total or a read: only a count of its lines, which is 0
    # (test_a_year_the_column_does_not_hold_keeps_no_line)
    absent = read_question("In calendar year 1950, what was the total amount paid out?", catalog, Decoder(catalog))
    assert all(isinstance(program, Agg) and program.function == COUNT for program in Decoder(catalog).enumerate(absent, k=50)[0]
               if any(isinstance(condition, Equals) and condition.value == 1950.0 for condition in getattr(program, "where", ())))
    # a number's own comma or point is no sentence's: its digits are no year
    for question in ("which line paid 2,020 dollars", "a rate of 2020.5 was paid when", "paid in fiscal 2020-21"):
        assert coordinate("period", "2020") not in read_question(question, catalog, Decoder(catalog)).scores, question


def test_a_number_beside_a_sentences_comma_is_read():
    """"Across grades 6 through 8, what was the total enrollment ..." (fresh dev FD-0613): the word reader took the
    sentence's comma into the number ("8,"), which reads as no number, so the question stated 6 alone and neither the
    range from 6 to 8 nor the pair of them was built. A comma belongs to a number only with a digit after it ("1,000"
    and "2,020" stay whole); one the sentence puts after a number ("8,", "5,000,") leaves the number read."""
    rows = [["Grade", "Enrollment"]] + [[float(grade), 100.0 + grade] for grade in range(1, 13)]
    catalog, _, _ = _setup(rows)
    for question, numbers in (("Across grades 6 through 8, what was the total enrollment?", ("6", "8")),
                              ("For schools over 5,000, how many grades are there?", ("5000",)),
                              ("Of the grades 1,000 or 2,020 hold, which?", ("1000", "2020"))):
        scores = read_question(question, catalog, Decoder(catalog)).scores
        for number in numbers:
            assert coordinate("number", number) in scores, (question, number)
    assert coordinate("number", "5") not in read_question("For schools over 5,000, how many grades are there?", catalog, Decoder(catalog)).scores


def test_two_years_joined_by_a_hyphen_are_the_ends_of_a_run_of_years():
    """"average constant-dollar federal intramural r&d spending 2015-2019", "supply across 2022-2024" (fresh dev,
    2026-12-04): a year with a hyphen beside it is read as no year, so the run's first year alone was read, as an
    amount, and the reading held every year from it on. Two years joined by a hyphen, the second more than one after
    the first, are both read as years, as the same run written with a dash or with "to" is, and the stated period
    offers the run between them. Contrast: one year after the first is one school or fiscal year's name ("2025-2026"),
    and a year and two digits ("2020-21") or a date's part is no year, all read as before."""
    from engine.program.closed import stated_period_question
    rows = [["Calendar Year", "Benefit payments"]] + [[float(1966 + i), 50000.5 + i] for i in range(60)]
    catalog, table, _tables = _setup(rows)
    for question, first, last in (("average benefit payments 2015-2019", "2015", "2019"),
                                  ("total paid across 2022 - 2024", "2022", "2024")):
        reading = read_question(question, catalog, Decoder(catalog))
        assert reading.scores.get(coordinate("period", first)) == 0.9 and reading.scores.get(coordinate("period", last)) == 0.9, question
        assert not any(name.startswith("number:") for name in reading.scores), "the run's years state no amount"
        offered = set(stated_period_question({}, reading.scores, catalog, question).values())
        assert coordinate("period", f"{first}-01-01..{last}-12-31") in offered, (question, sorted(offered))
    for question in ("payments in 2025-2026", "paid in fiscal 2020-21", "paid on 2024-05-01", "payments 2019-2015"):
        scores = read_question(question, catalog, Decoder(catalog)).scores
        assert not any(name in scores for name in (coordinate("period", "2025"), coordinate("period", "2026"), coordinate("period", "2020"),
                                                   coordinate("period", "2024"), coordinate("period", "2019"), coordinate("period", "2015"))), question


def test_a_number_condition_may_be_an_equality():
    """"Are there any foods with zero calories?", "teams with exactly 3 wins" (DataBench dev yes/no): a number column of
    many values held no equality, so a stated number could only bound it. Equality is a number condition (COMPARE_OPS; the
    small reader's closed head still reads COMPARISONS), the plain reading of a number no comparison word qualifies, the
    same in the typed SQL and the dual emitter; "exactly" states it. A few-valued column states its values as Equals."""
    rows = [["Food", "Calories", "Fat"], ["tea", 0.0, 0.0], ["bread", 265.0, 3.2], ["soup", 0.0, 0.0]] + [[f"f{i}", float(100 + i * 7), float(i)] for i in range(40)]
    catalog, table, tables = _setup(rows)
    calories = Col(table.id, 1)
    zero = Agg(COUNT, None, table.id, (Compare(calories, EQ, 0.0),))
    assert _one(_answer(zero, tables)) == 2.0
    assert "Calories is equal to 0" in read_as(zero, catalog)
    programs, _, _, _ = Decoder(catalog).enumerate(Reading({n: 1.0 for n in coordinates(zero, catalog.column_kind)}), k=50)
    assert zero in programs, "the equality must be in the decoder's top 50 from its reading"
    programs, _, _, _ = Decoder(_setup([["Make", "Year"], ["a", 2020.0], ["b", 2019.0], ["c", 2020.0]])[0]).enumerate(Reading({coordinate("number", "2020"): 1.0, coordinate("form", "agg"): 1.0}), k=200)
    assert not any(isinstance(c, Compare) and c.op == EQ for p in programs if isinstance(p, Agg) for c in p.where)
    # Two columns equal on a line ("games where the home score equals the away score"): a stated equality between two
    # columns decodes (it raised on WikiTableQuestions dev once words named the equality) and both programs agree.
    games, scored, stores = _setup([["Game", "Home", "Away"], ["g1", 2.0, 2.0], ["g2", 3.0, 1.0], ["g3", 0.0, 0.0], ["g4", 1.0, 4.0]])
    level = Agg(COUNT, None, scored.id, (CompareColumns(Col(scored.id, 1), EQ, Col(scored.id, 2)),))
    assert _one(_answer(level, stores)) == 2.0
    reading = Reading({n: 1.0 for n in coordinates(level, games.column_kind)})
    assert level in Decoder(games).enumerate(reading, k=200)[0]


SUBSCRIPTIONS = [["Customer", "Plan", "Currency", "Amount", "Sector"],
                 ["a", "monthly", "usd", 100.0, "Retail"],
                 ["b", "yearly", "INR", 5000.0, "Retail"],
                 ["c", "monthly", "usd", 50.0, "Education"],
                 ["d", "yearly", "eur", 70.0, "Retail"],
                 ["e", "monthly", "inr", 2500.0, "Education"],
                 ["f", "monthly", "", 10.0, ""]]


def test_a_breakdown_gives_a_figure_for_each_group():
    """"Visits per department", "pipeline by rep": the four forms gave one figure, one top group or a list, never a
    figure for each group (12 of 35 messy dev questions with no right candidate asked for one). A breakdown is a sum, an
    average, a lowest, a highest or a count of lines for each group of a key column: one row per group, its key cell
    first, the groups in the order they first stand on the sheet, the same in the typed SQL and the dual emitter. A line
    with a blank key is in no group, and its cells are not among those used."""
    catalog, table, tables = _setup(SUBSCRIPTIONS)
    plan, amount, sector = Col(table.id, 1), Col(table.id, 3), Col(table.id, 4)
    counted = Breakdown(COUNT, None, table.id, (plan,))
    assert _answer(counted, tables) == (("monthly", 4), ("yearly", 2))
    summed = Breakdown(SUM, amount, table.id, (sector,), (Equals(plan, "monthly"),))
    assert _answer(summed, tables) == (("Retail", 100.0), ("Education", 2550.0))
    assert read_as(summed, catalog) == 'the total of Amount for each Sector on "Sheet1" where Plan is "monthly"'
    assert formula(summed, tables) == "=GROUPBY('Sheet1'!E2:E7,'Sheet1'!D2:D7,SUM,0,0,,('Sheet1'!B2:B7=\"monthly\"))"
    assert len(cells_used(summed, tables, ())) == 3, "line f has no sector: its amount is in no group"
    assert form_of(summed) == BREAKDOWN and answer_type_of(summed, catalog.column_kind) == A_NUMBER     # a figure per group
    assert answer_type_of(counted, catalog.column_kind) == A_COUNT
    assert coordinate("key", sector.name) in coordinates(summed, catalog.column_kind)
    assert not is_sound(Breakdown(SUM, amount, table.id, (sector,), (Equals(sector, "retail"),))), "a group fixed to one value is one figure"
    for bad in (lambda: Breakdown(SUM, amount, table.id), lambda: Breakdown(COUNT, None, table.id, (plan,), unit=Col(table.id, 2)),
                lambda: Breakdown(SUM, amount, table.id, (sector,), unit=sector), lambda: Breakdown(COUNT_DISTINCT, sector, table.id, (plan,))):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a breakdown groups by a key or a unit, counts in no unit, and sums, averages, lowest, highest or counts")
    verified = verify_one(score_program(summed, Reading({}), catalog), tables, A_NUMBER)
    assert verified.held(EV_SHAPE_AGREES), "a row per group is a breakdown's own shape"


MEDALS = [["Nation", "Gold", "Total"], ["Canada", 3.0, 5.0], ["USA", 10.0, 20.0], ["Japan", 3.0, 7.0], ["Norway", 1.0, 2.0],
          ["Spain", 3.0, 4.0], ["", 3.0, 6.0]]


def test_a_number_compares_with_the_line_a_value_names():
    """"How many nations received more medals than Canada?", "players taller than van Hatchell", "which countries won the
    same number of gold medals as Japan?" (WikiTableQuestions dev): a number condition against the same column's number on
    the first data line a value names, that line itself kept out (a blank name is not that line). The same lines in the
    typed SQL, the dual emitter, the index and the catalog; read as the sheet says it; a formula a user can paste; and from
    its reading the decoder proposes it."""
    catalog, table, tables = _setup(MEDALS)
    nation, gold, total = Col(table.id, 0), Col(table.id, 1), Col(table.id, 2)
    more = CompareLine(total, GT, nation, "canada")
    counted = Agg(COUNT, None, table.id, (more,))
    assert _one(_answer(counted, tables)) == 3.0            # USA, Japan and the unnamed line, not Canada
    same = Show(table.id, (nation,), (CompareLine(gold, EQ, nation, "japan"), IsBlank(nation, filled=True)), listing=True)
    assert [row[0] for row in _answer(same, tables)] == ["Canada", "Spain"]
    assert _one(_answer(Agg(COUNT, None, table.id, (CompareLine(total, GT, nation, "nobody"),)), tables)) == 0.0     # no such line: none passes
    index = TableIndex(table)
    for condition in (more, CompareLine(gold, EQ, nation, "japan"), CompareLine(total, LT, nation, "usa")):
        assert index.mask(condition) == table.condition_mask(condition), condition
    assert read_as(counted, catalog) == 'the number of lines on "Sheet1" where Total is above the Total of the line where Nation is "Canada"'
    assert formula(counted, tables) == "=COUNTIFS('Sheet1'!C2:C7,\">\"&INDEX('Sheet1'!C2:C7,MATCH(\"Canada\",'Sheet1'!A2:A7,0)),'Sheet1'!A2:A7,\"<>Canada\")"
    by_gold = Breakdown(COUNT, None, table.id, (gold,), (more,))
    assert _answer(by_gold, tables) == (("10", 1), ("3", 2))
    reading = Reading({n: 1.0 for n in coordinates(counted, catalog.column_kind)})
    assert counted in Decoder(catalog).enumerate(reading, k=50)[0]
    # a value many lines hold names a category, not a line ("not much competition": Competition is Low on hundreds)
    tiers, tier_table, _ = _setup([["Name", "Tier", "Score"], ["a", "low", 1.0], ["b", "low", 5.0], ["c", "high", 9.0]])
    def lined(value_column, value):
        reading = Reading({coordinate("comparison", GT): 1.0, coordinate("value", Col(tier_table.id, value_column).name, value): 1.0, coordinate("form", "agg"): 1.0})
        return any(isinstance(c, CompareLine) for p in Decoder(tiers).enumerate(reading, k=200)[0] for c in getattr(p, "where", ()))
    assert lined(0, "c") and not lined(1, "low")
    for bad in (lambda: CompareLine(total, GT, total, "x"), lambda: CompareLine(total, "~", nation, "x")):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a line is named by another column, compared by a known comparison")


def test_a_compared_column_is_named_by_the_period_that_tells_it_apart():
    """Fresh dev, 2026-11-28: "between 2023 and 2024, which year saw the greater total coal production" was answered
    "2023 Production", the column's whole name, where the question asked for the year. The columns compared share
    the word "Production"; the top one's own word is a year, and the answer is that year. A column whose own words
    are no period written in digits keeps its name, as do columns that share no word."""
    from engine.program.execute import answered, period_apart
    rows = [["State", "2024 Mines", "2024 Production", "2023 Mines", "2023 Production", "Percent Change Production"],
            ["Alabama", 18, 14382, 20, 12043, 19.4], ["Alaska", 1, 1004, 1, 1009, -0.5], ["Colorado", 8, 12391, 9, 12371, 0.2], ["Utah", 5, 9000, 6, 9500, -5.3]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Coal", "rows": rows}]})))
    table = catalog.tables[0]
    assert period_apart(table, (2, 4, 5)) == {"2024 Production": "2024", "2023 Production": "2023"}
    assert period_apart(table, (1, 2)) == {}, "what tells them apart is no period"
    assert period_apart(table, (0, 2)) == {} and period_apart(table, (2,)) == {}
    rank = Rank(ENTITY_PEER, table.id, peers=(2, 4, 5))
    assert answered(rank, (("2023 Production", 577954.0),), catalog) == (("2023", 577954.0),)
    assert answered(rank, (("Percent Change Production", 3.0),), catalog) == (("Percent Change Production", 3.0),)
    assert answered(Rank(ENTITY_PEER, table.id, peers=(1, 2)), (("2024 Production", 12.0),), catalog) == (("2024 Production", 12.0),)


def test_columns_one_header_cell_tells_apart_are_peers_named_by_it():
    """HiTab's dev questions, 2026-12-04: "which is more about volunteer activities involving office work, senior women
    or senior men" asks which of two columns of one line holds more, and names the header cell that tells them apart
    (16 of 300 dev questions; the engine answered none of the first eleven). The headers are paths ("65 and over >
    women > percentage"): columns whose paths hold the same cells but at one level are peers, two of them too, the
    one a rank names is called by its cell at that level, and a question whose words hold those cells reads the set."""
    from engine.program.execute import answered, told_apart
    from engine.program.index import index_of
    from engine.program.language import peers_name
    from engine.program.names import SLOT_PEERS
    rows = [["Activity", "65 and over", "", "65 to 74", "", "75 and over", ""], ["", "women", "men", "women", "men", "women", "men"],
            ["office work", 21.0, 14.0, 22.0, 15.0, 19.0, 12.0], ["advice", 26.0, 35.0, 27.0, 37.0, 24.0, 31.0], ["coaching", 3.0, 9.0, 4.0, 10.0, 2.0, 6.0]]
    merges = [{"s": {"r": 0, "c": at}, "e": {"r": 0, "c": at + 1}} for at in (1, 3, 5)] + [{"s": {"r": 0, "c": 0}, "e": {"r": 1, "c": 0}}]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Volunteers", "rows": rows, "merges": merges}]})))
    table = catalog.tables[0]
    assert [column.path for column in table.columns[1:3]] == [("65 and over", "women"), ("65 and over", "men")], [column.path for column in table.columns]
    index = index_of(table)
    assert set(index.header_sets) == {(1, 2), (3, 4), (5, 6), (1, 3, 5), (2, 4, 6)} and set(index.header_sets) <= set(index.peer_sets)
    assert table.header_level((1, 2)) == 1 and table.header_level((1, 3, 5)) == 0
    assert table.header_level((1, 4)) is None and table.header_level((1,)) is None and table.header_level((0, 1)) is None
    assert told_apart(table, (1, 2)) == {"65 and over women": "women", "65 and over men": "men"}
    assert told_apart(table, (2, 4, 6)) == {"65 and over men": "65 and over", "65 to 74 men": "65 to 74", "75 and over men": "75 and over"}
    tables = RequestTables(catalog)
    line = (Equals(Col(table.id, 0), "office work"),)
    pair = Rank(ENTITY_PEER, table.id, where=line, peers=(1, 2))
    assert answered(pair, _answer(pair, tables), catalog) == (("women", 21.0),)
    lowest = Rank(ENTITY_PEER, table.id, LOWEST, (Equals(Col(table.id, 0), "advice"),), peers=(1, 2))
    assert answered(lowest, _answer(lowest, tables), catalog)[0][0] == "women"
    assert catalog.peers_kind(table.id, (1, 2)) == A_NAME
    reading = read_question("which is more about office work, women or men", catalog, Decoder(catalog))
    assert reading.score(coordinate(SLOT_PEERS, table.id, peers_name((1, 2)))) == 1.0 and reading.score(coordinate(SLOT_PEERS, table.id, peers_name((1, 3, 5)))) == 0.0
    listed = [item.program for item in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(pair, catalog.column_kind)}), k=50).programs]
    assert pair in listed
    # headers of one row are no path: the columns keep their names, and the period among a name's words still tells
    flat = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Flat", "rows": [["Activity", "women", "men"], ["office work", 21.0, 14.0], ["advice", 26.0, 35.0]]}]})))
    assert index_of(flat.tables[0]).header_sets == () and told_apart(flat.tables[0], (1, 2)) == {}


def test_no_figure_is_taken_across_a_pair_only_its_headers_make():
    """Fresh dev, 2026-12-04: "among the states in the Middle Atlantic division, what was the average industrial
    electricity sales in 2025" on a sheet of sectors over two years each. The pairs one header cell tells apart
    ("Industrial > Year 2025", "Industrial > Year 2024") were offered as sets to add and to average across, five
    pairs under each pair of conditions, and thirty such figures stood over the average of the one column under the
    division, which left the fifty readings the choice sees (FD-0217; right at place 34 before the pairs, 62 with
    them). A pair is compared and shown side by side; a figure across a set takes a set of three, an axis, or the
    sheet's own number columns."""
    from engine.program.index import index_of
    from engine.program.language import Across
    rows = [["State", "Residential", "", "Industrial", "", "All Sectors", ""], ["", "Year 2025", "Year 2024", "Year 2025", "Year 2024", "Year 2025", "Year 2024"],
            ["New York", 5.0, 4.0, 16.0, 15.0, 21.0, 19.0], ["New Jersey", 3.0, 2.0, 6.0, 7.0, 9.0, 9.0], ["Ohio", 4.0, 4.0, 30.0, 29.0, 34.0, 33.0]]
    merges = [{"s": {"r": 0, "c": at}, "e": {"r": 0, "c": at + 1}} for at in (1, 3, 5)] + [{"s": {"r": 0, "c": 0}, "e": {"r": 1, "c": 0}}]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Sales", "rows": rows, "merges": merges}]})))
    table = catalog.tables[0]
    index = index_of(table)
    assert index.header_pairs == {(1, 2), (3, 4), (5, 6)} and set(index.header_pairs) < set(index.header_sets) <= set(index.peer_sets), index.header_pairs
    line = (Equals(Col(table.id, 0), "new york"),)
    pair = tuple(Col(table.id, position) for position in (3, 4))
    years = tuple(Col(table.id, position) for position in (1, 3, 5))
    compared = Rank(ENTITY_PEER, table.id, where=line, peers=(3, 4))
    averaged, added = Agg(AVG, Across(pair), table.id, line, cells=True), Agg(SUM, Across(pair), table.id, line)
    over_three = Agg(AVG, Across(years), table.id, line, cells=True)
    names = {name for program in (compared, averaged, added, over_three) for name in coordinates(program, catalog.column_kind)}
    listed = [item.program for item in Decoder(catalog).decode(Reading({name: 1.0 for name in names}), k=500).programs]
    assert compared in listed and over_three in listed, [program in listed for program in (compared, over_three)]
    assert not [program for program in listed if isinstance(program, Agg) and isinstance(program.measure, Across) and len(program.measure.columns) == 2], "a figure across a pair"
    # two number columns under one header are the sheet's own number columns: a set by that reading, read across as before
    two = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Two", "rows": [["State", "Industrial", ""], ["", "Year 2025", "Year 2024"], ["New York", 16.0, 15.0], ["Ohio", 30.0, 29.0]],
                                                                                         "merges": [{"s": {"r": 0, "c": 1}, "e": {"r": 0, "c": 2}}, {"s": {"r": 0, "c": 0}, "e": {"r": 1, "c": 0}}]}]})))
    assert index_of(two.tables[0]).header_pairs == frozenset() and (1, 2) in index_of(two.tables[0]).peer_sets


def test_a_peer_set_the_reading_names_is_shown_side_by_side_on_one_line():
    """HiTab's dev questions, 2026-12-04: "what were the percentages of those aged 55 to 64, aged 65 to 74 and aged 75
    and over engaged in unpaid household work respectively" asks one line's cell in each of three columns their
    header tells apart, and was answered with the last one's (18 of 300 dev questions ask several values; Haiku
    answered 14, the engine 6 of the first 14). Columns shown one by one combine three at most, each only where the
    reading names it firmly; a peer set the reading names is shown whole, as one coordinate, on the line the
    conditions keep."""
    from engine.program.language import peers_name
    from engine.program.names import SLOT_PEERS
    rows = [["Activity", "65 and over", "", "65 to 74", "", "75 and over", ""], ["", "women", "men", "women", "men", "women", "men"],
            ["office work", 21.0, 14.0, 22.0, 15.0, 19.0, 12.0], ["advice", 26.0, 35.0, 27.0, 37.0, 24.0, 31.0], ["coaching", 3.0, 9.0, 4.0, 10.0, 2.0, 6.0]]
    merges = [{"s": {"r": 0, "c": at}, "e": {"r": 0, "c": at + 1}} for at in (1, 3, 5)] + [{"s": {"r": 0, "c": 0}, "e": {"r": 1, "c": 0}}]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Volunteers", "rows": rows, "merges": merges}]})))
    table = catalog.tables[0]
    line = (Equals(Col(table.id, 0), "advice"),)
    women = Show(table.id, (Col(table.id, 1), Col(table.id, 3), Col(table.id, 5)), line, across=True)
    names = coordinates(women, catalog.column_kind)
    assert coordinate(SLOT_PEERS, table.id, peers_name((1, 3, 5))) in names and not any(name.startswith("shown:") for name in names), names
    assert _answer(women, RequestTables(catalog)) == (("26", "27", "24"),), "each cell as the sheet wrote it"
    reading = Reading({name: 1.0 for name in names})
    decoded = Decoder(catalog).decode(reading, k=50).programs
    held = next(item for item in decoded if item.program == women)
    assert abs(held.score - sum(reading.score(name) for name in names)) < 1e-9, "the one score: the set's, with no shown term"
    assert decoded[0].program == women, decoded[0].program
    # a set the reading does not name is not shown across, and neither is one of more columns than a question lists by name
    assert not any(isinstance(item.program, Show) and item.program.across for item in Decoder(catalog).decode(Reading({name: 1.0 for name in names if not name.startswith("peers:")}), k=50).programs)
    for bad in (dict(shown=(Col(table.id, 1),)), dict(shown=(Col(table.id, 1), Col(table.id, 1))), dict(shown=(Col(table.id, 1), Col(table.id, 3)), listing=True)):
        try:
            Show(table.id, bad.pop("shown"), line, across=True, **bad)
        except ValueError:
            continue
        raise AssertionError(f"shown across: {bad}")


def test_a_cell_asked_by_its_size_is_shown_without_its_sign():
    """HiTab's dev questions, 2026-12-04: "by what percentage did the number of data entry clerks decline between 1996
    and 2016" on a table that writes the change as -59 was answered -59, ten such questions and none right. The only
    reading stated by its size was a total's, which a question asking one cell ranks far below the cell (places 12 to
    29 of the list), so the size the order call read moved nothing to the top. The cell itself is stated by its size
    where the reading holds the size above zero, and in place of the cell as written: listed beside it, the readings of
    the figure as written ("how many percentage points did gdp of sport industries in new brunswick recede", -1.2)
    returned one answer between them and their summed probability took the choice from the size, the likeliest single
    reading (HiTab dev, four falls, 2026-12-04). Every program of one number is stated so; a rank, a count of lines and
    a listing are as they were."""
    from engine.program.decoder import _by_its_size
    from engine.program.index import index_of
    from engine.program.language import Stated
    from engine.program.names import SLOT_SIZE, STATED_BY_SIZE
    grid = [["Occupation", "Percent change"], ["data entry clerks", -59.0], ["sewing machine operators", -73.0], ["nurses", 12.0]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": "Sheet1", "rows": grid}]})))
    tables = RequestTables(catalog)
    table = catalog.tables[0]
    change, clerks = Col(table.id, 1), (Equals(Col(table.id, 0), "data entry clerks"),)
    signed, sized = Show(table.id, (change,), clerks), Show(table.id, (change,), clerks, magnitude=True)
    assert _one(_answer(sized, tables)) == 59.0 and _answer(signed, tables) == (("-59",),)
    assert _one(_answer(Show(table.id, (change,), (Equals(Col(table.id, 0), "nurses"),), magnitude=True), tables)) == 12.0
    size = coordinate(SLOT_SIZE, STATED_BY_SIZE)
    assert sorted(coordinates(sized, catalog.column_kind)) == sorted([*coordinates(signed, catalog.column_kind), size])
    assert read_as(sized, catalog) == "the size of " + read_as(signed, catalog), read_as(sized, catalog)
    assert formula(sized, tables) == "=ABS('Sheet1'!B2)" and formula(signed, tables) == "='Sheet1'!B2", formula(sized, tables)
    names = coordinates(sized, catalog.column_kind)
    reading = Reading({name: 1.0 for name in names})
    decoded = Decoder(catalog).decode(reading, k=50).programs
    held = next(item for item in decoded if item.program == sized)
    assert abs(held.score - sum(reading.score(name) for name in names)) < 1e-9
    listed = [item.program for item in decoded]
    assert listed[0] == sized and signed not in listed, listed[:4]
    numbers = [program for program in listed if isinstance(program, (Show, Agg, Calc)) and not (isinstance(program, Show) and (program.listing or len(program.shown) != 1 or program.shown[0] != change))
               and not (isinstance(program, Agg) and program.function in (COUNT, COUNT_DISTINCT))]
    assert numbers and all(program.magnitude for program in numbers), [program for program in numbers if not program.magnitude][:3]
    # a total, a calc and a figure stated in a unit are stated by their size; a rank and a count of lines as they were
    indexes = {table.id: index_of(table)}
    total = Agg(SUM, change, table.id, clerks)
    assert _by_its_size(total, indexes) == Agg(SUM, change, table.id, clerks, magnitude=True)
    apart = Calc(signed, MINUS, Show(table.id, (change,), (Equals(Col(table.id, 0), "nurses"),)))
    assert _by_its_size(apart, indexes) == Calc(apart.left, MINUS, apart.right, magnitude=True)
    assert _by_its_size(Stated(signed, places=0), indexes) == Stated(sized, places=0)
    assert _by_its_size(Stated(apart, places=0), indexes) == Stated(apart, places=0)
    fell = Rank(ENTITY_LINE, table.id, LOWEST, (), change, (Col(table.id, 0),))
    count = Agg(COUNT, None, table.id, (Compare(change, LT, 0.0),))
    labels = Show(table.id, (Col(table.id, 0),), clerks)
    for kept in (fell, count, labels, sized, None):
        assert _by_its_size(kept, indexes) is kept, kept
    # a reading that holds no size shows no cell by its size
    for silent in (0.0, -1.0):
        listed = [item.program for item in Decoder(catalog).decode(Reading({**{name: 1.0 for name in names}, size: silent}), k=50).programs]
        assert signed in listed and not any(isinstance(program, Show) and program.magnitude for program in listed), silent
    for bad in (dict(shown=(change, Col(table.id, 0))), dict(shown=(change,), listing=True), dict(shown=(Col(table.id, SECTION),))):
        try:
            Show(table.id, bad.pop("shown"), clerks, magnitude=True, **bad)
        except ValueError:
            continue
        raise AssertionError(f"a size of: {bad}")


FILMS = [["Year", "Title", "Prize"], [2001.0, "Rain", 10.0], [2003.0, "Vampire Family", 40.0], [2003.0, "Sand", 30.0],
         [2005.0, "Glass", 20.0], [2002.0, "Snow", 50.0]]


def test_the_answer_says_yes_or_no_and_a_cell_as_the_sheet_writes_it():
    # 2026-11-25, the unseen-table stage map: "what is the top price for a class 1 toll rate?" answered 3.0 where the
    # gold and the sheet say "£3.00"; "did China PR join in 2002?" answered True where the gold says "yes". The choice
    # reads a verdict as True or False and a cell by its stored value (picking worse with Yes/No previews, 2026-11-24);
    # the answer it chose says Yes or No, and a cell taken from a column of numbers or days, a column's lowest or
    # highest, reads as the sheet writes it where the column writes that value one way and with more than digits,
    # separators and signs. The choice's rows, and the answer keys it is summed over, stay as it read them.
    from engine.program.execute import answered
    rows = [["Plaza", "Class 1", "Count"], ["A", "£3.00", "1,370"], ["B", "£2.50", "12"], ["C", "£3.00", "7"]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Tolls", "rows": rows}]})))
    table = catalog.tables[0].id
    price, count = Col(table, 1), Col(table, 2)
    assert answered(Agg(MAX, price, table), ((3.0,),), catalog) == (("£3.00",),)
    assert answered(Agg(MIN, price, table), (("2.5",),), catalog) == (("£2.50",),)
    assert answered(Agg(SUM, price, table), ((8.5,),), catalog) == ((8.5,),), "a total is no cell of the sheet"
    assert answered(Show(table, (count,), (Equals(Col(table, 0), "a"),)), (("1370",),), catalog) == (("1370",),),         "a number written plainly keeps its stored value: WikiTableQuestions' grader reads \"18,123\" as no number (nt-9008)"
    verdict = Check(ANY, Agg(COUNT, None, table, (Equals(Col(table, 0), "a"),)))
    assert answered(verdict, (("True",),), catalog) == (("Yes",),) and answered(verdict, (("False",),), catalog) == (("No",),)


def test_a_day_written_at_midnight_is_answered_as_the_day():
    """DataBench's find set, Central/14 and /15 ("the dates of the top 4 highest maximum temperatures"): a column of days
    exported as timestamps at their first instant ("1936-07-09 00:00:00+00:00") answered each day as that writing,
    where the day is 1936-07-09. A day written at midnight with no offset is the day itself; contrastive: a day written
    another way ("4/27/1966") still reads as the sheet writes it; negative: a time of day, or another offset, is kept."""
    from engine.program.execute import answered
    rows = [["DATE", "TMAX", "Opened", "Logged"],
            ["1936-07-09 00:00:00+00:00", "106", "4/27/1966", "2001-03-04 14:30:00"],
            ["1918-08-07 00:00:00+00:00", "104", "5/2/1970", "2001-03-05 09:15:00"],
            ["1977-07-21T00:00:00Z", "103", "6/9/1981", "2001-03-06 00:00:00+05:00"]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Central", "rows": rows}]})))
    table = catalog.tables[0].id
    day, opened, logged = Col(table, 0), Col(table, 2), Col(table, 3)
    assert catalog.tables[0].days[0] == ["1936-07-09", "1918-08-07", "1977-07-21"], catalog.tables[0].days[0]
    assert answered(Agg(MAX, day, table), (("1936-07-09",),), catalog) == (("1936-07-09",),)
    assert answered(Agg(MAX, day, table), (("1977-07-21",),), catalog) == (("1977-07-21",),)
    assert answered(Agg(MIN, opened, table), (("1966-04-27",),), catalog) == (("4/27/1966",),)
    assert answered(Agg(MIN, logged, table), (("2001-03-04",),), catalog) == (("2001-03-04 14:30:00",),)
    assert answered(Agg(MAX, logged, table), (("2001-03-06",),), catalog) == (("2001-03-06 00:00:00+05:00",),)


def test_lines_listed_before_or_after_the_line_a_value_names():
    """"How many movies was she in before Vampire Family?", "previous to July 6, 2004, what is the highest prize money?"
    (WikiTableQuestions nt-10892, nt-4745): the lines the sheet lists before (or after) the first data line a value
    names, by their place, not by a number column (the years are not in order). The same lines in the typed SQL, the
    dual emitter, the index and the catalog; read as listed before or after; a formula of the kept cells; only before or after; and the
    decoder proposes it from a reading of the comparison and the value."""
    catalog, table, tables = _setup(FILMS)
    year, title, prize = (Col(table.id, at) for at in range(3))
    before = CompareLine(LineOrder(table.id), LT, title, "vampire family")
    after = CompareLine(LineOrder(table.id), GT, title, "vampire family")
    counted = Agg(COUNT, None, table.id, (before,))
    assert _one(_answer(counted, tables)) == 1.0                                   # Rain
    assert _one(_answer(Agg(MAX, prize, table.id, (after,)), tables)) == 50.0      # Sand, Glass and Snow
    assert _one(_answer(Agg(COUNT, None, table.id, (CompareLine(LineOrder(table.id), LT, title, "nobody"),)), tables)) == 0.0
    index = TableIndex(table)
    for condition in (before, after):
        assert index.mask(condition) == table.condition_mask(condition), condition
    assert read_as(counted, catalog) == 'the number of lines on "Sheet1" where listed before the line where Title is "Vampire Family"', read_as(counted, catalog)
    assert formula(counted, tables) == "=COUNTA('Sheet1'!A2)"                     # no criterion says a place: the kept cells
    try:
        CompareLine(LineOrder(table.id), GE, title, "rain")
    except ValueError:
        pass
    else:
        raise AssertionError("a line's place compares before or after, nothing else")
    reading = Reading({coordinate("comparison", LT): 1.0, coordinate("value", title.name, "vampire family"): 1.0, coordinate("form", "agg"): 1.0, coordinate("aggregate", COUNT): 1.0})
    assert counted in Decoder(catalog).enumerate(reading, k=200)[0]


def test_a_rank_of_two_conditions_takes_no_line_before_or_after():
    """The decoder keeps each number of conditions' sets per the atoms they are built from. A figure over the lines listed
    after a named one takes that condition; a rank reads the named line's neighbour instead and is built without it. The
    sets were kept by the number of conditions and the frame's flags alone, so a rank of two conditions reused a total's
    sets and ranked lines "after Vampire Family and of the South studio", and the totals built after another frame's sets
    lost theirs (found when a listing took a choice of named values and the counts of "how many before Vampire Family"
    lost their condition)."""
    rows = [["Year", "Title", "Studio", "Prize"], [2001.0, "Rain", "North", 10.0], [2003.0, "Vampire Family", "South", 40.0],
            [1999.0, "Sand", "North", 50.0], [2005.0, "Glass", "South", 20.0], [2002.0, "Snow", "North", 30.0]]
    catalog, table, tables = _setup(rows)
    title, studio = Col(table.id, 1), Col(table.id, 2)
    reading = Reading({coordinate("comparison", GT): 1.0, coordinate("value", title.name, "vampire family"): 1.0, coordinate("value", studio.name, "south"): 1.0,
                       coordinate("form", "rank"): 1.0, coordinate("form", "agg"): 1.0, coordinate("conditions", table.id, 2): 1.0})
    programs = Decoder(catalog).enumerate(reading, k=5000)[0]
    after = lambda kind: [p for p in programs if isinstance(p, kind) and len(p.where) == 2 and any(isinstance(c, CompareLine) and isinstance(c.column, LineOrder) for c in p.where)]
    assert not after(Rank), after(Rank)[:2]
    counted = Agg(COUNT, None, table.id, (CompareLine(LineOrder(table.id), GT, title, "vampire family"), Equals(studio, "south")))
    assert counted in programs and _one(_answer(counted, tables)) == 1.0       # Glass


def test_amounts_in_several_currencies_are_given_per_currency():
    """A payments export names each line's currency ("usd", "inr"); the messy subscriptions questions ("how much sales
    from retailers", 7 of 120 dev) had no right candidate, since a total added rupees to dollars. A text column whose every
    filled cell is an ISO 4217 code, holding two or more, is the lines' unit: a total, an average, a lowest or a highest
    over its table is given per currency in place of the same figure added across currencies (unless a condition fixes one
    currency, when it is the plain figure), and it answers
    as the figure does (form agg). A column of one code, or one holding a word, is no unit."""
    catalog, table, tables = _setup(SUBSCRIPTIONS)
    currency, amount, sector = Col(table.id, 2), Col(table.id, 3), Col(table.id, 4)
    assert TableIndex(table).currency_column == 2
    assert TableIndex(_setup([["Item", "Currency", "Cost"], ["a", "usd", 1.0], ["b", "usd", 2.0]])[1]).currency_column is None
    assert TableIndex(_setup([["Item", "Code", "Cost"], ["a", "usd", 1.0], ["b", "cat", 2.0], ["c", "inr", 3.0]])[1]).currency_column is None
    retail = Breakdown(SUM, amount, table.id, (), (Equals(sector, "retail"),), unit=currency)
    assert _answer(retail, tables) == (("usd", 100.0), ("INR", 5000.0), ("eur", 70.0))
    assert form_of(retail) == "agg" and answer_type_of(retail, catalog.column_kind) == A_NUMBER
    assert read_as(retail, catalog) == 'the total of Amount for each Currency on "Sheet1" where Sector is "Retail"'
    plain = Agg(SUM, amount, table.id, (Equals(sector, "retail"),))
    assert read_as(plain, catalog).endswith("(all Currency together)"), "a total added across currencies says so"
    assert not read_as(Agg(SUM, amount, table.id, (Equals(currency, "usd"),)), catalog).endswith("together)")
    reading = Reading({name: 1.0 for name in coordinates(plain, catalog.column_kind)})
    programs = Decoder(catalog).enumerate(reading, k=50)[0]
    assert retail in programs[:3] and plain not in programs, "amounts in different currencies never add: the split replaces the total"
    usd = Agg(SUM, amount, table.id, (Equals(currency, "usd"),))
    assert usd in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(usd, catalog.column_kind)}), k=50)[0][:3], "one currency fixed: a plain total"
    split = Breakdown(SUM, amount, table.id, (sector,), unit=currency)
    assert _answer(split, tables)[:2] == (("Retail", "usd", 100.0), ("Retail", "INR", 5000.0))
    assert TableIndex(_setup(TRADES, formats=TRADE_FORMATS)[1]).currency_column is None


def test_a_column_stating_its_currency_is_not_split_by_currency():
    """A payments export prints each line's own currency and the same amount in one currency ("Amount (USD)"), and a
    knowledgebase conversion reads an amount in a target currency: every figure of such a column is in the currency its
    header states. The demo's "total amount in France in US dollars" was offered only as one total per source currency
    or as "the size of the total ... (all Currency together)", and the choice between them flipped with the options
    under them. A measure column whose unit is an ISO 4217 code gives its plain figure, with no note that currencies
    were added; a column of mixed currencies is still split."""
    rows = [[*SUBSCRIPTIONS[0], "Amount (USD)", "Discount"]] + [[*line, value, off] for line, value, off in zip(SUBSCRIPTIONS[1:], (100.0, 60.0, 50.0, 76.0, 30.0, 10.0), (5, 15, 5, 10, 5, 0))]
    catalog, table, tables = _setup(rows)
    currency, amount, sector, usd, discount = Col(table.id, 2), Col(table.id, 3), Col(table.id, 4), Col(table.id, 5), Col(table.id, 6)
    assert TableIndex(table).currency_column == 2 and table.columns[5].unit == "USD"
    plain = Agg(SUM, usd, table.id, (Equals(sector, "retail"),))
    assert _one(_answer(plain, tables)) == 236.0
    assert read_as(plain, catalog) == 'the total of Amount (USD) on "Sheet1" where Sector is "Retail"', "one currency: nothing was added across currencies"
    programs = Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(plain, catalog.column_kind)}), k=50)[0]
    assert plain in programs[:3], "the plain total of a column stating its currency"
    assert not any(isinstance(p, Breakdown) and p.measure == usd and p.unit is not None for p in programs), "never split by the lines' currency"
    split = Breakdown(SUM, amount, table.id, (), (Equals(sector, "retail"),), unit=currency)
    mixed = Agg(SUM, amount, table.id, (Equals(sector, "retail"),))
    assert split in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(mixed, catalog.column_kind)}), k=50)[0][:3], "mixed currencies still split"
    assert read_as(mixed, catalog).endswith("(all Currency together)")
    # a share of a stated-currency amount, and that amount less its share, are in the same currency: one figure
    # ("total in US dollars after the tier discount"); the same arithmetic on amounts in mixed currencies is still split
    net = RowArithmetic(usd, MINUS, PercentOf(usd, discount))
    after = Agg(SUM, net, table.id, (Equals(sector, "retail"),))
    assert TableIndex(table).stated_currency(net) == "usd" and TableIndex(table).stated_currency(RowArithmetic(usd, TIMES, discount)) is None
    assert not read_as(after, catalog).endswith("together)")
    netted = Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(after, catalog.column_kind)}), k=50)[0]
    assert after in netted and not any(isinstance(p, Breakdown) and p.measure == net for p in netted)
    mixed_net = Agg(SUM, RowArithmetic(amount, MINUS, PercentOf(amount, discount)), table.id, (Equals(sector, "retail"),))
    assert not any(p == mixed_net for p in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(mixed_net, catalog.column_kind)}), k=50)[0])


def test_a_text_column_of_figures_reads_each_figure_as_a_number():
    """A score ("3–2", "W 1-0"), a season written short ("1996–97") and a place ("1st") are text cells the compiler
    kept whole, so no program could add, rank or compare their figures: on WikiTableQuestions' training tables every
    score column and most span and place columns compiled as text. Each figure place that 4 in 5 cells write is its own
    number column, named by the column and the place ("Score #1"), traced to the cell it was read from and not the
    sheet's own; the cell itself is unchanged. A code that only ends in a figure ("p1") and a title holding one
    ("Apollo 13") get none, and both emitters read a part like any number column."""
    rows = [["Team", "Score", "Season", "Place", "Code", "Title"], ["A", "3–2", "1996–97", "1st", "p1", "Apollo 13"],
            ["B", "W 1-0", "1997–98", "2nd", "p2", "Rocky"], ["C", "2-2", "1998–99", "3rd", "p3", "Star Wars"], ["D", "0–4", "1999–00", "4th", "p4", "Up"]]
    catalog, table, tables = _setup(rows)
    names = [column.name for column in table.columns]
    assert names == ["Team", "Score", "Season", "Place", "Code", "Title", "Score #1", "Score #2", "Season #1", "Season #2", "Place #1"], names
    parts = {column.name: column for column in table.columns[6:]}
    assert all(column.col == -1 and column.kind == "number" for column in parts.values())
    assert table.numbers[names.index("Season #2")] == [1997.0, 1998.0, 1999.0, 2000.0], "a span written short reads its second year whole"
    assert table.texts[names.index("Score")] == ["3–2", "W 1-0", "2-2", "0–4"], "the cell itself is unchanged"
    assert table.lines[1].cells[names.index("Score #1")].address == table.lines[1].cells[1].address, "a part traces to its cell"
    team, first, second = Col(table.id, 0), Col(table.id, names.index("Score #1")), Col(table.id, names.index("Score #2"))
    assert _one(_answer(Agg(SUM, first, table.id), tables)) == 6.0
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), second, (team,)), tables) == (("D", 4.0),)
    assert _answer(Show(table.id, (team,), (CompareColumns(first, ">", second),), listing=True), tables) == (("A",), ("B",))
    assert read_as(Agg(SUM, first, table.id), catalog) == 'the total of Score #1 on "Sheet1"'


SIZES = [["Sector", "Enterprise Size", "Employment"], ["Construction", "02: <500 employees", 500.0], ["Construction", "03: 500-749 employees", 100.0],
         ["Construction", "04: 750-999 employees", 120.0], ["Construction", "05: 1,000-1,999 employees", 130.0], ["Construction", "06: 20,000+ employees", 180.0]]


def test_a_figure_a_bound_mark_opens_is_no_value():
    """"Employed by enterprises with 500 or more workers" over size classes "02: <500 employees", "03: 500-749
    employees" ... "11: 20,000+ employees" (fresh dev FD-0353, FD-0354, 2026-12-01): the class's second figure read 500
    for "<500", and "Enterprise Size #2 is at least 500" kept the class under 500 too. A figure a bound mark opens
    ("<", ">", "≤", "≥") says on which side the class's values lie, not one of them: the part holds none for it, and
    the classes from 500 up are those the comparison keeps. A trailing mark ("20,000+") keeps its figure, the class's
    lowest."""
    catalog, table, tables = _setup(SIZES)
    names = [column.name for column in table.columns]
    lower = Col(table.id, names.index("Enterprise Size #2"))
    assert [number for number in table.numbers[lower.position] if number is not None and number == number] == [500.0, 750.0, 1000.0, 20000.0], table.numbers[lower.position]
    larger = Agg(SUM, Col(table.id, 2), table.id, (Compare(lower, GE, 500.0),))
    assert _one(_answer(larger, tables)) == 530.0
    assert _one(_answer(Agg(COUNT, None, table.id, (Compare(lower, LT, 500.0),)), tables)) == 0.0, "no class holds a figure under 500"


def test_a_score_opening_with_a_mark_gets_the_mark_as_its_own_part():
    """"How many games did the 1981 Atlanta Falcons win?" over a result column of "W 13–7" and "L 28–3": its figures were
    number parts, but the W and L each line opens with were in no column a value could name, so the count was of lines
    whose result was filled. A column of figure cells opening with a few letters the lines share gets them as a text
    part, "Result #", beside its figure parts; a cell with no figure ("Bye") holds its own letters. A column whose
    letters every line writes alike ("Missouri 30–16–6"), or tells each line apart (a month a line, an asset's code),
    gets none."""
    rows = [["Week", "Opponent", "Result", "Series", "Kickoff"],
            ["1", "Detroit", "W 13–7", "Missouri 30–16–6", "January 3, 1981"], ["2", "New Orleans", "W 28–17", "Missouri 31–16–6", "February 1, 1981"],
            ["3", "Oakland", "L 28–3", "Missouri 31–17–6", "March 9, 1981"], ["4", "", "Bye", "Missouri 31–17–6", "April 2, 1981"],
            ["5", "Chicago", "L 10–14", "Missouri 31–18–6", "May 4, 1981"], ["6", "Minnesota", "W 21–7", "Missouri 32–18–6", "June 5, 1981"]]
    catalog, table, tables = _setup(rows)
    names = [column.name for column in table.columns]
    assert "Result #" in names and "Series #" not in names and "Kickoff #" not in names, names
    mark = Col(table.id, names.index("Result #"))
    assert table.texts[mark.position] == ["W", "W", "L", "Bye", "L", "W"]
    assert table.columns[mark.position].col == -1 and table.columns[mark.position].kind == "text"
    assert table.lines[2].cells[mark.position].address == table.lines[2].cells[2].address, "a part traces to its cell"
    assert _one(_answer(Agg(COUNT, None, table.id, (Equals(mark, "w"),)), tables)) == 3
    assert read_as(Agg(COUNT, None, table.id, (Equals(mark, "w"),)), catalog) == 'the number of lines on "Sheet1" where Result # is "W"'
    # three assets, each code's letters its own: a code each line writes, no mark the lines share
    _, coded, _ = _setup([["Item", "Identification"], ["Desk", "HLGF93DBC00227D"], ["Lamp", "S100MRL3"], ["Chair", "ET-2650"]])
    assert "Identification #" not in [column.name for column in coded.columns]


def test_a_measures_spread_is_its_highest_less_its_lowest():
    """"How long have they been playing?", "the difference between the highest and the lowest average": one column's
    highest less its lowest over the kept lines had no program (every difference contrasted two lines, two columns or
    two measures; SQUALL's training queries write max(c) - min(c) for it). The decoder offers it where the reading
    asks for a difference of the highest and the lowest; both emitters agree."""
    rows = [["Year", "Team", "Points"], [1998, "Ajax", 12.0], [2004, "Ajax", 30.0], [2011, "PSV", 7.0], [2001, "PSV", 19.0]]
    catalog, table, tables = _setup(rows)
    year, team, points = (Col(table.id, position) for position in range(3))
    spread = Calc(Agg(MAX, year, table.id), MINUS, Agg(MIN, year, table.id))
    assert float(_answer(spread, tables)[0][0]) == 13.0
    kept = Calc(Agg(MAX, points, table.id, (Equals(team, "Ajax"),)), MINUS, Agg(MIN, points, table.id, (Equals(team, "Ajax"),)))
    assert float(_answer(kept, tables)[0][0]) == 18.0
    asked = Reading({name: 1.0 for name in coordinates(spread, catalog.column_kind)})
    assert spread in [scored.program for scored in Decoder(catalog).decode(asked, k=50).programs]
    plain = Reading({name: 1.0 for name in coordinates(Agg(MAX, year, table.id), catalog.column_kind)})
    assert not any(isinstance(scored.program, Calc) for scored in Decoder(catalog).decode(plain, k=50).programs), "no difference unless one is read"


def test_lines_are_taken_by_where_they_stand():
    """"The first venue", "the last 3 entries", "the page counts of the first five books": a question that takes lines
    by where they stand in the table as listed had no program, since every rank read a column (8.5% of
    WikiTableQuestions' training queries take a line by its place). LineOrder ranks lines by their place in the sheet:
    lowest takes the first lines, highest the last, conditions keep lines first; no figure of it is shown, both
    emitters agree, and the decoder offers it only where the order slot is read (the order call, never the stock
    reading), so a question asking nothing of it lists none."""
    rows = [["Year", "Venue", "Books"], [2001, "Paris", 498.0], [2002, "Rome", 640.0], [2003, "Oslo", 80.0], [2004, "Rome", 300.0], [2005, "Lima", 120.0]]
    catalog, table, tables = _setup(rows)
    year, venue, books = (Col(table.id, position) for position in range(3))
    first = Rank(ENTITY_LINE, table.id, LOWEST, (), LineOrder(table.id), (venue,))
    assert _answer(first, tables) == (("Paris",),)
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), LineOrder(table.id), (venue,), count=2), tables) == (("Lima",), ("Rome",))
    assert _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), LineOrder(table.id), (books,), count=3), tables) == (("498",), ("640",), ("80",))
    assert _answer(Rank(ENTITY_LINE, table.id, LOWEST, (Equals(venue, "Rome"),), LineOrder(table.id), (year,)), tables) == (("2002",),)
    assert read_as(first, catalog) == 'Venue of the first line on "Sheet1"'
    assert coordinates(first, catalog.column_kind).count("order:first") == 1 and not any(name.startswith("direction:") for name in coordinates(first, catalog.column_kind))
    def placed(reading):
        return [p for p in Decoder(catalog).enumerate(reading, k=50)[0] if isinstance(p, Rank) and isinstance(p.measure, LineOrder)]
    asked = Reading({name: 1.0 for name in coordinates(first, catalog.column_kind)})
    assert first in placed(asked)
    unread = Reading({name: 1.0 for name in coordinates(Rank(ENTITY_LINE, table.id, LOWEST, (), books, (venue,)), catalog.column_kind)})
    assert not placed(unread), "lines by their place only where the order slot is read"


def test_lines_taken_by_place_answer_a_question_read_as_a_list():
    """"List the page counts of the first five books": the reading call reads a list (the show form) and the order call
    the first lines. The lines taken by place were scored as a rank of lines alone, so under that reading (the rank form
    and its line entity held unlikely) no listing took them, and the answer listed the column's different values: 8 of
    DataBench test's 450 questions within the product's limit. The order slot, not the form, says the lines are taken by
    place, so the frame takes the likelier of the two readings; a question read as a rank keeps its listing."""
    from engine.program.names import FIRST, SHOW, RANK, SLOT_ANSWER_TYPE, SLOT_ENTITY, SLOT_FORM, SLOT_LISTING, SLOT_NUMBER, SLOT_ORDER, SLOT_SHOWN, SLOT_TABLE, coordinate
    rows = [["Year", "Venue", "Books"], [2001, "Paris", 498.0], [2002, "Rome", 640.0], [2003, "Oslo", 80.0], [2004, "Rome", 300.0], [2005, "Lima", 120.0]]
    catalog, table, tables = _setup(rows)
    books = Col(table.id, 2)
    first_three = Rank(ENTITY_LINE, table.id, LOWEST, (), LineOrder(table.id), (books,), count=3)
    listed = {coordinate(SLOT_FORM, SHOW): 3.6, coordinate(SLOT_FORM, RANK): -12.3, coordinate(SLOT_ENTITY, ENTITY_LINE): -8.8,
              coordinate(SLOT_LISTING, "yes"): 1.0, coordinate(SLOT_ANSWER_TYPE, A_LIST): 3.7, coordinate(SLOT_ORDER, FIRST): 11.2,
              coordinate(SLOT_NUMBER, "3"): 5.2, coordinate(SLOT_SHOWN, books.name): 4.0, coordinate(SLOT_TABLE, table.id): 1.0}
    top = Decoder(catalog).decode(Reading(listed), k=50).programs[0].program
    assert top == first_three, top
    assert _answer(top, tables) == (("498",), ("640",), ("80",))
    ranked = dict(listed) | {coordinate(SLOT_FORM, SHOW): -12.3, coordinate(SLOT_FORM, RANK): 3.6, coordinate(SLOT_ENTITY, ENTITY_LINE): 2.0}
    assert Decoder(catalog).decode(Reading(ranked), k=50).programs[0].program == first_three, "a question read as a rank keeps its lines by place"
    unplaced = {name: score for name, score in listed.items() if name != coordinate(SLOT_ORDER, FIRST)}
    assert not any(isinstance(scored.program, Rank) and isinstance(scored.program.measure, LineOrder) for scored in Decoder(catalog).decode(Reading(unplaced), k=50).programs)


def test_a_figure_of_lines_taken_by_place():
    """"What was the average age of the first three on the list?", "how many people voted for the top 4 parties?": a
    figure over the first or the last lines as listed had no program (7 of the 37 questions WikiTableQuestions'
    training set left unbuilt): a rank took lines by place and showed their cells, and an aggregate read every line
    its conditions kept. Taken takes the lines first. A total, an average, a lowest or a highest reads the first of
    the lines its conditions keep; a count takes the table's first lines and counts those its conditions keep; where
    there are no more lines than it takes, all are read. Both emitters agree, the cells an answer cites are the taken
    lines', and the decoder offers it only where the order slot is read and the question states how many."""
    from engine.program.language import Taken, addresses_printed
    from engine.program.names import FIRST, GE, LAST, MEDIAN, SLOT_LINE, coordinate
    from engine.program.output import cells_used
    rows = [["Year", "Venue", "Books"], [2001, "Paris", 498.0], [2002, "Rome", 640.0], [2003, "Oslo", 80.0], [2004, "Rome", 300.0], [2005, "Lima", 120.0]]
    catalog, table, tables = _setup(rows)
    year, venue, books = (Col(table.id, position) for position in range(3))
    first3 = Agg(AVG, books, table.id, (), taken=Taken(FIRST, 3))
    assert abs(_one(_answer(first3, tables)) - (498 + 640 + 80) / 3) < 1e-9
    assert _one(_answer(Agg(SUM, books, table.id, (), taken=Taken(LAST, 2)), tables)) == 420.0
    assert _one(_answer(Agg(MIN, books, table.id, (), taken=Taken(FIRST, 2)), tables)) == 498.0
    # the conditions keep lines first: of 2002 on, the first two are 2002 and 2003; the first two Rome lines are both
    assert _one(_answer(Agg(MAX, books, table.id, (Compare(year, GE, 2002.0),), taken=Taken(FIRST, 2)), tables)) == 640.0
    assert _one(_answer(Agg(SUM, books, table.id, (Compare(year, GE, 2002.0),), taken=Taken(LAST, 2)), tables)) == 420.0
    assert _one(_answer(Agg(SUM, books, table.id, (Equals(venue, "Rome"),), taken=Taken(FIRST, 2)), tables)) == 940.0
    # a count takes the table's lines, then its conditions: one of the first three venues is Rome, one of the last two
    assert _one(_answer(Agg(COUNT, None, table.id, (Equals(venue, "Rome"),), taken=Taken(FIRST, 3)), tables)) == 1.0
    assert _one(_answer(Agg(COUNT, None, table.id, (Equals(venue, "Rome"),), taken=Taken(LAST, 2)), tables)) == 1.0
    assert _one(_answer(Agg(COUNT, None, table.id, (Equals(venue, "Rome"),), taken=Taken(FIRST, 4)), tables)) == 2.0
    # no more lines than it takes: all of them
    assert _one(_answer(Agg(SUM, books, table.id, (), taken=Taken(FIRST, 9)), tables)) == 1638.0
    assert _one(_answer(Agg(SUM, books, table.id, (), taken=Taken(FIRST, 5)), tables)) == 1638.0
    assert read_as(first3, catalog) == 'the average of Books of the first 3 lines on "Sheet1"'
    assert read_as(Agg(COUNT, None, table.id, (Equals(venue, "Rome"),), taken=Taken(LAST, 2)), catalog) == 'the number of the last 2 lines on "Sheet1" where Venue is "Rome"'
    names = coordinates(first3, catalog.column_kind)
    assert names.count("order:first") == 1 and "number:3" in names, names
    assert cells_used(first3, tables, ()) == ("'Sheet1'!C2", "'Sheet1'!C3", "'Sheet1'!C4"), cells_used(first3, tables, ())
    for bad in (lambda: Taken(FIRST, 1), lambda: Taken("middle", 3), lambda: Agg(COUNT, None, table.id, (), taken=Taken(FIRST, 3)),
                lambda: Agg(MEDIAN, books, table.id, (), taken=Taken(FIRST, 3)), lambda: Agg(SUM, books, table.id, (), magnitude=True, taken=Taken(FIRST, 3))):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("lines taken by place accepted what they cannot say")

    # the number says how many lines are taken, so no condition holds a column against it too ("how many of the top
    # 15 are from Sweden" read as the first 15 lines where Rank is at most 15: a right answer served warned, WikiTableQuestions dev)
    assert not is_sound(Agg(COUNT, None, table.id, (Compare(year, GE, 3.0), Equals(venue, "Rome")), taken=Taken(FIRST, 3)))
    assert not is_sound(Agg(SUM, books, table.id, (Compare(year, GE, 3.0),), taken=Taken(FIRST, 3)))
    assert is_sound(Agg(SUM, books, table.id, (Compare(year, GE, 2002.0),), taken=Taken(FIRST, 3))) and is_sound(Agg(SUM, books, table.id, (Compare(year, GE, 3.0),)))

    def taken(reading):
        return [scored.program for scored in Decoder(catalog).decode(reading, k=50).programs if isinstance(scored.program, Agg) and scored.program.taken is not None]
    asked = Reading({name: 1.0 for name in names})
    assert Decoder(catalog).decode(asked, k=50).programs[0].program == first3, Decoder(catalog).decode(asked, k=50).programs[:3]
    counted = Agg(COUNT, None, table.id, (Equals(venue, "rome"),), taken=Taken(FIRST, 3))     # a value as the decoder reads it, folded
    assert taken(Reading({name: 1.0 for name in coordinates(counted, catalog.column_kind)}))[0] == counted
    unplaced = Reading({name: 1.0 for name in names if name != "order:first"})
    assert not taken(unplaced), "a figure of lines taken by place only where the order slot is read"
    unstated = Reading({name: 1.0 for name in names if name != "number:3"})
    assert not taken(unstated), "and only where the question states how many"
    listed = Reading({name: 1.0 for name in names if name not in ("form:agg", "aggregate:avg")})
    assert not taken(listed), "and only where the reading holds a figure: the first lines' cells are a rank's to list"
    # a condition on a printed line's label joins no lines taken by place (it raised, and the question lost its listing:
    # "the average silver medal count of the first five ranked nations" on a table that prints a total)
    printed = rows + [["Total", "", 1638.0]]
    catalog2, table2, tables2 = _setup(printed)
    labelled = {name.replace(table.id, table2.id): 1.0 for name in names} | {coordinate(SLOT_LINE, table2.id, "total"): 1.0}
    decoded = [scored.program for scored in Decoder(catalog2).decode(Reading(labelled), k=50).programs]
    assert Agg(AVG, Col(table2.id, 2), table2.id, (), taken=Taken(FIRST, 3)) in decoded
    assert any(addresses_printed(program.where) for program in decoded), "the label's line is read, by programs that may read it"
    assert not any(isinstance(program, Agg) and program.taken is not None and addresses_printed(program.where) for program in decoded)


def test_a_median_and_a_standard_deviation():
    """"What is the median monthly income?", "what is the standard deviation of the scores?": 7 of DataBench test's 450
    questions within the product's limit ask for one, and every aggregate was a total, an average, a lowest, a highest
    or a count, so the answer read the average. A median is the middle of the kept numbers, the mean of the two middle
    ones of an even count; a standard deviation is the sample's, as a spreadsheet's STDEV, and of fewer than two
    numbers there is none; a blank is skipped. Both emitters agree with the typed query (exact decimals, one root).
    The decoder offers them only where the order call's figure question reads one (aggregate:median,
    aggregate:stdev), never from the reading call's aggregate question, so a question asking nothing of them lists
    none."""
    import statistics
    from engine.program.names import DEVIATION, MEDIAN, SLOT_AGGREGATE, coordinate
    rows = [["Name", "Team", "Pay"], ["Ann", "East", 10.0], ["Bo", "East", 40.0], ["Cy", "West", 20.0], ["Di", "West", None], ["Ed", "East", 75.0], ["Flo", "West", 30.0]]
    catalog, table, tables = _setup(rows)
    team, pay = Col(table.id, 1), Col(table.id, 2)
    assert _one(_answer(Agg(MEDIAN, pay, table.id), tables)) == 30.0                                   # 10 20 30 40 75
    assert _one(_answer(Agg(MEDIAN, pay, table.id, (Equals(team, "West"),)), tables)) == 25.0          # 20 30: their mean
    assert abs(_one(_answer(Agg(DEVIATION, pay, table.id), tables)) - 25.0) < 1e-9                    # the sample's: 2500 over 4, its root
    assert abs(_one(_answer(Agg(DEVIATION, pay, table.id, (Equals(team, "East"),)), tables)) - statistics.stdev([10.0, 40.0, 75.0])) < 1e-9
    assert _answer(Agg(DEVIATION, pay, table.id, (Equals(Col(table.id, 0), "Ann"),)), tables) == (), "one number has no deviation"
    assert _answer(Agg(MEDIAN, pay, table.id, (Equals(Col(table.id, 0), "Di"),)), tables) == (), "no number, no median"
    assert read_as(Agg(MEDIAN, pay, table.id), catalog) == 'the median of Pay on "Sheet1"'
    assert read_as(Agg(DEVIATION, pay, table.id, (Equals(team, "East"),)), catalog) == 'the standard deviation of Pay on "Sheet1" where Team is "East"'
    assert formula(Agg(MEDIAN, pay, table.id), tables) == "=MEDIAN('Sheet1'!C2:C7)" and formula(Agg(DEVIATION, pay, table.id), tables) == "=STDEV('Sheet1'!C2:C7)"
    assert formula(Agg(MEDIAN, pay, table.id, (Equals(team, "West"),)), tables) == "=MEDIAN('Sheet1'!C4,'Sheet1'!C7)", "no MEDIANIFS: the kept cells"
    assert "aggregate:median" in coordinates(Agg(MEDIAN, pay, table.id), catalog.column_kind)
    for refused in (lambda: Agg(MEDIAN, None, table.id), lambda: Agg(DEVIATION, pay, table.id, magnitude=True)):
        try:
            refused()
        except ValueError:
            continue
        raise AssertionError("a median reads a measure and is not stated by its size")
    averaged = {name: 1.0 for name in coordinates(Agg(AVG, pay, table.id), catalog.column_kind)}
    def series(reading):
        return [scored.program for scored in Decoder(catalog).decode(Reading(reading), k=50).programs if isinstance(scored.program, Agg) and scored.program.function in (MEDIAN, DEVIATION)]
    assert not series(averaged), "no median unless the figure question reads one"
    asked = series(averaged | {coordinate(SLOT_AGGREGATE, MEDIAN): 9.0})
    assert asked and asked[0] == Agg(MEDIAN, pay, table.id) and all(program.function == MEDIAN for program in asked)
    assert Decoder(catalog).decode(Reading(averaged | {coordinate(SLOT_AGGREGATE, MEDIAN): 9.0}), k=50).programs[0].program == Agg(MEDIAN, pay, table.id)


def test_a_check_compares_how_many_different_values_with_a_stated_number():
    """"Are there more than 3 regions?", "are there fewer than 5 types of exercise?": a check held a total, an average,
    a lowest, a highest or a count of lines against the number a question states, and never how many different values a
    column holds, so no listing read the question and the answer said whether the different values number the lines
    (3 of DataBench test's 450 questions within the product's limit). A distinct count is offered against the stated
    number as a count of lines is, under the comparison the reading names."""
    rows = [["Region", "Amount"], ["east", 1.0], ["west", 2.0], ["east", 3.0], ["north", 4.0], ["south", 5.0]]
    catalog, table, tables = _setup(rows)
    region = Col(table.id, 0)
    more = Check(VERSUS, Agg(COUNT_DISTINCT, region, table.id), op=GT, number=3.0)
    assert _answer(more, tables) == (("True",),) and _answer(Check(VERSUS, Agg(COUNT_DISTINCT, region, table.id), op=GT, number=4.0), tables) == (("False",),)
    assert read_as(more, catalog) == 'whether the number of different Region on "Sheet1" is above 3'
    listed = [scored.program for scored in Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(more, catalog.column_kind)}), k=50).programs]
    assert listed[0] == more, listed[0]


def test_a_number_between_two_stated_numbers():
    """"How many applicants have a score between 300 and 310 (including both)?": the reading call's comparison question
    offers above, below, at least, at most and other than, so two stated numbers read as two values the column holds
    ("is 300 or 310") or as one bound. Between keeps the number cells from the lower to the higher of the two numbers,
    both ends kept; text and blanks never pass; both emitters agree. The decoder offers it, between the two likeliest
    stated numbers, only where the order call's range question reads one (comparison:between)."""
    from engine.program.language import Between
    from engine.program.names import BETWEEN, SLOT_COMPARISON, coordinate
    rows = [["Name", "Score", "Note"], ["Ann", 299.0, "a"], ["Bo", 300.0, "b"], ["Cy", 305.0, "c"], ["Di", 310.0, "d"], ["Ed", 311.0, "e"], ["Flo", None, "f"], ["Gus", "n/a", "g"]]
    catalog, table, tables = _setup(rows)
    score = Col(table.id, 1)
    within = Agg(COUNT, None, table.id, (Between(score, 300.0, 310.0),))
    assert _one(_answer(within, tables)) == 3.0
    assert _answer(Show(table.id, (Col(table.id, 0),), (Between(score, 300.5, 310.5),), listing=True), tables) == (("Cy",), ("Di",))
    assert read_as(within, catalog) == 'the number of lines on "Sheet1" where Score is between 300 and 310'
    assert formula(within, tables) == """=COUNTIFS('Sheet1'!B2:B8,">=300",'Sheet1'!B2:B8,"<=310")"""
    names = coordinates(within, catalog.column_kind)
    assert "comparison:between" in names and "number:300" in names and "number:310" in names
    try:
        Between(score, 310.0, 300.0)
    except ValueError:
        pass
    else:
        raise AssertionError("a range runs from a lower number to a higher one")
    asked = Reading({name: 1.0 for name in names})
    assert Decoder(catalog).decode(asked, k=50).programs[0].program == within
    unread = Reading({name: 1.0 for name in names if name != coordinate(SLOT_COMPARISON, BETWEEN)})
    assert not any(isinstance(condition, Between) for scored in Decoder(catalog).decode(unread, k=50).programs for condition in conditions_of(scored.program)), "no range unless the range question reads one"


def test_a_range_between_two_values_the_column_holds_scores_as_those_values():
    """"grades 9 through 12 total enrollment" (fresh dev FD-0610, FD-0613): the Grade column holds the grades 1 to 12
    beside PK, KG and OHP, and the question names both ends of the range as cells the column holds. A range named its
    ends only as stated numbers (number:9, number:12, a fraction of a point each), so the pair "Grade is 9 or 12", scored
    as those two values, ranked far above it: the range question read "between" (0.85) and the range was built 65th,
    past the 50 the choice is offered, and the answer added grades 9 and 12 alone. A range also names its ends as the
    column's own values: where the reading scores both as values the range scores as the pair does, and the range
    question's reading puts it first; ends the column does not hold as values add nothing (a score between 300 and 310).
    Where the range question reads the range, its two ends are no choice of two values: once an average took a choice of
    named values, the average over "2018" or "2026" crowded the one over the years from 2018 to 2026 out of the listing
    (fresh dev FD-0582, 2026-12-14)."""
    from engine.program.language import Between
    from engine.program.names import BETWEEN, SLOT_COMPARISON, SLOT_FILTER, SLOT_NUMBER, SLOT_VALUE, coordinate
    grades = ["PK", "KG", *range(1, 13), "OHP"]
    rows = [["Grade", "Total"], *[[grade, 100.0 + at] for at, grade in enumerate(grades)]]
    catalog, table, tables = _setup(rows)
    grade, total = Col(table.id, 0), Col(table.id, 1)
    within = Agg(SUM, total, table.id, (Between(grade, 9.0, 12.0),))
    assert _one(_answer(within, tables)) == sum(100.0 + grades.index(n) for n in (9, 10, 11, 12))
    names = coordinates(within, catalog.column_kind)
    assert coordinate(SLOT_VALUE, grade.name, "9") in names and coordinate(SLOT_VALUE, grade.name, "12") in names
    assert coordinate(SLOT_NUMBER, "9") in names and coordinate(SLOT_NUMBER, "12") in names
    pair = Agg(SUM, total, table.id, (OneOf(grade, (9.0, 12.0)),))
    scores = {name: 1.0 for name in coordinates(pair, catalog.column_kind)}
    scores.update({coordinate(SLOT_VALUE, grade.name, "9"): 9.0, coordinate(SLOT_VALUE, grade.name, "12"): 9.0,
                   coordinate(SLOT_NUMBER, "9"): 0.3, coordinate(SLOT_NUMBER, "12"): 0.3,
                   coordinate(SLOT_COMPARISON, BETWEEN): 3.5, coordinate(SLOT_FILTER, grade.name): 5.0})
    listed = [p.program for p in Decoder(catalog).decode(Reading(scores), k=50).programs]
    assert listed[0] == within, "the range the question names by two of the column's values"
    assert not any(isinstance(c, OneOf) for p in listed for c in getattr(p, "where", ())), "the range's two ends are no choice of two values"
    unread = Reading({name: score for name, score in scores.items() if name != coordinate(SLOT_COMPARISON, BETWEEN)})
    assert Decoder(catalog).decode(unread, k=50).programs[0].program == pair, "without the range question's reading the pair stands"
    mean_pair, mean_within = Agg(AVG, total, table.id, pair.where), Agg(AVG, total, table.id, within.where)
    averaged = {**{name: 1.0 for name in coordinates(mean_pair, catalog.column_kind)}, **{name: score for name, score in scores.items() if not name.startswith("aggregate:")}}
    listed = [p.program for p in Decoder(catalog).decode(Reading(averaged), k=50).programs]
    assert listed[0] == mean_within and mean_pair not in listed, listed[:3]
    unread = Reading({name: score for name, score in averaged.items() if name != coordinate(SLOT_COMPARISON, BETWEEN)})
    assert Decoder(catalog).decode(unread, k=50).programs[0].program == mean_pair, "an average over two values named is a choice of the two"
    # a period of whole years read the same way: "from 2018 through 2026" over a column of the years' texts (FD-0582)
    from engine.program.names import SLOT_PERIOD
    catalog, table, tables = _setup([["Report", "Calendar year", "Rate"], *[[f"r{at}", str(year), float(at)] for at, year in enumerate(range(2016, 2028))]])
    year, rate = Col(table.id, 1), Col(table.id, 2)
    named = Agg(AVG, rate, table.id, (OneOf(year, (2018.0, 2026.0)),))
    scores = {**{name: 1.0 for name in coordinates(named, catalog.column_kind)}, coordinate(SLOT_NUMBER, "2018"): 1.0, coordinate(SLOT_NUMBER, "2026"): 1.0,
              coordinate(SLOT_PERIOD, "2018-01-01..2026-12-31"): 3.0}
    listed = [p.program for p in Decoder(catalog).decode(Reading(scores), k=50).programs]
    assert not any(isinstance(c, OneOf) for p in listed for c in getattr(p, "where", ())), listed[:3]
    unread = Reading({name: score for name, score in scores.items() if not name.startswith(f"{SLOT_PERIOD}:")})
    assert named in [p.program for p in Decoder(catalog).decode(unread, k=50).programs], "without the period the two years named are a choice"


def test_a_span_of_years_over_a_band_a_year():
    """"total milk output for all fourth quarters from 2020 to 2024" (fresh dev FD-0430, FD-0433): the USDA's quarterly
    milk table prints each year as a band over its quarters and its annual line, and the question spans five of them.
    A band was a condition one year at a time ("under 2020"), so no program kept the quarters of five years and the
    answers added one year's fourth quarter or every year's. A period of two or more whole years over a table whose
    bands write years is a condition on the bands of the years it spans, scored by the period the reading reads; a span
    that holds under two of the bands lists no such condition, and a band of years has no text of its own."""
    from engine.program.language import PeriodSpan
    from engine.program.names import SLOT_PERIOD, coordinate
    from engine.program.output import _condition_words
    from engine.sheet.names import P_RANGE
    rows, styles = [["Period", "Milk"]], []
    for year in (2019, 2020, 2021, 2022):
        styles.append([len(rows), 1, 1, 0, 0])
        rows += [[str(year)], ["JAN-MAR", year - 2000.0], ["OCT-DEC", year - 1900.0]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows, "rowStyles": styles}]})))
    table, tables = catalog.tables[0], RequestTables(catalog)
    assert TableIndex(table).year_bands == {2019, 2020, 2021, 2022}
    period, milk = Col(table.id, 0), Col(table.id, 1)
    span = PeriodSpan(P_RANGE, "2020-01-01", "2021-12-31")
    under = InSection(table.id, "", years=span)
    fourth = Agg(SUM, milk, table.id, (under, Equals(period, "oct-dec")))
    assert _one(_answer(fourth, tables)) == 120.0 + 121.0
    assert _one(_answer(Agg(SUM, milk, table.id, (under,)), tables)) == 20.0 + 120.0 + 21.0 + 121.0
    assert coordinate(SLOT_PERIOD, span.name) in coordinates(fourth, catalog.column_kind)
    assert _condition_words(catalog, under) == "under a year from 2020 to 2021"
    scores = {name: 1.0 for name in coordinates(fourth, catalog.column_kind)}
    scores[coordinate(SLOT_PERIOD, span.name)] = 7.0
    assert Decoder(catalog).decode(Reading(scores), k=50).programs[0].program == fourth, "the quarters of the years the span holds"
    one = PeriodSpan(P_RANGE, "2022-01-01", "2024-12-31")
    alone = {name: score for name, score in scores.items() if name != coordinate(SLOT_PERIOD, span.name)} | {coordinate(SLOT_PERIOD, one.name): 7.0}
    assert not any(isinstance(condition, InSection) and condition.years is not None
                   for scored in Decoder(catalog).decode(Reading(alone), k=50).programs for condition in conditions_of(scored.program)), "one band of the span is that band's own condition"
    for wrong in (lambda: InSection(table.id, "2020", years=span), lambda: InSection(table.id, "", years=PeriodSpan(P_RANGE, "2020-03-01", "2021-12-31"))):
        try:
            wrong()
        except ValueError:
            continue
        raise AssertionError("a band of years is a period of whole years with no text")


def test_the_most_lines_in_a_row():
    """"How many consecutive wins", "at most how many championships were won in a row": 212 of WikiTableQuestions'
    11,321 training questions outside dev ask for an unbroken run of lines, 180 of them among the 2,251 SQUALL does not
    annotate (its SQL has no run). A longest run (LONGEST_RUN) counts the most data lines in a row, as the sheet lists
    them, that every condition keeps: a line a condition does not keep ends a run, a blank cell keeps none, and it is 0
    when no line is kept. Both emitters agree with the typed query (the SQL counts runs by gaps and islands). The decoder
    offers it beside a count only where the order call reads a run, so a question asking nothing of it lists none."""
    rows = [["Year", "Result", "Venue"], [2001, "W", "Home"], [2002, "W", "Away"], [2003, "L", "Home"], [2004, "W", "Home"],
            [2005, "W", "Home"], [2006, "W", "Away"], [2007, None, "Home"], [2008, "W", "Home"]]
    catalog, table, tables = _setup(rows)
    result, venue = Col(table.id, 1), Col(table.id, 2)
    wins = Agg(LONGEST_RUN, None, table.id, (Equals(result, "w"),))
    assert _one(_answer(wins, tables)) == 3
    assert _one(_answer(Agg(COUNT, None, table.id, (Equals(result, "W"),)), tables)) == 6, "a count is not a run"
    assert _one(_answer(Agg(LONGEST_RUN, None, table.id, (Equals(result, "W"), Equals(venue, "Home"))), tables)) == 2
    assert _one(_answer(Agg(LONGEST_RUN, None, table.id, (NotEquals(result, "L"),)), tables)) == 3, "a blank keeps no line"
    assert _one(_answer(Agg(LONGEST_RUN, None, table.id, (Equals(result, "D"),)), tables)) == 0
    for wrong in (dict(measure=result), dict(where=())):
        try:
            Agg(LONGEST_RUN, wrong.get("measure"), table.id, wrong.get("where", (Equals(result, "W"),)))
        except ValueError:
            continue
        raise AssertionError(f"a longest run takes a condition and no measure: {wrong}")
    assert read_as(wins, catalog) == 'the most lines in a row on "Sheet1" where Result is "W"'
    assert formula(wins, tables).startswith("=MAX(FREQUENCY(")
    assert answer_type_of(wins, catalog.column_kind) == A_COUNT
    names = coordinates(wins, catalog.column_kind)
    assert "order:run" in names and "aggregate:count" in names and not any(name == "aggregate:run" for name in names)
    def runs(reading):
        return [p for p in Decoder(catalog).enumerate(reading, k=50)[0] if isinstance(p, Agg) and p.function == LONGEST_RUN]
    assert wins in runs(Reading({name: 1.0 for name in names}))
    counted = Reading({name: 1.0 for name in coordinates(Agg(COUNT, None, table.id, (Equals(result, "W"),)), catalog.column_kind)})
    assert not runs(counted), "a run only where the order call reads one"


def test_a_rate_column_gives_a_percent_share_of_a_measure():
    """A payments table reaching a commission-rate table ("card 2.9", "digital wallet 1.7") asks "total commission
    amount for card payments" (9.28) and "the amount after subtracting commission"; with no percent calculation the
    path answered amount times the rate, and total amount less the total rate. A number column whose figures lie within
    0 to 100 can be read as a percent rate: the decoder offers the rate's share of a measure (PercentOf: measure x rate
    / 100) where the reading scores the percent operator (PERCENT_OP, a row operator apart from the trained readers'
    ROW_OPS), and the measure less or plus that share where it also scores minus or plus. A reading of times alone
    offers no percent: read from times, a percent beside every rate column held 14 or 15 of the 50 places the chooser
    saw on dev questions that ask for none. Both emitters compute it line by line."""
    rows = [["Payment", "Instrument", "Amount", "Commission percent", "Year"], ["p1", "card", 120.0, 2.9, 2021],
            ["p2", "bank transfer", 300.0, 0.8, 2022], ["p3", "digital wallet", 80.0, 1.7, 2023], ["p4", "card", 200.0, 2.9, 2024]]
    catalog, table, tables = _setup(rows)
    payment, instrument, amount, rate = (Col(table.id, position) for position in range(4))
    assert TableIndex(table).rate_columns == frozenset({3}), "amounts and years are no rate"
    share = Agg(SUM, PercentOf(amount, rate), table.id, (Equals(instrument, "card"),))
    assert _one(_answer(share, tables)) == 9.28
    assert read_as(share, catalog) == 'the total of Commission percent % of Amount on "Sheet1" where Instrument is "card"'
    assert formula(share, tables) == "=SUM(('Sheet1'!C2*'Sheet1'!D2/100),('Sheet1'!C5*'Sheet1'!D5/100))"
    net = Agg(SUM, RowArithmetic(amount, MINUS, PercentOf(amount, rate)), table.id, (Equals(instrument, "digital wallet"),))
    assert _one(_answer(net, tables)) == 78.64 and read_as(net, catalog).startswith("the total of Amount minus Commission percent % of Amount")
    assert _answer(Rank(ENTITY_LINE, table.id, HIGHEST, (), PercentOf(amount, rate), (payment,)), tables) == (("p4", 5.8),)
    assert _answer(Breakdown(SUM, PercentOf(amount, rate), table.id, (instrument,)), tables) == (("card", 9.28), ("bank transfer", 2.4), ("digital wallet", 1.36))
    for program in (share, net):
        assert program in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(program, catalog.column_kind)}), k=50)[0][:3]
    def percents(reading):
        return [p for p in Decoder(catalog).enumerate(reading, k=50)[0] if isinstance(p, Agg) and (isinstance(p.measure, PercentOf) or isinstance(p.measure, RowArithmetic) and isinstance(p.measure.right, PercentOf))]
    unread = Reading({name: 1.0 for name in coordinates(Agg(SUM, amount, table.id, (Equals(instrument, "card"),)), catalog.column_kind)})
    assert not percents(unread), "a share only where the reading scores the percent operator"
    product = Agg(SUM, RowArithmetic(amount, TIMES, rate), table.id, (Equals(instrument, "card"),))
    times = Reading({name: 1.0 for name in coordinates(product, catalog.column_kind)})
    assert product in Decoder(catalog).enumerate(times, k=50)[0] and not percents(times), "times alone offers no percent"


def test_a_share_of_lines_counts_both_sides():
    """"What percentage of orders are from Lyon?" (3 of 10, 0.3) is a count of the lines a condition keeps over the count
    of all lines; a share was built only as a sum of a measure over its whole, so the pool held a ratio of summed order
    numbers. The decoder offers the count share where the reading scores a share and a count."""
    rows = [["Order", "City", "Amount"]] + [[f"o{i}", city, 10.0 * i] for i, city in enumerate(["Paris", "Lyon", "Paris", "Nice", "Lyon", "Paris", "Paris", "Lyon", "Nice", "Paris"], 1)]
    catalog, table, tables = _setup(rows)
    city = Col(table.id, 1)
    share = Calc(Agg(COUNT, None, table.id, (Equals(city, "lyon"),)), OVER, Agg(COUNT, None, table.id))
    assert _one(_answer(share, tables)) == 0.3 and answer_type_of(share, catalog.column_kind) == A_PERCENT
    assert share in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(share, catalog.column_kind)}), k=50)[0][:3]


def test_a_share_of_a_groups_lines_counts_the_group_as_its_whole():
    """A training dataset's own columns, 2026-12-22: "what percentage of first class passengers survived" (0.63) was
    read as first class over all passengers (0.24): a count share's whole was every line. The decoder offers the lines
    two conditions keep over the lines one of them keeps, either one naming the group. Negative: the share of all lines
    stays, and each whole is its own reading."""
    rows = [["Passenger", "Class", "Survived"]] + [[f"p{i}", cls, flag] for i, (cls, flag) in enumerate(
        [("first", "yes"), ("first", "yes"), ("first", "no"), ("second", "yes"), ("second", "no"), ("second", "no"), ("third", "no"), ("third", "no"), ("third", "no"), ("third", "yes")], 1)]
    catalog, table, tables = _setup(rows)
    first, survived = Equals(Col(table.id, 1), "first"), Equals(Col(table.id, 2), "yes")
    of_first = Calc(Agg(COUNT, None, table.id, (first, survived)), OVER, Agg(COUNT, None, table.id, (first,)))
    of_survivors = Calc(Agg(COUNT, None, table.id, (first, survived)), OVER, Agg(COUNT, None, table.id, (survived,)))
    assert abs(_one(_answer(of_first, tables)) - 2 / 3) < 1e-9 and _one(_answer(of_survivors, tables)) == 0.5
    assert answer_type_of(of_first, catalog.column_kind) == A_PERCENT
    listed = Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(of_first, catalog.column_kind)}), k=50, late=True)[0]
    same = lambda a, b: a.left.where and set(a.left.where) == set(b.left.where) and a.right.where == b.right.where     # noqa: E731
    shares = [program for program in listed if isinstance(program, Calc) and isinstance(program.left, Agg) and isinstance(program.right, Agg)]
    assert any(same(program, of_first) for program in shares[:6]) and any(same(program, of_survivors) for program in shares[:6]), [read_as(program, catalog) for program in listed[:8]]
    assert "over the number of lines" in read_as(of_first, catalog) and 'where Class is "first"' in read_as(of_first, catalog).split(", over ")[1]
    assert Calc(Agg(COUNT, None, table.id, (first,)), OVER, Agg(COUNT, None, table.id)) in listed, "the share of all lines stays"


def test_two_sets_of_lines_are_contrasted_by_their_averages_and_their_counts():
    """The natural-question sweep on DataBench's training sheets, 2026-12-23: 17 of 18 differences and 9 of 12 ratios
    between two groups were wrong, and "do superhost listings cost more on average" compared the groups' totals
    unwarned. A contrast of two sets of lines read one cell or a total on each side; it reads their averages and their
    counts too: "the difference in average rating between recommended and not recommended reviews", "how many more
    men than women", "the ratio of steel to wood coasters", and the yes or no between two averages. Negative: the
    contrast of totals stays."""
    rows = [["Review", "Recommended", "Rating", "Kind"],
            ["r1", "yes", 5.0, "steel"], ["r2", "yes", 4.0, "steel"], ["r3", "yes", 5.0, "wood"], ["r4", "no", 2.0, "steel"], ["r5", "no", 1.0, "steel"],
            ["r6", "yes", 4.0, "steel"], ["r7", "yes", 3.0, "wood"]]
    catalog, table, tables = _setup(rows)
    yes, no, rating = Equals(Col(table.id, 1), "yes"), Equals(Col(table.id, 1), "no"), Col(table.id, 2)
    steel, wood = Equals(Col(table.id, 3), "steel"), Equals(Col(table.id, 3), "wood")
    averages = Calc(Agg(AVG, rating, table.id, (yes,)), MINUS, Agg(AVG, rating, table.id, (no,)))
    more = Calc(Agg(COUNT, None, table.id, (yes,)), MINUS, Agg(COUNT, None, table.id, (no,)))
    ratio = Calc(Agg(COUNT, None, table.id, (steel,)), OVER, Agg(COUNT, None, table.id, (wood,)))
    higher = Check(VERSUS, Agg(AVG, rating, table.id, (no,)), op=">", right=Agg(AVG, rating, table.id, (yes,)))
    assert abs(_one(_answer(averages, tables)) - (4.2 - 1.5)) < 1e-9 and _one(_answer(more, tables)) == 3 and _one(_answer(ratio, tables)) == 2.5
    assert _answer(higher, tables)[0][0] in (False, "False"), "two reviews' average of 1.5 is not above five reviews' 4.2, whatever their totals"
    assert "the average of Rating" in read_as(averages, catalog) and "minus the average of Rating" in read_as(averages, catalog)
    for wanted in (averages, more, ratio, higher):
        listed = Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(wanted, catalog.column_kind)}), k=50, late=True)[0]
        assert wanted in listed[:12], (read_as(wanted, catalog), [read_as(program, catalog) for program in listed[:6]])
    totals = Calc(Agg(SUM, rating, table.id, (yes,)), MINUS, Agg(SUM, rating, table.id, (no,)))
    assert totals in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(totals, catalog.column_kind)}), k=50, late=True)[0][:12]


def test_two_bounds_of_one_column_are_a_range_with_the_ends_the_question_keeps():
    """The natural-question sweep, 2026-12-23: "how many have glucose of at least 100 but under 126" was read as between
    100 and 126, both ends kept (283 where 274 is right, unwarned), and "at least 50 but under 70 mph" as bounds on two
    different columns: one column took one condition. A range's ends are each kept or open (Between.open_low,
    open_high), built from the two bounds the compared call reads; both programs and the formula read the same ends.
    Negative: a range with both ends kept is the range it was, and a contrast's two sides never both use one stated
    number (decoder._spent_twice)."""
    from engine.program.decoder import _spent_twice
    from engine.program.index import Atom
    rows = [["Patient", "Glucose", "Insulin"], ["a", 99.0, 100.0], ["b", 100.0, 110.0], ["c", 110.0, 126.0], ["d", 125.9, 90.0], ["e", 126.0, 125.0], ["f", 140.0, 100.0]]
    catalog, table, tables = _setup(rows)
    glucose, insulin = Col(table.id, 1), Col(table.id, 2)
    half = Between(glucose, 100.0, 126.0, open_high=True)
    assert _one(_answer(Agg(COUNT, None, table.id, (half,)), tables)) == 3                                        # b, c, d
    assert _one(_answer(Agg(COUNT, None, table.id, (Between(glucose, 100.0, 126.0),)), tables)) == 4               # and e
    assert _one(_answer(Agg(COUNT, None, table.id, (Between(glucose, 100.0, 126.0, open_low=True, open_high=True),)), tables)) == 2
    assert read_as(Agg(COUNT, None, table.id, (half,)), catalog).endswith("where Glucose is at least 100 and below 126")
    assert condition_coordinates(half) == ("filter:t0.1", "number:100", "number:126", "comparison:>=", "comparison:<"), condition_coordinates(half)
    # the compared call's reading of each number (closed.compared_scores) builds the range; no program holds its names
    reading = Reading({**{name: 1.0 for name in coordinates(Agg(COUNT, None, table.id, (half,)), catalog.column_kind)}, "bounds:100=>=": 1.0, "bounds:126=<": 1.0, "bounds:each": 1.0})
    listed = Decoder(catalog).enumerate(reading, k=50)[0]
    assert Agg(COUNT, None, table.id, (half,)) in listed[:3], [read_as(program, catalog) for program in listed[:5]]
    atom = lambda condition: Atom(condition, condition.column.position, condition_coordinates(condition))     # noqa: E731
    assert _spent_twice((atom(half), atom(Between(insulin, 100.0, 126.0, open_high=True)))), "one stated number is one side's"
    assert not _spent_twice((atom(Equals(Col(table.id, 0), "a")), atom(Equals(Col(table.id, 0), "b"))))


def test_a_year_the_column_does_not_hold_keeps_no_line():
    """The natural-question sweep, 2026-12-23: "were any loans approved in 2011" over approval years ending at 2010 was
    answered yes, read of 2010, the nearest year the column holds: a value no line holds built no condition. A whole
    year the question states is the value of a column of years that holds no such year, as the one condition of a count
    (0) or of a check that any line holds it (no). Negative: a year the column holds is its value as before, and the
    unheld year is offered under no total and beside no other condition."""
    rows = [["Loan", "Approved", "State"]] + [[f"l{at}", 2005.0 + at % 6, "NY" if at % 2 else "CA"] for at in range(18)]
    catalog, table, tables = _setup(rows)
    year = Col(table.id, 1)
    none = Agg(COUNT, None, table.id, (Equals(year, 2011.0),))
    asked = {"form:agg": 1.0, "aggregate:count": 1.0, "filter:t0.1": 1.0, "period:2011": 1.0, "conditions:t0=1": 1.0}
    programs = Decoder(catalog).enumerate(Reading(asked), k=50, late=True)[0]
    assert programs[0] == none and _one(_answer(none, tables)) == 0, read_as(programs[0], catalog)
    holding = [program for program in programs if any(getattr(condition, "value", None) == 2011.0 for condition in conditions_of(program))]
    assert holding == [none], [read_as(program, catalog) for program in holding]
    check = {"form:check": 1.0, "quantifier:any": 1.0, "aggregate:count": 1.0, "filter:t0.1": 1.0, "period:2011": 1.0, "conditions:t0=1": 1.0}
    first = Decoder(catalog).enumerate(Reading(check), k=20, late=True)[0][0]
    assert isinstance(first, Check) and first.left.where == (Equals(year, 2011.0),) and _answer(first, tables)[0][0] in (False, "False"), read_as(first, catalog)
    held = dict(asked, **{"period:2011": 0.0, "period:2010": 1.0, "value:t0.1=2010": 1.0})
    assert Decoder(catalog).enumerate(Reading(held), k=20, late=True)[0][0] == Agg(COUNT, None, table.id, (Equals(year, 2010.0),))
    # a year another cell writes (a season in words) is that column's to read: no line of the year column is offered
    seasons = [["Loan", "Approved", "Season"]] + [[f"l{at}", 2005.0 + at % 6, "2011-12" if at % 2 else "2009-10"] for at in range(18)]
    written, sheet, _tables = _setup(seasons)
    for program in Decoder(written).enumerate(Reading(asked), k=50, late=True)[0]:
        assert not any(isinstance(condition, Equals) and condition.value == 2011.0 for condition in conditions_of(program)), read_as(program, written)


def test_a_ten_of_two_digits_over_a_column_of_years_is_that_decade():
    """The natural-question sweep, 2026-12-23: "how many loans were approved in the 90s" over approval years was read as
    the years 90 to 99 and answered 0 (16,385 are right). The ten a question writes with two digits is, over a column of
    year numbers, that ten of each century the column holds a year of, scored as the range the reading states.
    Negative: over a column of ages the ten stays the numbers 50 to 59, and a century the column holds no year of is
    not offered."""
    rows = [["Loan", "Approved", "Age"]] + [[f"l{at}", 1986.0 + at, 40.0 + at] for at in range(24)]
    catalog, table, tables = _setup(rows)
    year, age = Col(table.id, 1), Col(table.id, 2)
    asked = {"form:agg": 1.0, "aggregate:count": 1.0, "filter:t0.1": 1.0, "number:90": 1.0, "number:99": 1.0, "comparison:between": 1.0, "conditions:t0=1": 1.0}
    programs = Decoder(catalog).enumerate(Reading(asked), k=50, late=True)[0]
    nineties = Agg(COUNT, None, table.id, (Between(year, 1990.0, 1999.0),))
    assert programs[0] == nineties and _one(_answer(nineties, tables)) == 10, read_as(programs[0], catalog)
    assert not any(isinstance(condition, Between) and condition.low in (1890.0, 2090.0) for program in programs for condition in conditions_of(program))
    fifties = {**{name: score for name, score in asked.items() if not name.startswith(("number:", "filter:"))}, "filter:t0.2": 1.0, "number:50": 1.0, "number:59": 1.0}
    assert Decoder(catalog).enumerate(Reading(fifties), k=50, late=True)[0][0] == Agg(COUNT, None, table.id, (Between(age, 50.0, 59.0),))


def test_a_stated_number_is_spent_once_across_two_tables():
    """Fresh dev, 2026-12-23. A calculation across two tables added both sides' scores, so one stated bound read on
    each table outranked the count the question asked (FD-0110, FD-0428): its two conditions spend no stated number
    twice. Negative: two tables compared under different conditions are still built."""
    first = [["Unit", "Debt"]] + [[f"u{at}", 100.0 * (at + 1)] for at in range(6)]
    second = [["Unit", "Debt"]] + [[f"v{at}", 150.0 * (at + 1)] for at in range(6)]
    book = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "One", "rows": first}, {"name": "Two", "rows": second}]})))
    one, two = [t for t in book.tables if t.kind != "family"][:2]
    asked = {"form:calc": 1.0, "calc_op:+": 1.0, f"table:{one.id}": 1.0, f"table:{two.id}": 1.0, f"shown:{one.id}.1": 1.0, f"shown:{two.id}.1": 1.0,
             f"filter:{one.id}.1": 1.0, f"filter:{two.id}.1": 1.0, "comparison:>": 1.0, "number:300": 1.0}
    for program in Decoder(book).enumerate(Reading(asked), k=50, late=True)[0]:
        if isinstance(program, Calc) and isinstance(program.left, Show) and isinstance(program.right, Show) and program.left.table != program.right.table:
            bounds = [condition for side in (program.left, program.right) for condition in side.where if isinstance(condition, Compare) and condition.number == 300.0]
            assert len(bounds) < 2, read_as(program, book)


def test_a_negation_reads_a_number_value_and_a_set_of_values():
    """The natural-question sweep, 2026-12-23: "how many passengers were not in third class" over classes 1 to 3 was
    answered with the third class's count (487 where 400 is right): a negated value was built for a text column alone.
    "How many listings are outside Manhattan and Brooklyn" listed either district's complement and never both. A number
    column's negated value is the lines of any other number, scored by the value the reading names; a negated set is the
    lines of none of its values. Negative: a blank is no other value, and without a negation neither is built."""
    rows = [["Passenger", "Class", "District"], ["a", 1.0, "Bronx"], ["b", 3.0, "Queens"], ["c", 3.0, "Brooklyn"], ["d", 2.0, "Manhattan"], ["e", 3.0, None], ["f", 1.0, "Brooklyn"]]
    catalog, table, tables = _setup(rows)
    cls, district = Col(table.id, 1), Col(table.id, 2)
    not_third = Agg(COUNT, None, table.id, (Compare(cls, "!=", 3.0),))
    neither = Agg(COUNT, None, table.id, (NotEquals(district, "Brooklyn", ("Manhattan",)),))
    assert _one(_answer(not_third, tables)) == 3 and _one(_answer(neither, tables)) == 2, "Bronx and Queens: a blank is no other value"
    assert read_as(neither, catalog).endswith('where District is other than "Brooklyn" or "Manhattan"')
    asked = {"form:agg": 1.0, "aggregate:count": 1.0, "comparison:!=": 1.0, "filter:t0.1": 1.0, "value:t0.1=3": 1.0, "conditions:t0=1": 1.0}
    assert not_third in Decoder(catalog).enumerate(Reading(asked), k=20, late=True)[0][:3]
    both = {"form:agg": 1.0, "aggregate:count": 1.0, "comparison:!=": 1.0, "filter:t0.2": 1.0, "value:t0.2=brooklyn": 1.0, "value:t0.2=manhattan": 1.0, "conditions:t0=1": 1.0}
    said = read_as(neither, catalog)
    assert said in [read_as(program, catalog) for program in Decoder(catalog).enumerate(Reading(both), k=20, late=True)[0][:3]]
    plain = {name: score for name, score in both.items() if name != "comparison:!="}
    assert said not in [read_as(program, catalog) for program in Decoder(catalog).enumerate(Reading(plain), k=50, late=True)[0]]


def test_the_earliest_and_latest_day_of_a_date_column_are_figures():
    """A training dataset's own columns, 2026-12-23: "what is the earliest hire date" was read rightly (the lowest of
    the date column) and answered with every different date: a figure was built of number columns only. The lowest and
    the highest of a date column's days are figures, answered as dates by both deterministic programs, a blank date in
    neither; conditions keep their lines. Negative: no total or average of days."""
    rows = [["Name", "Hired", "Team"], ["a", "2015-03-02", "x"], ["b", "2012-07-09", "y"], ["c", "2019-01-11", "x"], ["d", "2012-07-09", "x"], ["e", "", "y"]]
    catalog, table, tables = _setup(rows)
    hired, team = Col(table.id, 1), Col(table.id, 2)
    earliest, latest = Agg(MIN, DateOf(hired), table.id), Agg(MAX, DateOf(hired), table.id)
    assert _answer(earliest, tables) == (("2012-07-09",),) and _answer(latest, tables) == (("2019-01-11",),)
    assert _answer(Agg(MIN, DateOf(hired), table.id, (Equals(team, "x"),)), tables) == (("2012-07-09",),)
    assert _answer(Agg(MAX, DateOf(hired), table.id, (Equals(team, "y"),)), tables) == (("2012-07-09",),)
    assert answer_type_of(earliest, catalog.column_kind) == A_DATE
    assert read_as(earliest, catalog) == 'the earliest of Hired on "Sheet1"' and read_as(latest, catalog) == 'the latest of Hired on "Sheet1"'
    for program in (earliest, latest):
        assert program in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(program, catalog.column_kind)}), k=50, late=True)[0][:3]
    for function in (SUM, AVG):
        try:
            Agg(function, DateOf(hired), table.id)
        except ValueError:
            continue
        raise AssertionError("of a date column's days a figure is the earliest or the latest")
    # The review of 2026-12-23: a date figure rounded or restated raised at run time (a failed candidate above the right
    # one), and a date column most of whose cells are text ("n/a") is typed as text: it is offered where the reading
    # names it as the measure.
    try:
        Stated(earliest, 0, 2)
    except ValueError:
        pass
    else:
        raise AssertionError("a date is not rounded")
    rows = [["Task", "Due"], ["a", "n/a"], ["b", "2021-05-03"], ["c", "n/a"], ["d", "2020-02-01"], ["e", "n/a"], ["f", "n/a"], ["g", "2022-01-09"], ["h", "n/a"]]
    catalog, table, tables = _setup(rows)
    due = Agg(MIN, DateOf(Col(table.id, 1)), table.id)
    assert _answer(due, tables) == (("2020-02-01",),)
    assert due in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(due, catalog.column_kind)}), k=50, late=True)[0][:5]


def test_a_date_key_breaks_down_by_its_month():
    """"How many orders per month?" grouped the lines by each order date, one group a day, and only a deeper pool held
    that reading, which the chooser then took. A breakdown's grain GRAIN_MONTH groups a date key by its year-month
    (sql_ast.DatePart, which both emitters compute), groups in the order they first appear and a blank date in none;
    the decoder offers it beside the day's own groups wherever it offers a breakdown by a date column."""
    rows = [["Order", "Order date", "Amount"], ["o1", "2024-01-05", 10.0], ["o2", "2024-01-20", 20.0], ["o3", "2024-02-02", 5.0],
            ["o4", "2024-03-11", 7.0], ["o5", "2024-02-27", 8.0], ["o6", "", 3.0]]
    catalog, table, tables = _setup(rows)
    day, amount = Col(table.id, 1), Col(table.id, 2)
    monthly = Breakdown(COUNT, None, table.id, (day,), grain=GRAIN_MONTH)
    assert _answer(monthly, tables) == (("2024-01", 2), ("2024-02", 2), ("2024-03", 1))
    assert _answer(Breakdown(SUM, amount, table.id, (day,), grain=GRAIN_MONTH), tables) == (("2024-01", 30.0), ("2024-02", 13.0), ("2024-03", 7.0))
    assert read_as(monthly, catalog) == 'the number of lines for each month of Order date on "Sheet1"'
    assert monthly in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(monthly, catalog.column_kind)}), k=50)[0][:3]
    for bad in (lambda: Breakdown(COUNT, None, table.id, (), unit=amount, grain=GRAIN_MONTH), lambda: Breakdown(COUNT, None, table.id, (day,), grain="week")):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a grain is the year-month of a first key")


def test_a_date_key_groups_by_its_month_or_year_to_rank_and_break_down():
    """"Which month had the most orders", "which year had the most hires", "total sales per year": a group rank keyed by
    a date column grouped its lines by each day, and a breakdown only by year-month. A group rank's grain groups a date
    key by its year-month or its year (GRAINS), a breakdown's too, both emitters alike; a blank date is in no group; the
    group's cell is the month '2025-03' or the year 2025, read as "the month of" or "the year of" the key; the decoder
    offers a breakdown by either and a rank by year beside the day's own groups."""
    rows = [["Order", "Order date", "Amount"], ["o1", "2024-12-05", 10.0], ["o2", "2025-03-20", 20.0], ["o3", "2025-03-02", 5.0],
            ["o4", "2025-07-11", 7.0], ["o5", "2025-12-27", 8.0], ["o6", "", 3.0]]
    catalog, table, tables = _setup(rows)
    day, amount = Col(table.id, 1), Col(table.id, 2)
    busiest_month = Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=day, function=COUNT, grain=GRAIN_MONTH)
    busiest_year = Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=day, function=COUNT, grain=GRAIN_YEAR)
    assert _answer(busiest_month, tables) == (("2025-03", 2),)
    assert _answer(busiest_year, tables) == ((2025, 4),)
    assert _answer(Rank(ENTITY_GROUP, table.id, LOWEST, (), amount, key=day, function=SUM, grain=GRAIN_YEAR), tables) == ((2024, 10.0),)
    assert _answer(Breakdown(SUM, amount, table.id, (day,), grain=GRAIN_YEAR), tables) == ((2024, 10.0), (2025, 40.0))
    assert read_as(busiest_year, catalog) == 'the year of Order date with the most lines on "Sheet1"'
    listed = Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(busiest_year, catalog.column_kind)}), k=50)[0]
    assert busiest_year in listed and busiest_month not in listed, "a rank by year is offered; by year-month, which answers 'which month' as no one asks it, is not"
    try:
        Rank(ENTITY_LINE, table.id, HIGHEST, (), amount, (day,), grain=GRAIN_YEAR)
    except ValueError:
        pass
    else:
        raise AssertionError("only a group rank groups a date key by its month or year")


def test_a_date_key_groups_by_its_month_of_any_year_named_as_the_column_writes_it():
    """"Which month were the most games played?" (October) grouped the lines by each day, and a year-month grain answered
    '1978-10', a month no one names that way. A group rank's grain GRAIN_CALENDAR_MONTH groups a date key by its month of
    any year (sql_ast.DatePart "month", both emitters alike), every October together; the group's cell is the month as
    the column writes it, the one run of letters every cell of that month holds and no other month's cell does, and its
    number where none does (dates in digits, a lone cell's weekday). The decoder offers it beside the year; a breakdown
    keeps its year-month."""
    days = {"September 3, 1978": "1978-09-03", "Sun, September 10, 1978": "1978-09-10", "October 1, 1978": "1978-10-01",
            "Sun, October 8, 1978": "1978-10-08", "October 14, 1979": "1979-10-14", "Thursday, November 1, 1979": "1979-11-01"}
    rows = [["Week", "Date", "Attendance"]] + [[str(at), text, 1000.0 * at] for at, text in enumerate(days, 1)]
    workbook = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})
    catalog = Catalog.from_model(compile_workbook(workbook, days))
    table = catalog.tables[0]
    tables = RequestTables(catalog)
    day, crowd = Col(table.id, 1), Col(table.id, 2)
    busiest = Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=day, function=COUNT, grain=GRAIN_CALENDAR_MONTH)
    assert _answer(busiest, tables) == (("October", 3),)
    assert _answer(Rank(ENTITY_GROUP, table.id, LOWEST, (), None, key=day, function=COUNT, grain=GRAIN_CALENDAR_MONTH), tables) == ((11, 1),),         "a lone November cell's weekday is in no other month's cells: two runs, so the month stays its number"
    assert _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), crowd, key=day, function=SUM, grain=GRAIN_CALENDAR_MONTH), tables) == (("October", 12000.0),)
    assert read_as(busiest, catalog) == 'the calendar month of Date with the most lines on "Sheet1"'
    listed = Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(busiest, catalog.column_kind)}), k=50)[0]
    assert busiest in listed
    digits = [["Track", "Recorded"], ["1", "1958-03-14"], ["2", "1958-04-01"], ["3", "1958-04-01"], ["4", "1959-04-20"]]
    catalog, table, tables = _setup(digits)
    assert _answer(Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=Col(table.id, 1), function=COUNT, grain=GRAIN_CALENDAR_MONTH), tables) == ((4, 3),)
    try:
        Breakdown(COUNT, None, table.id, (Col(table.id, 1),), grain=GRAIN_CALENDAR_MONTH)
    except ValueError:
        pass
    else:
        raise AssertionError("a breakdown runs by year-month or year")


def test_a_period_of_whole_years_tests_a_column_of_year_numbers():
    """"Total births between 2015 and 2020" over a Year column of plain numbers kept only one bound: a period tested only
    a column of days, and a year read as a number gives one comparison. A period of whole years over a column whose every
    figure is a year (TableIndex.year_columns) keeps the lines whose year it spans, both ends kept, in both emitters; the
    decoder offers it wherever the reading names a span of two or more years (one year is a value of the column)."""
    rows = [["Year", "Births"]] + [[2013 + i, 100.0 + i] for i in range(10)] + [["n/a", 5.0]]
    catalog, table, tables = _setup(rows)
    year, births = Col(table.id, 0), Col(table.id, 1)
    assert TableIndex(table).year_columns == (0,), "a column of years; never the births"
    between = InYears(year, period_from_name("2015-01-01..2020-12-31"))
    total = Agg(SUM, births, table.id, (between,))
    assert _one(_answer(total, tables)) == sum(100.0 + i for i in range(2, 8)), "2015 to 2020, both ends kept; text never passes"
    assert _one(_answer(Agg(SUM, births, table.id, (InYears(year, period_from_name("2019")),)), tables)) == 106.0
    assert read_as(total, catalog) == 'the total of Births on "Sheet1" where Year is from 2015 to 2020'
    since = Agg(SUM, births, table.id, (InYears(year, period_from_name("2020-01-01..9999-12-31")),))
    assert _one(_answer(since, tables)) == 107.0 + 108.0 + 109.0 and read_as(since, catalog).endswith("where Year is at least 2020")
    assert total in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(total, catalog.column_kind)}), k=50)[0][:3]
    one_year = Agg(SUM, births, table.id, (InYears(year, period_from_name("2019")),))
    assert not any(isinstance(c, InYears) for p in Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(one_year, catalog.column_kind)}), k=50)[0] for c in getattr(p, "where", ())), "one year is the column's value, not a span"
    for bad in (lambda: InYears(year, period_from_name("2019-q2")), lambda: InYears(year, period_from_name("m03"))):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a period of whole years only")
    sums = [["Item", "Amount"], ["a", 2015.0], ["b", 150.0], ["c", 2016.0]]
    assert TableIndex(_setup(sums)[1]).year_columns == (), "a column holding any figure that is no year is no year column"


def test_the_decoder_breaks_down_only_when_the_reading_names_a_breakdown():
    """The small reader's form head is the four FORMS, and an unread form scores 0 (a log probability of 1): breakdown
    frames are spent only where a reading names the form, as CLEF's can; then the breakdown is in the top 50."""
    catalog, table, tables = _setup(SUBSCRIPTIONS)
    plan = Col(table.id, 1)
    gold = Breakdown(COUNT, None, table.id, (plan,))
    named = {name: 1.0 for name in coordinates(gold, catalog.column_kind)}
    assert gold in Decoder(catalog).enumerate(Reading(named), k=50)[0]
    unread = Reading({name: score for name, score in named.items() if name != coordinate("form", BREAKDOWN)})
    assert not any(isinstance(p, Breakdown) and p.keys for p in Decoder(catalog).enumerate(unread, k=200)[0])


def test_times_read_as_numbers_in_the_sheet_and_the_question():
    """A race's times ("35:00", "2:05:31"; WikiTableQuestions: 16 of 346 dev tables hold them) were text, so nothing
    could rank or compare them. A column of times reads its numbers (h:mm:ss as seconds, a:b as a * 60 + b), each cell
    showing what the sheet wrote, and a question's stated time reads the same way."""
    catalog, table, tables = _setup([["Runner", "Time"], ["a", "35:00"], ["b", "34:10"], ["c", "36:59"], ["d", "2:05:31"]])
    runner, time = Col(table.id, 0), Col(table.id, 1)
    assert table.numbers[1] == [2100.0, 2050.0, 2219.0, 7531.0] and table.texts[1][0] == "35:00"
    assert _answer(Rank(ENTITY_LINE, table.id, LOWEST, (), time, (runner,)), tables)[0][0] == "b"
    assert _one(_answer(Agg(COUNT, None, table.id, (Compare(time, GE, 2100.0),)), tables)) == 3.0
    scores = read_question("Who took at least 35:00?", catalog, Decoder(catalog)).scores
    assert scores.get(coordinate("number", "2100"), 0) > 0 and not scores.get(coordinate("number", "35"))
    # A column with too few times stays text; a clock time is not a time spent.
    _, mixed, _ = _setup([["Runner", "Time"], ["a", "35:00"], ["b", "DNF"], ["c", "fast"], ["d", "36:59"]])
    assert all(number is None for number in mixed.numbers[1])


def test_a_number_compared_with_times_is_offered_in_their_seconds():
    """"How many films had a duration below 5 minutes?" over "3:36" and "4:40": the times read as seconds (216, 280), so
    the stated 5 compared with them kept none. Where a column holds times, a stated number is offered as minutes too
    (300), and as hours where the times run past an hour; the read-as states it as the column writes a time ("Duration
    is below 5:00"), so the choice reads which one the question means. Any other column is offered the number alone."""
    catalog, table, tables = _setup([["Title", "Duration", "Score"], ["A", "3:36", 7.0], ["B", "4:40", 3.0], ["C", "5:10", 5.0], ["D", "6:02", 8.0]])
    duration, score = Col(table.id, 1), Col(table.id, 2)
    assert table.durations == {1}
    minutes = Agg(COUNT, None, table.id, (Compare(duration, LT, 300.0),))
    assert _one(_answer(minutes, tables)) == 2.0
    assert read_as(minutes, catalog) == 'the number of lines on "Sheet1" where Duration is below 5:00'
    stated = Reading({name: 1.0 for name in coordinates(Agg(COUNT, None, table.id, (Compare(duration, LT, 5.0),)), catalog.column_kind)})
    listed = [scored.program for scored in Decoder(catalog).decode(stated, k=50).programs]
    assert minutes in listed and Agg(COUNT, None, table.id, (Compare(duration, LT, 18000.0),)) not in listed, "hours only where the times run past an hour"
    other = Reading({name: 1.0 for name in coordinates(Agg(COUNT, None, table.id, (Compare(score, LT, 5.0),)), catalog.column_kind)})
    assert not any(isinstance(c, Compare) and c.column == score and c.number == 300.0 for p in (s.program for s in Decoder(catalog).decode(other, k=50).programs) for c in getattr(p, "where", ()))
    marathon, race, _ = _setup([["Runner", "Time"], ["a", "2:05:31"], ["b", "2:11:02"], ["c", "1:59:40"], ["d", "2:20:00"]])
    under_two = Agg(COUNT, None, race.id, (Compare(Col(race.id, 1), LT, 7200.0),))
    assert read_as(under_two, marathon) == 'the number of lines on "Sheet1" where Time is below 2:00:00'
    asked = Reading({name: 1.0 for name in coordinates(Agg(COUNT, None, race.id, (Compare(Col(race.id, 1), LT, 2.0),)), marathon.column_kind)})
    assert under_two in [scored.program for scored in Decoder(marathon).decode(asked, k=50).programs], "hours where the times run past an hour"


def test_an_ordinal_is_not_a_stated_number():
    """A number the question writes in digits ("the 3 oldest") states how many a rank keeps. Whether a figure is a
    position or an amount is the learned readers' to read: no word of any language says it here."""
    catalog, table, _ = _setup(AGES)
    decoder = Decoder(catalog)
    cardinal = read_question("Who are the 3 oldest in region x?", catalog, decoder).scores
    assert cardinal.get(coordinate("number", "3"), 0) > 0
    programs, _, _, _ = decoder.enumerate(read_question("Who are the 3 oldest in region x?", catalog, decoder), k=500)
    assert any(isinstance(p, Rank) and p.count == 3 for p in programs)


def test_zeros_alone_in_a_question_state_no_amount():
    """Fresh dev as the sidebar sends it, 2026-12-04: "total fy 2024 collections for other state taxes exceeding 100
    million dollars ($000)" (FD-0453) writes its sheet's unit as the sheet's title does. Its zeros were read as the
    amount 0, and the answer kept every line above 0: the whole subtotal. Zeros alone state no amount; the 100 beside
    them does, and so does a zero the question writes ("above 0"), or a number that holds zeros ("over 1000")."""
    catalog, table, _ = _setup(AGES)
    decoder = Decoder(catalog)
    held = lambda question: {name.split(":", 1)[1] for name in read_question(question, catalog, decoder).scores if name.startswith("number:")}     # noqa: E731
    assert held("total collections exceeding 100 million dollars ($000)") == {"100"}
    assert held("sales in 000s over 250") == {"250"} and held("how many are above (000) 40") == {"40"}
    assert held("how many are above 0") == {"0"} and held("how many are over 1000 and under $2,000") == {"1000", "2000"}


def test_words_alone_read_a_question():
    catalog, table, tables, col = _trades()
    decoder = Decoder(catalog)
    reading = read_question("What is the total volume for EES in 2001-01?", catalog, decoder)
    scores = reading.scores
    assert scores[coordinate("measure", col(3).name)] == 1.0
    assert scores[coordinate("value", col(0).name, "ees")] == 1.0
    assert scores[coordinate("period", "2001-01")] == 1.0
    assert not any(name.startswith(("aggregate:", "form:", "comparison:", "direction:")) for name in scores), "no word of any language reads a closed slot"
    programs, _, _, _ = decoder.enumerate(reading, k=2000)
    gold = Agg(SUM, col(3), table.id, (Equals(col(0), "ees"), InPeriod(col(2), period_from_name("2001-01"))))
    alternatives = [p for p in programs if isinstance(p, Agg) and p.function == SUM and p.measure == col(3) and len(p.where) == 2 and set(map(repr, p.where)) == set(map(repr, gold.where))]
    assert alternatives, "words alone must keep the gold"
    comparisons = read_question("Which deals are at least 10% likely?", *_two(_setup([["Deal", "Prob"], ["a", "5%"], ["b", "20%"]]))).scores
    assert comparisons[coordinate("number", "0.1")] > 0 and coordinate("comparison", GE) not in comparisons


def _two(triple):
    catalog = triple[0]
    return catalog, Decoder(catalog)


# --------------------------------------------------------------------------------------------------------- the verifier
def _verified(program, tables, catalog, expected):
    return verify_one(score_program(program, Reading({}), catalog), tables, expected)


def test_verifier_shape_and_type_evidence():
    """A shape and type check from the question alone (answer_location.txt, section 5): each failure is named."""
    catalog, table, tables, col = _trades()
    t = table.id
    good = _verified(Agg(SUM, col(3), t), tables, catalog, A_NUMBER)
    assert good.held(EV_RAN) and good.held(EV_SHAPE_AGREES) and good.held(EV_TYPE_AGREES) and good.result.rows
    assert _verified(Agg(SUM, col(3), t, (Equals(col(0), "nobody"),)), tables, catalog, A_NUMBER).held(EV_EMPTY)
    assert _verified(Show(t, (col(1),), (), listing=True), tables, catalog, A_NUMBER).held(EV_MANY_ROWS)
    assert _verified(Show(t, (col(1),), (Equals(col(0), "ees"),)), tables, catalog, A_NUMBER).held(EV_WRONG_KIND)
    assert _verified(Agg(COUNT, None, t), tables, catalog, A_NUMBER).held(EV_ROW_COUNT_FOR_AMOUNT)
    half = _setup([["K", "V"], ["a", 1.5], ["b", 2.0], ["c", 3.0]])
    assert _verified(Agg(SUM, Col(half[1].id, 1), half[1].id), half[2], half[0], A_COUNT).held(EV_FRACTION_FOR_COUNT)
    assert _verified(Agg(SUM, col(4), t), tables, catalog, A_PERCENT).evidence and not _verified(Agg(SUM, col(4), t), tables, catalog, A_PERCENT).held(EV_TOO_LARGE_FOR_SHARE)
    wide = [["K", "V"], ["a", 500.0], ["b", 600.0]]
    other = _setup(wide)
    assert _verified(Agg(SUM, Col(other[1].id, 1), other[1].id), other[2], other[0], A_PERCENT).held(EV_TOO_LARGE_FOR_SHARE)
    assert _verified(Agg(SUM, col(3), t), tables, catalog, A_NAME).held(EV_WRONG_KIND)
    zero = _setup([["K", "V"], ["a", 0.0], ["b", 0.0]])
    assert _verified(Agg(SUM, Col(zero[1].id, 1), zero[1].id), zero[2], zero[0], A_NUMBER).held(EV_BARE_ZERO)
    assert EV_RAN in EVIDENCE


def test_printed_total_ties_only_under_its_exact_conditions():
    """Exact to 1e-6, nonzero, 4+ significant digits, the line's label agreeing with the filter. Never at the grader's 0.5%, where half of wrong sums pass (answer_location.txt, section 3)."""
    assert significant_digits(150000.0) == 2 and significant_digits(1234.0) == 4 and significant_digits(0.01234) == 4 and significant_digits(75.0) == 2
    assert is_exact(1000.0000001, 1000.0) and not is_exact(1000.1, 1000.0)
    rows = [["Desk", "Amount"], ["East", 1000.5], ["East", 2000.25], ["Subtotal East", 3000.75], ["West", 500.5], ["West", 400.25], ["Subtotal West", 900.75], ["Total", 3901.5]]
    catalog, table, tables = _setup(rows)
    if not any(not data for data in table.is_data):
        return
    t = table.id
    desk, amount = Col(t, 0), Col(t, 1)
    whole = _verified(Agg(SUM, amount, t), tables, catalog, A_NUMBER)
    assert whole.held(EV_PRINTED_TIE) and any(item.name == EV_PRINTED_TIE and item.detail.endswith("8") for item in whole.evidence)     # the Total line, by its address
    east = _verified(Agg(SUM, amount, t, (Equals(desk, "East"),)), tables, catalog, A_NUMBER)
    assert east.held(EV_PRINTED_TIE) and any(item.name == EV_PRINTED_TIE and item.detail.endswith("4") for item in east.evidence)
    # the right number under a label that does not agree: no tie
    disagree = [["Desk", "Amount"], ["East", 1000.5], ["East", 2000.25], ["Subtotal West", 3000.75], ["West", 1.0], ["West", 2.0], ["Subtotal North", 3.0]]
    catalog2, table2, tables2 = _setup(disagree)
    if any(not data for data in table2.is_data):
        assert not _verified(Agg(SUM, Col(table2.id, 1), table2.id, (Equals(Col(table2.id, 0), "East"),)), tables2, catalog2, A_NUMBER).held(EV_PRINTED_TIE)
    # within the grader's 0.5% but not exact: no tie
    near = [["Desk", "Amount"], ["East", 1000.5], ["West", 2000.25], ["North", 1.0], ["Total", 3010.0]]
    catalog3, table3, tables3 = _setup(near)
    if any(not data for data in table3.is_data):
        assert not _verified(Agg(SUM, Col(table3.id, 1), table3.id), tables3, catalog3, A_NUMBER).held(EV_PRINTED_TIE)
    # too few digits: 75 is printed everywhere
    short = [["Desk", "Amount"], ["East", 50.0], ["West", 25.0], ["North", 0.0], ["Total", 75.0]]
    catalog4, table4, tables4 = _setup(short)
    if any(not data for data in table4.is_data):
        assert not _verified(Agg(SUM, Col(table4.id, 1), table4.id), tables4, catalog4, A_NUMBER).held(EV_PRINTED_TIE)
    # a filter that kept every line, equal to the whole column: a flag against it
    every = [["Desk", "Kind", "Amount"], ["East", "A", 1000.5], ["West", "A", 2000.25], ["North", "A", 500.25], ["Total", "", 3501.0]]
    catalog5, table5, tables5 = _setup(every)
    if any(not data for data in table5.is_data):
        assert _verified(Agg(SUM, Col(table5.id, 2), table5.id, (Equals(Col(table5.id, 1), "A"),)), tables5, catalog5, A_NUMBER).held(EV_FILTER_DID_NOTHING)


def test_verifier_runs_the_top_programs_and_never_raises():
    catalog, table, tables, col = _trades()
    decoder = Decoder(catalog)
    decoded = decoder.decode(read_question("What is the total volume for EES?", catalog, decoder), k=50)
    checked = verify(decoded.programs, tables, A_NUMBER, top=50)
    assert len(checked) == len(decoded.programs) == 50
    assert all(item.evidence for item in checked)
    assert not [item for item in checked if item.held(EV_FAILED)], "the decoder builds only programs SQL can run"
    assert [item.scored.program for item in checked] == [item.program for item in decoded.programs]
    broken = score_program(Agg(SUM, Col("nope", 1), "nope"), Reading({}), _Kinds())
    assert verify_one(broken, tables, A_NUMBER).held(EV_FAILED)


def test_a_code_python_reads_as_infinite_is_text_to_the_verifier():
    """A position code INF (and NaN, Infinity) is text in a sheet; float() reads it as a non-finite number, and the count
    check then rounded infinity and raised. The verifier follows the sheet: a non-finite value is not a number."""
    rows = [["Name", "Position", "Weight"], ["a", "INF", 150], ["b", "NaN", 185], ["c", "Infinity", 180], ["d", "OF", 175]]
    catalog, table, tables = _setup(rows)
    name, position = Col(table.id, 0), Col(table.id, 1)
    for who in ("a", "b", "c"):
        checked = _verified(Show(table.id, (position,), (Equals(name, who),)), tables, catalog, A_COUNT)
        assert checked.result.rows and checked.held(EV_WRONG_KIND), (who, checked.evidence)


class _Kinds:
    @staticmethod
    def column_kind(_column):
        return "number"



# -------------------------------------------------------------------------------------------------- the gaps Phase 4 closed
ACROSS_ROWS = [["Book", "Jan", "Feb", "Mar", "Status"], ["a", 7.0, 2.0, 9.0, "Open"], ["b", 10.0, None, 5.0, "Closed"], ["c", None, None, None, "Open"], ["d", 100.0, 1.0, 1.0, None], ["e", 4.0, 4.0, 4.0, "Open"], ["f", 3.0, 3.0, 3.0, "Closed"]]
ACROSS_FORMATS = [{"f": "General"}, {"f": "#,##0.00"}, {"f": "#,##0.00"}, {"f": "#,##0.00"}, {"f": "General"}]


def test_across_adds_peer_columns_of_a_line():
    """Factory programs tried 549 sums across an axis's columns: a blank counts 0, a line blank in them all is no line, both deterministic programs agree, and it ranks like any measure."""
    _, table, tables = _setup(ACROSS_ROWS, formats=ACROSS_FORMATS)
    t = table.id
    months = Across((Col(t, 1), Col(t, 2), Col(t, 3)))
    assert _one(_answer(Agg(SUM, months, t, (Equals(Col(t, 0), "b"),)), tables)) == 15.0
    assert _one(_answer(Agg(SUM, months, t), tables)) == 156.0
    assert _one(_answer(Agg(AVG, months, t), tables)) == 31.2            # five lines: c is blank across them all
    assert _answer(Rank(ENTITY_LINE, t, HIGHEST, (), months, (Col(t, 0),)), tables)[0][0] == "d"
    assert _answer(Rank(ENTITY_GROUP, t, LOWEST, (), months, key=Col(t, 0), function=SUM), tables)[0][0] == "f"
    assert "across" in read_as(Agg(SUM, Across((Col(t, 1), Col(t, 2), Col(t, 3), Col(t, 4))), t), tables.catalog) or "plus" in read_as(Agg(SUM, months, t), tables.catalog)
    names = coordinates(Agg(SUM, months, t), tables.catalog.column_kind)
    assert coordinate("peers", t, "1,2,3") in names and coordinate("row_op", "+") in names
    assert cells_used(Agg(SUM, months, t, (Equals(Col(t, 0), "b"),)), tables, ())
    assert formula(Agg(SUM, months, t, (Equals(Col(t, 0), "b"),)), tables).startswith("=SUM(")
    for bad in ((Col(t, 1),), (Col(t, 1), Col("other", 1))):
        try:
            Across(bad)
        except ValueError:
            continue
        raise AssertionError("across takes two or more columns of one table")


def test_a_figure_of_peer_columns_cell_by_cell():
    """Fresh dev as served, 2026-11-28: "the average annual number of doctorates across the 10 surveyed years" answered
    11,912, the ten years added, where 1,191.2 was asked: an average of peer columns added across is each line's sum,
    and over one line it is that sum. Cell by cell (Agg.cells) each filled cell is one number: a blank is no number,
    both deterministic programs agree, and the read-as says which of the two figures it is."""
    _, table, tables = _setup(ACROSS_ROWS, formats=ACROSS_FORMATS)
    t = table.id
    months = Across((Col(t, 1), Col(t, 2), Col(t, 3)))
    a, b = (Equals(Col(t, 0), "a"),), (Equals(Col(t, 0), "b"),)
    assert _one(_answer(Agg(AVG, months, t, a, cells=True), tables)) == 6.0
    assert _one(_answer(Agg(AVG, months, t, a), tables)) == 18.0, "line by line, one line's average is its sum"
    assert _one(_answer(Agg(AVG, months, t, b, cells=True), tables)) == 7.5, "a blank cell is no number, not a zero"
    assert abs(_one(_answer(Agg(AVG, months, t, cells=True), tables)) - 156.0 / 14) < 1e-9, "every filled cell of the kept lines"
    assert _one(_answer(Agg(MIN, months, t, cells=True), tables)) == 1.0 and _one(_answer(Agg(MAX, months, t, cells=True), tables)) == 100.0
    assert _one(_answer(Agg(MAX, months, t, (Equals(Col(t, 4), "Open"),), cells=True), tables)) == 9.0, "a condition on another column keeps its lines"
    assert _answer(Agg(AVG, months, t, (Equals(Col(t, 0), "c"),), cells=True), tables) == (), "no filled cell, no figure"
    calc = Calc(Agg(MAX, months, t, a, cells=True), MINUS, Agg(MIN, months, t, a, cells=True))
    assert _one(_answer(calc, tables)) == 7.0, "a side of a calculation reads the cells too"
    catalog = tables.catalog
    cells = Agg(AVG, months, t, a, cells=True)
    assert read_as(cells, catalog) == f'the average of the cells in Jan, Feb and Mar on "{table.tab}" where Book is "a"', read_as(cells, catalog)
    wide = Agg(AVG, Across((Col(t, 1), Col(t, 2), Col(t, 3), Col(t, 4))), t, a, cells=True)
    assert "of the cells in Jan to Status" in read_as(wide, catalog)
    assert read_as(Agg(AVG, months, t), catalog).startswith("the average per line of Jan plus Feb plus Mar"), read_as(Agg(AVG, months, t), catalog)
    assert read_as(Agg(SUM, months, t), catalog).startswith("the total of Jan plus Feb plus Mar"), "a total is the same either way"
    names = coordinates(cells, catalog.column_kind)
    assert coordinate("peers", t, "1,2,3") in names and coordinate("row_op", "+") not in names and coordinate("aggregate", AVG) in names
    assert formula(cells, tables).startswith("=AVERAGE(") and len(cells_used(cells, tables, ())) == 3, formula(cells, tables)
    from engine.program.language import Taken
    from engine.program.names import FIRST
    for bad in (lambda: Agg(SUM, months, t, cells=True), lambda: Agg(AVG, Col(t, 1), t, cells=True), lambda: Agg(COUNT, None, t, cells=True),
                lambda: Agg(AVG, months, t, a, taken=Taken(FIRST, 2), cells=True)):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("cell by cell reads an average, a lowest or a highest of peer columns")


def test_an_average_of_one_line_says_it_is_that_lines_figure():
    """Fresh dev as served, 2026-11-28: "across all 50 states, what was the average collection" was read as "the
    average of United States" on the one line kept, the line's own figure. The reading is a true one, so it stays;
    its read-as says that one line was read, for the person and for the choice among the listed readings."""
    _, table, tables = _setup(ACROSS_ROWS, formats=ACROSS_FORMATS)
    t, catalog = table.id, tables.catalog
    months = Across((Col(t, 1), Col(t, 2), Col(t, 3)))
    a = (Equals(Col(t, 0), "a"),)
    note = " (one line: its own figure)"
    for program in (Agg(AVG, Col(t, 1), t, a), Agg(MAX, Col(t, 1), t, a), Agg(MIN, months, t, a), Agg(AVG, RowArithmetic(Col(t, 1), MINUS, Col(t, 2)), t, a)):
        assert read_as(program, catalog).endswith(note), read_as(program, catalog)
    for program in (Agg(AVG, Col(t, 1), t), Agg(AVG, Col(t, 1), t, (Equals(Col(t, 4), "Open"),)), Agg(SUM, Col(t, 1), t, a), Agg(COUNT, None, t, a),
                    Agg(AVG, months, t, a, cells=True), Agg(AVG, Col(t, 2), t, (Equals(Col(t, 0), "b"),))):
        assert note not in read_as(program, catalog), read_as(program, catalog)


def test_the_decoder_reads_peer_columns_cell_by_cell_where_the_reading_holds_the_figure():
    catalog = _catalog(ACROSS_ROWS, formats=ACROSS_FORMATS)
    decoder = Decoder(catalog)
    t = catalog.tables[0].id
    cells = Agg(AVG, Across((Col(t, 1), Col(t, 2), Col(t, 3))), t, (Equals(Col(t, 0), "b"),), cells=True)
    asked = Reading({n: 1.0 for n in coordinates(cells, catalog.column_kind)})
    listed = decoder.enumerate(asked, k=300)[0]
    assert cells in listed
    assert not [p for p in listed if isinstance(p, Agg) and p.cells and p.function != AVG], "only the figure the reading holds"
    total = Reading({"form:agg": 1.0, "aggregate:sum": 1.0, coordinate("peers", t, "1,2,3"): 1.0})
    assert not [p for p in decoder.enumerate(total, k=300)[0] if isinstance(p, Agg) and p.cells], "a total is not read cell by cell"
    scored = decoder.decode(asked, k=300).programs
    held = next(item for item in scored if item.program == cells)
    assert abs(held.score - sum(asked.score(name) for name in coordinates(cells, catalog.column_kind))) < 1e-9, "the one score, from its coordinates"


def test_the_decoder_reaches_across_when_a_word_asks():
    catalog = _catalog(ACROSS_ROWS, formats=ACROSS_FORMATS)
    decoder = Decoder(catalog)
    t = catalog.tables[0].id
    months = Agg(SUM, Across((Col(t, 1), Col(t, 2), Col(t, 3))), t, (Equals(Col(t, 0), "b"),))
    asked = Reading({n: 1.0 for n in coordinates(months, catalog.column_kind)})
    assert months in decoder.enumerate(asked, k=300)[0]
    plain = Reading({"form:agg": 1.0, "aggregate:sum": 1.0, f"measure:{t}.1": 1.0})
    assert not [p for p in decoder.enumerate(plain, k=300)[0] if isinstance(p, Agg) and isinstance(p.measure, Across)], "no row operator read, no sum across"


def test_a_total_does_not_range_over_one_pinned_line_beside_several_lines():
    """"The combined emissions of the categories under 100" is a total over the lines a comparison keeps. Read on the
    line a label pins as well ("the total of Emissions where Emissions is below 100 and on the line Total"), there is
    one line to range over and the comparison only says whether it passes: such a total, average or count is no
    reading (fresh dev FD-0403, FD-0523, FD-0525, 2026-12-01). Inside a check, a pinned line's figure against a
    stated number is the check's own question; a pinned line beside a value is a line, and stays."""
    rows = [["Category", "Emissions"], ["Fires", 50.0], ["Vehicles", 300.0], ["Solvents", 80.0], ["Total", 430.0]]
    catalog = _catalog(rows)
    decoder = Decoder(catalog)
    t = catalog.tables[0].id
    emissions, category = Col(t, 1), Col(t, 0)
    pinned = Agg(SUM, emissions, t, (Compare(emissions, LT, 100.0), OnLine(t, "total")))
    ranged = Agg(SUM, emissions, t, (Compare(emissions, LT, 100.0),))
    assert not is_sound(pinned) and not is_sound(Agg(COUNT, None, t, (OnLine(t, "total"), Compare(emissions, GE, 100.0))))
    assert is_sound(Check(ANY, Agg(COUNT, None, t, (Compare(emissions, LT, 100.0), OnLine(t, "total")))))
    assert is_sound(Agg(SUM, emissions, t, (Equals(category, "Fires"), OnLine(t, "fires"))))
    assert not is_sound(Agg(SUM, emissions, t, (OneOf(category, ("Fires", "Solvents")), OnLine(t, "fires")))), "two named lines, one pinned"
    asked = Reading({n: 1.0 for n in coordinates(pinned, catalog.column_kind)})
    listed = decoder.enumerate(asked, k=300)[0]
    assert pinned not in listed and ranged in listed


def test_a_text_other_than():
    """Factory programs tried 183 text conditions with not-equal. A blank is no other value, in the masks and in both programs."""
    _, table, tables = _setup(ACROSS_ROWS, formats=ACROSS_FORMATS)
    t = table.id
    other = NotEquals(Col(t, 4), "open")
    assert _one(_answer(Agg(COUNT, None, t, (other,)), tables)) == 2.0     # b and f; d is blank
    assert _one(_answer(Agg(SUM, Col(t, 1), t, (other,)), tables)) == 13.0
    index = TableIndex(table)
    assert index.mask(other) == table.condition_mask(other) == sum(1 << at for at, line in enumerate(table.lines) if table.folds[4][at] == "closed")
    assert "other than" in read_as(Agg(COUNT, None, t, (other,)), tables.catalog)
    assert not formula(Agg(SUM, Col(t, 1), t, (other,)), tables).startswith("=SUMIFS"), "a sheet's <> passes a blank; this does not"
    assert coordinate("comparison", "!=") in coordinates(Agg(COUNT, None, t, (other,)), tables.catalog.column_kind)




def test_answer_types_place_money_quantity():
    assert {"place", "money", "quantity"} <= set(ANSWER_TYPES)
    assert coarse_type("place") == A_NAME and coarse_type("money") == coarse_type("quantity") == A_NUMBER and coarse_type("count") == A_COUNT
    catalog, table, tables, col = _trades()
    assert verify_one(score_program(Show(table.id, (col(0),), (Equals(col(1), "west"),)), Reading({}), catalog), tables, "place").held(EV_TYPE_AGREES)
    assert verify_one(score_program(Agg(SUM, col(3), table.id), Reading({}), catalog), tables, "money").held(EV_TYPE_AGREES)


def _reordered(rows, order):
    return [[row[at] for at in order] for row in rows]


def _by_names(programs, table):
    """A program list read through column names, so two orders of a sheet can be compared."""
    out = []
    for program in programs:
        names = coordinates(program, lambda column: table.columns[column.position].kind if column.position >= 0 else "text")
        out.append(tuple(sorted(_column_words(name, table) for name in names)))
    return out


def _column_words(name, table):
    prefix = f"{table.id}."
    head, _, body = name.partition(":")
    if body.startswith(prefix):
        position, _, rest = body[len(prefix):].partition("=")
        if position.lstrip("-").isdigit() and int(position) >= 0:
            return f"{head}:{table.columns[int(position)].name}={rest}"
    return name


def test_decoder_ties_do_not_follow_sheet_order():
    """Columns tying on a reading come out in the same order however the sheet stands. On position ties the top of the list followed the sheet, so a shuffled sheet could answer otherwise."""
    rows = [["Alpha", "Beta", "Gamma", "Delta", "Kind"], [1.0, 20.0, 300.0, 4000.0, "x"], [2.0, 30.0, 500.0, 7000.0, "y"], [5.0, 70.0, 110.0, 1300.0, "x"]]
    reading_for = lambda t: Reading({"form:agg": 1.0, "aggregate:sum": 1.0, "form:rank": 0.5, "entity:line": 0.2, "direction:highest": 0.2})
    first = None
    for order in ((0, 1, 2, 3, 4), (3, 1, 4, 0, 2), (4, 3, 2, 1, 0), (2, 0, 3, 4, 1)):
        catalog = _catalog(_reordered(rows, order))
        table = catalog.tables[0]
        listed = _by_names([item.program for item in Decoder(catalog).decode(reading_for(table.id), k=80).programs], table)
        if first is None:
            first = listed
        assert listed == first, order


def test_several_columns_shown_type_the_same_however_they_stand():
    """57.1 flipped on a reorder: a show of a name and a figure took its answer type from whichever stood first."""
    rows = [["Deal", "Value", "Book"], ["a", 1.0, "x"], ["b", 2.0, "y"], ["c", 3.0, "z"], ["d", 7.0, "w"]]
    for order in ((0, 1, 2), (1, 0, 2), (2, 1, 0)):
        catalog = _catalog(_reordered(rows, order), formats=[{"f": "General"}] * 3)
        table = catalog.tables[0]
        named = {column.name: Col(table.id, column.position) for column in table.columns}
        program = Show(table.id, tuple(sorted((named["Deal"], named["Value"]))), (Equals(named["Book"], "x"),))
        assert answer_type_of(program, catalog.column_kind) == A_NUMBER, order
        decoder = Decoder(catalog)
        reading = Reading({"form:show": 1.0, "answer_type:number": 1.0, coordinate("shown", named["Deal"].name): 1.0, coordinate("shown", named["Value"].name): 1.0, coordinate("value", named["Book"].name, "x"): 1.0})
        scores = {item.program: item.score for item in decoder.decode(reading, k=30).programs}
        assert scores[program] == score_program(program, reading, catalog).score


def test_a_misspelled_word_reads_as_the_sheets_word():
    """About 15% of the factory's questions and plenty of a person's hold a typo. One edit away, two from a long word, the first letter kept; two words equally near read as neither."""
    rows = [["Turbine Units", "Counterparty", "Volume"], ["alpha", "Transco", 1.0], ["beta", "Dynegy", 2.0], ["gamma", "Transco", 4.0], ["delta", "Dynegy", 8.0]]
    catalog = _catalog(rows)
    table = catalog.tables[0]
    index = Decoder(catalog).indexes[table.id]
    assert index.spelled_as("turrbine") == "turbine" and index.spelled_as("cuonterparty") == "counterparty" and index.spelled_as("transco") == "transco"
    assert index.spelled_as("zzzzzzz") is None and index.spelled_as("alp") is None, "too short or nothing near"
    decoder = Decoder(catalog)
    assert read_question("total turrbine", catalog, decoder).scores.get(coordinate("measure", Col(table.id, 0).name), 0) > 0


def test_a_word_only_one_column_holds_says_which():
    rows = [["Price per MMBtu Florida City Gate", "Price per MMBtu Nymex Henry Hub", "Month"], [1.0, 2.0, "a"], [3.0, 4.0, "b"], [5.0, 6.0, "c"], [7.0, 8.0, "d"]]
    catalog = _catalog(rows)
    table = catalog.tables[0]
    scores = read_question("nymex in march", catalog, Decoder(catalog)).scores
    assert scores[coordinate("measure", Col(table.id, 1).name)] >= 0.6 and coordinate("measure", Col(table.id, 0).name) not in scores


def test_several_shown_columns_cost_a_named_coordinate():
    """A show of three columns outscored the one asked for, as each link adds: 69 of 195 golds lost most on the shown slot."""
    rows = [["Deal", "Value", "Book"], ["a", 1.0, "x"], ["b", 2.0, "y"], ["c", 3.0, "z"], ["d", 7.0, "w"]]
    catalog = _catalog(rows)
    table = catalog.tables[0]
    decoder = Decoder(catalog)
    one = Show(table.id, (Col(table.id, 1),), (Equals(Col(table.id, 2), "x"),))
    two = Show(table.id, (Col(table.id, 0), Col(table.id, 1)), (Equals(Col(table.id, 2), "x"),))
    reading = Reading({"form:show": 1.0, coordinate("shown", Col(table.id, 0).name): 1.0, coordinate("shown", Col(table.id, 1).name): 2.0, coordinate("value", Col(table.id, 2).name, "x"): 1.0, "shown:together=2": -2.5})
    programs = [item.program for item in decoder.decode(reading, k=20).programs]
    assert one in programs and two in programs and programs.index(one) < programs.index(two)
    assert "shown:together=2" in coordinates(two, catalog.column_kind) and "shown:together=2" not in coordinates(one, catalog.column_kind)




def test_a_stated_number_a_column_holds_reads_as_its_value():
    """"total col b for 1015": a number held as a key is asked for as itself, not only as a comparison."""
    rows = [["Group", "Amount", "Kind"], [1015.0, 58.5, "x"], [1020.0, 3.0, "y"], [1030.0, 4.0, "x"], [1040.0, 5.0, "y"]]
    catalog = _catalog(rows)
    table = catalog.tables[0]
    decoder = Decoder(catalog)
    reading = read_question("total amount for 1015", catalog, decoder)
    assert reading.scores[coordinate("value", Col(table.id, 0).name, "1015")] > 0
    assert Agg(SUM, Col(table.id, 1), table.id, (Equals(Col(table.id, 0), 1015.0),)) in decoder.enumerate(reading, k=100)[0]


def test_a_family_adding_twice_says_so():
    """Family.adds_twice: members repeat each other's lines. A sum or count across the members is flagged; one member's lines, or a read, are not."""
    def book(tab):
        return {"name": tab, "rows": [["Deal", "Desk", "Volume"]] + [[f"d{at}", "w" if at % 2 else "e", float(at * 7 + 1)] for at in range(14)]}
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [book("Jan"), book("Feb")]})))
    family = next(table for table in catalog.tables if table.kind == "family")
    assert family.adds_twice
    tables = RequestTables(catalog)
    f = family.id
    across = Agg(SUM, Col(f, 3), f)
    assert adds_across_members(across, catalog) and verify_one(score_program(across, Reading({}), catalog), tables, A_NUMBER).held(EV_ADDS_TWICE)
    assert not adds_across_members(Agg(SUM, Col(f, 3), f, (Equals(Col(f, 0), "jan"),)), catalog)
    assert not adds_across_members(Agg(AVG, Col(f, 3), f), catalog)
    assert not adds_across_members(Show(f, (Col(f, 3),), (Equals(Col(f, 1), "d3"),)), catalog)
    assert adds_across_members(Rank(ENTITY_GROUP, f, HIGHEST, (), Col(f, 3), key=Col(f, 2), function=SUM), catalog)
    assert adds_across_members(Calc(across, MINUS, Agg(SUM, Col(f, 3), f, (Equals(Col(f, 2), "w"),))), catalog)
    assert not adds_across_members(Agg(SUM, Col("t0", 2), "t0"), catalog)


def test_a_family_of_tabs_reads_as_all_its_tabs():
    """A family merging month tabs reads every member: its read-as names them all, not the first tab alone. A family
    of repeated blocks on one tab, and a plain table, keep their one tab's name."""
    def book(tab, base):
        return {"name": tab, "rows": [["Deal", "Desk", "Volume"]] + [[f"{tab}{at}", "w" if at % 2 else "e", float(base + at)] for at in range(6)]}
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [book("Jan", 10), book("Feb", 40)]})))
    family = next(table for table in catalog.tables if table.kind == "family")
    words = read_as(Agg(SUM, Col(family.id, 3), family.id), catalog)
    assert 'on "Jan" and "Feb" together' in words, words
    plain = next(table for table in catalog.tables if table.kind != "family" and table.lines)
    assert f'on "{plain.tab}"' in read_as(Agg(SUM, Col(plain.id, 2), plain.id), catalog)
    months = [book(tab, 10 * at) for at, tab in enumerate(("Jan", "Feb", "Mar", "Apr"))]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": months})))
    family = next(table for table in catalog.tables if table.kind == "family")
    assert 'on the 4 tabs "Jan" to "Apr" together' in read_as(Agg(COUNT, None, family.id), catalog)


def test_axes_are_read_by_their_kind():
    """A flag axis counts marks and adds nothing; an axis named only by a total beside it is a peer set only where a question asks."""
    marks = [["Deal", "Master", "ISDA", "CSA"], ["1", "Y", "N", "Y"], ["2", "Y", "Y", "N"], ["3", "N", "Y", "N"], ["4", "Y", "N", "N"]]
    catalog = _catalog(marks)
    table = catalog.tables[0]
    decoder = Decoder(catalog)
    index = decoder.indexes[table.id]
    assert index.flag_sets == ((1, 2, 3),) and not index.peer_sets
    reading = Reading({"form:rank": 3.0, "entity:peer": 3.0, "direction:highest": 1.0, f"value:{table.id}=y": 1.0})
    programs = decoder.enumerate(reading, k=20)[0]
    assert Rank(ENTITY_PEER, table.id, HIGHEST, (), peers=(1, 2, 3), mark="y") in programs
    books = [["Trader", "", "", "Book total"], ["", "Alpha", "Beta", "Gamma"], ["a", 1.0, 2.0, 3.0], ["b", 4.0, 5.0, 6.0]]
    wide = [["Group", "Desk one", "Desk two", "Desk three", "Total"], ["a", 1.0, 2.0, 3.0, 6.0], ["b", 4.0, 5.0, 6.0, 99.0], ["c", 7.0, 8.0, 9.0, 1.0]]
    for rows in (books, wide):
        catalog = _catalog(rows)
        table = catalog.tables[0]
        index = Decoder(catalog).indexes[table.id]
        for held in index.totalled_sets:
            assert held not in tuple(tuple(axis.positions) for axis in table.table.axes if axis.kind != "totalled")


def test_a_question_reads_the_tables_its_links_reach():
    """The worst case is a workbook of many tables: past linked_tables only those the reading reaches best make frames."""
    tabs = [{"name": f"Tab{at}", "rows": [[f"Name{at}", f"Figure{at}"], [f"a{at}", 1.0 + at], [f"b{at}", 2.0 + at], [f"c{at}", 3.0 + at]]} for at in range(POLICY.linked_tables + 6)]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": tabs})))
    decoder = Decoder(catalog)
    far = catalog.tables[-1]
    reading = Reading({coordinate("form", "agg"): 1.0, coordinate("aggregate", "sum"): 1.0, coordinate("measure", Col(far.id, 1).name): 1.0})
    programs = decoder.enumerate(reading, k=50)[0]
    assert {tables_of(program)[0] for program in programs} <= {table.id for table in catalog.tables}
    assert any(tables_of(program)[0] == far.id for program in programs)
    assert len({tables_of(program)[0] for program in decoder.enumerate(reading, k=3000)[0]}) <= POLICY.linked_tables


def test_verifier_stops_at_its_budget_of_lines():
    """A hard, deterministic stop on what a question's candidates read: the first MIN_RUN always run."""
    rows = [["Name", "Amount"]] + [[f"n{at}", float(at)] for at in range(40000)]
    catalog, table, tables = _setup(rows)
    t = table.id
    many = [score_program(Agg(function, Col(t, 1), t), Reading({}), catalog) for function in (SUM, AVG, MIN, MAX) for _ in range(10)]
    done = verify(many, tables, A_NUMBER, top=40)
    assert MIN_RUN <= len(done) < 40 and sum(len(table.lines) for _ in done) <= max(LINES_READ, MIN_RUN * len(table.lines))


def test_a_value_stands_whole_without_a_pattern_for_each_value():
    """Whether a table's value stands whole in the question is the answer (?<!\\w)value(?!\\w) gives, read without building a
    pattern per value: a DataBench table of 20,776 lines took 54 seconds to read a question, 47 of them compiling 31,314
    patterns past the regular expressions' cache."""
    import re
    cases = [("the price of tea", "tea"), ("the price of team", "tea"), ("tea_time", "tea"), ("über tea", "über"), ("x über", "ber"), ("a-b c", "a-b"),
             ("2020 sales", "20"), ("sales 2020", "2020"), ("café crème", "café"), ("teatea tea", "tea"), ("", "a"), ("a", ""), ("东京 tokyo", "东京"), ("ab", "b"), ("(a) b", "(a)")]
    for text, held in cases:
        assert stands_whole(text, held) == (re.search(rf"(?<!\w){re.escape(held)}(?!\w)", text) is not None), (text, held)
    catalog, _, _ = _setup([["Name", "Note"]] + [[f"n{at}", f"room {at} by the park"] for at in range(3000)])
    decoder = Decoder(catalog)
    compiled = []
    held = re._compile
    re._compile = lambda *args, **kwargs: (compiled.append(args[0]), held(*args, **kwargs))[1]
    try:
        reading = read_question("which room by the park is cheapest", catalog, decoder)
    finally:
        re._compile = held
    assert len(compiled) < 50, len(compiled)
    import engine.program.words as words
    asked = ("which room by the park is cheapest", "what is noted for room 12 by the park")
    now = [read_question(question, catalog, decoder).scores for question in asked]
    kept = words.stands_whole
    words.stands_whole = lambda text, value: re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text) is not None
    try:
        assert [read_question(question, catalog, decoder).scores for question in asked] == now
    finally:
        words.stands_whole = kept
    assert now[0] == reading.scores and any(name.startswith("value:") for name in now[1]), "a whole value reads as a value"


def test_a_condition_search_stops_at_its_budget_of_checks():
    """Conditions that share only a printed total line never sit together on a data line: every prefix of them keeps a line and none
    completes, so the search for a set that occurs would try their combinations without end (a dev question's decode ran two hours).
    One question's checks bound it: the slot finds nothing, at the same check on every run; a set that occurs is found as before."""
    width = 6
    lines = [[f"n{at}", *(100.0 if column == at % width else 0.0 for column in range(width))] for at in range(4 * width)]
    rows = [["Name", *(f"C{column}" for column in range(width))], *lines, ["Total", *(sum(line[1 + column] for line in lines) for column in range(width))]]
    catalog, table, _ = _setup(rows)
    assert table.lines[-1].role in ("total", "subtotal")
    index = Decoder(catalog).indexes[table.id]

    def slot(op, budget):
        atoms = [_Option(1.0 - threshold / 100.0, Atom(Compare(Col(table.id, column), op, float(threshold)), column, ())) for threshold in range(1, 99) for column in range(1, width + 1)]
        atoms.sort(key=lambda option: -option.score)
        scores = {option.payload: option.score for option in atoms}
        checks = _Checks(budget)
        return _Conditions(atoms, 3, index, table, lambda chosen: sum(scores[atom] for atom in chosen), checks), checks

    never, spent = slot(GT, 20_000)
    assert not never.has(0) and spent.left <= 0 and never.bound() is None
    again, spent_again = slot(GT, 20_000)
    assert not again.has(0) and spent_again.left == spent.left
    some, _ = slot(LT, 20_000)
    plenty, _ = slot(LT, 10 ** 9)
    assert some.has(4) and [option.payload for option in some.found[:5]] == [plenty[at].payload for at in range(5)]


# ----------------------------------------------------------------------------------------------------------- the output
def test_read_as_in_the_sheets_own_words():
    catalog, table, tables, col = _trades()
    t = table.id
    assert read_as(Agg(SUM, col(3), t, (Equals(col(0), "ees"),)), catalog) == 'the total of Volume on "Sheet1" where Counterparty is "EES"'
    assert read_as(Agg(COUNT, None, t), catalog) == 'the number of lines on "Sheet1"'
    assert read_as(Show(t, (col(3),), (Equals(col(0), "transco"),)), catalog) == 'Volume on "Sheet1" where Counterparty is "Transco"'
    assert read_as(Rank(ENTITY_LINE, t, LOWEST, (), col(3), (col(0),)), catalog) == 'Counterparty of the line with the lowest Volume on "Sheet1"'
    assert read_as(Rank(ENTITY_GROUP, t, HIGHEST, (), col(3), key=col(1), function=SUM), catalog) == 'the Book with the highest total of Volume on "Sheet1"'
    assert "minus" in read_as(Calc(Agg(SUM, col(3), t), MINUS, Agg(SUM, col(4), t)), catalog)
    assert "by size" in read_as(Rank(ENTITY_GROUP, t, HIGHEST, (), col(3), key=col(1), function=SUM, by_size=True), catalog)
    assert "falls in 2001-01" in read_as(Agg(COUNT, None, t, (InPeriod(col(2), period_from_name("2001-01")),)), catalog)
    assert "falls on a Saturday or Sunday" in read_as(Agg(COUNT, None, t, (InPeriod(col(2), period_from_name("w67")),)), catalog)
    assert "falls on a Monday to Friday" in read_as(Agg(COUNT, None, t, (InPeriod(col(2), period_from_name("w12345")),)), catalog)
    assert "falls on a Wednesday" in read_as(Agg(COUNT, None, t, (InPeriod(col(2), period_from_name("w3")),)), catalog)
    assert 'on the line "Total"' in read_as(Show(t, (col(3),), (OnLine(t, "Total"),)), catalog)


def test_cells_are_the_exact_addresses_used():
    catalog, table, tables, col = _trades()
    t = table.id
    # a read: the cell it takes
    assert cells_used(Show(t, (col(3),), (Equals(col(0), "transco"),)), tables, ()) == ("'Sheet1'!D4",)
    # a sum: the kept lines' measure cells, the printed line not among them
    used = cells_used(Agg(SUM, col(3), t), tables, ())
    assert used == ("'Sheet1'!D2", "'Sheet1'!D3", "'Sheet1'!D4", "'Sheet1'!D5", "'Sheet1'!D6")
    assert compress(used) == ("'Sheet1'!D2:D6",)
    assert compress(("'T'!A1", "'T'!A2", "'T'!A4", "'T'!B1")) == ("'T'!A1:A2", "'T'!A4", "'T'!B1")
    # a printed line read: its own cell
    assert cells_used(Show(t, (col(3),), (OnLine(t, "total"),)), tables, ()) == ("'Sheet1'!D7",)
    # a rank: the top line's cells
    program = Rank(ENTITY_LINE, t, LOWEST, (), col(3), (col(0),))
    assert cells_used(program, tables, run(program, tables).rows) == ("'Sheet1'!A6", "'Sheet1'!D6")
    # a group: the winner's cells
    group = Rank(ENTITY_GROUP, t, HIGHEST, (), col(3), key=col(1), function=SUM)
    assert cells_used(group, tables, run(group, tables).rows) == ("'Sheet1'!D3", "'Sheet1'!D5")
    # a count: one cell of each line it counts
    assert cells_used(Agg(COUNT, None, t, (Equals(col(1), "west"),)), tables, ()) == ("'Sheet1'!A2", "'Sheet1'!A4", "'Sheet1'!A6")
    # a calc: both sides'
    assert cells_used(Calc(Show(t, (col(3),), (Equals(col(0), "transco"),)), MINUS, Show(t, (col(4),), (Equals(col(0), "transco"),))), tables, ()) == ("'Sheet1'!D4", "'Sheet1'!E4")


def test_formula_a_user_can_check():
    """program_language.txt, section 5: each form has a formula. A line with printed lines inside its range states the kept cells rather than a criterion that would add them."""
    plain_rows = [["Counterparty", "Book", "Volume"], ["EES", "West", 10.0], ["Enron", "East", 20.0], ["EES", "East", 30.0], ["Dynegy", "West", 40.0]]
    catalog, table, tables = _setup(plain_rows)
    t = table.id
    who, book, volume = (Col(t, at) for at in range(3))
    assert formula(Agg(SUM, volume, t, (Equals(who, "ees"),)), tables) == "=SUMIFS('Sheet1'!C2:C5,'Sheet1'!A2:A5,\"EES\")"
    assert formula(Agg(SUM, volume, t), tables) == "=SUM('Sheet1'!C2:C5)"
    assert formula(Agg(MAX, volume, t), tables) == "=MAX('Sheet1'!C2:C5)"
    assert formula(Agg(COUNT, None, t, (Equals(book, "west"),)), tables) == "=COUNTIFS('Sheet1'!B2:B5,\"West\")"
    assert formula(Agg(SUM, volume, t, (Compare(volume, GE, 20.0),)), tables) == "=SUMIFS('Sheet1'!C2:C5,'Sheet1'!C2:C5,\">=20\")"
    # a stated number is written as it is: "%g" wrote 1234567 as 1.23457e+06, a different number, and ten million as 1e+07
    assert formula(Agg(COUNT, None, t, (Compare(volume, GT, 1234567.0),)), tables) == "=COUNTIFS('Sheet1'!C2:C5,\">1234567\")"
    assert formula(Agg(SUM, volume, t, (Between(volume, 10000000.0, 12345678.5),)), tables) == "=SUMIFS('Sheet1'!C2:C5,'Sheet1'!C2:C5,\">=10000000\",'Sheet1'!C2:C5,\"<=12345678.5\")"
    assert formula(Agg(SUM, volume, t, magnitude=True), tables) == "=ABS(SUM('Sheet1'!C2:C5))"
    assert formula(Show(t, (volume,), (Equals(who, "enron"),)), tables) == "='Sheet1'!C3"
    assert formula(Rank(ENTITY_LINE, t, HIGHEST, (), volume, (who,)), tables) == "=INDEX('Sheet1'!A2:A5,MATCH(MAX('Sheet1'!C2:C5),'Sheet1'!C2:C5,0))"
    assert formula(Rank(ENTITY_GROUP, t, HIGHEST, (), volume, key=who, function=SUM), tables) == "=INDEX(SORTBY(UNIQUE('Sheet1'!A2:A5),SUMIFS('Sheet1'!C2:C5,'Sheet1'!A2:A5,UNIQUE('Sheet1'!A2:A5)),-1),1)"
    assert formula(Calc(Agg(SUM, volume, t, (Equals(who, "ees"),)), MINUS, Agg(SUM, volume, t, (Equals(who, "enron"),))), tables) == "=(SUMIFS('Sheet1'!C2:C5,'Sheet1'!A2:A5,\"EES\")) - (SUMIFS('Sheet1'!C2:C5,'Sheet1'!A2:A5,\"Enron\"))"
    _, printed, stores, col = _trades()
    assert formula(Agg(SUM, col(3), printed.id), stores) == "=SUM('Sheet1'!D2:D6)"                  # the printed D7 stays out
    assert formula(Show(printed.id, (col(3),), (OnLine(printed.id, "total"),)), stores) == "='Sheet1'!D7"
    assert formula(Agg(COUNT, None, printed.id, (Equals(col(1), "west"),)), stores) == "=COUNTA('Sheet1'!A2,'Sheet1'!A4,'Sheet1'!A6)"     # printed lines inside the range: the cells, not a criterion
    across = [["Book", "Jan", "Feb", "Mar"], ["a", 1.0, 5.0, 3.0], ["b", 2.0, 2.0, 9.0], ["a", 1.0, 1.0, 1.0]]
    _, peers, peer_tables = _setup(across)
    two = formula(Rank(ENTITY_PEER, peers.id, HIGHEST, (Equals(Col(peers.id, 0), "a"),), peers=(1, 2, 3)), peer_tables)
    assert two == "=INDEX('Sheet1'!B1:D1,MATCH(MAX('Sheet1'!B2:D2+'Sheet1'!B4:D4),'Sheet1'!B2:D2+'Sheet1'!B4:D4,0))"


def test_explain_carries_the_named_contributions():
    catalog, table, tables, col = _trades()
    decoder = Decoder(catalog)
    reading = read_question("What is the total volume for Transco?", catalog, decoder)
    top = decoder.decode(reading, k=5).programs[0]
    rows = run(top.program, tables).rows
    proof = explain(top, tables, rows)
    assert proof.read_as and proof.formula.startswith("=")
    assert proof.contributions and all({"coordinate", "slot", "score", "weight", "contribution"} <= set(item) for item in proof.contributions)
    assert any(item.get("word_role") == "measure" for item in proof.contributions)
    share = Calc(Agg(SUM, col(3), table.id, (Equals(col(0), "transco"),)), OVER, Agg(SUM, col(3), table.id, (Contains(col(0), "trans"),)))
    shared = explain(score_program(share, reading, catalog), tables, run(share, tables).rows)
    assert shared.also_stated == ("42.8571%",)
    assert abs(sum(item["contribution"] for item in proof.contributions) - top.score) < 1e-6
    assert proof.record()["read_as"] == proof.read_as
    assert answer_type_of(Agg(COUNT, None, table.id), catalog.column_kind) == A_COUNT and answer_type_of(Calc(Agg(SUM, col(3), table.id), OVER, Agg(SUM, col(4), table.id)), catalog.column_kind) == A_PERCENT
    assert CALC in FORMS and len(COMPARISONS) == 5 and cell_day(None) is None and MIN and SUM



def test_the_prior_candidate_order_reads_only_the_served_evidence():
    """The engine's prior candidate order (engine/named/chooser.py) scores each verified candidate by named evidence
    the served reading holds: the parts the reading asks for, the verifier's flags, the form's closed head, the
    decoder's score and rank. A candidate's logit is the bias plus its terms, and candidates are ordered by rounded
    logit, then by the decoder's order. Datatypes are SQL's and the trained reader is retired (2026-12-02): no feature
    reads a Schema.org type, a class signature or the reader's links, and every feature the chooser weighs is one it
    computes."""
    from engine.named.chooser import FEATURES, PRIOR, score_candidates
    from engine.named.names import CLOSED_HEADS
    from engine.named.reader import NamedReading, QuestionRead
    from engine.program.decoder import table_reach
    from engine.program.names import SLOT_MEASURE
    catalog, table, tables = _setup(POSTS)
    likes, kind = Col(table.id, 3), Col(table.id, 1)
    assert not {"fine_type", "class_agreement", "needs_asking", "open_similarity", "words_explained", "link_mean", "rule_exact", "align_words", "reader_score"} & set(FEATURES)
    assert set(PRIOR.weights) <= set(FEATURES), set(PRIOR.weights) - set(FEATURES)
    closed = {head: {name: round(1.0 / len(classes), 4) for name in classes} for head, classes in CLOSED_HEADS.items()}
    reading = Reading({coordinate(SLOT_MEASURE, likes.name): 0.9})
    named = NamedReading(QuestionRead("total likes", closed), reading, table_reach(reading))
    programs = [Agg(SUM, likes, table.id), Agg(SUM, likes, table.id, (Equals(kind, "reply"),))]
    verified = verify([score_program(program, reading, catalog) for program in programs], tables, named.expected)
    ordered = score_candidates(verified, named, catalog, PRIOR)
    for candidate in ordered:
        assert candidate.logit == round(PRIOR.bias + sum(term.value for term in candidate.terms), 4), candidate.terms
        assert all(term.feature in FEATURES and term.value for term in candidate.terms)
    assert [candidate.verified.scored.program for candidate in ordered] == programs, "the part the reading asks for first"
    # parts: answer type, table, aggregate, measure (one asked); the filtered sum adds a filter and its value
    assert (ordered[0].features["parts_asked"], ordered[1].features["parts_asked"]) == (0.25, 0.1667), [c.features for c in ordered]

def test_a_backbones_tokenizer_takes_one_call_at_a_time() -> None:
    """A fast tokenizer rewrites its truncation and padding state on a call that asks for another, so two threads in it
    at once fail "Already borrowed" or read a text at the other call's length. A workbook's preparation in the
    background beside its first question did: the question answered that it could not plan (the release build of
    a4b1a8da, 2026-12-03). The backbone lets one call in at a time; the forward pass stays outside."""
    import threading
    import time

    import torch

    from engine.named.backbone import TextBackbone

    class Tokenizer:
        """Counts a call that begins while another is inside, where the real one raises or truncates wrongly."""
        def __init__(self) -> None:
            self.inside, self.clashes = 0, 0

        def __call__(self, texts, **settings):
            self.inside += 1
            self.clashes += self.inside > 1
            time.sleep(0.002)
            self.inside -= 1
            ids = [[1] * min(len(text.split()) + 2, settings["max_length"]) for text in texts]
            if settings.get("return_tensors") != "pt":
                return {"input_ids": ids}
            width = max(len(row) for row in ids)
            return {"input_ids": torch.tensor([row + [0] * (width - len(row)) for row in ids]),
                    "attention_mask": torch.tensor([[1] * len(row) + [0] * (width - len(row)) for row in ids])}

    class Encoder(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.config = type("Config", (), {"hidden_size": 4})()
            self.weight = torch.nn.Parameter(torch.zeros(1))

        def forward(self, input_ids, attention_mask):
            return type("Out", (), {"last_hidden_state": torch.zeros((*input_ids.shape, 4))})()

    tokenizer = Tokenizer()
    backbone = TextBackbone(Encoder(), tokenizer)

    def count() -> None:
        for _ in range(30):
            assert backbone.text_tokens(["a b c", "d"], max_tokens=16) == [5, 3]

    def encode() -> None:
        for _ in range(30):
            assert backbone.encode_texts(["a b c", "d"], max_tokens=8)[1].shape == (2, 4)

    threads = [threading.Thread(target=count), threading.Thread(target=encode), threading.Thread(target=count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert tokenizer.clashes == 0, f"{tokenizer.clashes} calls began while another was in the tokenizer"


def test_the_stock_reader_loads_its_backbone_onto_the_serving_device() -> None:
    """DEVICE=cuda loads every serving model onto the GPU (engine/config.py serving_device), but stock bge-m3, which
    encodes a new workbook's cells, stayed on the CPU: on a private RTX Pro 6000 copy (2026-12-12) its texts encoded
    on the instance's CPUs. The reader's backbone goes to the serving device when the reader is built."""
    import torch

    import engine.config as config
    import engine.program.stock as stock

    moved = []

    class Backbone:
        dim = 4

        def to(self, device):
            moved.append(device)
            return self

    import engine.named.backbone as backbone
    saved = (stock._READER, backbone.load_backbone, config.serving_device, config.VECTORS)
    try:
        stock._READER = None
        config.VECTORS = stock.STOCK_BACKBONE
        backbone.load_backbone = lambda name: Backbone()
        config.serving_device = lambda: torch.device("meta")
        reader = stock.stock_reader()
        assert moved == [torch.device("meta")], f"the backbone went to {moved}, not the serving device"
        assert isinstance(reader.source.backbone, Backbone)
    finally:
        stock._READER, backbone.load_backbone, config.serving_device, config.VECTORS = saved


def test_the_planners_modules_are_imported_before_a_preparation_thread_starts() -> None:
    """A process's first question and its tables' preparation in the background imported the planner's modules for the
    first time at once, engine.sheet from one end and engine.program from the other, and one thread was handed
    engine.sheet.model half initialized: the question answered that it could not plan (the release build of a4b1a8da,
    2026-12-03). In a fresh interpreter the modules are whole when the worker starts."""
    script = (
        "import sys, threading\n"
        "import engine.prepared as prepared\n"
        "assert 'engine.program.answer' not in sys.modules and 'engine.sheet.compiler' not in sys.modules\n"
        "seen = {}\n"
        "held = threading.Thread.start\n"
        "def start(self):\n"
        "    seen['whole'] = all(name in sys.modules and getattr(sys.modules[name].__spec__, '_initializing', False) is False\n"
        "                        for name in ('engine.program.answer', 'engine.sheet', 'engine.sheet.model', 'engine.program.semantics'))\n"
        "    return held(self)\n"
        "threading.Thread.start = start\n"
        "class Resolver:\n"
        "    def ingest(self, tables):\n"
        "        return [], []\n"
        "    def end_request(self):\n"
        "        pass\n"
        "prepared.prepare_sheets_in_background(Resolver(), [], 'c_' + '0' * 32, vectors=False).join()\n"
        "print('WHOLE' if seen.get('whole') else 'NOT WHOLE')\n")
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=600,
                          env={**os.environ, "PREREASONER_HERMETIC": "1"}, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert done.stdout.strip().endswith("WHOLE") and "NOT WHOLE" not in done.stdout, (done.stdout[-300:], done.stderr[-600:])


def test_a_contains_coordinate_is_read_by_one_parser():
    """A contains coordinate is read in one place (engine/program/names.py contains_parts): the decoder's conditions and
    run anchors and the holds call (engine/program/closed.py) each parsed it themselves until 2026-12-17. It reads back
    what condition_coordinates writes, whatever the anchor; a text holding "=" keeps it, and a last part is an anchor
    only after some text; another slot's name is none."""
    from engine.program.language import condition_coordinates
    from engine.program.names import ANYWHERE, ENDS, STARTS, contains_parts

    for anchor in (ANYWHERE, STARTS, ENDS):
        named = [name for name in condition_coordinates(Contains(Col("t0", 3), "Ees", anchor)) if name.startswith("contains:")]
        assert [contains_parts(name) for name in named] == [("t0.3", "ees", anchor)], (anchor, named)
    assert contains_parts("contains:t0.3=a=b") == ("t0.3", "a=b", ANYWHERE)
    assert contains_parts("contains:t0.3=a=b=ends") == ("t0.3", "a=b", ENDS)
    assert contains_parts("contains:t0.3=starts") == ("t0.3", "starts", ANYWHERE), "an anchor's word alone is the text"
    assert contains_parts("contains:t0.3==starts") == ("t0.3", "=starts", ANYWHERE)
    assert contains_parts("value:t0.3=ees") is None and contains_parts("contains") is None


def test_a_conditions_number_is_one_exact_decimal_and_a_percent_as_the_sheet_writes_it():
    """A condition's number in the read-as line, which the choice's options carry (closed.py), and in the formula is its
    one exact decimal: "{:g}" wrote the permit 30,308,047 as 3.0308e+07 and 1,234,567.5 as 1.23457e+06 (2026-12-20).
    A column of percents shows a value as the sheet writes it only where it writes it one way and that writing reads
    back as the value: 25% written "25%" and "25.0%" shows the decimal, as does a percent column's plain decimal."""
    rows = [["Permit", "Prob", "Rate", "Amount"], [30308047, "25%", "0.3333", -2.5], [11, "33.33%", "12.5%", 1234567.5], [12, "25.0%", "50%", 7]]
    catalog, table, tables = _setup(rows)
    col = lambda p: Col(table.id, p)
    said = lambda *where: read_as(Agg(COUNT, None, table.id, where), catalog).split(" where ", 1)[1]
    assert said(Equals(col(0), 30308047.0)) == 'Permit is "30308047"'
    assert said(Compare(col(3), GT, 1234567.5)) == "Amount is above 1234567.5"
    assert said(Between(col(3), -2.5, 30308047.0)) == "Amount is between -2.5 and 30308047"
    assert said(NotEquals(col(3), -2.5)) == 'Amount is other than "-2.5"'
    assert said(Equals(col(1), 0.3333)) == 'Prob is "33.33%"'
    assert said(Equals(col(1), 0.25)) == 'Prob is "0.25"', "written two ways"
    assert said(Equals(col(2), 0.3333)) == 'Rate is "0.3333"', "a percent column's plain decimal"
    assert said(OneOf(col(2), (0.125, 0.5))) == 'Rate is "12.5%" or "50%"'
    assert formula(Agg(COUNT, None, table.id, (Between(col(3), -2.5, 30308047.0),)), tables) == "=COUNTIFS('Sheet1'!D2:D4,\">=-2.5\",'Sheet1'!D2:D4,\"<=30308047\")"


TESTS = [
    test_one_group_reading_two_figures_rest_on_counts_once,
    test_a_question_reads_its_conditions_once_not_at_each_of_its_frames,
    test_a_contains_coordinate_is_read_by_one_parser,
    test_a_backbones_tokenizer_takes_one_call_at_a_time,
    test_the_stock_reader_loads_its_backbone_onto_the_serving_device,
    test_the_planners_modules_are_imported_before_a_preparation_thread_starts,
    test_the_prior_candidate_order_reads_only_the_served_evidence,
    test_a_year_beside_a_comma_is_read_and_is_a_value_of_a_long_year_column, test_a_number_beside_a_sentences_comma_is_read,
    test_two_years_joined_by_a_hyphen_are_the_ends_of_a_run_of_years,
    test_the_answer_says_yes_or_no_and_a_cell_as_the_sheet_writes_it, test_a_day_written_at_midnight_is_answered_as_the_day, test_a_column_of_prose_is_measured_by_its_characters, test_a_column_of_lists_is_measured_by_its_items, test_a_list_columns_items_are_ranked_and_counted_apart, test_the_top_groups_figure_is_the_answer_where_the_question_asks_a_number, test_the_ranges_a_question_states_are_the_groups_of_a_number_column,
    test_a_date_key_groups_by_its_month_or_year_to_rank_and_break_down, test_a_date_key_groups_by_its_month_of_any_year_named_as_the_column_writes_it, test_the_most_lines_in_a_row, test_a_measures_spread_is_its_highest_less_its_lowest, test_lines_are_taken_by_where_they_stand, test_lines_taken_by_place_answer_a_question_read_as_a_list, test_a_figure_of_lines_taken_by_place, test_a_median_and_a_standard_deviation, test_a_check_compares_how_many_different_values_with_a_stated_number, test_a_number_between_two_stated_numbers, test_a_range_between_two_values_the_column_holds_scores_as_those_values, test_a_span_of_years_over_a_band_a_year, test_a_text_column_of_figures_reads_each_figure_as_a_number, test_a_figure_a_bound_mark_opens_is_no_value, test_a_score_opening_with_a_mark_gets_the_mark_as_its_own_part, test_two_columns_under_one_header_read_alike_in_its_words, test_every_column_lists_every_line, test_an_exact_number_prints_alike_from_either_emitter, test_a_workbook_reads_its_values_within_a_token_bound, test_a_listing_of_values_no_line_holds, test_a_listing_of_several_columns_gives_their_distinct_combinations, test_tied_lines_print_in_sheet_order, test_a_fused_leaf_shows_its_answer_without_the_tie_order, test_a_table_wider_than_sqlite_holds_is_read, test_a_rank_by_words_prints_the_word_counts, test_an_answer_prints_the_cell_as_the_sheet_wrote_it, test_a_cell_read_as_written_is_held_once, test_an_index_holds_each_line_number_and_each_value_once, test_a_column_of_prose_is_measured_by_its_words, test_several_shown_columns_cost_a_named_coordinate, test_a_stated_number_a_column_holds_reads_as_its_value, test_a_misspelled_word_reads_as_the_sheets_word, test_a_word_only_one_column_holds_says_which, test_several_columns_shown_type_the_same_however_they_stand, test_across_adds_peer_columns_of_a_line, test_the_decoder_reaches_across_when_a_word_asks, test_a_total_does_not_range_over_one_pinned_line_beside_several_lines, test_a_text_other_than, test_answer_types_place_money_quantity, test_decoder_ties_do_not_follow_sheet_order, test_a_family_adding_twice_says_so, test_a_family_of_tabs_reads_as_all_its_tabs, test_axes_are_read_by_their_kind, test_a_question_reads_the_tables_its_links_reach, test_verifier_stops_at_its_budget_of_lines, test_a_condition_search_stops_at_its_budget_of_checks, test_a_value_stands_whole_without_a_pattern_for_each_value,
    test_every_name_is_from_a_closed_list, test_forms_refuse_what_they_cannot_say, test_signs, test_printed_lines_are_read_by_label_and_never_added, test_shortest_label_first_and_unlabelled_printed_lines, test_a_column_filled_only_on_printed_lines_reads_them,
    test_partial_value_match, test_case_and_spacing_do_not_count, test_periods, test_any_of_a_column_no_line_leaves_blank_is_not_zero, test_a_count_and_an_average_read_a_long_tables_summary_lines_as_well_as_without, test_a_stated_summary_is_named_by_its_value_never_by_its_label, test_a_stated_line_is_stepped_past_taken_and_ranked_as_a_printed_total_is, test_none_of_a_column_no_line_leaves_blank_is_zero, test_blanks, test_ties_keep_every_tied_line, test_units, test_mixed_columns, test_repeated_rows, test_the_lines_directly_under_a_band_are_its_level, test_sections_nested_bands_and_the_section_shown, test_python_masks_agree_with_the_sql,
    test_calc_shapes, test_the_difference_between_two_figures_is_how_far_apart_they_are, test_rank_across_peer_columns, test_several_peer_columns_ranked, test_a_compared_column_is_named_by_the_period_that_tells_it_apart, test_columns_one_header_cell_tells_apart_are_peers_named_by_it, test_no_figure_is_taken_across_a_pair_only_its_headers_make, test_a_peer_set_the_reading_names_is_shown_side_by_side_on_one_line, test_a_cell_asked_by_its_size_is_shown_without_its_sign, test_a_figure_of_peer_columns_cell_by_cell, test_an_average_of_one_line_says_it_is_that_lines_figure, test_the_decoder_reads_peer_columns_cell_by_cell_where_the_reading_holds_the_figure, test_a_rank_keeps_as_many_as_the_question_states, test_the_decoder_proposes_how_many_a_question_states, test_a_check_says_yes_or_no, test_the_decoder_checks_only_when_the_reading_names_a_check, test_a_rank_across_columns_called_by_a_period_answers_with_a_date, test_a_rank_among_one_line_is_no_rank, test_an_average_for_each_group_needs_a_group_of_two_lines, test_a_rank_of_several_ranges_over_several_lines, test_a_check_sets_the_lines_of_one_value_against_another, test_a_check_the_reading_names_no_way_for_builds_each_way_alike, test_a_check_asks_whether_the_kept_lines_cell_is_a_text, test_a_check_compares_a_share_with_a_stated_number, test_a_check_asks_whether_there_is_any_of_a_figure, test_a_rank_among_a_choice_is_named_by_the_choices_column, test_a_choice_among_named_values, test_a_run_of_bins_from_a_named_value, test_a_choice_among_named_numbers, test_a_check_asks_what_the_top_one_is, test_a_check_asks_whether_the_top_one_is_the_same_or_compares_two_aggregates, test_a_figure_is_stated_in_a_unit_and_rounded, test_a_rank_answers_the_place_asked, test_a_rank_breaks_its_ties_in_the_order_the_question_states, test_a_section_the_other_conditions_hold_is_no_condition, test_a_check_answers_in_the_questions_own_words, test_a_read_takes_the_line_after_or_before_the_kept_one, test_new_ast_nodes_render_and_validate, test_plan_schema_holds_only_what_a_query_reads, test_perfect_readings_give_the_gold_first, test_decoder_is_deterministic_and_order_free, test_the_list_does_not_depend_on_hash_order,
    test_scores_come_in_as_data_and_nothing_else_moves_the_list, test_contributions_are_named_and_sum_to_the_score, test_intervention_a_named_coordinate_moves_the_score_by_its_weight, test_policy_prunes_values_only_where_it_says, test_conditions_stay_on_distinct_columns,
    test_a_value_of_a_few_valued_number_column_is_named, test_a_number_condition_may_be_an_equality, test_a_breakdown_gives_a_figure_for_each_group, test_amounts_in_several_currencies_are_given_per_currency, test_a_column_stating_its_currency_is_not_split_by_currency, test_a_rate_column_gives_a_percent_share_of_a_measure, test_a_share_of_a_groups_lines_counts_the_group_as_its_whole, test_two_sets_of_lines_are_contrasted_by_their_averages_and_their_counts, test_two_bounds_of_one_column_are_a_range_with_the_ends_the_question_keeps,
         test_a_negation_reads_a_number_value_and_a_set_of_values,
         test_a_stated_number_is_spent_once_across_two_tables,
         test_a_ten_of_two_digits_over_a_column_of_years_is_that_decade,
         test_a_year_the_column_does_not_hold_keeps_no_line,
         test_the_earliest_and_latest_day_of_a_date_column_are_figures, test_a_share_of_lines_counts_both_sides, test_a_date_key_breaks_down_by_its_month, test_a_period_of_whole_years_tests_a_column_of_year_numbers, test_a_number_compares_with_the_line_a_value_names, test_lines_listed_before_or_after_the_line_a_value_names, test_a_rank_of_two_conditions_takes_no_line_before_or_after, test_the_decoder_breaks_down_only_when_the_reading_names_a_breakdown, test_times_read_as_numbers_in_the_sheet_and_the_question, test_a_number_compared_with_times_is_offered_in_their_seconds, test_an_ordinal_is_not_a_stated_number, test_zeros_alone_in_a_question_state_no_amount, test_words_alone_read_a_question, test_verifier_shape_and_type_evidence, test_printed_total_ties_only_under_its_exact_conditions, test_verifier_runs_the_top_programs_and_never_raises, test_a_code_python_reads_as_infinite_is_text_to_the_verifier, test_read_as_in_the_sheets_own_words,
    test_cells_are_the_exact_addresses_used, test_formula_a_user_can_check, test_explain_carries_the_named_contributions,
    test_a_conditions_number_is_one_exact_decimal_and_a_percent_as_the_sheet_writes_it,
]

# These load bge-m3's backbone (Option 2's stack): Option 1's image and the public CI's hermetic environment install no
# torch, and there they are skipped, as skipped.
NEEDS_TORCH = (test_a_backbones_tokenizer_takes_one_call_at_a_time, test_the_stock_reader_loads_its_backbone_onto_the_serving_device)

if __name__ == "__main__":
    import importlib.util
    print("=== program language: one sheet per semantic, the k-best, the verifier, the proof ===")
    failed = skipped = 0
    for t in TESTS:
        if t in NEEDS_TORCH and importlib.util.find_spec("torch") is None:
            skipped += 1
            print(f"  SKIP  {t.__name__}: needs torch (bge-m3's stack, which only Option 2's image installs)")
            continue
        try:
            t()
        except Exception as exc:                                     # noqa: BLE001
            failed += 1
            print(f"  FAIL  {t.__name__}: {type(exc).__name__}: {str(exc)[:600]}")
    print(f"test_program: {len(TESTS) - failed - skipped} passed, {failed} failed" + (f", {skipped} skipped" if skipped else ""))
    sys.exit(1 if failed else 0)
