"""The sheet compiler on small synthetic grids, one per shape. Hermetic: no model training, no network, no Postgres; the xlsx reader's test skips where openpyxl is absent."""
from __future__ import annotations

import os
import sys
import tempfile

from engine.sheet import compile_tab, compile_workbook, line_roles, names
from engine.sheet.compiler import key_values
from engine.sheet.formulas import classify
from engine.sheet.grid import Grid
from engine.sheet.line_facts import line_facts
from engine.sheet.line_model import FEATURES, SECOND_FEATURES, contributions, final_scores, header_score, line_features, load_model, second_features
from engine.sheet.names import (AXIS_GROUP, AXIS_PERIOD, AXIS_SEQUENCE, BAND, COLUMN_ROLES, DATE, F_CURRENCY, F_DATE, F_GENERAL, F_PERCENT, FX_AGG_COLUMN, FX_AGG_ROW, FX_LINK_COLUMN, FX_ROW_ARITH, HEADER, KEY, LABEL, LINE_ROLES,
                                MEASURE, NOTE, P_MONTH, P_YEAR, PEER, ROW_TOTAL, S_AUTOFILTER_TOP, S_FORMULA_TOTAL, S_FROZEN_LAST, S_SPANNED_KEY, SECTION_LABEL, SHEET_CHART, STRAY_ERROR,
                                STRAY_LABEL, STRAY_NUMBER_WITH_WORD, STRAY_REPEATED_HEADER, SUBTOTAL, TAB_NAME, TITLE, TOTAL, V_NUMBER, V_TEXT)
from engine.sheet.payload import tab_from_json, workbook_from_json
from engine.sheet.values import cell_figures, figure_share, figures_of, format_kind, parse_number, parse_period, sum_in_order


def _tab(rows, name="Sheet1", **more):
    return compile_tab(tab_from_json({"name": name, "rows": rows, **more}))


def _roles(model):
    return {line.row: line.role for line in model.lines}


def _tab_heads(rows, heads, **more):
    """A tab compiled with exactly these lines called headers, whatever the line model says: a rule after the model is tested on its own."""
    held, line_roles.header_lines = line_roles.header_lines, lambda grid, facts, printed: {r: [] for r in heads}
    try:
        return _tab(rows, **more)
    finally:
        line_roles.header_lines = held


CLEAN = [["Region", "Rep", "Date", "Amount"], ["East", "Ann", 36892, 10.0], ["West", "Bob", 36893, 20.5], ["East", "Cal", 36894, 30.0], ["North", "Dee", 36895, 40.0]]
CLEAN_FORMATS = [{"f": "General"}, {"f": "General"}, {"f": "mm/dd/yy"}, {"f": "#,##0.00"}]


def test_number_parser():
    assert parse_number("(1,234.50)").value == -1234.5
    assert parse_number("$1,234").value == 1234 and parse_number("$1,234").currency == "$"
    assert parse_number("45%").value == 0.45 and parse_number("45%").percent
    assert parse_number("(45%)").value == -0.45
    assert parse_number("1,234-").value == -1234
    assert parse_number("-$5.5").value == -5.5
    assert parse_number("30M") is None and parse_number("5K") is None      # a magnitude letter is a word of one language
    assert parse_number("1.5e3").value == 1500
    for text in ("1,23", "12,34,5", "abc", "12 apples", "(5", "", "3-4", "1/2"):
        assert parse_number(text) is None, text


def test_a_minus_that_touches_a_figure_is_its_sign_where_nothing_touches_it_on_the_left():
    """An en dash writes a minus as typeset tables print it, and a minus after a bracket or a comma signs its figure.
    Before, a golf table's "To par" of "–6" was no number, "268 (–12)" read 12 and a coordinate pair
    "(40.880512, -73.881538)" read its longitude east (WikiTableQuestions csv/203-csv/134.csv, csv/203-csv/531.csv;
    the fresh dev set's georeferenced columns; 2026-12-03)."""
    assert parse_number("–6").value == -6 and parse_number("–0.4%").value == -0.004
    assert parse_number("−7").value == -7 and parse_number("+2").value == 2
    assert figures_of("268 (–12)") == (268.0, -12.0)
    assert figures_of("(40.880512, -73.881538)") == (40.880512, -73.881538)
    assert figures_of("Texas (31.827233, -99.423022)") == (31.827233, -99.423022)
    assert figures_of("−10 pts\n−15 pts") == (-10.0, -15.0) and figures_of("+12/-5") == (12.0, -5.0)
    # the same marks between two figures join them
    assert figures_of("3–2") == (3.0, 2.0) and figures_of("W 55-7") == (55.0, 7.0) and figures_of("10 -20") == (10.0, 20.0)
    assert figures_of("1996–97") == (1996.0, 1997.0) and figures_of("1913–1973") == (1913.0, 1973.0)
    assert figures_of("3 – 2") == (3.0, 2.0)
    # a dash before a bare year opens a span whose start is unwritten: no negative number
    assert parse_number("–1954") is None and cell_figures("–1954") == (1954.0,)
    # a code that only ends in a figure still measures nothing, and a lone dash is no number
    assert cell_figures("A-123") == () and parse_number("–") is None
    model = _tab([["Player", "To par"], ["Ann", "–6"], ["Bob", "–3"], ["Cal", "+2"], ["Dee", "–1"]])
    column = model.tables[0].columns[1]
    assert [line.cells[1].value for line in model.tables[0].lines] == [-6, -3, 2, -1], "the dashes are minus signs"
    assert all(line.cells[1].kind == V_NUMBER for line in model.tables[0].lines), column


def test_period_parser():
    """Days, months and years written in digits; a month, a quarter or a season written in words is no period here: the
    learned readers read words, the parser reads digits."""
    assert parse_period("3/4/01").start == "2001-03-04"
    assert parse_period("13/4/2001").start == "2001-04-13"
    assert parse_period("2001-03-04").start == "2001-03-04"
    assert parse_period("30.04.2019").start == "2019-04-30"
    # A year and a month as exports write them (DataBench Disneyland's "2019-4"); a season or fiscal year ("2011-12",
    # "2001-02": the month is the next year's last two digits) and an id ("1234-5") are no month.
    for text in ("2019-04", "2019-4", "2019/04", "4/2019"):
        assert (parse_period(text).kind, parse_period(text).start, parse_period(text).end) == (P_MONTH, "2019-04-01", "2019-04-30"), text
    for text in ("2011-12", "2001-02", "1234-5", "2019-13"):
        assert parse_period(text) is None, text
    assert parse_period("2001").kind == P_YEAR
    assert (parse_period("1/2/2019 - 3/4/2019").start, parse_period("1/2/2019 - 3/4/2019").end) == ("2019-01-02", "2019-03-04")
    for worded in ("04-MAY-2000", "March 4, 2001", "Q2", "2Q01", "Jul-Sep 02", "summer 2001", "YTD", "Monday", "week 3"):
        assert parse_period(worded) is None, worded


def test_format_kinds():
    for fmt, kind in (("General", F_GENERAL), ("0.00%", F_PERCENT), ('_($* #,##0_)', F_CURRENCY), ("[$-409]mmmm\\-yy", F_DATE), ("m/d/yy h:mm", F_DATE), ("#,##0_);(#,##0)", "number"), ("h:mm AM/PM", "time"), ("[h]:mm", "duration"), ("@", "text")):
        assert format_kind(fmt) == kind, fmt


def test_formula_shapes():
    assert classify("=SUM(B2:B9)", 10, 2).kind == FX_AGG_COLUMN and classify("=SUM(B2:B9)", 10, 2).span == (2, 9)
    assert classify("=B2+B3+B4", 5, 2).kind == FX_AGG_COLUMN
    assert classify("=SUM(B2:D2)", 2, 5).kind == FX_AGG_ROW
    assert classify("=C5-D5", 5, 6).kind == FX_ROW_ARITH
    assert classify("=B7", 9, 2).kind == FX_LINK_COLUMN


def test_clean_table_comes_out_unchanged():
    model = _tab(CLEAN, columnFormats=CLEAN_FORMATS)
    assert len(model.tables) == 1
    table = model.tables[0]
    assert [c.name for c in table.columns] == ["Region", "Rep", "Date", "Amount"]
    assert [c.letter for c in table.columns] == ["A", "B", "C", "D"]
    assert [line.row for line in table.lines] == [2, 3, 4, 5]
    assert table.header_rows == (1,)
    assert not table.printed and not table.bands and not table.strays and not table.axes
    assert [table.columns[i].role for i in (0, 2, 3)] == [LABEL, DATE, MEASURE]
    assert table.lines[1].cells[3].value == 20.5 and table.lines[1].cells[3].address == "D3"
    assert table.lines[1].cells[2].value == "2001-01-02"
    assert all(role in LINE_ROLES for role in _roles(model).values()) and all(c.role in COLUMN_ROLES for c in table.columns)


def test_title_lines_give_context():
    rows = [["Gas Report, in thousands"], ["as of 4/20/01"], [], ["Pipe", "Volume", "Price"], ["A", 1, 2], ["B", 3, 4], ["C", 5, 6]]
    model = _tab(rows, name="West")
    table = model.tables[0]
    assert _roles(model)[1] == TITLE and _roles(model)[4] == HEADER
    assert table.context.tab == "West"
    assert table.context.as_of.start == "2001-04-20" and table.context.as_of_address == "A2"
    assert table.context.unit == ""      # "in thousands" is words: the unit a title states is the learned readers' to read
    assert [t[0] for t in table.context.titles] == ["A1", "A2"]
    assert _tab(CLEAN, name="2001-01", columnFormats=CLEAN_FORMATS).tables[0].context.as_of.start == "2001-01-01"


def test_multi_row_header_joins_with_merges():
    rows = [["", "Volume", "", "Price", ""], ["Pipe", "In", "Out", "Bid", "Ask"], ["A", 4, 2, 3, 9], ["B", 5, 7, 6, 8], ["C", 9, 1, 2, 3]]
    table = _tab(rows, merges=[{"s": {"r": 0, "c": 1}, "e": {"r": 0, "c": 2}}, {"s": {"r": 0, "c": 3}, "e": {"r": 0, "c": 4}}]).tables[0]
    assert table.header_rows == (1, 2)
    assert [c.name for c in table.columns] == ["Pipe", "Volume In", "Volume Out", "Price Bid", "Price Ask"]
    assert table.columns[2].path == ("Volume", "Out") and table.columns[2].header_cells == ("B1", "C2")
    assert table.columns[2].letter == "C"



def test_a_label_carried_right_stops_where_the_group_above_it_ends():
    """The IRS's excise taxes by fiscal year (fresh dev FD-0418..0423, 2026-12-02): over its columns a year, merged over
    its group in the years 2006 to 2008 (rates, total, four quarters); under them "by quarter ending—" and each
    quarter's date; under every column its number. A label on a line sparser than the lines under it carries right over
    the columns they name, so 2008's last quarter named every later year ("2015 by quarter ending— 2008-09-08 32") and
    no question could name a fiscal year after 2008. It carries within its group: a label of a line above it starts
    another. Negative: within the group the label still names every quarter."""
    rows = [["Type", 2005, 2006, "", "", "", 2007, "", "", "", 2008, 2009],
            ["", "", "Total", "by quarter", "", "", "Total", "by quarter", "", "", "", ""],
            ["", "", "", "Q1", "Q2", "Q3", "", "Q1", "Q2", "Q3", "", ""],
            ["", 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11],
            ["Gasoline", 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11], ["Diesel", 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12], ["Coal", 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]]
    merges = [{"s": {"r": 0, "c": 2}, "e": {"r": 0, "c": 5}}, {"s": {"r": 0, "c": 6}, "e": {"r": 0, "c": 9}}]
    names = [column.name for column in _tab_heads(rows, {1, 2, 3, 4}, merges=merges).tables[0].columns]
    assert names[10:] == ["2008", "2009"], names     # the line that numbers the columns names none of them
    assert names[3:6] == ["2006 by quarter Q1", "2006 by quarter Q2", "2006 by quarter Q3"], names
    assert names[7:10] == ["2007 by quarter Q1", "2007 by quarter Q2", "2007 by quarter Q3"], names

def test_total_lines_are_printed_and_never_records():
    rows = [["Book", "Amt", "Qty"], ["a", 1, 2], ["b", 3, 4], ["Subtotal", 4, 6], ["c", 5, 6], ["d", 7, 8], ["", 16, 20]]
    formulas = [[3, 1, "=SUM(B2:B3)"], [3, 2, "=SUM(C2:C3)"], [6, 1, "=B4+SUM(B5:B6)"], [6, 2, "=C4+SUM(C5:C6)"]]
    model = _tab(rows, formulas=formulas)
    table = model.tables[0]
    assert [line.row for line in table.lines] == [2, 3, 5, 6]
    assert [(line.row, line.role) for line in table.printed] == [(4, SUBTOTAL), (7, TOTAL)]
    assert table.printed[0].label == "Subtotal" and table.printed[0].scope == (2, 3)
    assert S_FORMULA_TOTAL in table.printed[1].signals
    assert sum(line.cells[1].value for line in table.lines) == 16


def test_total_word_inside_a_name_stays_a_record():
    rows = [["Company", "Book", "Amt"], ["Total Fina Elf", "West", 1], ["Enron", "East", 2], ["Duke", "East", 3], ["Total", "", 6]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.lines] == [2, 3, 4]
    assert [line.row for line in table.printed] == [5]


def test_total_word_in_prose_is_no_mark():
    """A patent abstract that mentions "the total" or "a subtotal" is a record (DataBench Patents): no word marks a printed
    line any more; a printed line is known by its formula, its arithmetic or its style."""
    prose = "A method that reduces the energy used to a fraction of the total."
    rows = [["Id", "Kind", "Claims", "Abstract"], ["1", "utility", 12, prose], ["2", "design", 3, "A lamp shade."],
            ["3", "utility", 7, "The subtotal of each batch is stored before the sum is formed by the device."], ["4", "utility", 9, "A chair."]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.lines] == [2, 3, 4, 5] and not table.printed








def test_a_total_printed_over_its_block_is_printed():
    """Government tables print the national line first ("United States" over the states). Its figures are the sums of
    their columns below it: a printed line by that arithmetic, whatever it is called, and never a record to rank."""
    rows = [["Area", "Tax", "Fees"], ["Whole", 60, 15], ["a", 10, 4], ["b", 20, 5], ["c", 30, 6]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.lines] == [3, 4, 5]
    assert [line.row for line in table.printed] == [2]
    # the same shape with a first line that sums nothing below it: the largest of a sorted list is a record
    rows = [["Area", "Tax", "Fees"], ["z", 70, 19], ["a", 10, 4], ["b", 20, 5], ["c", 30, 6]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.lines] == [2, 3, 4, 5] and not table.printed
    # one small figure of two that happens to equal the sum under it is chance: 10 golds over 3, 1, 3 and 3 (a medal table)
    rows = [["Nation", "Gold", "Total"], ["Canada", 3, 5], ["USA", 10, 20], ["Japan", 3, 7], ["Norway", 1, 2], ["Spain", 3, 4], ["", 3, 6]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.lines] == [2, 3, 4, 5, 6, 7] and not table.printed


def test_totals_over_their_blocks_above_a_total_at_the_foot_are_printed():
    """EIA's sales by state (fresh dev, 2026-11-29): each census division prints over its states and "U.S. Total" sums
    them all at the foot. Read upward the foot entered every sum and no division tied its states, so "the states of the
    Middle Atlantic" read the division's own line and a total over all states counted the divisions twice. Read without
    the foot the divisions tie their blocks (Pacific Noncontiguous over two states: a sum of two lines on four figures at
    once is no chance), and the foot ties their sum."""
    rows = [["Area", "A", "B", "C", "D"], ["North", 15, 18, 21, 24], ["n1", 1, 2, 3, 4], ["n2", 5, 6, 7, 8], ["n3", 9, 10, 11, 12],
            ["South", 8, 10, 12, 14], ["s1", 2, 3, 4, 5], ["s2", 6, 7, 8, 9], ["Total", 23, 28, 33, 38]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.printed] == [2, 6, 9]
    assert {line.label: line.section for line in table.lines} == {"n1": ("North",), "n2": ("North",), "n3": ("North",), "s1": ("South",), "s2": ("South",)}
    # each total is read by the lines under it (_heads_over): a foot that ties nothing is a record, the totals stay printed
    rows[-1] = ["Total", 99, 98, 97, 96]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.printed] == [2, 6] and 9 in [line.row for line in table.lines]


def test_a_total_over_its_block_is_read_by_the_lines_under_it():
    """The FAA's pilots by region and state (fresh dev FD-0174, 2026-11-29): "Total" and "United States--Total" at the
    top, each region's total over its states, and at the foot a total of three commands beside loose lines that belong
    to no block. Read upward, the foot's loose lines entered the first sum and no region tied its states: every line
    was a record, and "the three states of the Central Region with the most pilots" answered the region's own line.
    Each line is tried as the total of the lines that follow it: the regions are printed over their states, the total
    of the regions is printed with no block of its own, and the states stand under their region."""
    rows = [["Region and state", "A", "B", "C", "D"],
            ["All regions", 111, 222, 333, 21],
            ["West--Total", 60, 120, 180, 12], ["w1", 10, 20, 30, 3], ["w2", 20, 40, 60, 4], ["w3", 30, 60, 90, 5],
            ["East--Total", 51, 102, 153, 9], ["e1", 11, 22, 33, 2], ["e2", 17, 34, 51, 3], ["e3", 23, 46, 69, 4],
            ["Forces", 6, 9, 12, 15], ["f1", 1, 2, 3, 4], ["f2", 2, 3, 4, 5], ["f3", 3, 4, 5, 6], ["loose", 7, 1, 2, 3], ["other", 900, 5, 8, 1]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.printed] == [2, 3, 7, 11], [line.row for line in table.printed]
    sections = {line.label: line.section for line in table.lines}
    assert sections["w2"] == ("West--Total",) and sections["e3"] == ("East--Total",) and sections["f1"] == ("Forces",)
    assert sections["loose"] == () and sections["other"] == ()
    # one figure equal to the sum of the lines under it is chance: the line stays a record
    rows = [["Item", "A", "B", "C"], ["x", 60, 7, 1], ["a", 10, 20, 30], ["b", 20, 40, 60], ["c", 30, 60, 90]]
    assert not _tab(rows).tables[0].printed
    # so are small counts in a long table: an hourly count, a total beside its two sides, ties the next hours' sums now
    # and then (Seattle's bridge counter, 60,000 lines: 239 such lines), and every line stays a record
    hours = [["Hour", "Total", "East", "West"]] + [[f"h{at}", 9 + at % 5, 4 + at % 3, 5 + at % 5 - at % 3] for at in range(400)]
    hours[11][1:] = [sum(row[1] for row in hours[12:15]), sum(row[2] for row in hours[12:15]), sum(row[3] for row in hours[12:15])]
    assert not _tab(hours).tables[0].printed


def test_a_lone_label_over_repeated_labels_is_a_panels_name():
    """The NSF's clinical-trials R&D by kind of institution (fresh dev FD-0249, 2026-11-29): "All institutions",
    "Doctorate", "Nondoctorate", each alone on its line over the same labels. The sheet sets the names in bold, and the
    flat text a client sends holds no style: every panel's lines read as one list, "Nonfederal R&D" was five lines, and
    "nonfederal spending by nondoctorate institutions" added lines called "Nondoctorate" or "Nonfederal". A lone label
    whose lines of figures repeat, in order, the labels under another lone label is its panel's name."""
    rows = [["Source", "2010", "2011"],
            ["All institutions", "", ""], ["All R&D", 100, 110], ["Federal R&D", 61, 65], ["Nonfederal R&D", 42, 45],
            ["Doctorate", "", ""], ["All R&D", 90, 98], ["Federal R&D", 57, 59], ["Nonfederal R&D", 36, 39],
            ["Nondoctorate", "", ""], ["All R&D", 10, 12], ["Federal R&D", 4, 6], ["Nonfederal R&D", 7, 6]]
    table = _tab(rows).tables[0]
    assert [text for _, text in table.bands] == ["All institutions", "Doctorate", "Nondoctorate"], table.bands
    assert len(table.lines) == 9 and ("Nonfederal R&D", ("Nondoctorate",)) in [(line.label, line.section) for line in table.lines]
    # lone labels over lines that repeat no other's stay lines of the list, as they were
    rows = [["Item", "A", "B"], ["First", "", ""], ["x", 1, 2], ["y", 3, 4], ["Second", "", ""], ["z", 5, 6], ["w", 7, 8]]
    assert not _tab(rows).tables[0].bands
    # and one lone label is no repetition
    rows = [["Item", "A", "B"], ["First", "", ""], ["x", 1, 2], ["y", 3, 4], ["x", 5, 6], ["y", 7, 8]]
    assert not _tab(rows).tables[0].bands
    # Fresh dev FD-0441..FD-0444, 2026-12-01: the NSF's R&D by performer, its panels keyed by years: "Current
    # $millions" and "Constant 2017 $millions", each over the same years. Read as one list, every year was two lines and
    # "constant-dollar federal intramural spending from 2015 to 2019" averaged both panels' figures.
    rows = [["Year", "All performers", "Federal"], ["Current $millions"], [1953, 5160, 1146], [1954, 5621, 1127], [1955, 6185, 1292],
            ["Constant 2017 $millions"], [1953, 51180, 11368], [1954, 55113, 11050], [1955, 59020, 12330]]
    table = _tab(rows).tables[0]
    assert [text for _, text in table.bands] == ["Current $millions", "Constant 2017 $millions"], table.bands
    assert {line.row: line.section for line in table.lines}[8] == ("Constant 2017 $millions",)
    # negative: figures that repeat no run under another lone label are no keys
    rows = [["Year", "All"], ["First"], [1953, 5160], [1954, 5621], ["Second"], [1955, 6185], [1956, 8501]]
    assert not _tab(rows).tables[0].bands


def test_a_total_over_subtotals_and_loose_lines_is_printed():
    """"States", then two more lines, "States and territories", two more, "Total": each wider line sums every record
    above it, not only those since the last printed line (two records are too few to tie on their own)."""
    rows = [["Area", "Amt", "Qty"], ["a", 10, 1], ["b", 20, 2], ["c", 30, 3], ["First", 60, 6], ["d", 5, 4], ["e", 7, 5], ["Wider", 72, 15],
            ["f", 100, 7], ["g", 200, 8], ["All", 372, 30]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.lines] == [2, 3, 4, 6, 7, 9, 10]
    assert [line.row for line in table.printed] == [5, 8, 11]
    assert sum(line.cells[1].value for line in table.lines) == 372
    # a last line that is not the sum of all above stays a record
    rows = rows[:-1] + [["h", 371, 31]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.printed] == [5, 8] and 11 in [line.row for line in table.lines]


def test_a_groups_subtotal_is_printed_wherever_it_stands():
    """An export prints each platform's line after the states of every platform ("Total, Total, HC.gov", then "Total,
    Total, SBM"): its figures are the sums of the other lines holding its platform, so it is that group's printed
    subtotal by arithmetic, whatever its words say, and never a record to add or rank with the states. Before this rule
    both lines were records: "the states on platform P" summed 180 with P's own line among them."""
    rows = [["State", "Platform", "New", "Back"], ["a", "P", 10, 1], ["b", "Q", 20, 2], ["c", "P", 30, 3], ["d", "Q", 40, 4], ["e", "P", 50, 5],
            ["f", "Q", 60, 6], ["g", "P", 7, 1], ["Sum", "P", 97, 10], ["Sum", "Q", 120, 12]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.printed] == [9, 10]
    assert all(line.role == SUBTOTAL and names.S_GROUP_TIE in line.signals for line in table.printed)
    assert sum(line.cells[2].value for line in table.lines if line.cells[1].value == "P") == 97
    # contrastive: the same lines where P's line ties on one figure of two is chance, and it stays a record
    rows[8] = ["Sum", "P", 97, 11]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.printed] == [10] and 9 in [line.row for line in table.lines]
    # negative: a group of three lines is too few to tie (two small figures adding to a third is chance), and a list
    # whose repeated values sum nothing has no printed line
    rows = [["State", "Platform", "New", "Back"], ["a", "P", 10, 1], ["b", "Q", 20, 2], ["c", "P", 30, 3], ["d", "P", 40, 4]]
    assert not _tab(rows).tables[0].printed
    rows = [["Store", "Region", "Sales", "Staff"], ["a", "N", 10, 2], ["b", "S", 20, 3], ["c", "N", 30, 4], ["d", "S", 40, 5], ["e", "N", 50, 6], ["f", "N", 60, 7]]
    assert not _tab(rows).tables[0].printed


def test_a_groups_subtotal_within_its_rounding_is_weighed_after_the_screen():
    """A group's lines are screened together before they are weighed one by one (line_facts._could_tie): the screen must
    keep every line sums_to ties, a subtotal of published hundredths a few hundredths off its group's sum included. P's
    six lines add up to 131.31 and 15.21; its printed line says 131.34 and 15.24, inside the rounding of six cells and
    its own (3.5 hundredths), so it is P's subtotal. A screen allowing only a fixed gap dropped it."""
    def rows_of(new, back):
        return [["State", "Platform", "New", "Back"], ["a", "P", 10.11, 1.01], ["b", "Q", 20, 2], ["c", "P", 30.22, 3.02],
                ["d", "Q", 40, 4], ["e", "P", 50.33, 5.03], ["f", "Q", 60, 6], ["g", "P", 7.44, 1.04], ["h", "P", 12.55, 2.05],
                ["i", "P", 20.66, 3.06], ["j", "Q", 25, 3], ["Sum", "P", new, back]]
    table = _tab(rows_of(131.34, 15.24)).tables[0]
    assert [line.row for line in table.printed] == [12]
    assert table.printed[0].role == SUBTOTAL and names.S_GROUP_TIE in table.printed[0].signals
    # contrastive: four hundredths off on each figure is past the rounding, and the line stays a record
    table = _tab(rows_of(131.35, 15.25)).tables[0]
    assert not table.printed and 12 in [line.row for line in table.lines]


def test_a_groups_subtotal_tying_by_the_cent_is_weighed_after_the_screen():
    """The screen's cent (line_facts._could_tie): a group's subtotal of small shares ties its group by the cent alone,
    0.10 over cells summing to 0.104 and 0.096, where two percent of the figure and the cells' rounding (two and a half
    thousandths) are both under the gap. A screen without the cent dropped it (the Accuracy review's damage D1 of
    2026-12-18, which no test saw). Contrastive: 0.11 and 0.09 are past the cent, and no line is printed."""
    def rows_of(new, back):
        return [["State", "Platform", "New", "Back"], ["a", "P", 0.026, 0.024], ["b", "Q", 2, 3], ["c", "P", 0.027, 0.023],
                ["d", "Q", 4, 5], ["e", "P", 0.025, 0.025], ["f", "Q", 6, 7], ["g", "P", 0.026, 0.024], ["h", "Q", 8, 9],
                ["Sum", "P", new, back]]
    table = _tab(rows_of(0.10, 0.10)).tables[0]
    assert [(line.row, line.role) for line in table.printed] == [(10, SUBTOTAL)], [(line.row, line.role) for line in table.printed]
    assert names.S_GROUP_TIE in table.printed[0].signals
    assert not _tab(rows_of(0.11, 0.09)).tables[0].printed


def test_a_total_printed_at_both_ends_of_a_later_block_is_its_twin():
    """_ties_one_way reads a block's first line once a block, for its twin, the same total printed under the block
    (line_facts, ``first``): it must be the block's own first line. Block A's five lines fill it before A's subtotal
    closes the block; B's total stands over and under B's three lines; a foot total under them all starts the upward
    reading's block, so only the downward reading can find B's twin. A first line kept from A left B's lower total a
    line, to be added and counted with B's regions (found by opt1's differential check of 2026-12-18). The foot adds
    A's and B's lines once, and is their total (it stayed a line while B's top twin stood in the whole sum beside B's
    lines: test_a_foot_total_under_a_block_printed_at_both_ends_adds_its_lines_once)."""
    rows = [["Region", "Sales", "Units"], ["a", 10, 1], ["b", 20, 2], ["c", 30, 3], ["d", 40, 4], ["e", 50, 5], ["A total", 150, 15],
            ["B total", 240, 24], ["f", 70, 7], ["g", 80, 8], ["h", 90, 9], ["B total", 240, 24], ["Total", 390, 39]]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.printed] == [7, 8, 12, 13], [(line.row, line.role) for line in table.printed]
    assert 12 not in [line.row for line in table.lines] and 13 not in [line.row for line in table.lines]


def test_a_foot_total_under_a_block_printed_at_both_ends_adds_its_lines_once():
    """A block printed with its total at both ends that opens a table ("West" over and under its regions), another block
    and its subtotal, and a foot total over them all. The top twin entered the whole sum as a line before the lower
    twin showed it a total, so the foot's sum held the block's total beside its lines and the foot stayed a line, to
    be added with the regions it adds up (the Accuracy review's count of 2026-12-18: line_facts._ties_one_way). Found
    a total, the top twin leaves the whole sum. Contrastive: a foot that is not the whole stays a line, and a block
    whose two ends differ is no twin."""
    def sheet(foot, top=("West", 100, 10), bottom=("West", 100, 10)):
        west = [["a", 20, 2], ["b", 30, 3], ["c", 50, 5]]
        east = [["d", 70, 7], ["e", 80, 8], ["f", 90, 9]]
        return [["Region", "Sales", "Units"], list(top), *west, list(bottom), *east, ["East", 240, 24], ["Total", *foot]]
    table = _tab(sheet((340, 34))).tables[0]
    assert [(line.row, line.label) for line in table.printed] == [(2, "West"), (6, "West"), (10, "East"), (11, "Total")], [(line.row, line.label) for line in table.printed]
    assert [line.label for line in table.lines] == ["a", "b", "c", "d", "e", "f"]
    # contrastive: the sum counting the top twin twice (440, 44) is no foot total, and stays a line as it did
    table = _tab(sheet((440, 44))).tables[0]
    assert "Total" in [line.label for line in table.lines] and [line.row for line in table.printed] == [2, 6, 10]
    # near-identical: the block's two ends differ, so no twin closes it and its top line is a line beside its regions
    table = _tab(sheet((340, 34), bottom=("West", 101, 10))).tables[0]
    assert "West" in [line.label for line in table.lines] and 11 not in [line.row for line in table.printed]


def test_the_line_models_digit_reading_is_each_texts_own():
    """The line model reads whether a text holds a digit once a tab (line_model._Below.has_digit), keyed by the whole
    text: "Region" over "Region 4", "Region 7" ... is a name over coded labels (digits_under_text 1, digits_share 0),
    and "Regional" beside them holds no digit. A reading kept by the text's first characters gave the header the
    labels' digit (the Accuracy review's damage E5 of 2026-12-18, which no test saw)."""
    rows = [["Region", "Sales"], ["Region 4", 10], ["Region 7", 20], ["Region 9", 30], ["Region 12", 40], ["Regional", 50]]
    grid = Grid(tab_from_json({"name": "S", "rows": rows}))
    features = line_features(line_facts(grid), grid)
    assert (features[1]["digits_under_text"], features[1]["digits_share"]) == (1, 0.0), features[1]
    assert features[2]["digits_share"] == 1.0 and features[6]["digits_share"] == 0.0


def test_a_block_total_at_the_edge_of_each_rule_is_weighed_after_the_reach():
    """_ties_one_way weighs no figure further from its column's running sum than a tie rule allows (line_facts._REACH):
    the reach must keep every tie, at each rule's edge. Small shares within half a cent of their sum tie by the cent
    (0.046 under 0.05, past five percent of it); a total over withheld cells four percent short of the figures shown
    ties as one (short_by_withheld, past DECIMAL_SHARE). Contrastive: 0.06 is past the cent, and the foot is a line."""
    def shares(total):
        return [["Item", "Share A", "Share B"], ["a", 0.01, 0.01], ["b", 0.011, 0.012], ["c", 0.012, 0.011], ["d", 0.013, 0.013],
                ["Sum", total, total]]
    table = _tab(shares(0.05)).tables[0]
    assert [(line.row, line.role) for line in table.printed] == [(6, TOTAL)], [(line.row, line.role) for line in table.printed]
    table = _tab(shares(0.06)).tables[0]
    assert not table.printed and 6 in [line.row for line in table.lines]
    rows = [["Origin country", "Purchases", "Price"], ["Australia", 6712, 36.88], ["Austria", "W", "W"], ["Canada", 6908, 35.09],
            ["Kazakhstan", 16557, 34.16], ["Namibia", 3214, 36.01], ["Niger", 1773, 39.08]]
    shown = sum(row[1] for row in rows[1:] if isinstance(row[1], int))
    table = _tab([*rows, ["Total Foreign", round(shown * 1.04), 35.2]]).tables[0]
    assert [line.label for line in table.printed] == ["Total Foreign"], [line.label for line in table.printed]


def test_a_leader_is_found_over_a_texts_tail_as_over_the_whole_text():
    """grid._leader_at searches only a text's tail, the spaces and leader marks it ends in and the character before
    them, for the leader a printed table's labels end in ("California.........."): the whole text's search, which tried
    every character of a long review, finds the same leader in every text, or none. Every text of up to five
    characters drawn from a letter, the marks and four kinds of space, and labels as sheets write them."""
    import itertools
    from engine.sheet.grid import _LEADER, _without_leader
    alphabet = ["a", " ", ".", "…", "‥", "·", " ", "\t"]
    texts = ["California..........", "Total . . . . .", "Net sales ……", "Region··· ", "and so on...", "....", "a....b",
             "Revenue　. . . .", "…‥", "x … . ·", "Price $.....", "Q4 .... ...."]
    texts += ["".join(chars) for size in range(1, 6) for chars in itertools.product(alphabet, repeat=size)]
    for text in texts:
        text = text.rstrip()
        assert _without_leader(text) == _LEADER.sub("", text), repr(text)


def test_a_long_tables_total_over_the_lines_of_its_other_keys_is_printed():
    """A state portal's long table prints each year, region and sex's "Total" age group beside the age groups it adds
    up (regress/sets/fresh_dev, the opioid deaths of 2026-11-30: "the average deaths per age group" and "the top two age
    brackets" took the Total among them). Its figure is the sum of the lines agreeing with it on every other key, so it
    is a printed subtotal by arithmetic, whatever its word, and never a line to add, count or rank."""
    def rows_of(total_of):
        rows = [["Year", "Region", "Sex", "Age Group", "Deaths"]]
        for year in (2001, 2002, 2003):
            for region in ("NYC", "Rest"):
                for sex in ("F", "M"):
                    ages = {"0-24": year % 7 + 2, "25-44": year % 5 + 11, "45-64": year % 3 + 23, "65+": 4 + len(region)}
                    for age, n in ages.items():
                        rows.append([year, region, sex, age, n])
                    rows.append([year, region, sex, "Total", total_of(year, region, sex, ages)])
        return rows
    table = _tab(rows_of(lambda year, region, sex, ages: sum(ages.values()))).tables[0]
    assert len(table.printed) == 12 and all(line.role == SUBTOTAL and names.S_KEY_TIE in line.signals for line in table.printed)
    assert all(line.cells[3].value != "Total" for line in table.lines) and len(table.lines) == 48
    # contrastive: the Total adds its age groups in only some of the groups (a published rate in the others): it names
    # no total, and every line stays a record
    table = _tab(rows_of(lambda year, region, sex, ages: sum(ages.values()) if year == 2001 and sex == "F" else 9)).tables[0]
    assert not table.printed and len(table.lines) == 60
    # negative: the "Total" line holds a rate over all ages, no sum of the lines beside it
    table = _tab(rows_of(lambda year, region, sex, ages: round(sum(ages.values()) / len(ages), 1))).tables[0]
    assert not table.printed and len(table.lines) == 60
    # one word marks every total ("Total"): it names no lines
    table = _tab(rows_of(lambda year, region, sex, ages: sum(ages.values()))).tables[0]
    assert not any(line.summed or line.section for line in table.lines)


def test_a_value_read_as_standing_for_its_columns_others_is_printed_where_no_sum_shows_it():
    """A health portal's long table of rates gives each county and year's "Total" beside the age groups, and a birth
    rate no age group breaks down under the same "Total" (regress/sets/fresh_dev, the fertility rates of 2026-12-16:
    "the average fertility rate across age groups" and "the number of age groups at 20 or higher" took the Total among
    them). No sum shows it: a rate's total is no sum of its groups. The workbook's loading reads which of the column's
    values stand for several of the others (engine/program/closed.py group_records) and the compiler sets their lines
    apart beside the lines they stand for, never to add, count or rank with them."""
    rows = [["Year", "County", "Measure", "Age Range", "Rate"]]
    for year in (2021, 2022, 2023):
        for county in ("Albany", "Bronx", "Erie", "State"):
            rates = {"15-19": 9.5 + year % 3, "20-29": 61.2 + len(county), "30-39": 80.1 + year % 5, "40+": 12.4}
            for age, rate in rates.items():
                rows.append([year, county, "Fertility Rate", age, rate])
            rows.append([year, county, "Fertility Rate", "Total", 48.3 + len(county)])
            rows.append([year, county, "Birth Rate", "Total", 10.9 + year % 4])
    payload = tab_from_json({"name": "Sheet1", "rows": rows})
    plain = compile_tab(payload).tables[0]
    assert not plain.printed and len(plain.lines) == 72, "no sum shows a rate's total: every line is a record"
    assert key_values(plain) == {2: ["Albany", "Bronx", "Erie", "State"], 4: ["15-19", "20-29", "30-39", "40+", "Total"]}, key_values(plain)
    table = compile_tab(payload, None, {4: {"Total"}}).tables[0]
    assert len(table.printed) == 12 and all(line.role == SUBTOTAL and names.S_KEY_STATED in line.signals and names.S_KEY_TIE not in line.signals
                                            and line.cells[2].value == "Fertility Rate" for line in table.printed)
    assert len(table.lines) == 60 and sum(line.cells[3].value == "Total" for line in table.lines) == 12, "a birth rate's Total stands for no line beside it: a record"
    assert not any(line.section for line in table.lines), "a stated value names no line"
    # two columns' values: the state's lines stand for the counties' too, the birth rate's among them
    table = compile_tab(payload, None, {4: {"Total"}, 2: {"State"}}).tables[0]
    assert len(table.printed) == 12 + 18 - 3 and len(table.lines) == 45, "the state's six lines a year, its fertility Total taken once"
    assert not any(line.cells[1].value == "State" for line in table.lines)
    # same profile, contrastive: a value the reading names that holds most of the lines names no total; a value of
    # another column, or one the column does not hold, sets nothing apart
    most = [["Year", "Kind", "Rate"]] + [[year, kind, 1.5 + year % 7] for year in range(2001, 2013) for kind in ("All", "All", "All", "Other")]
    assert not compile_tab(tab_from_json({"name": "Sheet1", "rows": most}), None, {2: {"All"}}).tables[0].printed
    assert not compile_tab(payload, None, {3: {"Total"}, 4: {"Totals"}}).tables[0].printed
    # every line of a group holding a stated value: none stands for records beside it, and all stay records
    alone = [["Year", "Area", "Rate"]] + [[year, area, 3.5 + year % 7 + len(area)] for year in range(2001, 2007) for area in ("North region", "South region", "State")]
    assert not compile_tab(tab_from_json({"name": "Sheet1", "rows": alone}), None, {2: {"North region", "South region", "State"}}).tables[0].printed
    # where the sums show the total, the arithmetic's own signal stands and its lines are taken once
    sums = [["Year", "Region", "Sex", "Age Group", "Deaths"]]
    for year in (2001, 2002, 2003):
        for region in ("NYC", "Rest"):
            for sex in ("F", "M"):
                ages = {"0-24": year % 7 + 2, "25-44": year % 5 + 11, "45-64": year % 3 + 23, "65+": 4 + len(region)}
                sums += [[year, region, sex, age, n] for age, n in ages.items()] + [[year, region, sex, "Total", sum(ages.values())]]
    table = compile_tab(tab_from_json({"name": "Sheet1", "rows": sums}), None, {4: {"Total"}}).tables[0]
    assert len(table.printed) == 12 and len(table.lines) == 48
    assert all(names.S_KEY_TIE in line.signals and names.S_KEY_STATED not in line.signals for line in table.printed)
    # the workbook compiles the tab its groups name with them, and takes every other tab from the model before
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Rates", "rows": rows}, {"name": "Other", "rows": most}]})
    before = compile_workbook(book)
    after = compile_workbook(book, None, before, {"Rates": {4: {"Total"}}})
    assert after.tabs[1] is before.tabs[1] and len(after.tabs[0].tables[0].printed) == 12 and not before.tabs[0].tables[0].printed


def test_a_tab_compiled_again_for_its_groups_reads_its_lines_once():
    """The workbook's loading compiles a tab again when its groups are read (engine/program/answer.py prepare), and the
    second compile read every line again: EPA's 324,392 cells compiled in 12.6 s, and in 25.4 with a stated line
    (regress/sets/fresh_dev FD-0406, 2026-12-17), most of it the lines' roles (line_roles.read_roles), which read no
    group. A tab's roles read by the first compile are kept and taken as read by the second, and its model is the one
    a compile from nothing makes. Contrastive: a tab holding text the loading types as a date is another grid, and is
    read afresh; a tab compiled without the kept roles reads them itself."""
    from engine.sheet import compiler
    rows = [["Year", "County", "Measure", "Age Range", "Rate"]]
    for year in (2021, 2022, 2023):
        for county in ("Albany", "Bronx", "Erie", "State"):
            for age, rate in {"15-19": 9.5 + year % 3, "20-29": 61.2 + len(county), "30-39": 80.1 + year % 5, "40+": 12.4}.items():
                rows.append([year, county, "Fertility Rate", age, rate])
            rows.append([year, county, "Fertility Rate", "Total", 48.3 + len(county)])
    dated = [["Period", "Total"], [1992.0], ["January", 1.0], ["February", 2.0], ["March", 3.0]]
    other = [["Year", "Kind", "Rate"]] + [[year, kind, 1.5 + year % 7] for year in range(2001, 2013) for kind in ("All", "All", "All", "Other")]
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Rates", "rows": rows}, {"name": "Dated", "rows": dated}, {"name": "Other", "rows": other}]})
    typed = {"January": "--01", "February": "--02", "March": "--03"}
    groups = {"Rates": {4: {"Total"}}}
    reads: list[str] = []
    read_roles = compiler.read_roles

    def counted(grid):
        reads.append(grid.tab.name)
        return read_roles(grid)

    def shape(tab):
        return ([(line.row, line.role, line.signals, line.section) for line in tab.lines],
                [([(line.row, line.role, line.signals, line.section) for line in table.lines], [(line.row, line.role, line.signals) for line in table.printed],
                  [(column.name, column.role, column.kind) for column in table.columns]) for table in tab.tables])
    compiler.read_roles = counted
    try:
        roles: dict[int, dict] = {}
        before = compile_workbook(book, roles=roles)
        assert reads == ["Rates", "Dated", "Other"] and sorted(roles) == [0, 1, 2]
        kept = {at: dict(held) for at, held in roles.items()}
        after = compile_workbook(book, typed, before, groups, roles=roles)
        assert reads == ["Rates", "Dated", "Other", "Dated"], "the stated tab takes its roles as read; the typed tab is read afresh"
        assert roles == kept, "the second compile leaves the kept reading as read"
        assert after.tabs[2] is before.tabs[2] and len(after.tabs[0].tables[0].printed) == 12
        del reads[:]
        assert shape(after.tabs[0]) == shape(compile_tab(book.tabs[0], typed, groups["Rates"])) and reads == ["Rates"]
        assert shape(after.tabs[1]) == shape(compile_tab(book.tabs[1], typed))
        assert shape(before.tabs[0]) == shape(compile_tab(book.tabs[0])), "kept roles leave the first compile as it was"
        del reads[:]
        compile_workbook(book, typed, before, groups)
        assert reads == ["Rates", "Dated"], "without the kept roles each tab compiled again reads its lines"
        # the regions set a line's role in place (a data line joined to a repeated header: read a header, set a
        # record): the kept reading is copied before they do, so a compile again takes it as read, not as the last
        # compile left it
        head = ["Company", "Plant", "Total MW", "Unit", "City"]
        plants = tab_from_json({"name": "Plants", "rows": [head] + [[f"Co{i}", f"P{i}", 100 + i, i, f"C{i}"] for i in range(1, 8)]
                                + [head, ["Tva", "Haywood", 680, 1, "Brown"]] + [[f"Co{i}", f"P{i}", 200 + i, i, f"C{i}"] for i in range(8, 12)]})
        held_heads, line_roles.header_lines = line_roles.header_lines, lambda grid, facts, printed: {r: [] for r in (1, 9, 10)}
        try:
            kept_plants: dict = {}
            first = compile_tab(plants, roles=kept_plants)
        finally:
            line_roles.header_lines = held_heads
        assert kept_plants[10][0] == names.HEADER and first.lines[9].role == names.RECORD, "read a header, set a record by the regions"
        read = dict(kept_plants)
        assert shape(compile_tab(plants, roles=kept_plants)) == shape(first) and kept_plants == read, "the kept reading stays as read"
    finally:
        compiler.read_roles = read_roles


def test_a_long_tables_totals_name_the_lines_they_add():
    """A state's long table gives each year's county line beside the towns it adds up, the towns' own names saying
    nothing of their county (regress/sets/fresh_dev, the building permits of 2026-11-30: "the towns of Arapahoe County
    in 2010" read the county's line itself). Each county's name marks totals, so each names its towns: their section,
    as a subtotal's label names its block. The town's few permits tell no line apart, so they are a figure, not a key
    splitting a county from its towns."""
    counties = {1: ("ADAMS COUNTY", {"Arvada": (3, 2857), "Aurora": (12, 39978), "Unincorp. Area": (9, 8855)}),
                3: ("ALAMOSA COUNTY", {"Alamosa": (4, 8796), "Hooper": (0, 103), "Unincorp. Area": (3, 6575)}),
                5: ("ARAPAHOE COUNTY", {"Centennial": (3, 10055), "Foxfield": (1, 689), "Unincorp. Area": (2, 8491)}),
                7: ("BACA COUNTY", {"Campo": (0, 109), "Vilas": (0, 114), "Unincorp. Area": (1, 1388)})}

    def rows_of(county_of):
        rows = [["County Code", "Area", "Year", "Permits", "Population"]]
        for year in (2010, 2011, 2012):
            lines = []
            for code, (county, towns) in counties.items():
                for town, (permits, people) in towns.items():
                    rows.append([code, town, year, permits + year % 3, people + year - 2010])
                    lines.append(rows[-1])
            for code, (county, towns) in counties.items():
                members = [line for line in lines if line[0] == code]
                rows.append([code, county, year, *county_of(sum(line[3] for line in members), sum(line[4] for line in members))])
        return rows
    table = _tab(rows_of(lambda permits, people: (permits, people))).tables[0]
    assert len(table.printed) == 12 and all(line.role == SUBTOTAL for line in table.printed)
    assert len(table.lines) == 36 and all(line.summed for line in table.lines)
    by_town = {(line.cells[1].value, line.cells[0].value, line.cells[2].value): line.section for line in table.lines}
    assert by_town[("Aurora", 1, 2011)] == ("ADAMS COUNTY",) and by_town[("Unincorp. Area", 5, 2012)] == ("ARAPAHOE COUNTY",)
    # contrastive: the county lines are estimates of their own, no sums: they are records, and name nothing
    table = _tab(rows_of(lambda permits, people: (permits + 7, people * 2 + 1))).tables[0]
    assert not table.printed and len(table.lines) == 48 and not any(line.section for line in table.lines)


def test_published_whole_numbers_tie_within_their_rounding():
    """A published total of rounded whole numbers misses the sum of its lines by their rounding (here by 2 in five
    million). Small counts tie only exactly, and so do figures with fractions."""
    rows = [["Area", "Dollars"], ["a", 1234567], ["b", 2345678], ["c", 1456789], ["d", 345679], ["All", 5382715]]
    table = _tab(rows).tables[0]
    assert sum(line.cells[1].value for line in table.lines) == 5382713
    assert [line.row for line in table.printed] == [6] and [line.row for line in table.lines] == [2, 3, 4, 5]
    rows = [["Area", "Count"], ["a", 3], ["b", 4], ["c", 5], ["d", 6], ["e", 19]]
    table = _tab(rows).tables[0]
    assert not table.printed and len(table.lines) == 5, "18 is the sum; 19 is one more line"
    rows = [["Area", "Rate"], ["a", 1234567.5], ["b", 2345678.25], ["c", 1456789.0], ["d", 345679.0], ["e", 5382715.0]]
    table = _tab(rows).tables[0]
    assert not table.printed and len(table.lines) == 5, "fractions were not rounded to whole numbers: a miss of 1.25 is no tie"


def test_published_decimals_tie_within_their_rounding():
    """A survey publishes its figures rounded to hundredths: a region's homes are the sum of its two divisions' to the
    hundredth on most columns and a hundredth off on the others (regress/sets/fresh_dev, the EIA housing table of
    2026-11-30: 3.15 beside 0.99 and 2.15, 5.1 beside 1.1 and 3.99). Each published cell moves the sum by half a unit
    of its last place, so the region is the subtotal of its divisions; a figure further off than its rounding is not."""
    def rows_of(northeast):
        return [["Area", "All", "Detached", "Attached", "Small", "Large", "Mobile"],
                ["Northeast", *northeast],
                ["New England", 5.88, 3.34, 0.3, 0.99, 1.1, 0.14],
                ["Middle Atlantic", 16.04, 7.89, 1.65, 2.15, 3.99, 0.36],
                ["Midwest", 27.04, 18.58, 1.33, 1.95, 4.2, 0.97],
                ["East North Central", 18.55, 12.59, 0.91, 1.49, 2.94, 0.63],
                ["West North Central", 8.5, 5.99, 0.43, 0.47, 1.26, 0.35]]
    table = _tab(rows_of([21.92, 11.23, 1.95, 3.15, 5.1, 0.5])).tables[0]
    assert {line.cells[0].value for line in table.printed} == {"Northeast", "Midwest"}
    assert [line.section for line in table.lines][:2] == [("Northeast",), ("Northeast",)]
    # contrastive: two figures five hundredths off, more than two cells' rounding can move a sum
    table = _tab(rows_of([21.92, 11.23, 1.95, 3.19, 5.14, 0.5])).tables[0]
    assert "Northeast" not in {line.cells[0].value for line in table.printed}


def test_a_lone_label_over_a_breakdown_of_the_whole_heads_it():
    """A survey's table of characteristics breaks one whole down again and again, each time under a label alone on its
    line, with no style and no gap (regress/sets/fresh_dev, the EIA housing table of 2026-11-30: "Year of construction",
    "Major outside wall construction"; "how many wall materials", "the top two wall materials" read every line of
    the table). The lines under each label add up to the whole, a printed line: the label heads them. A lone name in a
    list of figures (a state with none) adds up to nothing and stays a record."""
    rows = [["Characteristic", "All", "Detached", "Attached"],
            ["All homes", 123.53, 77.07, 7.45],
            ["Year of construction", None, None, None],
            ["Before 1980", 63.84, 42.17, 3.41], ["1980 to 1999", 33.46, 19.32, 2.6], ["2000 or later", 26.25, 15.56, 1.43],
            ["Major outside wall construction", None, None, None],
            ["Siding", 45.44, 31.14, 2.45], ["Brick", 33.37, 17.52, 2.51], ["Wood", 18.8, 12.63, 1.1], ["Other", 25.9, 15.78, 1.39]]
    table = _tab(rows).tables[0]
    sections = {line.cells[0].value: line.section for line in table.lines}
    assert sections["1980 to 1999"] == ("Year of construction",) and sections["Brick"] == ("Major outside wall construction",)
    assert [line.cells[0].value for line in table.printed] == ["All homes"]
    # negative: a state without figures among states is no label over a breakdown
    rows = [["State", "Homes", "Owned"], ["Alabama", 2.2, 1.5], ["Alaska", None, None], ["Arizona", 2.9, 1.9],
            ["Arkansas", 1.3, 0.9], ["California", 14.0, 7.7], ["Colorado", 2.4, 1.6]]
    table = _tab(rows).tables[0]
    assert not any(line.section for line in table.lines) and len(table.lines) == 6


def test_a_total_under_a_header_of_years_is_printed():
    """A state agency's emissions by state and year (regress/sets/fresh_dev, 2026-11-30): a header of the years 1970 to
    2022 as numbers, fifty-one lines, "Total of states" at the foot beside the changes in percent. The header's years
    are an axis, never added into a total: read with them, no total under them tied. The published total misses the
    exact sum of its lines in the early years and its rates of change are no sums; on nine tenths of its figures it
    is the largest of its column and within its near share of the column's sum, a printed total."""
    years = list(range(2013, 2023))
    states = [[f"s{at}", *(10 + at + 3 * k for k in range(len(years)))] for at in range(12)]
    sums = [sum(line[1 + k] for line in states) for k in range(len(years))]
    table = _tab([["State", *years], *states, ["Total", *sums]]).tables[0]
    assert [line.cells[0].value for line in table.printed] == ["Total"] and len(table.lines) == 12
    rated = [["State", *years, "Change"], *[[*line, 1.5 + at] for at, line in enumerate(states)],
             ["Total of states", *(round(total * 1.01) for total in sums), 2.5]]
    table = _tab(rated).tables[0]
    assert [line.cells[0].value for line in table.printed] == ["Total of states"] and len(table.lines) == 12
    # negative: the last line is a state like the others, no total of them
    table = _tab([["State", *years], *states, ["s99", *(30 + k for k in range(len(years)))]]).tables[0]
    assert not table.printed and len(table.lines) == 13


def test_a_header_of_codes_written_with_a_leading_zero_is_added_into_no_total():
    """Pennsylvania's enrollment by school year (fresh dev FD-0644, 2026-12-14): a header "K", "001" ... "012", "Total"
    over each year's Public, PNPE and Total lines. The grades written with a leading zero read as the numbers 1 to 12,
    so the first block's sums held the header and its Total line did not tie its two lines. A line whose numbers are
    all codes written with a leading zero is a header's axis, added into no sum; written without the zeros, the same
    header is the count 1 to 12 it reads as, and no year's Total is a total of the lines under the header."""
    def book(grades):
        rows = [["Year", "Sector", "K", *grades, "Total"]]
        for at, year in enumerate(("2020 - 2021", "2021 - 2022", "2022 - 2023")):
            public = [100 + at + g for g in range(13)]
            private = [10 + g for g in range(13)]
            rows += [[year, "Public", *public, sum(public)], ["", "PNPE", *private, sum(private)], ["", "Total", *(a + b for a, b in zip(public, private)), sum(public) + sum(private)]]
        return [line for table in _tab(rows).tables for line in table.printed]
    printed = book([f"{g:03d}" for g in range(1, 13)])
    assert [line.cells[1].value for line in printed] == ["Total"] * 3, [line.row for line in printed]
    # negative: the same grades written as numbers are figures every sum holds, and no year's Total ties under them
    assert not book(list(range(1, 13)))


def test_a_years_summary_line_adds_some_figures_and_averages_the_others():
    """The USDA's milk table (fresh dev FD-0431, 2026-12-14): each year a lone heading line ("2014"), four quarters, and
    an ANNUAL line that adds the quarters' milk per cow and production and averages their herd and feed value; its cow
    price is the year's own. Two of five figures are sums, under the half a total needs, so the annual line stood as
    a fifth quarter and "the average milk per cow across the 4 quarters of 2020" averaged it in. A line whose figures
    are half or more its block's sums and means, two of them sums, is the block's summary. A year whose quarters
    withhold figures ("NA") ties nothing, and the years under it are still read each under its own heading."""
    rows, at = [["", "Milk cows", "Milk per cow", "Production", "Feed value", "Cow price"]], 0
    for year in range(2010, 2016):
        rows.append([year])
        quarters = [[name, 9100 + 10 * k + year % 7, 5200 + 30 * k + year % 5, 48000 + 500 * k + year % 3, round(10.5 + 0.4 * k + (year % 4) / 10, 2), 1400 + 20 * k]
                    for k, name in enumerate(("JAN-MAR", "APR-JUN", "JUL-SEP", "OCT-DEC"))]
        if year == 2012:
            quarters[0][1] = quarters[0][2] = quarters[1][1] = quarters[1][2] = "NA"
        rows += quarters
        figures = [[q[c] for q in quarters if isinstance(q[c], (int, float))] for c in range(1, 6)]
        rows.append(["ANNUAL", round(sum(figures[0]) / len(figures[0])), sum(figures[1]), sum(figures[2]), round(sum(figures[3]) / 4, 2), 1500 + at])
        at += 1
    table = _tab(rows).tables[0]
    annual = {line.row for line in table.printed if line.cells[0].value == "ANNUAL"}
    years = [r + 1 for r, line in enumerate(rows) if line[:1] == ["ANNUAL"]]     # a line's row counts from 1
    assert annual == {r for r in years if r != years[2]}, (sorted(annual), years)
    assert not any(line.cells[0].value == "ANNUAL" and line.row != years[2] for line in table.lines)
    # negative: a fifth line that neither adds the quarters up nor averages them stays a record of its year
    rows = [line if line[:1] != ["ANNUAL"] else ["ANNUAL", line[1] + 400, line[2] + 900, line[3] - 7000, line[4] + 3, line[5]] for line in rows]
    assert not any(line.cells[0].value == "ANNUAL" for table in _tab(rows).tables for line in table.printed)


def test_a_total_whose_figures_copy_other_cells_ties_its_blocks():
    """The FHWA's travel by region and state (fresh dev FD-0426, 2026-12-14): states under each region's lone heading,
    a "Subtotal" of =SUM formulas under each region, and a "TOTALS" line at the foot whose stations are =SUM(D6:D68)
    and whose miles and change are =Q60, =R60, =S60, copies of cells in the tab's working area. Each copy was read as
    a figure its own formula computes, no block's total whatever it equals, so the line tied nothing and stood as a
    state: "which state in the west drove the most rural miles" ranked TOTALS first. A copy of one other cell shows the
    value it copies; read as written, the line ties every state and the subtotals' sums, and is printed. (The note under
    it leaves its one =SUM no block's close by itself.)"""
    rows, formulas, top = [["Region And State", "Stations", "Miles 2025", "Miles 2024", "Change"]], [], 2
    for region, states in (("Northeast", 4), ("South", 5), ("West", 4)):
        rows.append([region])
        first = len(rows) + 1
        for k in range(states):
            now, then = 900 + 37 * k + len(rows), 880 + 35 * k + len(rows)
            rows.append([f"{region} {k}", 10 + 3 * k, now, then, round((now - then) / then * 100, 1)])
        last = len(rows)
        now, then = sum(line[2] for line in rows[first - 1:last]), sum(line[3] for line in rows[first - 1:last])
        rows.append(["Subtotal", None, now, then, (now - then) / then * 100])
        at = len(rows) - 1
        formulas += [[at, 2, f"=SUM(C{first}:C{last})"], [at, 3, f"=SUM(D{first}:D{last})"], [at, 4, f"=((C{at + 1}-D{at + 1})/D{at + 1})*100"]]
    states = [line for line in rows[1:] if len(line) == 5 and line[0] != "Subtotal"]
    now, then = sum(line[2] for line in states), sum(line[3] for line in states)

    def foot(figures):
        at = len(rows)
        book = rows + [["TOTALS", sum(line[1] for line in states), *figures], ["Note: where no stations are shown, the state reported none."]]
        copies = [[at, 1, f"=SUM(B{top}:B{at})"], [at, 2, "=H60"], [at, 3, "=I60"], [at, 4, "=J60"]]
        return _tab(book, formulas=formulas + copies).tables[0]
    table = foot([now, then, round((now - then) / then * 100, 1)])
    assert [line.cells[0].value for line in table.printed].count("TOTALS") == 1, [(line.row, line.cells[0].value) for line in table.printed]
    assert not any(line.cells[0].value == "TOTALS" for line in table.lines)
    # negative: copies of cells that add nothing up leave the foot a line of its own
    table = foot([now // 3, then // 3, 0.4])
    assert not any(line.cells[0].value == "TOTALS" for line in table.printed)


def test_running_balance_is_not_a_total():
    rows = [["Day", "In", "Balance"], ["a", 1, 1], ["b", 2, 3], ["c", 3, 6], ["d", 4, 10]]
    formulas = [[r, 2, f"=SUM(C{r}:C{r})+B{r + 1}"] for r in ()] + [[2, 2, "=C2+B3"], [3, 2, "=C3+B4"], [4, 2, "=C4+B5"]]
    table = _tab(rows, formulas=formulas).tables[0]
    assert len(table.lines) == 4 and not table.printed


def test_bands_give_sections():
    rows = [["Item", "Amt"], ["East"], ["a", 1], ["b", 2], ["West"], ["c", 3], ["d", 4]]
    styles = [[1, 1, 1, 0, 0], [4, 1, 1, 0, 0]]
    table = _tab(rows, rowStyles=styles).tables[0]
    assert table.bands == ((2, "East"), (5, "West"))
    assert [line.section for line in table.lines] == [("East",), ("East",), ("West",), ("West",)]
    assert _roles(_tab(rows, rowStyles=styles))[2] == BAND


def test_sparse_label_column_fills_down_and_traces_to_its_source():
    rows = [["Region", "Item", "Amt"], ["East", "a", 1], ["", "b", 2], ["", "c", 3], ["West", "d", 4], ["", "e", 5], ["", "f", 6]]
    table = _tab(rows).tables[0]
    assert table.columns[0].role == SECTION_LABEL
    assert [line.cells[0].value for line in table.lines] == ["East", "East", "East", "West", "West", "West"]
    assert table.lines[2].cells[0].address == "A2" and table.lines[4].cells[0].address == "A5"


def test_stacked_tables_split():
    rows = [["Pipe", "Vol"], ["a", 1], ["b", 2], ["c", 3], [], ["Trader", "Desk", "Pnl"], ["x", "d1", 1], ["y", "d2", 2], ["z", "d3", 3]]
    model = _tab(rows)
    assert [t.header_rows for t in model.tables] == [(1,), (6,)]
    assert [c.name for c in model.tables[1].columns] == ["Trader", "Desk", "Pnl"]
    assert [line.row for line in model.tables[0].lines] == [2, 3, 4]


def test_repeated_header_continues_its_table():
    rows = [["Pipe", "Vol", "Price"], ["a", 1, 2], ["b", 3, 4], [], ["Pipe", "Vol", "Price"], ["c", 5, 6], ["d", 7, 8]]
    model = _tab(rows)
    assert len(model.tables) == 1
    assert [line.row for line in model.tables[0].lines] == [2, 3, 6, 7]
    assert model.tables[0].repeated_header_rows == (5,)


def test_side_by_side_blocks_split():
    rows = [["Pipe", "Vol", "", "Trader", "Pnl"], ["a", 1, "", "x", 5], ["b", 2, "", "y", 6], ["c", 3, "", "z", 7]]
    model = _tab(rows)
    assert [[c.name for c in t.columns] for t in model.tables] == [["Pipe", "Vol"], ["Trader", "Pnl"]]
    assert model.tables[1].columns[1].letter == "E"
    assert model.tables[1].lines[0].cells[1].address == "E2"


def test_spacer_columns_do_not_split_one_table():
    rows = [["Pipe", "", "Jan", "Feb", "", "Mar"], ["a", "", 4, 2, "", 3], ["b", "", 4, 9, "", 6], ["c", "", 7, 3, "", 9]]
    model = _tab(rows)
    assert len(model.tables) == 1 and [c.name for c in model.tables[0].columns] == ["Pipe", "Jan", "Feb", "Mar"]


def test_repeated_blocks_merge_into_one_family():
    rows = [["Pipe", "Vol", "", "Pipe", "Vol"], ["a", 1, "", "x", 5], ["b", 2, "", "y", 6], ["c", 3, "", "z", 7]]
    book = compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": "S", "rows": rows}]}))
    assert len(book.tabs[0].tables) == 2
    family = book.families[0]
    assert family.basis == "repeated_blocks" and len(family.table.lines) == 6
    assert family.table.lines[3].cells[1].address == "D2"


def test_months_across_are_an_axis():
    rows = [["Pipe", "2019-01", "2019-02", "2019-03", "2019-04", "Total"], ["a", 1, 2, 3, 4, 10], ["b", 5, 6, 7, 8, 26], ["c", 1, 1, 1, 1, 4]]
    formulas = [[1, 5, "=SUM(B2:E2)"], [2, 5, "=SUM(B3:E3)"], [3, 5, "=SUM(B4:E4)"]]
    table = _tab(rows, formulas=formulas).tables[0]
    assert [(a.kind, a.positions) for a in table.axes] == [(AXIS_PERIOD, (1, 2, 3, 4))]
    assert table.columns[1].role == PEER and table.columns[5].role == ROW_TOTAL and table.columns[0].role in (KEY, LABEL)


def test_sequence_and_group_axes():
    rows = [["Unit", 1, 2, 3, 4], ["a", 9, 8, 7, 6], ["b", 5, 4, 3, 2], ["c", 6, 2, 3, 4]]
    table = _tab(rows).tables[0]
    assert table.header_rows == (1,) and [a.kind for a in table.axes] == [AXIS_SEQUENCE]
    rows = [["", "Actual", "", ""], ["Pipe", "Gas", "Oil", "Power"], ["a", 2, 1, 3], ["b", 4, 9, 6], ["c", 7, 3, 9]]
    table = _tab(rows, merges=[{"s": {"r": 0, "c": 1}, "e": {"r": 0, "c": 3}}]).tables[0]
    assert [(a.kind, a.name) for a in table.axes] == [(AXIS_GROUP, "Actual")]


def test_stray_cells_are_set_apart_by_kind():
    rows = [["Pipe", "Vol"], ["a", 1], ["b", "#REF!"], ["c", "On Peak"], ["d", "n/a"], ["e", 5], ["f", "Vol"], ["g", "total due"], ["h", "300,000 (MAQ)"], ["i", 9], ["j", 10], ["k", 11], ["l", 12], ["m", 13], ["n", 14]]
    table = _tab(rows).tables[0]
    assert table.columns[1].kind == V_NUMBER and table.columns[0].kind == V_TEXT
    kinds = {s.address: s.kind for s in table.strays}
    assert kinds == {"B3": STRAY_ERROR, "B4": STRAY_LABEL, "B5": STRAY_LABEL, "B7": STRAY_REPEATED_HEADER, "B8": STRAY_LABEL, "B9": STRAY_NUMBER_WITH_WORD}     # "n/a" and "total due" are words
    assert table.lines[1].cells[1].stray == STRAY_ERROR and table.lines[1].cells[1].raw == "#REF!"
    assert sum(line.cells[1].value for line in table.lines if line.cells[1].stray is None) == 1 + 5 + 9 + 10 + 11 + 12 + 13 + 14


def test_a_number_with_a_bracketed_aside_reads_as_its_number():
    """Typeset tables print a figure with another reading of it in brackets: caps and goals "41(11)", a temperature
    and its Fahrenheit "38 (100)", a height in metres and in feet "1.90 m (6 ft 3 in)", a negative with the minus sign
    itself (U+2212). Each reads as its first number, showing what the sheet wrote; before, they were text: "who had
    more points?" found no number column, and the months table's text lines grew into its header."""
    from engine.program.semantics import cell_text
    minus = "−"
    rows = [["Player", "-1967", "Total"], ["Shigeo", "41(11)", "45(11)"], ["Mitsuo", "37(2)", "40(2)"], ["Takaji", "4(0)", "48(1)"]]
    table = _tab(rows).tables[0]
    assert [column.kind for column in table.columns] == [V_TEXT, V_NUMBER, V_NUMBER]
    assert [line.cells[2].value for line in table.lines] == [45.0, 40.0, 48.0] and cell_text(table.lines[0].cells[2]) == "45(11)"
    months = [["Month", "Jan", "Feb", "Mar", "Apr"], ["Record high C (F)", "38 (100)", "40 (104)", "43 (109)", "48 (118)"],
              ["Record low C (F)", minus + "7 (19)", minus + "7 (19)", minus + "1 (30)", "5 (41)"], ["Sunshine hours", "193", "137", "155", "167"]]
    model = _tab(months)
    assert len(model.tables) == 1
    table = model.tables[0]
    assert table.header_rows == (1,) and [line.row for line in table.lines] == [2, 3, 4], (table.header_rows, [line.row for line in table.lines])
    assert [table.lines[1].cells[p].value for p in range(1, 5)] == [-7.0, -7.0, -1.0, 5.0]
    heights = [["Name", "Height"], ["Fabiana", "1.93 m (6 ft 4 in)"], ["Thaisa", "1.96 m (6 ft 5 in)"], ["Sheilla", "1.85 m (6 ft 1 in)"]]
    table = _tab(heights).tables[0]
    assert (table.columns[1].kind, table.columns[1].unit) == (V_NUMBER, "m") and [line.cells[1].value for line in table.lines] == [1.93, 1.96, 1.85]
    # contrastive: a bracket holding words is no aside, and an accounting negative still reads negative
    rows = [["Team", "Best"], ["a", "4 (last: 1958)"], ["b", "2 (first: 1950)"], ["c", "1 (last: 1949)"], ["d", "(1,234)"]]
    table = _tab(rows).tables[0]
    assert table.columns[1].kind != V_NUMBER and table.lines[3].cells[1].value == -1234.0
    # negative: a plain text column stays text
    rows = [["Code", "Name"], ["a", "Region (North)"], ["b", "Region (South)"], ["c", "Region (East)"]]
    assert _tab(rows).tables[0].columns[1].kind == V_TEXT


def test_a_column_of_one_unit_reads_as_numbers():
    """"1,370 tons", "20 knots" (WikiTableQuestions: "which name has the largest displacement?" could not rank a text
    column): a column whose cells nearly all state a number with one unit reads as numbers of it, each cell showing what
    the sheet wrote. Different words after numbers (addresses) or several units stay text."""
    from engine.program.catalog import Catalog
    from engine.program.semantics import cell_text
    rows = [["Name", "Displacement", "Address", "Result"], ["River", "1,370 tons", "10 Main St", "3 wins"], ["Kaibokan", "870 tons", "22 Oak Ave", "2 losses"],
            ["FMR", "1,200 tons", "5 Pine Rd", "4 draws"], ["Flower", "1,040 tons", "7 Elm Ct", "1 win"]]
    model = _tab(rows)
    table = model.tables[0]
    shipped, address, result = table.columns[1], table.columns[2], table.columns[3]
    assert (shipped.kind, shipped.unit) == (V_NUMBER, "tons"), (shipped.kind, shipped.unit)     # the unit as written: no language's plural is cut
    assert address.kind == V_TEXT and result.kind == V_TEXT
    assert [line.cells[1].value for line in table.lines] == [1370.0, 870.0, 1200.0, 1040.0]
    assert [cell_text(line.cells[1]) for line in table.lines] == ["1,370 tons", "870 tons", "1,200 tons", "1,040 tons"]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "ships", "tabs": [{"name": "Sheet1", "rows": rows}]})))
    assert catalog.tables[0].numbers[1] == [1370.0, 870.0, 1200.0, 1040.0] and catalog.tables[0].texts[1][0] == "1,370 tons"
    from engine.program.index import index_of        # its texts are still values a question names ("the 870 tons one")
    index = index_of(catalog.tables[0])
    assert index.quantity_columns == {1} and (1, "870 tons") in index.value_words["870"]
    # A word after a number is its unit as written, in any language: "$48 million" reads as 48 of "million" (which words
    # are scales is a learned reader's to read, not a list's).
    # Fewer than 4 in 5 cells with the unit: the column stays text, the stated numbers its strays as before.
    mixed = _tab([["Name", "Speed"], ["a", "20 knots"], ["b", "fast"], ["c", "21 knots"], ["d", "slow"], ["e", "19 knots"]]).tables[0]
    assert mixed.columns[1].kind == V_TEXT


def test_hidden_lines_and_columns_are_kept_and_flagged():
    model = _tab(CLEAN, columnFormats=CLEAN_FORMATS, hiddenRows=[[2, 2]], hiddenColumns=[[1, 1]])
    table = model.tables[0]
    assert [line.row for line in table.lines] == [2, 3, 4, 5]
    assert [line.hidden for line in table.lines] == [False, True, False, False]
    assert table.columns[1].hidden and not table.columns[0].hidden
    assert model.lines[2].hidden and model.hidden_columns == (2,)


def test_label_value_notes():
    rows = [["Report: Daily"], ["Book:", "West"], ["As of", 36892], [], ["Pipe", "Vol"], ["a", 1], ["b", 2], ["c", 3], [], ["Prepared by: Ann"]]
    model = _tab(rows, columnFormats=[{"f": "General"}, {"f": "General", "x": [[2, "mm/dd/yy"]]}])
    notes = {n.label: n for n in model.notes}
    assert notes["Report"].value.value == "Daily" and notes["Report"].address == "A1"
    assert notes["Book"].value.value == "West"
    assert notes["As of"].value.value == "2001-01-01"
    assert notes["Prepared by"].value.value == "Ann"
    assert _roles(model)[10] == NOTE and model.tables[0].header_rows == (5,)


def test_tab_family_merges_with_the_tab_name_as_a_column():
    def month(name, base):
        return {"name": name, "rows": [["Pipe", "Vol"], ["a", base], ["b", base + 1], ["c", base + 2]]}

    book = compile_workbook(workbook_from_json({"name": "w", "tabs": [month("2019-01", 1), month("2019-02", 5), {"name": "Other", "rows": [["X", "Y", "Z"], ["p", "q", 1], ["r", "s", 2]]}]}))
    assert len(book.families) == 1
    family = book.families[0]
    assert family.members == (("2019-01", 0), ("2019-02", 0))
    table = family.table
    assert table.columns[0].role == TAB_NAME and [c.name for c in table.columns] == ["", "Pipe", "Vol"]
    assert len(table.lines) == 6
    last = table.lines[5]
    assert last.tab == "2019-02" and last.cells[0].value == "2019-02" and last.cells[0].period.start == "2019-02-01"
    assert last.cells[2].value == 7 and last.cells[2].address == "B4"


def test_direct_markers_name_the_header():
    rows = [["Title line", "x"], ["Sub", "y"], ["Pipe", "Vol"], ["a", 1], ["b", 2], ["c", 3]]
    by_filter = _tab(rows, autofilter={"s": {"r": 2, "c": 0}, "e": {"r": 5, "c": 1}})
    assert S_AUTOFILTER_TOP in by_filter.lines[2].signals and by_filter.lines[2].role == HEADER
    by_frozen = _tab(rows, frozenRows=3)
    assert S_FROZEN_LAST in by_frozen.lines[2].signals


def test_style_alone_never_moves_the_first_header():
    rows = [["Pipe", "Vol"], ["a", 1], ["b", 2], ["c", 3], ["d", 4], ["e", 5], ["f", 6], ["g", 7], ["h", 8], ["i", 9], ["j", 10], ["k", 11]]
    model = _tab(rows, rowStyles=[[4, 2, 2, 0, 0]])
    assert model.tables[0].header_rows == (1,)


def test_a_line_of_withheld_values_is_no_header():
    # A state whose every value is withheld ("Alaska", "(D)", "Suppressed", "(D)"), read as a header between Alabama's
    # figures and Arizona's, split its table in two: "the total establishments of all states" read the lower table and
    # left Alabama out, and Alaska's line named the columns.
    def kept(rows, heads, **more):
        grid = Grid(tab_from_json({"name": "Sheet1", "rows": rows, **more}))
        facts = line_facts(grid)
        return sorted(line_roles._withheld_records({r: list(s) for r, s in heads.items()}, grid, facts, line_roles._printed_signals(facts)))

    def states(alaska, connecticut="S"):
        return [["State", "Establishments", "Employees", "Payroll"], ["Alabama", 1204, 35120, 1902334], alaska,
                ["Arizona", 2310, 61045, 3450120], ["Arkansas", 877, 21000, 1120450], ["Connecticut", connecticut, 21330, 1705220]]

    # Compiled whole, the states are one table of five records, Alaska's values set apart from its numbers (before the
    # rule: header lines (1,) and (3,), Alabama a table of its own).
    whole = _tab(states(["Alaska", "(D)", "Suppressed", "(D)"]))
    assert [table.header_rows for table in whole.tables] == [(1,)], [table.header_rows for table in whole.tables]
    assert [line.row for line in whole.tables[0].lines] == [2, 3, 4, 5, 6]
    assert [column.kind for column in whole.tables[0].columns] == [V_TEXT, V_NUMBER, V_NUMBER, V_NUMBER]
    assert kept(states(["Alaska", "(D)", "Suppressed", "(D)"]), {1: [names.S_MODEL], 3: [names.S_MODEL]}) == [1]
    # A mark written once that stands in its column among figures on another line (Connecticut's "S"): no name either.
    assert kept(states(["Alaska", "S", "Suppressed", "NA"]), {1: [names.S_MODEL], 3: [names.S_MODEL]}) == [1]
    # Marks written once and nowhere else give no evidence they are no names: kept.
    assert kept(states(["Alaska", "(D)", "Suppressed", "NA"], 1500), {1: [names.S_MODEL], 3: [names.S_MODEL]}) == [1, 3]
    # A stacked table's header between records names its columns apart, by new names: kept.
    stacked = [["State", "Firms", "Workers"], ["Alabama", 1204, 35120], ["Alaska", 880, 4410], ["County", "Establishments", "Employees"],
               ["Autauga", 120, 3100], ["Baldwin", 340, 9800]]
    assert kept(stacked, {1: [names.S_MODEL], 4: [names.S_MODEL]}) == [1, 4]
    # A line holding a figure, the filter's own top line, or one with no record of figures above it: kept.
    assert kept(states(["Alaska 2", "(D)", "Suppressed", "(D)"]), {1: [names.S_MODEL], 3: [names.S_MODEL]}) == [1, 3]
    assert kept(states(["Alaska", "(D)", "Suppressed", "(D)"]), {1: [names.S_MODEL], 3: [names.S_AUTOFILTER_TOP]}) == [1, 3]
    assert kept(states(["Alaska", "(D)", "Suppressed", "(D)"])[1:], {2: [names.S_MODEL]}) == [2]


def test_a_first_record_shaped_like_the_next_is_no_second_header_line():
    # A list's first line, read as a second header line (the club, its founding year, its nickname), took a name into
    # every column and left the table one record short: every count on it read one less.
    def kept(rows, heads, **more):
        grid = Grid(tab_from_json({"name": "Sheet1", "rows": rows, **more}))
        facts = line_facts(grid)
        return sorted(line_roles._records_under_the_header({r: list(s) for r, s in heads.items()}, grid, facts, line_roles._printed_signals(facts)))

    clubs = [["Club", "Founded", "Nickname", "Ground"], ["Bundoora", 1974, "Bulls", "Yulong"], ["Eltham", 1909, "Panthers", "Central"], ["Lalor", 1955, "Bloods", "Lalor"], ["Macleod", 1946, "Kangaroos", "De Winton"]]
    assert kept(clubs, {1: [names.S_MODEL], 2: [names.S_JOINED_BELOW]}) == [1]
    assert kept(clubs, {1: [names.S_MODEL], 2: [names.S_MODEL], 3: [names.S_MODEL]}) == [1]     # from the bottom of the block up
    # A marker says nothing of its column: a dash over a place in the line below is no difference.
    places = [["Nation", "1986", "1989", "Years"], ["Argentina", "4th", "-", 10], ["Brazil", "3rd", "3rd", 11], ["Canada", "2nd", "1st", 7]]
    assert kept(places, {1: [names.S_MODEL], 2: [names.S_MODEL]}) == [1]
    # A two-level header's upper line spans the columns its lower line splits, repeating its name or merged: kept.
    split = [["", "Volume", "Volume", "Price", "Price"], ["Pipe", "In", "Out", "Bid", "Ask"], ["A", "x", "y", "z", "w"], ["B", "x", "y", "z", "w"]]
    assert kept(split, {1: [], 2: []}) == [1, 2]
    merged = [["", "Volume", "", "Price", ""], ["Pipe", "In", "Out", "Bid", "Ask"], ["A", "x", "y", "z", "w"], ["B", "x", "y", "z", "w"]]
    assert kept(merged, {1: [], 2: []}, merges=[{"s": {"r": 0, "c": 1}, "e": {"r": 0, "c": 2}}, {"s": {"r": 0, "c": 3}, "e": {"r": 0, "c": 4}}]) == [1, 2]
    # A units line, or years naming the columns of figures, holds what the records do not: kept.
    assert kept([["Revenue", "Cost"], ["$", "$"], [10.0, 20.0], [30.0, 40.0]], {1: [], 2: []}) == [1, 2]
    assert kept([["City", "Census", "Estimate"], ["", 2010, 2020], ["Boston", 617594, 650706], ["Lynn", 90329, 101253]], {1: [], 2: []}) == [1, 2]
    # Set apart by its author's marks, or the filter's own top line: kept.
    assert kept(clubs, {1: [], 2: []}, rowStyles=[[2, 4, 4, 0, 0]]) == [1, 2]
    assert kept(clubs, {1: [], 2: [names.S_AUTOFILTER_TOP]}) == [1, 2]
    # Compiled whole, the list keeps every record (WikiTableQuestions csv/204-csv/959.csv: the line model and the block's
    # growth read its first record as a second header line).
    listed = _tab([["Club", "Founded", "Nickname", "Location", "Home Ground", "Entered Competition", "Most recent Promotion"],
                   ["Bundoora Football Club", 1974, "Bulls", "Bundoora", "Yulong Reserve", 1981, 1982], ["Eltham Football Club", 1909, "Panthers", "Eltham", "Central Park", 1922, 2003],
                   ["Greensborough Football Club", 1905, "Boro", "Greensborough", "War Memorial Park", 1922, 2007], ["Heidelberg Football Club", 1876, "Tigers", "Heidelberg", "Warringal Park", 1923, 1983],
                   ["Lalor Football Club", 1955, "Bloods", "Lalor", "Lalor Reserve", 1968, 2011]]).tables[0]
    assert listed.header_rows == (1,) and len(listed.lines) == 5


def test_a_lone_year_after_a_gap_opens_a_section():
    # A table of rates by area with a line for each year: the first year was read as a second header line ("Year and
    # Area 1964") and every later year as a record, so no line knew its year.
    rows = [["Homeownership rates by area"], [], ["Year and Area", "First Quarter", "Second Quarter"], [], [1964.0], ["United States", 63.1, 63.3], ["Midwest", 69.1, 68.6],
            [], [1965.0], ["United States", 62.9, 62.9], ["Midwest", 68.1, 68.7], [], [1966.0], ["United States", 63.5, 63.2], ["Midwest", 68.9, 69.0]]
    table = _tab(rows).tables[0]
    assert table.header_rows == (3,) and [c.name for c in table.columns] == ["Year and Area", "First Quarter", "Second Quarter"]
    assert [line.section for line in table.lines] == [("1964",)] * 2 + [("1965",)] * 2 + [("1966",)] * 2
    # A year alone on a line among the years of its column, with no gap, is a record whose other cells are blank.
    series = _tab([["Year", "Deaths", "Rate"], [1905.0, 10.0, 1.5], [1906.0], [1907.0, 12.0, 1.25], [1908.0, 9.0, 1.0], [1909.0, 11.0, 1.75]]).tables[0]
    assert len(series.lines) == 5 and not any(line.section for line in series.lines)


def test_a_column_of_dates_written_in_digits_is_dates():
    # NOAA's monthly series (fresh dev, 2026-11-29): "Date" holds 189512, 189601, ...: the year, then the month, no mark.
    # Read as numbers, no condition kept a year's months, and "Date is above 12" was built for "the twelve months".
    rows = [["Date", "Value"]] + [[str(202300 + month), 50.0 + month] for month in range(1, 13)]
    table = _tab(rows).tables[0]
    assert table.columns[0].kind == names.V_PERIOD and table.columns[0].role == names.PERIOD
    first = table.lines[0].cells[0]
    assert (first.kind, first.value, first.period.start, first.period.end) == (names.V_PERIOD, "2023-01", "2023-01-01", "2023-01-31")
    days = _tab([["Day", "Count"]] + [[20240101.0 + day, float(day)] for day in range(10)]).tables[0]
    assert days.columns[0].kind == names.V_DATE and days.lines[9].cells[0].value == "2024-01-10"
    # Numbers that only look like it stay numbers: one that names no month (190007), too few of them, a fraction.
    for column in ([190000.0 + 7 * i for i in range(12)], [202301.0, 202302.0, 202303.0], [202301.5] + [202300.0 + m for m in range(1, 12)]):
        assert _tab([["Code", "Count"]] + [[value, 1.0] for value in column]).tables[0].columns[0].kind == V_NUMBER


def test_a_month_under_its_headings_year_is_that_years_month():
    # EIA's and the Census Bureau's monthly tables (fresh dev, 2026-11-29): a year heads the months under it ("Year 2024"
    # over "January" ...), a heading the flat CSV a client sends keeps as a line of its own, so no condition kept "the
    # months of 2024" or "April through June of 2024", and "Period is 2024" took the annual line. The month a cell names
    # is the workbook loading's reading ("--MM"); the year is its heading's.
    rows = [["Period", "Coal", "Gas"], ["Annual Totals"], [2023.0, 100.0, 200.0], [2024.0, 110.0, 210.0], ["Year 2023"], ["January", 10.0, 20.0],
            ["February", 11.0, 21.0], ["March", 12.0, 22.0], ["Year 2024"], ["Jan. - Feb.", 27.0, 47.0], ["January", 13.0, 23.0], ["February", 14.0, 24.0]]
    typed = {"January": "--01", "February": "--02", "March": "--03"}
    table = compile_tab(tab_from_json({"name": "Sheet1", "rows": rows}), typed).tables[0]
    column = next(c for c in table.columns if c.name == "Period #§")
    assert column.kind == names.V_PERIOD and column.role == names.PERIOD and column.col == -1
    held = {line.row: line.cells[column.position] for line in table.lines if column.position in line.cells}
    assert {row: cell.period.start[:7] for row, cell in held.items()} == {6: "2023-01", 7: "2023-02", 8: "2023-03", 11: "2024-01", 12: "2024-02"}, \
        "the annual lines and the line naming two months hold none: the months are never added to the lines that add them up"
    assert held[6].raw == "January" and held[6].col == 1, "the cell prints as the sheet wrote it and traces to its label"
    # A year heading written as a number ("1992" over its months) heads them as well.
    numbered = compile_tab(tab_from_json({"name": "Sheet1", "rows": [["Period", "Total"], [1992.0], ["January", 1.0], ["February", 2.0], ["March", 3.0]]}), typed).tables[0]
    column = next(c for c in numbered.columns if c.name == "Period #§")
    assert [line.cells[column.position].period.start[:7] for line in numbered.lines if column.position in line.cells] == ["1992-01", "1992-02", "1992-03"]
    # No reading of the words, or a heading that names no year: no column.
    assert not any(c.name.endswith("#§") for c in compile_tab(tab_from_json({"name": "Sheet1", "rows": rows})).tables[0].columns)
    unheaded = [["Period", "Coal"], ["Annual Totals"], ["January", 1.0], ["February", 2.0], ["March", 3.0]]
    assert not any(c.name.endswith("#§") for c in compile_tab(tab_from_json({"name": "Sheet1", "rows": unheaded}), typed).tables[0].columns)


def test_a_label_and_value_the_records_hold_in_their_column_is_no_note():
    # An album list whose details column reads "Released: ..." on every line: its last line, short of figures, was
    # read as a note under the table and the count of albums fell by one.
    details = "Released: June {}, 20{:02d} Label: Universal Format: CD, digital download"
    rows = [["Title", "Album details", "Peak position", "Certifications"]] + [[f"Album {i}", details.format(i, i), float(i), "Gold" if i % 2 else ""] for i in range(1, 7)] + [["Last Album", details.format(24, 11), "—", ""]]
    model = _tab(rows)
    assert len(model.tables[0].lines) == 7 and _roles(model)[8] == names.RECORD
    # A label set beside its value in a column whose records hold none is a note under the table.
    noted = _tab([["Region", "Sales", "Units"], ["East", 10.0, 1.0], ["West", 20.0, 2.0], ["North", 30.0, 3.0], ["Source: company filings", "", ""]])
    assert len(noted.tables[0].lines) == 3 and _roles(noted)[5] == NOTE


def test_a_header_set_apart_from_its_units_line_by_blank_lines_is_one_header():
    # Names, two blank lines, then a units line over the figures: the units line opened a table of its own, so the
    # names owned a table with no line and every figure was named "-- Pounds --".
    rows = [["Year", "Population", "Beef", "Pork"], [], [], ["", "-- Millions --", "-- Pounds --", "-- Pounds --"]] + [[1909.0 + i, 90.5 + i, 74.2 - i, 67.0 + i] for i in range(6)]
    model = _tab(rows, styleRead=False)
    assert len(model.tables) == 1
    table = model.tables[0]
    assert table.header_rows == (1, 4) and len(table.lines) == 6
    assert [c.name for c in table.columns][:3] == ["Year", "Population -- Millions --", "Beef -- Pounds --"]
    # A table with lines under its header still closes at the next header.
    stacked = _tab([["Year", "Beef"], [1909.0, 74.2], [1910.0, 70.4], [1911.0, 68.5], [], [], ["Region", "Pork"], ["East", 67.0], ["West", 62.3], ["North", 69.1]])
    assert [t.header_rows for t in stacked.tables] == [(1,), (7,)]


def test_a_value_spanning_columns_is_a_record_not_a_header():
    # A web table's merged cell writes its text into every column it covers: a season "did not play" across won, lost
    # and tied read as a header line mid-table and split the seasons in two, and a first season that "did not enter"
    # read as a second header line.
    head = ["Year", "W", "L", "T", "Finish", "Coach"]
    seasons = [[1910.0 + i, float(i % 5), float(3 - i % 3), 0.0, f"{i % 4 + 1}th", f"Coach {i}"] for i in range(8)]
    gap = [[1918.0, "did not play", "did not play", "did not play", "did not play", "did not play"]]
    later = [[1919.0 + i, float(i % 4), float(2 - i % 2), 1.0, f"{i % 3 + 1}th", f"Coach {i}"] for i in range(6)]
    model = _tab([head] + seasons + gap + later)
    assert len(model.tables) == 1 and model.tables[0].header_rows == (1,) and len(model.tables[0].lines) == 15
    first = _tab([["Year", "Round", "GP", "W", "D", "L"], [1963.0, "Did not enter", "Did not enter", "Did not enter", "Did not enter", "Did not enter"],
                  [1964.0, "Champions", 4.0, 3.0, 1.0, 0.0], [1966.0, "Champions", 6.0, 5.0, 1.0, 0.0], [1968.0, "Fourth place", 4.0, 1.0, 2.0, 1.0], [1972.0, "Runners-up", 5.0, 3.0, 1.0, 1.0]])
    assert first.tables[0].header_rows == (1,) and len(first.tables[0].lines) == 5
    # A line of spanned text with no cell of its own (a units line over the figures, a group's label) is no record.
    units = [["Region", "Q1", "Q2", "Q3", "Q4"], ["", "thousands", "thousands", "thousands", "thousands"], ["East", 100.0, 200.0, 300.0, 400.0], ["West", 110.0, 210.0, 310.0, 410.0]]
    grid = Grid(tab_from_json({"name": "Sheet1", "rows": units}))
    facts = line_facts(grid)
    assert sorted(line_roles._records_under_the_header({1: [], 2: []}, grid, facts, {})) == [1, 2]
    assert line_roles.spanned_columns(grid.rows[2]) == {2, 3, 4, 5} and not line_roles.spanned_columns(grid.rows[3])
    # Two cells alike are no span: a record's "4th | 4th" is two values.
    assert not line_roles.spanned_columns(Grid(tab_from_json({"name": "S", "rows": [["Argentina", "4th", "4th", "3rd"]]})).rows[1])


def test_a_label_spanning_the_key_beside_a_figure_is_printed():
    # WikiTableQuestions 203-csv/581: the footer's "Total" is written across club, city and stadium over the mean
    # attendance, which adds up nothing, so it read as a seventeenth club ("how many clubs are listed?" 17 for 16).
    head = ["Club", "City", "Stadium", "Capacity", "Average attendance"]
    clubs = [[f"Club {i}", f"City {i}", f"Stadium {i}", 20000.0 + 1000 * i, 10000.0 + 500 * i] for i in range(8)]
    model = _tab([head] + clubs + [["Total", "Total", "Total", "Total", 11750.0]])
    table = model.tables[0]
    assert len(table.lines) == 8, [(line.row, line.role) for line in table.lines]
    assert [(line.role, line.signals) for line in table.printed] == [(TOTAL, (S_SPANNED_KEY,))]
    # Two cells alike before the figures are a record's two values (a province named as its capital), and a span
    # that does not start the line ("did not play" after a season) is one record's value: both stay records.
    alike = _tab([head] + clubs + [["Seville", "Seville", "Stadium 9", 30000.0, 12000.0]]).tables[0]
    assert len(alike.lines) == 9 and not alike.printed
    later = _tab([head] + clubs + [["Club 9", "did not play", "did not play", "did not play", 0.0]]).tables[0]
    assert len(later.lines) == 9 and not later.printed
    # A no-value mark spanning the key (204-csv/978: "/" over position, nation and number beside "Own Goals") is no label.
    marked = _tab([head] + clubs + [["/", "/", "/", 0.0, 500.0]]).tables[0]
    assert len(marked.lines) == 9 and not marked.printed


def test_short_last_lines_under_their_records_are_records():
    # Members, then the states that only observe, their other columns blank: the last lines held no figure and read
    # as notes under the table, so the count of countries fell by three.
    head = ["Country", "Status", "Joined", "Votes", "Seats", "Budget"]
    members = [[f"Country {i}", "Member", 1990.0 + i, float(i), float(i % 3), 10.0 * i] for i in range(1, 8)]
    observers = [["Estonia", "Observers"], ["Latvia", "Observers"], ["Lithuania", "Observers"]]
    table = _tab([head] + members + observers).tables[0]
    assert len(table.lines) == 10
    # Under a note, a short line is that note's: a signature block stays out of the table.
    signed = _tab([head] + members + [["Approved: ____", "Approved: ____"], ["Marketer", "Trader"]])
    assert len(signed.tables[0].lines) == 7 and _roles(signed)[10] == NOTE
    # A short line set apart by a blank line stays a note.
    apart = _tab([head] + members + [[], ["Prepared by", "J. Smith"]])
    assert len(apart.tables[0].lines) == 7


def _every_data_cell_is_held(model):
    """The invariant behind F4: every filled cell on a data line belongs to a table."""
    held = {(cell.row, cell.col) for table in model.tables for line in table.lines + table.printed for cell in line.cells.values()}
    lost = [(line.row, c) for line in model.lines if line.role in (names.RECORD, SUBTOTAL, TOTAL) for c in line.cells if (line.row, c) not in held]
    assert not lost, lost


def test_a_key_left_of_repeated_names_goes_with_every_block():
    # F4: Long Short Long Short make two blocks; the dates left of them fell out of both.
    rows = [["", "Long", "Short", "Long", "Short"]] + [[36892 + i, 5.5 + i, 2.5 * i, 7.25 - i, 9.5 * i] for i in range(6)]
    model = _tab_heads(rows, {1}, columnFormats=[{"f": "mm/dd/yy"}])
    assert len(model.tables) == 2
    assert all(table.columns[0].letter == "A" and table.columns[0].role == DATE for table in model.tables)
    assert [c.letter for c in model.tables[1].columns] == ["A", "D", "E"]
    _every_data_cell_is_held(model)


def test_all_names_alike_are_a_peer_run_not_blocks():
    # F4: 24 hour columns all named HB became 12 two-column tables and the zone, unnamed, fell out.
    rows = [[""] + ["HB"] * 8] + [[f"Z{i}"] + [1.5 * (i + 1) + 3.25 * k for k in range(8)] for i in range(5)]
    model = _tab_heads(rows, {1})
    assert len(model.tables) == 1 and model.tables[0].columns[0].letter == "A" and len(model.tables[0].columns) == 9
    _every_data_cell_is_held(model)


def test_a_column_beyond_the_named_blocks_stays_in_a_table():
    # F4: an unnamed computed column after A B A B, in no table.
    rows = [["Hub", "Vol", "Hub", "Vol", ""]] + [[f"h{i}", i, f"k{i}", i + 1, 1] for i in range(1, 6)]
    model = _tab(rows, formulas=[[r, 4, f"=D{r + 1}-B{r + 1}"] for r in range(1, 6)])
    assert model.tables[-1].columns[-1].letter == "E"
    _every_data_cell_is_held(model)


def test_rule_lines_are_spacers_and_never_names():
    # F6c: lines of dashes were headers, so columns were named "--" and a table split at each one.
    rows = [["Cnterparty", "Deal", "Volume"], ["--------", "-----", "------"], ["a", "x1", 5], ["------", "---", "---"], ["Deal Sum", "", 5], ["b", "x2", 6], ["------", "---", "---"], ["Deal Sum", "", 6], ["c", "x3", 7], ["d", "x4", 8], ["e", "x5", 9]]
    model = _tab(rows)
    assert len(model.tables) == 1
    table = model.tables[0]
    assert [c.name for c in table.columns] == ["Cnterparty", "Deal", "Volume"]
    assert [line.row for line in table.lines] == [3, 5, 6, 8, 9, 10, 11] and not table.printed      # one line's figure again is no total any arithmetic shows
    assert model.lines[1].role == names.BLANK and names.S_RULE_LINE in model.lines[1].signals


def test_a_subtotal_names_the_lines_it_adds_up():
    """The FAA's pilots by region and state print each region's total over its states, with no band: "Central
    Region--Total", then Iowa to Tennessee. "Which three states in the Central Region had the most pilots" could
    name no such lines, and the retry it was owed came back empty (fresh dev as served, 2026-11-28). A subtotal's
    label is the section of the lines it adds up: by its formulas' rows, else by the block its figures tie to. A
    label every block's subtotal repeats names none of them."""
    rows = [["Region and state", "Pilots", "Students"],
            ["Central Region--Total", 60, 30], ["Iowa", 10, 5], ["Kansas", 20, 10], ["Missouri", 30, 15],
            ["Eastern Region--Total", 600, 300], ["Maine", 100, 50], ["Ohio", 200, 100], ["Vermont", 300, 150]]
    formulas = [[1, 1, "=SUM(B3:B5)"], [1, 2, "=SUM(C3:C5)"], [5, 1, "=SUM(B7:B9)"], [5, 2, "=SUM(C7:C9)"]]
    for more in ({"formulas": formulas}, {}):
        table = _tab(rows, **more).tables[0]
        assert [line.label for line in table.printed] == ["Central Region--Total", "Eastern Region--Total"], (more, [line.label for line in table.printed])
        assert all(line.role == names.SUBTOTAL for line in table.printed)
        sections = {line.label: line.section for line in table.lines}
        assert sections == {"Iowa": ("Central Region--Total",), "Kansas": ("Central Region--Total",), "Missouri": ("Central Region--Total",),
                            "Maine": ("Eastern Region--Total",), "Ohio": ("Eastern Region--Total",), "Vermont": ("Eastern Region--Total",)}, (more, sections)
        assert all(line.summed for line in table.lines), "marked as summed: the label is a condition's, not a heading an answer shows"
    under = [["State", "Pilots", "Students"], ["Iowa", 10, 5], ["Kansas", 20, 10], ["Missouri", 30, 15], ["Subtotal", 60, 30],
             ["Maine", 100, 50], ["Ohio", 200, 100], ["Vermont", 300, 150], ["Subtotal", 600, 300], ["Total", 660, 330]]
    table = _tab(under).tables[0]
    assert len(table.printed) == 3 and not any(line.section for line in table.lines), "a label the blocks share names no block"
    named = [["State", "Pilots", "Students"], ["Iowa", 10, 5], ["Kansas", 20, 10], ["Missouri", 30, 15], ["Central", 60, 30],
             ["Maine", 100, 50], ["Ohio", 200, 100], ["Vermont", 300, 150], ["Eastern", 600, 300], ["All regions", 660, 330]]
    table = _tab(named).tables[0]
    assert {line.label: line.section for line in table.lines}["Ohio"] == ("Eastern",) and {line.label: line.section for line in table.lines}["Iowa"] == ("Central",)


def test_a_subtotal_under_a_band_heads_its_lines_one_level_down():
    # Fresh dev FD-0380/FD-0381, 2026-12-02: the EIA's commercial buildings by census region and division, the regions
    # printed over their divisions inside the band "Census region and division". The subtotals named no lines, their
    # parts standing under the band already, and "the top two census regions" ranked the divisions. A subtotal names
    # the lines it adds under the bands both stand under: the levels of the band.
    rows = [["Region", "Buildings", "Floorspace"], ["All buildings", 3651, 54683], ["Census region and division"], ["Northeast", 793, 15951],
            ["New England", 275, 3749], ["Middle Atlantic", 518, 12202], ["Midwest", 1719, 25932], ["East North Central", 1110, 17561],
            ["West North Central", 609, 8371], ["South", 1139, 12800], ["South Atlantic", 1034, 10000], ["East South Central", 105, 2800],
            ["Climate zone"], ["Cold", 539, 7044], ["Hot", 600, 9000], ["Mixed", 700, 8000]]
    styles = [[2, 1, 1, 0, 0], [12, 1, 1, 0, 0]]
    table = _tab_heads(rows, {1}, rowStyles=styles).tables[0]
    sections = {line.label: (line.section, int(line.summed)) for line in [*table.lines, *table.printed]}
    assert sections["New England"] == (("Census region and division", "Northeast"), 1), sections
    assert sections["Midwest"] == (("Census region and division",), 0) and sections["Cold"] == (("Climate zone",), 0), sections
    # negative: a subtotal over lines under another band names none of them
    rows = [["Region", "Buildings"], ["North"], ["a", 1], ["b", 2], ["South"], ["Total", 3], ["c", 5], ["d", 6]]
    table = _tab_heads(rows, {1}).tables[0]
    assert all(len(line.section) <= 1 for line in table.lines), [(line.label, line.section) for line in table.lines]


def test_a_label_indented_under_another_stands_under_it():
    """The EIA's housing units by census region and division indent each division under its region, and the Mountain
    division's two halves under it: "West" over "Mountain" (over "Mountain North" and "Mountain South") and "Pacific".
    The indent a host sends (rowIndents) says who stands under whom at every level; a line whose figures the lines
    under it add up to is their subtotal, rounded past a blind tie or not ("Health care" 137 over 9 and 129 thousand
    buildings: read by its figures alone, it heads nothing)."""
    rows = [["Area", "Homes", "Rooms"],
            ["West", 27.72, 16.97], ["Mountain", 9.22, 6.06], ["Mountain North", 4.62, 3.10], ["Mountain South", 4.60, 2.96], ["Pacific", 18.51, 10.91],
            ["South", 46.84, 30.29], ["South Atlantic", 24.84, 15.25], ["East South Central", 7.38, 5.17], ["West South Central", 14.62, 9.87],
            ["Health care", 137, 4018], ["Inpatient", 9, 2259], ["Outpatient", 129, 1760]]
    indents = [[2, 3], [3, 6], [4, 6], [5, 3], [7, 3], [8, 3], [9, 3], [11, 3], [12, 3]]
    table = _tab_heads(rows, {1}, rowIndents=indents).tables[0]
    read = {line.label: (line.section, int(line.summed), line.role) for line in [*table.lines, *table.printed]}
    assert read["Pacific"] == (("West",), 1, names.RECORD), read
    assert read["Mountain"] == (("West",), 1, names.SUBTOTAL), read
    assert read["Mountain North"] == (("West", "Mountain"), 2, names.RECORD) and read["Mountain South"][0] == ("West", "Mountain"), read
    assert read["West"] == ((), 0, names.SUBTOTAL) and read["South"] == ((), 0, names.SUBTOTAL), read
    assert read["Health care"] == ((), 0, names.SUBTOTAL) and read["Inpatient"] == (("Health care",), 1, names.RECORD), read
    assert sorted(line.label for line in table.lines) == sorted(["Mountain North", "Mountain South", "Pacific", "South Atlantic", "East South Central", "West South Central", "Inpatient", "Outpatient"])
    # the same sheet with no indent read: what its figures tie says the same of the West, and nothing of "Health care"
    flat = _tab_heads(rows, {1}).tables[0]
    plain = {line.label: (line.section, line.role) for line in [*flat.lines, *flat.printed]}
    assert plain["Pacific"] == (("West",), names.RECORD) and plain["Inpatient"] == ((), names.RECORD), plain
    assert plain["Health care"] == ((), names.RECORD), "the indent is what says it"
    # one space before a label is typing, no level
    stray = _tab_heads(rows, {1}, rowIndents=[[row, 1] for row, _ in indents]).tables[0]
    assert {line.label: (line.section, line.role) for line in [*stray.lines, *stray.printed]} == plain


def test_a_total_over_a_total_and_loose_lines_names_them():
    """The EIA's housing units by census region and division as a host that reads no indent sends them (the Sheets
    sidebar): "West" is printed over "Mountain", itself over its two halves, and "Pacific", which heads none. The West
    tied their sum and was given no block, as a total of totals has none of its own: "Pacific" and "Mountain" stood
    beside the four regions, and "the average across the 4 census regions" took six lines (fresh dev FD-0372,
    2026-12-04). A total over totals and loose lines names them all: its parts are the totals under it and the lines
    in no block of theirs. A total of totals alone names nothing, as before
    (test_a_total_over_its_block_is_read_by_the_lines_under_it: "All regions" over two regions' totals)."""
    rows = [["Area", "Homes", "Rooms"],
            ["West", 27.72, 16.97], ["Mountain", 9.22, 6.06], ["Mountain North", 4.62, 3.10], ["Mountain South", 4.60, 2.96], ["Pacific", 18.51, 10.91],
            ["South", 46.84, 30.29], ["South Atlantic", 24.84, 15.25], ["East South Central", 7.38, 5.17], ["West South Central", 14.62, 9.87]]
    table = _tab_heads(rows, {1}).tables[0]
    read = {line.label: (line.section, int(line.summed), line.role) for line in [*table.lines, *table.printed]}
    assert read["Pacific"] == (("West",), 1, names.RECORD) and read["Mountain"] == (("West",), 1, names.SUBTOTAL), read
    assert read["Mountain North"] == (("West", "Mountain"), 2, names.RECORD) and read["West"] == ((), 0, names.SUBTOTAL), read
    assert read["South Atlantic"] == (("South",), 1, names.RECORD), read
    # a line after the last the West adds up is under nothing: no total printed over it ties with it
    apart = _tab_heads([*rows[:6], ["Islands", 1.11, 2.22], *rows[6:]], {1}).tables[0]
    sections = {line.label: line.section for line in apart.lines}
    assert sections["Islands"] == () and sections["Pacific"] == ("West",), sections


def test_a_total_under_blocks_their_totals_head_is_a_total():
    """HiTab's court tables (dev, 2026-12-04): each offence group's total heads its offences, then "criminal code" sums
    the groups, "total criminal code offences" sums the criminal code and the traffic offences after it, and "total
    offences" that and the federal statutes. Read downward, each head counted beside its own lines and no total under
    them tied: the three totals were lines like any offence, so "the most common charge" was a total and "the
    percentage of all cases" divided by a whole that held them. Read with each head standing for its block, they are
    totals; and a total a later printed line adds up with the printed lines between them is a level of the same table,
    not its end (cut there, "total offences" stood in another table from the offences it adds up). Contrastive: a
    total no later line adds into still closes its table, and the records after it are another table on the same
    header (test_a_closing_total_ends_its_table_when_records_resume)."""
    rows = [["Offence", "Females", "Males", "Total"],
            ["Violent offences", 600, 1400, 2000], ["Homicide", 100, 300, 400], ["Robbery", 200, 400, 600], ["Assault", 300, 700, 1000],
            ["Property offences", 6000, 10000, 16000], ["Theft", 1000, 2000, 3000], ["Fraud", 2000, 3000, 5000], ["Mischief", 3000, 5000, 8000],
            ["Administration of justice", 900, 2100, 3000], ["Failure to appear", 200, 500, 700], ["Breach of probation", 300, 600, 900], ["Failure to comply", 400, 1000, 1400],
            ["Criminal code", 7500, 13500, 21000],
            ["Traffic offences", 1200, 1800, 3000], ["Impaired driving", 300, 500, 800], ["Dangerous driving", 400, 600, 1000], ["Other traffic", 500, 700, 1200],
            ["Total criminal code offences", 8700, 15300, 24000],
            ["Federal statutes", 12000, 24000, 36000], ["Drug possession", 4000, 9000, 13000], ["Other drug offences", 2000, 4000, 6000], ["Other federal", 6000, 11000, 17000],
            ["Total offences", 20700, 39300, 60000]]
    indents = [[r, 3] for r, row in enumerate(rows) if row[0] in ("Homicide", "Robbery", "Assault", "Theft", "Fraud", "Mischief", "Failure to appear", "Breach of probation", "Failure to comply", "Impaired driving",
                                                                  "Dangerous driving", "Other traffic", "Drug possession", "Other drug offences", "Other federal")]
    model = _tab_heads(rows, {1}, rowIndents=indents)
    assert len(model.tables) == 1, [[line.label for line in t.lines] for t in model.tables]
    table = model.tables[0]
    printed = {line.label: line.role for line in table.printed}
    assert {"Criminal code", "Total criminal code offences", "Total offences"} <= set(printed), printed
    assert printed["Total offences"] == names.TOTAL, printed
    assert sorted(line.label for line in table.lines) == sorted(row[0] for r, row in enumerate(rows) if [r, 3] in indents), [line.label for line in table.lines]
    # the same table with no group heading its offences: the downward reading ties the same totals, as it did
    flat = [row for row in rows if row[0] not in ("Violent offences", "Property offences", "Administration of justice", "Traffic offences", "Federal statutes")]
    read = _tab_heads(flat, {1})
    assert len(read.tables) == 1 and {"Criminal code", "Total criminal code offences", "Total offences"} <= {line.label for line in read.tables[0].printed}, [[line.label for line in t.lines] for t in read.tables]
    # negative: a line after the groups whose figures are not their sum stays a line
    odd = [["Criminal code", 7501, 13533, 21034] if row[0] == "Criminal code" else row for row in rows]
    read = _tab_heads(odd, {1}, rowIndents=indents)
    assert "Criminal code" in {line.label for t in read.tables for line in t.lines}, [[line.label for line in t.printed] for t in read.tables]


def test_lines_indented_under_a_line_they_do_not_add_up_to_leave_it_a_record():
    """A third of the lines a real workbook indents others under are no sum of them (115 of 316 across fresh dev's
    workbooks, 2026-12-04): choices of which more than one applies ("Any renovation" over its kinds), some of a whole
    ("of which"), a rate. The indent still says who stands under whom, so "the kinds of renovation" reads them; the line
    stays a record, and nothing printed is made of figures that do not tie."""
    rows = [["Renovation", "Buildings", "Floorspace"],
            ["Any renovation", 100, 5000], ["Roof replacement", 60, 3100], ["Window replacement", 70, 3900],
            ["No renovation", 40, 1500],
            ["Exports", 90, 400], ["of which to Canada", 30, 100]]
    table = _tab_heads(rows, {1}, rowIndents=[[2, 3], [3, 3], [6, 3]]).tables[0]
    read = {line.label: (line.section, int(line.summed), line.role) for line in [*table.lines, *table.printed]}
    assert read["Any renovation"] == ((), 0, names.RECORD) and read["Exports"] == ((), 0, names.RECORD), read
    assert read["Roof replacement"] == (("Any renovation",), 1, names.RECORD) and read["of which to Canada"] == (("Exports",), 1, names.RECORD), read
    assert read["No renovation"] == ((), 0, names.RECORD) and not table.printed, read


def test_of_which_lines_after_a_totals_breakdown_stand_under_nothing():
    """The NSF's research space by field (fresh dev FD-0572, 2026-12-14): "All research space" over the twelve S&E fields
    it adds up, then "Medical school space" and "Research animal space", indented as the fields are, which are space
    of every field and add up to nothing. Read by the indent alone they stood under "All research space" beside the
    fields, so "the top 3 S&E fields by research space" and "the fields with at least 20 million square feet" took
    medical school space among them. Lines indented under a total after the block it adds, which do not add up to it
    themselves, are its "of which" lines: they stand under nothing. Contrastive: lines after the block that add up to
    the total as well are a second breakdown and stand under it (a total of public and private space)."""
    fields = [["Agricultural sciences", 27.9, 29.5, 27.6], ["Biological and biomedical sciences", 44.8, 50.3, 53.7], ["Computer and information sciences", 4.8, 5.2, 5.0],
              ["Engineering", 28.4, 30.2, 31.7], ["Geosciences", 8.4, 8.0, 7.8], ["Health sciences", 37.0, 36.3, 36.7], ["Mathematics and statistics", 1.6, 1.5, 1.5],
              ["Natural resources", "na", "na", "na"], ["Physical sciences", 20.3, 20.5, 21.8], ["Psychology", 4.9, 5.2, 5.5], ["Social sciences", 6.0, 5.5, 5.7],
              ["Other fields of S&E", 3.7, 3.9, 5.2]]
    total = ["All research space", 187.9, 196.1, 202.2]

    def read(after):
        rows = [["Field", "FY 2007", "FY 2009", "FY 2011"], total, *fields, *after]
        table = _tab_heads(rows, {1}, rowIndents=[[r, 3] for r in range(2, len(rows))]).tables[0]
        return {line.label: line.section for line in [*table.lines, *table.printed]}
    sections = read([["Medical school space", 43.8, 44.3, 47.6], ["Research animal space", 17.8, 18.1, 18.4]])
    assert sections["Engineering"] == ("All research space",) and sections["Other fields of S&E"] == ("All research space",), sections
    assert sections["Medical school space"] == () and sections["Research animal space"] == (), sections
    # contrastive: a second breakdown after the first adds up to the total and stands under it
    sections = read([["Public institutions", 120.0, 126.0, 130.0], ["Private institutions", 67.9, 70.1, 72.2]])
    assert sections["Public institutions"] == ("All research space",) and sections["Engineering"] == ("All research space",), sections


def test_numbers_set_flush_right_with_spaces_are_no_levels():
    """A text file's column of numbers is often set flush right with spaces ("100", "  9", "120", "  7"): each shorter
    number begins to the right of the longer one over it, as a label indented under another does. A number under a
    number is no level, or every short code would stand under the long one before it. A number under a label is one:
    the years under "Coal"."""
    rows = [["Code", "Amount", "Units"], [100, 5, 1], [9, 6, 2], [120, 7, 3], [7, 8, 4]]
    table = _tab_heads(rows, {1}, rowIndents=[[2, 2], [4, 2]]).tables[0]
    assert all(line.section == () for line in table.lines) and not table.printed, [(line.label, line.section) for line in table.lines]
    rows = [["Fuel and year", "Mined", "Burned"], ["Coal", 110, 85], [2015, 50, 40], [2016, 60, 45], ["Gas", 150, 65], [2015, 70, 30], [2016, 80, 35]]
    table = _tab_heads(rows, {1}, rowIndents=[[2, 2], [3, 2], [5, 2], [6, 2]]).tables[0]
    assert [line.section for line in table.lines] == [("Coal",), ("Coal",), ("Gas",), ("Gas",)], [(line.label, line.section) for line in table.lines]
    assert [line.label for line in table.printed] == ["Coal", "Gas"], table.printed


def test_a_line_printed_over_its_breakdown_and_its_parts_is_read_at_each_level():
    """The NSF's doctorates by field and citizenship print, under each total, its three citizenship lines and then its
    fields, each field over its own three: "Science and engineering" stands over a breakdown and over its parts, and
    each adds up to it. Read by figures, every field named its three lines and nothing said a field stands under
    "Science and engineering"; the breakdown's lines under a total were records beside the fields' own, and a sum of
    the table's records counted every doctorate once a level (fresh dev FD-0167, 2026-12-04)."""
    rows = [["Field and citizenship", "2022", "2023"],
            ["All fields", 300, 330], ["Citizen", 200, 220], ["Visa holder", 100, 110],
            ["Science", 180, 200], ["Citizen", 110, 120], ["Visa holder", 70, 80],
            ["Biology", 100, 110], ["Citizen", 60, 65], ["Visa holder", 40, 45],
            ["Physics", 80, 90], ["Citizen", 50, 55], ["Visa holder", 30, 35],
            ["Humanities", 120, 130], ["Citizen", 90, 100], ["Visa holder", 30, 30]]
    indents = [[2, 3], [3, 3], [4, 3], [5, 6], [6, 6], [7, 6], [8, 9], [9, 9], [10, 6], [11, 9], [12, 9], [13, 3], [14, 6], [15, 6]]
    table = _tab_heads(rows, {1}, rowIndents=indents).tables[0]
    by_row = {line.row: line for line in [*table.lines, *table.printed]}
    assert by_row[8].section == ("All fields", "Science") and by_row[8].role == names.SUBTOTAL, by_row[8]
    assert by_row[9].section == ("All fields", "Science", "Biology") and by_row[9].role == names.RECORD, by_row[9]
    assert [by_row[r].role for r in (3, 4, 6, 7)] == [names.SUBTOTAL] * 4, "a breakdown printed among the parts it sums over is printed"
    assert sorted(line.row for line in table.lines) == [9, 10, 12, 13, 15, 16], sorted(line.row for line in table.lines)
    assert sum(line.cells[2].value for line in table.lines) == 330, "the records add up to the total once"


def test_a_band_indented_under_a_band_stands_under_it():
    """A heading indented under another heads a part of it though lines came between: "Fuels" over its lines, then
    "Alternative fuels" indented under it over its own. Read without the indent a band after lines closes every band
    before it, and the alternative fuels stood under no "Fuels"."""
    rows = [["Tax", "Collected", "Refunded"],
            ["Fuels"], ["Gasoline", 500, 10], ["Diesel", 300, 20],
            ["Alternative fuels"], ["Biodiesel", 5, 1], ["Hydrogen", 2, 1],
            ["Tobacco"], ["Cigars", 40, 2], ["Cigarettes", 60, 3]]
    styles = [[1, 1, 1, 0, 0], [4, 1, 1, 0, 0], [7, 1, 1, 0, 0]]
    table = _tab_heads(rows, {1}, rowStyles=styles, rowIndents=[[2, 3], [3, 3], [4, 3], [5, 6], [6, 6], [8, 3], [9, 3]]).tables[0]
    sections = {line.label: line.section for line in table.lines}
    assert sections["Gasoline"] == ("Fuels",) and sections["Biodiesel"] == ("Fuels", "Alternative fuels"), sections
    assert sections["Cigars"] == ("Tobacco",), sections
    flat = _tab_heads(rows, {1}, rowStyles=styles).tables[0]
    assert {line.label: line.section for line in flat.lines}["Biodiesel"] == ("Alternative fuels",), "with no indent read, as before"


def test_a_lone_label_the_next_line_is_indented_under_is_a_band():
    """A survey's table sets each question over its answers, the answers indented (HiTab dev, Statistics Canada,
    2026-12-04). With no style, gap or total, a question was a band where its answers repeated another's and its
    label was short; "feel safe and not fearful of who they are or are perceived to be" (66 characters) was read a
    line of the question before it, and its answers stood under that one. The indent says it of every label: a lone
    label the next line is indented under heads the lines after it. With no indent read the long label is read as
    before."""
    long = "feel safe and not fearful of who they are or are perceived to be"
    rows = [["belief", "percent", "from", "to"],
            ["feel safe on school campus"], ["agree", 82, 67, 91], ["disagree", 9, 4, 18],
            [long], ["agree", 70, 54, 82], ["neither", 11, 5, 22], ["disagree", 19, 10, 31]]
    indents = [[2, 3], [3, 3], [5, 3], [6, 3], [7, 3]]
    table = _tab_heads(rows, {1}, rowIndents=indents).tables[0]
    sections = [(line.label, line.section) for line in table.lines]
    assert sections == [("agree", ("feel safe on school campus",)), ("disagree", ("feel safe on school campus",)),
                            ("agree", (long,)), ("neither", (long,)), ("disagree", (long,))], sections
    assert long not in {line.label for line in table.lines}, "the question is a band, no line"
    flat = _tab_heads(rows, {1}).tables[0]
    assert long in {line.label for line in flat.lines}, "with no indent read, as before"


def test_one_long_tie_is_a_total_among_figures_that_do_not_add():
    """The Economic Research Service prints, under thirty-one pathogens, a subtotal of their cases beside a mean total
    cost and a cost per case, which add up to nothing: one figure of three ties. "The three pathogens with the
    greatest mean total cost" was answered "Total", "Subtotal" and one more (fresh dev as served, 2026-11-28). A
    figure of LONG_TIE_SIZE or more that is to the cent the sum of LONG_TIE_CELLS or more cells is a total by
    itself; a short or a small sum still needs half of the line's figures."""
    pathogens = [[f"Pathogen {at}", 1000 + 37 * at, 10.5 + at, 3.25] for at in range(1, 11)]
    cases = sum(row[1] for row in pathogens)
    rows = [["Pathogen", "Cases", "Mean cost", "Cost per case"], *pathogens, ["Subtotal", cases, 44.7, 4.1], ["Other illness", 52000, 30.1, 0.8], ["Total", cases + 52000, 74.8, 1.6]]
    table = _tab(rows).tables[0]
    assert [line.label for line in table.printed] == ["Subtotal", "Total"], [line.label for line in table.printed]
    assert "Subtotal" not in {line.label for line in table.lines} and "Other illness" in {line.label for line in table.lines}
    short = [["Pathogen", "Cases", "Mean cost", "Cost per case"], *pathogens[:5], ["Subtotal", sum(row[1] for row in pathogens[:5]), 44.7, 4.1]]
    assert not _tab(short).tables[0].printed, "five cells are too few for one figure to say so alone"
    small = [["Team", "Wins", "Rating", "Seed"], *[[f"Team {at}", at, 50.5 + at, 3.5] for at in range(1, 11)], ["League", 55, 61.2, 9.5]]
    assert not _tab(small).tables[0].printed, "a small figure may equal a sum by chance"


def test_a_published_total_need_not_be_the_exact_sum():
    """MACPAC prints "Total" over fifty-one states, two to four percent from their sum in every column (the total
    counts enrollees once, the states by where they enrolled). It tied nothing, stayed a state, and "which three states
    had more than one million dually eligible enrollees" was answered "Total", California and New York (fresh dev as
    served, 2026-11-29). A line at an end of the table whose every figure is its column's largest and within five
    percent of the other lines' sum, on three columns or more over ten lines or more, is their total."""
    states = [[f"State {at}", 100.0 + 7 * at, 40.0 + 3 * at, 10.0 + at, 5.5 + at % 4] for at in range(12)]
    sums = [sum(row[c] for row in states) for c in range(1, 5)]
    head = ["State", "Total", "Child", "Adult", "Aged"]
    table = _tab([head, ["Total", *(round(value * 0.97, 3) for value in sums)], *states]).tables[0]
    assert [line.label for line in table.printed] == ["Total"] and len(table.lines) == 12, [line.label for line in table.printed]
    table = _tab([head, *states, ["All states", *(round(value * 1.03, 3) for value in sums)]]).tables[0]
    assert [line.label for line in table.printed] == ["All states"], "at the end of the table as at its top"
    far = _tab([head, ["Total", *(round(value * 0.9, 3) for value in sums)], *states]).tables[0]
    assert not far.printed, "ten percent off is no total"
    few = _tab([head, ["Total", *(round(value * 0.97, 3) for value in [sum(row[c] for row in states[:6]) for c in range(1, 5)])], *states[:6]]).tables[0]
    assert not few.printed, "six lines are too few"
    one_short = [["Total", round(sums[0] * 0.97, 3), round(sums[1] * 0.97, 3), 1.0, round(sums[3] * 0.97, 3)]]
    assert not _tab([head, *one_short, *states]).tables[0].printed, "every figure column must tie"


def test_a_published_total_over_withheld_cells_is_a_total():
    """The Energy Information Administration prints, under twenty-two countries' uranium deliveries, "Total Foreign",
    then "United States" and "Total Purchases", beside each year's weighted-average price; eight countries' cells are
    "W", withheld. The figures shown add up to less than "Total Foreign" by what the withheld cells hold, so it tied
    nothing, and "Total Purchases" tied nothing over it: both stayed countries, and "the three foreign countries that
    delivered the most uranium in 2024" was answered "Total Purchases", "Total Foreign" and Canada (fresh dev as served,
    FD-0540, 2026-12-09). A total over withheld cells ties where the shown figures fall short of it by at most
    NEAR_TIE_SHARE of it; with no withheld cell it ties as before, to the cent or within rounding. A withheld mark
    stands right of its line's name, under its column's first figure: a header or a band of units withholds nothing;
    and a column holding a negative figure falls short of nothing."""
    countries = [["Australia", 6712, 36.88, 3620, 42.08], ["Austria", "W", "W", 0, 0], ["Canada", 6908, 35.09, 11110, 37.22],
                 ["Czech Republic", 24, 27.35, 0, 0], ["France", "W", "W", "W", "W"], ["Kazakhstan", 16557, 34.16, 10019, 39.05],
                 ["Malawi", 60, 52.25, 451, 50.98], ["Namibia", 3214, 36.01, 1961, 41.96], ["Niger", 1773, 39.08, 1187, 34.55],
                 ["Russia", 6314, 22.76, 4781, 35.2]]
    head = ["Origin country", "Purchases 2021", "Price 2021", "Purchases 2022", "Price 2022"]
    shown = [sum(row[c] for row in countries if isinstance(row[c], int)) for c in (1, 3)]     # 41,562 and 33,129

    def sheet(foreign, rows=countries):
        us = ["United States", 2474, 43.04, 2052, 50.96]
        return [head, *rows, ["Total Foreign", foreign[0], 33.4, foreign[1], 38.45], us,
                ["Total Purchases", foreign[0] + us[1], 33.91, foreign[1] + us[3], 39.08]]

    table = _tab(sheet([shown[0] + 120, shown[1] + 400])).tables[0]
    assert [line.label for line in table.printed] == ["Total Foreign", "Total Purchases"], [line.label for line in table.printed]
    assert [line.row for line in table.lines] == [*range(2, 2 + len(countries)), 3 + len(countries)], "every country and the United States"
    shown_all = [[row[0], *(0 if cell == "W" else cell for cell in row[1:])] for row in countries]
    assert not _tab(sheet([shown[0] + 120, shown[1] + 400], shown_all)).tables[0].printed, "no cell withheld: 120 short is no tie"
    assert not _tab(sheet([round(shown[0] * 1.1), round(shown[1] * 1.1)])).tables[0].printed, "ten percent more than the shown figures is no total"
    assert not _tab(sheet([shown[0] - 120, shown[1] - 400])).tables[0].printed, "withheld cells hold what the total lacks, never less"
    plain = [["Country", "Purchases", "Shipments"], ["A", 6712, 3620], ["B", 6908, 11110], ["C", 16557, 10019], ["D", 3214, 1961],
             ["E", 1773, 1187], ["F", round((6712 + 6908 + 16557 + 3214 + 1773) * 1.01), round((3620 + 11110 + 10019 + 1961 + 1187) * 1.01)]]
    assert not _tab(plain).tables[0].printed, "a header over the figures holds no digit and withholds nothing"
    banded = [["Outcome", "Wives", "Women"], ["Employed", 73.8, 65.8], ["Employed full time", 37.4, 29.9], ["Employed any", 75.7, 74.0],
              ["", "dollars", ""], ["Weekly earnings", 613.0, 490.0], ["Weekly earnings, full time", 829.0, 742.0]]
    assert not _tab(banded).tables[0].printed, "a band of units between blocks names no record and withholds nothing (HiTab 978)"
    estimates = [["Characteristic", "Beta", "P-value"], ["r2", 0.422, ""], ["men", -0.142, 0.119], ["women", "..", ".."],
                 ["20 to 39", -0.608, 0.001], ["40 to 59", -0.497, 0.011], ["60 to 79", "..", ".."], ["asian", 1.576, 0.001], ["other", 0.76, 0.007]]
    assert not _tab(estimates).tables[0].printed, "a column with negative figures falls short of nothing (HiTab 2198)"


def test_a_total_printed_at_both_ends_of_its_block():
    """The Department of Veterans Affairs prints "Totals" over the states and again under them. Each line kept the
    other out of its own sum, both stayed data lines, and "which three states had the largest veteran populations"
    was answered "Totals", Texas and California (fresh dev as served, 2026-11-28). The block's first line printed
    again at its end ties the lines between the two, and both are totals."""
    states = [["Alabama", 347, 5853], ["Alaska", 68, 1004], ["Arizona", 495, 6746], ["Texas", 1534, 21000], ["Utah", 150, 1700]]
    totals = ["Totals", sum(row[1] for row in states), sum(row[2] for row in states)]
    table = _tab([["State", "Veterans", "Spending"], totals, *states, totals]).tables[0]
    assert [line.label for line in table.printed] == ["Totals", "Totals"] and [line.label for line in table.lines] == [row[0] for row in states]
    assert not any(line.section for line in table.lines), "a label printed twice names no block"
    repeated = [["State", "Veterans", "Spending"], states[0], *states[1:], states[0]]
    assert not _tab(repeated).tables[0].printed, "a line printed twice that adds up nothing is a line"


def test_a_column_adding_up_the_columns_beside_it_is_a_row_total():
    """The Census Bureau's state tax collections print "United States (excludes Washington, DC)" before fifty state
    columns and Washington, DC, as values with no formula. "Which state collected the most motor fuel tax" read the
    United States as the largest state (fresh dev as served, 2026-11-28). A figure column at an end of its run that
    is the sum of the others on most lines, of all of them or of all but the same one, is the run's row total."""
    head = ["Tax", "United States", "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Washington, DC"]
    body = [["Property", 1, 2, 3, 4, 5, 9], ["Sales", 10, 20, 30, 40, 50, 7], ["Fuel", 3, 1, 4, 1, 5, 2], ["Income", 8, 6, 7, 5, 3, 1]]
    without = [head] + [[row[0], sum(row[1:6]), *row[1:]] for row in body]
    columns = _tab(without).tables[0].columns
    roles = {column.name: column.role for column in columns}
    assert roles["United States"] == names.ROW_TOTAL and roles["Alabama"] != names.ROW_TOTAL and roles["Washington, DC"] != names.ROW_TOTAL, roles
    added = {column.name: [columns[position].name for position in column.adds] for column in columns if column.adds}
    assert added == {"United States": ["Alabama", "Alaska", "Arizona", "Arkansas", "California"]}, f"what it adds up, the one left out not among them: {added}"
    whole = [head] + [[row[0], sum(row[1:]), *row[1:]] for row in body]
    columns = _tab(whole).tables[0].columns
    assert {column.name: column.role for column in columns}["United States"] == names.ROW_TOTAL
    assert [columns[position].name for position in columns[1].adds] == head[2:], "all of its run"
    last = [[*head[:1], *head[2:], "All"]] + [[row[0], *row[1:], sum(row[1:])] for row in body]
    assert {column.name: column.role for column in _tab(last).tables[0].columns}["All"] == names.ROW_TOTAL
    mean = [[*head[:1], *head[2:], "Average"]] + [[row[0], *row[1:], sum(row[1:]) / len(row[1:])] for row in body]
    assert {column.name: column.role for column in _tab(mean).tables[0].columns}["Average"] == names.ROW_TOTAL, "a printed mean of its line"
    apart = [head] + [[row[0], 1000 + at, *row[1:]] for at, row in enumerate(body)]
    assert names.ROW_TOTAL not in {column.role for column in _tab(apart).tables[0].columns}, "a column that adds up nothing is a measure"
    few = [["Nation", "Gold", "Silver", "Bronze", "Sum"], ["A", 1, 2, 3, 6], ["B", 2, 2, 2, 6], ["C", 5, 0, 1, 6], ["D", 3, 3, 3, 9]]
    assert names.ROW_TOTAL not in {column.role for column in _tab(few).tables[0].columns}, "three columns are too few to say so by arithmetic alone"


def test_a_label_columns_leader_dots_are_the_pages():
    """A printed table runs dots from each label to its figures (the Census Bureau's school finance tables:
    "Alabama...............", "  United States......."). Read as part of the name, no question found the line
    ("how much did California receive" was offered "united states......" and the line after it) and an answer printed
    the dots (2026-11-28). A column most of whose text cells end in a leader is read without them; a sentence that
    trails off among other cells keeps its dots."""
    from engine.program.semantics import cell_text, cell_written
    rows = [["Geographic area", "Total", "Note"], ["  United States.......", 878417472, "see page 3...."],
            ["Alabama...............", 10656351, ""], ["Alaska................", 2769266, "revised"],
            ["California . . . . . .", 122000000, ""], ["New York", 90000000, "as reported"]]
    table = _tab(rows).tables[0]
    labels = [cell_text(line.cells.get(0)) for line in table.lines]
    assert labels == ["United States", "Alabama", "Alaska", "California", "New York"], labels
    assert [cell_written(line.cells.get(0)) for line in table.lines][:2] == ["United States", "Alabama"]
    assert cell_text(table.lines[0].cells.get(2)) == "see page 3....", "one cell that trails off keeps its dots"
    # two led cells are not a column of leaders
    few = _tab([["Name", "Amount"], ["Ann....", 1], ["Bob....", 2], ["Cy", 3], ["Di", 4], ["Ed", 5]]).tables[0]
    assert [cell_text(line.cells.get(0)) for line in few.lines][:2] == ["Ann....", "Bob...."]
    # the leader a word processor writes: ellipsis characters, then a dot (the Census Bureau's housing tables)
    dotted = _tab([["Area", "Rate"], ["United States\u2026\u2026\u2026.", 63.1], ["Northeast\u2026\u2026\u2026\u2026\u2026", 57.8], ["Midwest\u2026\u2026\u2026\u2026\u2026.", 69.1], ["West", 59.2]]).tables[0]
    assert [cell_text(line.cells.get(0)) for line in dotted.lines] == ["United States", "Northeast", "Midwest", "West"]
    # a label that is a year under its leader is read as the year it is
    years = _tab([["Year", "Amount"], ["1990.....", 1], ["1991.....", 2], ["1992.....", 3]]).tables[0]
    assert [cell_text(line.cells.get(0)) for line in years.lines] == ["1990", "1991", "1992"]


def test_no_header_inside_the_filter_range():
    # F6a: lines inside the autofilter that read like names opened new tables and named columns from data.
    body = [[f"Plant {i}", f"Tank {i}", 100 + i] for i in range(1, 12)]
    odd = [["Legal description", "Tank number", "Location"]]
    rows = [["Plant", "Tank", "Vol"]] + body[:6] + odd + body[6:]
    held, line_roles.final_scores = line_roles.final_scores, lambda facts, grid, features, model=None: {r: 1.0 if v["text"] == 3 else -1.0 for r, v in features.items()}
    try:
        model = _tab(rows, autofilter={"s": {"r": 0, "c": 0}, "e": {"r": len(rows) - 1, "c": 2}})
        repeat = _tab(rows[:9] + [["Plant", "Tank", "Vol"]] + rows[9:], autofilter={"s": {"r": 0, "c": 0}, "e": {"r": len(rows), "c": 2}})
    finally:
        line_roles.final_scores = held
    assert len(model.tables) == 1 and model.tables[0].header_rows == (1,)
    assert model.lines[7].role != HEADER and [c.name for c in model.tables[0].columns] == ["Plant", "Tank", "Vol"]
    assert len(repeat.tables) == 1 and repeat.tables[0].repeated_header_rows == (10,), "a page's header kept inside the range stays a repeat"


def test_a_data_line_joined_to_a_repeated_header_stays_data():
    # F6b: the block's first line repeats the header, the next is data: the whole block was compared, so a new table opened and read its data line as names.
    head = ["Company", "Plant", "Total MW", "Unit", "City"]
    rows = [head] + [[f"Co{i}", f"P{i}", 100 + i, i, f"C{i}"] for i in range(1, 8)] + [head, ["Tva", "Haywood", 680, 1, "Brown"]] + [[f"Co{i}", f"P{i}", 200 + i, i, f"C{i}"] for i in range(8, 12)]
    model = _tab_heads(rows, {1, 9, 10})
    assert len(model.tables) == 1 and model.tables[0].repeated_header_rows == (9,)
    assert 10 in [line.row for line in model.tables[0].lines] and model.lines[9].role == names.RECORD and names.S_DATA_LINE in model.lines[9].signals


def test_a_lone_data_line_called_a_header_stays_in_its_table():
    # F6b: a data line among records named columns "550" and "340" and split the table.
    head = ["Company", "Plant", "Total MW", "Unit", "City"]
    rows = [head] + [[f"Co{i}", f"P{i}", 100 + i, i, f"C{i}"] for i in range(1, 8)] + [["Dearborn", "Rouge", 550, 2, "Detroit"]] + [[f"Co{i}", f"P{i}", 200 + i, i, f"C{i}"] for i in range(8, 12)]
    model = _tab_heads(rows, {1, 9})
    assert len(model.tables) == 1 and [c.name for c in model.tables[0].columns] == head
    assert 9 in [line.row for line in model.tables[0].lines] and model.lines[8].role == names.RECORD and names.S_DATA_LINE in model.lines[8].signals
    # Styled apart from the records, its cells may fit and it is still a header: a schedule's bold line of a slot number and names.
    styled = _tab_heads(rows, {1, 9}, rowStyles=[[8, 5, 5, 0, 0]])
    assert [t.header_rows for t in styled.tables] == [(1,), (9,)]
    # A real stacked header beneath a table still opens a new table.
    rows = [head] + [[f"Co{i}", f"P{i}", 100 + i, i, f"C{i}"] for i in range(1, 8)] + [["Trader", "Desk", "Pnl"], ["x", "d1", 1], ["y", "d2", 2], ["z", "d3", 3]]
    assert [t.header_rows for t in _tab_heads(rows, {1, 9}).tables] == [(1,), (9,)]


def test_a_later_line_styled_as_the_header_is_a_header():
    # A stacked table's header reads short when its words are as odd as data: the same marks, set off, on the same columns.
    rows = [["5", "John", "Martin", "Jim"]] + [[f"2:{i}0", f"p{i}", f"q{i}", f"r{i}"] for i in range(5)] + [["6", "Keith", "Mike", "Jeff"]] + [[f"3:{i}0", f"s{i}", f"t{i}", f"u{i}"] for i in range(5)]
    styles = [[0, 4, 4, 0, 0], [6, 4, 4, 0, 0]]
    heads = {r: (1.0 if r == 1 else -1.0) for r in range(1, 13)}
    held, line_roles.final_scores = line_roles.final_scores, lambda facts, grid, features, model=None: heads
    try:
        model = _tab(rows, rowStyles=styles)
        plain = _tab(rows)
    finally:
        line_roles.final_scores = held
    assert [t.header_rows for t in model.tables] == [(1,), (7,)]
    assert [t.header_rows for t in plain.tables] == [(1,)]


def test_a_units_line_repeating_over_new_names_opens_a_table():
    # A repeated units line over names of its own is the next table's header, not a repeat with data joined to it.
    rows = [["$/Gj", "$/Gj", "$/Gj"], ["Price A", "Price B", "Price C"]] + [[1.5 + i, 2.5 * i, 3.5] for i in range(5)] + [[], ["$/Gj", "$/Gj", "$/Gj"], ["Risk A", "Risk B", "Risk C"]] + [[4.5 + i, 5.5 * i, 6.5] for i in range(5)]
    model = _tab_heads(rows, {1, 2, 9, 10})
    assert [t.header_rows for t in model.tables] == [(1, 2), (9, 10)]
    assert model.tables[1].columns[0].path == ("$/Gj", "Risk A")


def test_a_total_word_naming_a_column_can_be_a_header():
    # "Date, Total, Grand Total" over the columns it names: printed lines took it, and its columns lost their names.
    rows = [["Date", "Total", 2001, "Grand Total"]] + [[36892 + i, 1.5 + i, 2.5 * i, 3.5] for i in range(6)]
    held, line_roles.final_scores = line_roles.final_scores, lambda facts, grid, features, model=None: {r: 3.0 if r == 1 else -3.0 for r in features}
    try:
        model = _tab(rows, columnFormats=[{"f": "mm/dd/yy"}])
    finally:
        line_roles.final_scores = held
    assert model.tables[0].header_rows == (1,) and model.tables[0].columns[3].name == "Grand Total" and not model.tables[0].printed


def test_a_closing_total_ends_its_table_when_records_resume():
    # Phase 2, 40.2: closed deals came after TOTAL DEALS on the same header, and a sum ran across both.
    rows = [["Deal", "Region", "Value"], ["a", "East", 10], ["b", "West", 20], ["1Q TOTAL", "", 30], ["c", "East", 5], ["d", "West", 7], ["2Q TOTAL", "", 12], ["TOTAL DEALS", "", 42], ["x", "East", 100], ["y", "West", 200], ["z", "East", 300]]
    model = _tab_heads(rows, {1}, formulas=[[3, 2, "=SUM(C2:C3)"], [6, 2, "=SUM(C5:C6)"], [7, 2, "=C4+C7"]])
    assert [t.header_rows for t in model.tables] == [(1,), (1,)]
    assert sum(line.cells[2].value for line in model.tables[0].lines) == 42 and [line.row for line in model.tables[1].lines] == [9, 10, 11]
    assert model.tables[0].printed[-1].label == "TOTAL DEALS" and not model.tables[1].printed
    # A section's own total closes nothing: the sections are one table, down to the grand total.
    rows = [["Deal", "Value"], ["a", 10], ["b", 20], ["A TOTAL", 30], ["c", 5], ["d", 7], ["B TOTAL", 12], ["GRAND TOTAL", 42]]
    model = _tab_heads(rows, {1}, formulas=[[3, 1, "=SUM(B2:B3)"], [6, 1, "=SUM(B5:B6)"], [7, 1, "=B4+B7"]])
    assert len(model.tables) == 1 and len(model.tables[0].lines) == 4


def test_a_total_of_plain_records_closes_its_table_over_a_summary_below_it():
    """The EPA's national emissions tabs (fresh dev FD-0400, 2026-12-03): thirteen tier 1 categories, their total, then
    wildfires, the total without them and the categories summed again by sector. No printed line stood above the
    total, so nothing closed the table and "how many tier 1 categories produced over 100" counted the summary's lines
    too. A total that ties to every record above it, figures only, closes its table where a later line states it
    again: the lines between re-cut the same records. Contrastive: a balance sheet's "Total supply" over its use lines
    (the ERS's sugar tables, FD-0438), which no later line repeats, is a section's total in one table. Negative: a
    total of under four digits or one tying to no sum closes nothing, and a sheet that ends at its total is one
    table."""
    rows = [["Source Category", "1990", "2020"], ["FUEL ELEC", 1500, 700], ["FUEL INDUSTRIAL", 900, 200], ["METALS", 300, 50],
            ["HIGHWAY", 200, 12], ["MISCELLANEOUS", 100, 140], [], [], ["Total", 3000, 1102], ["Wildfires", 40, 120],
            ["Total without wildfires", 2960, 982], [], ["Stationary fuel combustion", 2400, 900], ["Industrial", 300, 50],
            ["Transportation", 200, 12], ["Miscellaneous", 100, 140], ["Total", 3000, 1102]]
    model = _tab_heads(rows, {1})
    first = model.tables[0]
    assert [line.label for line in first.lines] == ["FUEL ELEC", "FUEL INDUSTRIAL", "METALS", "HIGHWAY", "MISCELLANEOUS"], [line.label for line in first.lines]
    assert sum(1 for line in first.lines if line.cells[2].value > 100) == 3 and len(model.tables) == 2
    # rows 1-based: records 2 and 3, their total 4, more lines 5 and 6, a later total 7
    from engine.sheet.compiler import _closes_table, _Totals
    from engine.sheet.grid import Grid
    def grid_of(rows):
        return Grid(workbook_from_json({"name": "w", "tabs": [{"name": "t", "rows": rows}]}).tabs[0])
    def closes(grid, totals):      # the first total, with no printed line above it
        return _closes_table(grid, _Totals(grid, totals), 0, 0, [2, 3], [5, 6, 7])
    regrouped = grid_of([["Item", "1990", "2020"], ["a", 1000, 3000], ["b", 2000, 4000], ["Total", 3000, 7000], ["east", 1200, 5000], ["west", 1800, 2000], ["Total", 3000, 7000]])
    assert closes(regrouped, [4])
    # contrastive: a balance sheet's supply total, then its use lines and their own total
    balance = grid_of([["Item", "1995", "1996"], ["Beginning stocks", 1497, 1323], ["Production", 4379, 4545], ["Total supply", 5876, 5868],
                       ["Deliveries", 4097, 4057], ["Exports", 609, 911], ["Total use", 4706, 4968]])
    assert not closes(balance, [4, 7])
    # negative: a total of under four digits, or one that ties to no sum, closes nothing
    assert not closes(grid_of([["Item", "x", "y"], ["a", 10, 30], ["b", 20, 40], ["Total", 30, 70], ["c", 5, 1], ["d", 7, 2], ["Total", 30, 70]]), [4, 7])
    assert not closes(grid_of([["Item", "x", "y"], ["a", 1000, 3000], ["b", 2000, 4000], ["Total", 3500, 7500], ["c", 5, 1], ["d", 7, 2], ["Total", 3500, 7500]]), [4, 7])
    rows = [["Deal", "Value"], ["a", 1000], ["b", 2000], ["Total", 3000]]
    # and a sheet that ends at its total is one table
    model = _tab_heads(rows[:4], {1})
    assert len(model.tables) == 1


# Pinned: what the compiler gave these grids before the closing-total rule, the line model's columns under a line and
# its neighbours, and the value scores were read through running counts and sums. Their values were printed by that code.
_UNDER_GRID = [["Report on stock", None, None, None, None], ["Name", "Code", "Date", "Amount", "Note"], ["Ann", "A1", "2024-01-05", 10, "ok"],
               ["Bob", "B22", "2024-01-06", 20.5, None], ["Cal", "C3", "2024-02-01", "n/a", "late 2"], ["Ann", "A1", None, 7, "ok"], [None, "D4", "2024-03-01", 12, None],
               ["Dee", None, "Q1 2024", 3, "ok 2"], ["Eve", "E5", "2024-03-09", "#N/A", None], ["Fay", "F6", "2024-04-01", 1000, "x"], ["Gus", "G7", "2024-04-02", 2000, None],
               ["Total", None, None, 3052.5, None], [], ["Name", "Code", "Date", "Amount", "Note"], ["Hal", "H8", "2024-05-01", 4, "ok"], ["Ivy", "Ivy", "May 2024", 5, "Ivy"],
               ["Notes", "see 1", "see 2", None, "see 3"]]
_UNDER_KEYS = ("covered_share", "kind_break_share", "text_over_typed", "text_over_typed_share", "text_repeats_below", "text_over_text", "digits_under_text",
               "length_against_below", "next_same_columns", "next_same_kinds", "prev_same_columns", "prev_same_kinds")
_UNDER_FEATURES = {
    1: (1.0, 0.0, 0, 0.0, 0.0, 1, 0, 4.7727272727272725, 0.2, 1.0, 0.0, 0.0),
    2: (1.0, 0.4, 2, 0.4, 0.0, 3, 1, 1.473684210526316, 1.0, 0.6, 0.2, 0.2),
    3: (1.0, 0.0, 0, 0.0, 0.6, 3, 1, 0.8340425531914895, 0.8, 0.8, 1.0, 0.6),
    4: (1.0, 0.0, 0, 0.0, 0.0, 2, 0, 1.135135135135135, 0.8, 0.75, 0.8, 1.0),
    5: (1.0, 0.2, 1, 0.2, 0.0, 3, 0, 1.2923076923076922, 0.8, 0.6, 0.8, 0.6),
    6: (1.0, 0.0, 0, 0.0, 0.25, 3, 0, 0.8223776223776222, 0.5, 0.5, 0.8, 0.75),
    7: (1.0, 0.0, 0, 0.0, 0.0, 1, 0, 0.8, 0.5, 0.3333333333333333, 0.5, 0.6666666666666666),
    8: (1.0, 0.25, 1, 0.25, 0.0, 2, 0, 1.0566037735849056, 0.75, 0.25, 0.5, 0.25),
    9: (1.0, 0.0, 0, 0.0, 0.0, 2, 0, 0.7446808510638298, 0.8, 0.75, 0.75, 0.25),
    10: (1.0, 0.2, 0, 0.0, 0.0, 3, 0, 0.569620253164557, 0.8, 0.8, 0.8, 0.6),
    11: (1.0, 0.25, 0, 0.0, 0.0, 2, 0, 0.6666666666666666, 0.5, 0.5, 0.8, 1.0),
    12: (1.0, 0.0, 0, 0.0, 0.0, 1, 0, 1.3333333333333333, 0.4, 0.5, 0.5, 1.0),
    14: (1.0, 0.2, 1, 0.2, 0.0, 4, 2, 0.9504950495049506, 1.0, 0.6, 0.4, 0.2),
    15: (1.0, 0.2, 0, 0.0, 0.0, 3, 1, 0.5833333333333334, 1.0, 0.8, 1.0, 0.6),
    16: (0.8, 0.0, 0, 0.0, 0.0, 4, 2, 0.85, 0.8, 0.8, 1.0, 0.8),
    17: (0.0, 0.0, 0, 0.0, 0.0, 0, 0, 1.0, 0.0, 0.0, 0.8, 1.0),
}
_UNDER_VALUE_SCORES = {1: (0.0, 0), 2: (2.007820512820513, 5), 3: (-0.5777272727272726, 4), 4: (0.02000000000000024, 3), 5: (2.6611111111111114, 5), 6: (0.06500000000000017, 3),
                       7: (-0.5499999999999999, 2), 8: (0.47142857142857153, 3), 9: (2.220446049250313e-16, 3), 10: (0.5160000000000002, 4), 11: (-0.01749999999999985, 3),
                       12: (0.0, 0), 14: (3.0166666666666666, 5), 15: (0.5600000000000003, 4), 16: (-1.2, 0), 17: (0.0, 0)}


def test_the_columns_under_a_line_read_the_same_as_the_line_moves_down():
    """The line model's reading of the columns under a line (line_model._Below: the _BELOW lines under it, one joining
    and one leaving at each step) and of its neighbours' columns, and line_facts' value scores (line_facts._Under, the
    lines under it moved down as the lines are read), give the values they gave read line by line: bit for bit, the
    same integer sums before each division. The grid has text, codes with and without digits, days, a period, numbers,
    an error and a marker, a repeated name, blank cells, a gap and a repeated header."""
    grid = Grid(tab_from_json({"name": "w", "rows": _UNDER_GRID}))
    facts = line_facts(grid)
    features = line_features(facts, grid)
    got = {r: tuple(values[k] for k in _UNDER_KEYS) for r, values in features.items()}
    assert got == _UNDER_FEATURES, {r: v for r, v in got.items() if v != _UNDER_FEATURES.get(r)}
    assert all(type(a) is type(b) for r, values in got.items() for a, b in zip(values, _UNDER_FEATURES[r])), "the counts stay integers and the shares floats"
    scores = {r: (f.value_score, f.named) for r, f in facts.items()}
    assert scores == _UNDER_VALUE_SCORES, {r: v for r, v in scores.items() if v != _UNDER_VALUE_SCORES.get(r)}


_SPLIT_GRID = [["Item", "Q1", "Q2"], ["a", 1000, 3000], ["b", 2000, 4000], ["c", 1500, 2500], ["Total A", 4500, 9500], ["d", 1200, 1000], ["e", 1300, 2000], ["f", 1100, 3000],
               ["Total B", 3600, 6000], ["Grand", 8100, 15500], ["g", 2000, 1000], ["h", 3000, 2000], ["i", 4000, 3000], ["Total C", 9000, 6000], ["east", 5000, 2500],
               ["west", 4000, 3500], ["Total C again", 9000, 6000], ["j", 10, 20], ["k", 30, 40], ["Total D", 40, 60], ["l", 1, 2]]


def test_closing_totals_split_where_they_split_before_their_sums_were_bounded():
    """_split_at_closing_totals counts each region's records once and bounds each tie by running sums before adding it
    up (compiler._Totals): the grid splits where it split before. "Grand" reads on "Total A" and "Total B" (_read_on),
    so "Total A" closes nothing; "Grand" ties to the two printed lines above it and closes; "Total C" ties to its
    records and a later line states it again; "Total D" has one record after it. Pinned from that code: the regions of
    the rule alone on these roles, and the roles and tables of the whole compile."""
    from engine.sheet.compiler import _Region, _split_at_closing_totals
    from engine.sheet.names import RECORD
    roles = {r: (TOTAL if r in (5, 9, 10, 14, 17, 20) else RECORD, ()) for r in range(2, len(_SPLIT_GRID) + 1)}
    grid = Grid(tab_from_json({"name": "w", "rows": _SPLIT_GRID}))
    out = _split_at_closing_totals(grid, [_Region([1], list(range(2, len(_SPLIT_GRID) + 1)), [], [])], roles)
    assert [(region.header_rows, region.body, region.repeats, region.titles) for region in out] == [
        ([1], [2, 3, 4, 5, 6, 7, 8, 9, 10], [], []), ([1], [11, 12, 13, 14], [], []), ([1], [15, 16, 17, 18, 19, 20, 21], [], [])]
    model = _tab(_SPLIT_GRID, name="w")
    assert _roles(model) == {1: "header", 2: "record", 3: "record", 4: "record", 5: "subtotal", 6: "record", 7: "record", 8: "record", 9: "subtotal", 10: "total", 11: "record",
                             12: "record", 13: "record", 14: "total", 15: "record", 16: "record", 17: "record", 18: "record", 19: "record", 20: "record", 21: "record"}, _roles(model)
    assert [(t.header_rows, [line.row for line in t.lines], [line.row for line in t.printed]) for t in model.tables] == [
        ((1,), [2, 3, 4, 6, 7, 8], [5, 9, 10]), ((1,), [11, 12, 13], [14]), ((1,), [15, 16, 17, 18, 19, 20, 21], [])]


def test_a_tie_to_the_cent_holds_through_the_running_sums():
    """The running sums only set apart a tie the exact sum sets apart: a figure just under a cent from the sum of the
    printed lines it reads ties, just over does not, at the size of thousands and of hundreds of billions (where the
    sums' own rounding nears a cent), both where a later line reads a total on (_read_on) and where a total sums the
    printed lines above it (_closes_table). Negative: a sum of one line is no tie."""
    from engine.sheet.compiler import _closes_table, _read_on, _Totals
    for low, high in ((1000.1, 2000.2), (123456789012.34, 987654321098.76)):
        for gap, ties in ((0.0095, True), (-0.0095, True), (0.0105, False), (-0.0105, False)):
            grid = Grid(tab_from_json({"name": "w", "rows": [["Item", "x"], ["A", low], ["B", high], ["All", low + high + gap]]}))
            totals = _Totals(grid, [2, 3, 4])
            assert _read_on(grid, totals, 0) is ties, (low, high, gap)
            assert _closes_table(grid, totals, 2, 0) is ties, (low, high, gap)
            assert not _read_on(grid, totals, 1) and not _closes_table(grid, totals, 2, 1), "one line summed is no tie"


def test_a_column_read_in_its_unit_reads_the_blocks_again():
    """The blocks a grid's figures tie (line_facts block_spans) are read once and kept on the grid, and read again once
    the compiler reads a column's cells as numbers of its unit: "Weight" is text when the lines' roles are read, and
    "Group 2" ties the counts of every line above it; read as knots, its weight adds only the five lines over it, and the
    block of counts is no block any line is summed in. Kept unread, every line above "Group 2" stood under it. Values
    are the release commit's (6ea9e646). Negative: a column of plain numbers is retyped by nothing."""
    from engine.sheet.compiler import _type_column
    from engine.sheet.model import Column
    rows = [["Item", "Weight", "Count"], ["Elm 00", "1,680 knots", None], ["Elm 01", "713 knots", 2], ["Yew 02", "6,810 knots", None], ["All", "9,203 knots", None],
            ["Fir 10", "295 knots", 8], ["Elm 11", "72 knots", None], ["Oak 12", "2,690 knots", None], ["Fir 13", "751 knots", None], ["Ash 14", "3,610 knots", None],
            ["Subtotal", "7,418 knots", None], ["Yew 20", "504 knots", 2], ["Box 21", "2,700 knots", None], ["Yew 22", "9,690 knots", None], ["Fir 23", "6,300 knots", None],
            ["Yew 24", "4,790 knots", 2], ["Group 2", "23,984 knots", 14], ["Ash 30", "8,210 knots", None], ["Ash 31", "266 knots", 9], ["Yew 32", "1,740 knots", 1],
            ["Box 33", "324 knots", 9], ["Subtotal", "10,540 knots", None], ["Total", "51,145 knots", None]]
    table = _tab(rows, "T").tables[0]
    assert [(c.name, c.kind, c.unit) for c in table.columns] == [("Item", V_TEXT, ""), ("Weight", V_NUMBER, "knots"), ("Count", V_NUMBER, "")], table.columns
    read = sorted((line.row, line.role, line.section, line.summed) for line in (*table.lines, *table.printed))
    assert read == [(r, SUBTOTAL if r == 17 else names.RECORD, (), 0) for r in range(2, 24)], read
    grid = Grid(tab_from_json({"name": "T", "rows": [["Count"], [1], [2], [3]]}))
    cells = [grid.rows[r][1] for r in (2, 3, 4)]
    assert not _type_column(Column(position=0, col=1, letter="A", name="Count"), cells, [], "T")


def test_a_line_that_numbers_the_columns_names_none_of_them():
    """The IRS's excise taxes (fresh dev FD-0422, 2026-12-03) print 1, 2, 3 ... under the header, a number per column;
    the numbers joined the names ("2015 32"), and no year column read as its year. A header line of whole numbers, each
    one more per column, numbers the columns where the lines above already name each of them apart. Contrastive: under
    "Week" spanning them all, the numbers are the names. Negative: a line of figures that do not count up."""
    rows = [["Type", "2015", "2016", "2017", "2018", "2019"], ["", 1, 2, 3, 4, 5], ["Beer", 10, 11, 12, 13, 14], ["Wine", 20, 21, 22, 23, 24]]
    model = _tab_heads(rows, {1, 2})
    assert [c.name for c in model.tables[0].columns] == ["Type", "2015", "2016", "2017", "2018", "2019"], [c.name for c in model.tables[0].columns]
    rows = [["Team", "Week", "", "", "", ""], ["", 1, 2, 3, 4, 5], ["Ann", 10, 11, 12, 13, 14], ["Bob", 20, 21, 22, 23, 24]]
    model = _tab_heads(rows, {1, 2})     # "Week" carries right over the columns the line below names
    names = [c.name for c in model.tables[0].columns]
    assert len(set(names)) == len(names) and all(any(str(n) in name for name in names) for n in (1, 2, 3, 4, 5)), names
    rows = [["Type", "2015", "2016", "2017", "2018", "2019"], ["", 1, 2, 4, 8, 16], ["Beer", 10, 11, 12, 13, 14], ["Wine", 20, 21, 22, 23, 24]]
    model = _tab_heads(rows, {1, 2})
    assert [c.name for c in model.tables[0].columns][1:] == ["2015 1", "2016 2", "2017 4", "2018 8", "2019 16"], [c.name for c in model.tables[0].columns]


def test_titles_with_one_cell_a_block_part_side_by_side_blocks():
    # Phase 2, 18.2: a sparse title above a repeated header is a band of its own block, with no gutter between the blocks.
    def block(hub, base):
        return [[f"{hub} PURCHASES", "", "", f"{hub} SALES", "", ""], ["", "MW", "PRICE", "", "MW", "PRICE"]] + [[f"c{i}", base + i, 1.5, f"s{i}", base - i, 2.5] for i in range(4)]

    rows = block("COB", 10) + [[]] + block("MIDC", 20) + [[]] + block("PV", 30)
    model = _tab_heads(rows, {1, 2, 8, 9, 15, 16})
    assert len(model.tables) == 2
    left, right = model.tables
    assert [c.letter for c in left.columns] == ["A", "B", "C"] and [c.letter for c in right.columns] == ["D", "E", "F"]
    assert [text for _, text in left.bands] == ["COB PURCHASES", "MIDC PURCHASES", "PV PURCHASES"]
    assert [text for _, text in right.bands] == ["COB SALES", "MIDC SALES", "PV SALES"]
    assert left.lines[-1].section == ("PV PURCHASES",) and right.lines[0].section == ("COB SALES",) and left.columns[1].path == ("MW",)


def test_titles_over_blocks_that_share_the_line_labels_are_a_header_level():
    """HiTab's tables by sex (dev, 2026-12-04): "women" and "men" each over sample size, % and a confidence interval,
    the characteristic on the left of both. The title rule cut them into two tables, a table of women and one of men,
    and "which gender were more likely to ..." compared nothing: 8 of the 21 dev misses on such tables asked which of
    two titled blocks is higher. Blocks that share the line labels left of them hold the same lines, so the titles are
    a level of one table's header. Contrastive: blocks each with a key column of its own stay two lists
    (test_titles_with_one_cell_a_block_part_side_by_side_blocks). Negative: blocks nothing names apart stay blocks."""
    rows = [["", "women", "", "", "men", "", ""], ["", "number", "%", "rate", "number", "%", "rate"],
            ["hypertensive", 1720, 21.5, 3.1, 1832, 24.5, 3.4], ["diabetic", 900, 8.1, 1.2, 950, 9.2, 1.5], ["smoker", 1100, 13.2, 2.0, 1300, 16.4, 2.2]]
    merges = [{"s": {"r": 0, "c": 1}, "e": {"r": 0, "c": 3}}, {"s": {"r": 0, "c": 4}, "e": {"r": 0, "c": 6}}]
    model = _tab_heads(rows, {1, 2}, merges=merges)
    assert len(model.tables) == 1, [[c.name for c in t.columns] for t in model.tables]
    table = model.tables[0]
    assert [c.name for c in table.columns][1:] == ["women number", "women %", "women rate", "men number", "men %", "men rate"], [c.name for c in table.columns]
    assert table.columns[2].path == ("women", "%") and table.columns[5].path == ("men", "%")
    assert [line.cells[0].value for line in table.lines if line.cells] == ["hypertensive", "diabetic", "smoker"]
    # Negative: the same blocks with nothing above them naming them apart stay blocks.
    model = _tab_heads(rows[1:], {1})
    assert len(model.tables) == 2, [[c.name for c in t.columns] for t in model.tables]


def test_each_side_by_side_list_has_its_own_bands():
    # Phase 2, 13.1: in lists of accounts under people, the person with an extension heads the accounts under them, per list.
    rows = [["Settlements", "Ext.", "", "Upstream", "Ext."]]
    for i in range(1, 4):
        rows += [[f"Team {i}", 3000 + i, "", f"Person {i}", 4000 + i], ["", "", "", f"Account {i}a", ""], ["", "", "", f"Account {i}b", ""], ["", "", "", f"Account {i}c", ""]]
    model = _tab_heads(rows, {1})
    upstream = model.tables[1]
    assert [text for _, text in upstream.bands] == ["Person 1", "Person 2", "Person 3"]
    assert {line.row: line.section for line in upstream.lines}[7] == ("Person 2",)
    assert not model.tables[0].bands


def test_a_lone_label_between_a_total_and_figures_is_a_band():
    # Phase 2, 31.1: a month alone on its line in the key column, after the last block's total and over the next block's figures, stayed a record.
    rows = [["Item", "Amt", "Net"], [], ["July '00"], ["run", 2.5, 3.5], ["more", 4.5, 5.5], ["", 7.0, 9.0], ["Aug"], ["run", 1.5, 2.5], ["more", 3.5, 4.5], ["", 5.0, 7.0], ["Sep"], ["run", 6.5, 7.5], ["more", 8.5, 9.5]]
    formulas = [[5, 1, "=SUM(B4:B5)"], [5, 2, "=SUM(C4:C5)"], [9, 1, "=SUM(B8:B9)"], [9, 2, "=SUM(C8:C9)"]]
    table = _tab_heads(rows, {1}, formulas=formulas).tables[0]
    assert [text for _, text in table.bands] == ["July '00", "Aug", "Sep"]
    assert {line.row: line.section for line in table.lines}[8] == ("Aug",)


def test_a_lone_label_where_a_band_stands_is_its_sibling():
    # Fresh dev FD-0424, 2026-12-01: a press release's flat CSV, its regions lines of their own with no gap, style or
    # subtotal. "Northeast" stood over the header's code line and was a band; "South Atlantic" and "West", in the same
    # column over their states' figures, stayed records, and "the states of the South Atlantic region" could not be read.
    rows = [["Region And State", "Stations", "Miles"], ["Northeast"], ["", "STATIONS", "CMILES"], ["Connecticut", 5, 139], ["Maine", 71, 536],
            ["Vermont", 12, 260], ["South Atlantic"], ["Delaware", 11, 115], ["Florida", 90, 2373], ["Georgia", 51, 1736], ["West"], ["Alaska", 37, 110],
            ["Arizona", 79, 1145], ["Utah", 3, 654]]
    tab = _tab_heads(rows, {1, 3})
    table = next(t for t in tab.tables if t.lines)
    sections = {line.row: line.section for line in table.lines}
    assert sections[8] == ("South Atlantic",) and sections[13] == ("West",), sections
    assert 7 not in sections and 11 not in sections, "a band is no record"
    # negative: with no band in the sheet, a lone label over figures stays a record (a name with its figures blank)
    rows = [["State", "Stations", "Miles"], ["Connecticut", 5, 139], ["Maine", 71, 536], ["Vermont"], ["Delaware", 11, 115], ["Florida", 90, 2373]]
    table = _tab_heads(rows, {1}).tables[0]
    assert 4 in {line.row for line in table.lines} and not table.bands


def test_a_code_line_under_the_first_band_continues_the_header():
    # Fresh dev FD-0424..FD-0429, 2026-12-01: FHWA's traffic tables, as the Sheets sidebar sends them. The names
    # ("Vehicle-Miles (Millions)"), a blank line, the first region's band ("Northeast"), then a line of codes
    # ("STATIONS | CMILES | ... | INDEX", one code more than the names) over the states. The code line opened a table of
    # its own named "Northeast", and the names' table kept no line.
    rows = [["Region And State", "Stations", "Miles", "Change", "Revised"], [], ["Northeast"], ["", "STATIONS", "CMILES", "CCHANGE", "PCMILES", "INDEX"],
            ["Connecticut", 5, 139, 2.1, 164, 1], ["Maine", 71, 536, 1.2, 620, 2], ["Vermont", 12, 260, -0.8, 284, 3], ["South Atlantic"],
            ["Delaware", 11, 115, 0.5, 120, 4], ["Florida", 90, 2373, 1.9, 2400, 5], ["Georgia", 51, 1736, 2.2, 1800, 6]]
    tab = _tab_heads(rows, {1, 4})
    table = next(t for t in tab.tables if t.lines)
    assert [c.name for c in table.columns] == ["Region And State", "Stations", "Miles CMILES", "Change CCHANGE", "Revised PCMILES", "INDEX"], [c.name for c in table.columns]
    assert table.header_rows == (1, 4) and len(table.lines) == 6
    sections = {line.row: line.section for line in table.lines}
    assert sections[5] == ("Northeast",) and sections[10] == ("South Atlantic",), sections
    # negative: a line naming other columns under a band is another table's header
    rows = [["Pipe", "Vol"], [], ["Trading"], ["", "", "Trader", "Desk", "Pnl"], ["", "", "x", "d1", 1], ["", "", "y", "d2", 2], ["", "", "z", "d3", 3]]
    tab = _tab_heads(rows, {1, 4})
    assert [c.name for c in next(t for t in tab.tables if t.lines).columns] == ["Trader", "Desk", "Pnl"]


def test_a_lone_label_inside_the_header_is_the_first_band():
    # Fresh dev FD-0424..FD-0429, 2026-12-01: the same tables read whole. "Northeast", bold as the regions under it, sat
    # between the names and the code line, one header block; it was read as part of every column's name ("Miles
    # Northeast CMILES") and the Northeast states stood under no region.
    rows = [["Region And State", "Stations", "Miles"], ["Northeast"], ["", "STATIONS", "CMILES"], ["Connecticut", 5, 139], ["Maine", 71, 536],
            ["Vermont", 12, 260], ["South Atlantic"], ["Delaware", 11, 115], ["Florida", 90, 2373], ["Georgia", 51, 1736]]
    styles = [[1, 1, 1, 0, 0], [6, 1, 1, 0, 0]]
    table = _tab_heads(rows, {1, 2, 3}, rowStyles=styles).tables[0]
    assert [c.name for c in table.columns] == ["Region And State", "Stations", "Miles CMILES"], [c.name for c in table.columns]
    assert [text for _, text in table.bands] == ["Northeast", "South Atlantic"]
    assert {line.row: line.section for line in table.lines}[4] == ("Northeast",)
    # negative: a lone units line over a measure column, not the bands' column, stays a name
    rows = [["Region", "Sales", "Cost"], ["", "(USD)"], ["", "Q1", "Q1"], ["East", 5, 3], ["West", 7, 2], ["North"], ["Ohio", 4, 1], ["Iowa", 6, 2]]
    table = _tab_heads(rows, {1, 2, 3}, rowStyles=[[5, 1, 1, 0, 0]]).tables[0]
    assert table.columns[1].name == "Sales (USD) Q1", [c.name for c in table.columns]


def test_a_block_beside_a_line_or_two_across_a_gutter_is_its_own_table():
    # Fresh dev FD-0426, FD-0427, 2026-12-01: right of two states' lines, across blank columns, FHWA set the national
    # totals under their own codes ("CMILES | PMILES" over 57253 | 56133). They were read as the table's columns Q to W,
    # and "the total travel of the states where it declined" summed R where V is below S.
    rows = [["State", "Stations", "Miles"]] + [[f"State {i}", i, 100 + i] for i in range(1, 13)]
    rows[6] = rows[6] + ["", "", "CMILES", "PMILES"]
    rows[7] = rows[7] + ["", "", 57253, 56133]
    model = _tab_heads(rows, {1})
    main, side = model.tables
    assert [c.name for c in main.columns] == ["State", "Stations", "Miles"] and len(main.lines) == 12
    assert [c.name for c in side.columns] == ["CMILES", "PMILES"] and [sorted(c.value for c in line.cells.values()) for line in side.lines] == [[56133, 57253]]
    assert side.columns[0].letter == "F"
    # negative: an unnamed column across a gutter filled on most lines stays the table's
    rows = [["State", "Stations", "Miles"]] + [[f"State {i}", i, 100 + i, "", f"note {i}"] for i in range(1, 13)]
    model = _tab_heads(rows, {1})
    assert len(model.tables) == 1 and len(model.tables[0].columns) == 4


def test_a_total_over_two_lines_ties_its_sums_beside_its_means():
    # Fresh dev FD-0378..FD-0381, 2026-12-01: census regions over their divisions, buildings and floorspace added, the
    # mean size and the share not. Only the region of three divisions was read as their total; the regions of two
    # stayed records, and "the nine census divisions" counted regions with them.
    rows = [["Region", "Buildings", "Floorspace", "Mean size", "Share"], ["Census region"],
            ["Northeast", 793, 15951, 20.1, 64], ["New England", 275, 3749, 13.6, 75], ["Middle Atlantic", 518, 12202, 23.6, 59],
            ["Midwest", 1719, 25932, 15.1, 62], ["East North Central", 1110, 17561, 15.8, 62], ["West North Central", 609, 8372, 13.7, 60],
            ["South", 2143, 34907, 16.3, 60], ["South Atlantic", 1034, 17923, 17.3, 58], ["East South Central", 347, 5404, 15.6, 59],
            ["West South Central", 762, 11580, 15.2, 63]]
    table = _tab_heads(rows, {1}).tables[0]
    assert sorted(line.row for line in table.printed) == [3, 6, 9], [line.row for line in table.printed]
    assert {line.row: line.section[-1:] for line in table.lines}[5] == ("Northeast",)
    # negative: a pair whose small figures add up once is no total (one tie, the others apart)
    rows = [["Team", "Gold", "Silver", "Bronze"], ["A", 3, 2, 9], ["B", 1, 5, 2], ["C", 2, 7, 1], ["D", 4, 1, 1]]
    assert not _tab_heads(rows, {1}).tables[0].printed


def test_axes_cross_spacers_and_totals_and_reach_flag_columns():
    # Phase 2, 6.1: books under no shared label, a total between them and spacers around: peers no axis stated.
    # Phase 2, 1.1: agreement columns marked Y and N.
    rows = [["Deal", "Entity", "Master", "Omnibus", "Netting", "Letter", "Date"], ["a", "ENA", "N", "Y", "N", "N", "n/a"], ["b", "EPMI", "N", "Y", "N", "Y", "n/a"], ["c", "ENA", "Y", "Y", "N", "N", "n/a"]]
    table = _tab_heads(rows, {1}).tables[0]
    assert [(a.kind, a.positions) for a in table.axes] == [(names.AXIS_FLAG, (2, 3, 4, 5))]
    # Phase 2, 53.3: a month with nothing in it yet is still a month of the axis.
    rows = [["Day", "2019-01", "2019-02", "2019-03", "2019-04"], [1, "", "", 8.5, 7.5], [2, "", "", 6.5, 5.5], [3, "", "", 4.5, 3.5]]
    table = _tab_heads(rows, {1}).tables[0]
    assert [(a.kind, a.positions) for a in table.axes] == [(AXIS_PERIOD, (1, 2, 3, 4))]


def test_a_spacer_column_does_not_part_labels_from_their_figures():
    # F7: labels A:C and figures E:H across a spacer, on the same lines, became two tables, so no question could filter by quarter and sum value; line labels were parted from their figures.
    rows = [["Deal", "", "Quarter", "", "Team", "Region", "", "Value"]]
    rows += [[f"D{i}", "", "Q1", "", f"T{i}", "East", "", i * 10] for i in range(1, 7)]
    rows += [["TOTAL DEALS", "", "", "", "", "", "", 210]]
    model = _tab(rows, formulas=[[7, 7, "=SUM(H2:H7)"]])
    assert len(model.tables) == 1
    table = model.tables[0]
    assert [c.name for c in table.columns] == ["Deal", "Quarter", "Team", "Region", "Value"]
    assert table.printed[0].label == "TOTAL DEALS" and table.printed[0].cells[4].value == 210


def test_statistic_lines_under_a_date_key_are_printed():
    # F5: Sum and Average under a date column stayed records: top-row answered the Sum line and a sum doubled.
    rows = [["Dates", "Price", "Volume"]] + [[36892 + i, 2.0 + i, 10.0] for i in range(10)] + [["Sum", 65.0, 100.0], ["Average", 6.5, 10.0], ["Maximum", 11.0, 10.0]]
    model = _tab_heads(rows, {1}, columnFormats=[{"f": "mm/dd/yy"}])
    table = model.tables[0]
    assert len(table.lines) == 10 and sum(line.cells[1].value for line in table.lines) == 65.0
    assert [line.label for line in table.printed] == ["Sum", "Average", "Maximum"]
    assert set(table.printed[0].signals) & {names.S_STRAY_KEY, names.S_ARITHMETIC_TIE} and model.lines[11].role in (SUBTOTAL, TOTAL)
    # Under a text key a line whose figure is its column's sum is printed by that arithmetic; no word is read.
    rows = [["Hub", "Price"]] + [[f"h{i}", 2.0 + i] for i in range(10)] + [["Sum", 65.0]]
    assert len(_tab(rows).tables[0].lines) == 10
    # A record whose date is not written fills the text columns as records do: it stays a record (2026-12-23: a sheet
    # of 8,020 reviews, one dated "NaT", answered 8,019 to "how many reviews are there"). A statistic under the same
    # table names nothing in them and is still printed.
    rows = ([["Posted", "Country", "Company", "Stars"]] + [[36892 + i, "GB", "Wise", 5.0] for i in range(6)] + [["TBD", "GR", "Wise", 4.0]]
            + [[36900 + i, "US", "Stripe", 3.0] for i in range(6)] + [["Average", None, None, 4.0]])
    table = _tab_heads(rows, {1}, columnFormats=[{"f": "mm/dd/yy"}]).tables[0]
    assert len(table.lines) == 13 and [line.label for line in table.printed] == ["Average"], ([line.label for line in table.printed], len(table.lines))
    rows = [["Hub", "Price"]] + [[f"h{i}", 2.0 + i] for i in range(10)] + [["Sum", 64.0]]
    assert len(_tab(rows).tables[0].lines) == 11


def test_a_repeated_block_that_differs_opens_a_section():
    # F8: hubs named on repeated header lines went to repeated rows with no section, so every record sat under the first hub's name.
    def block(hub, base):
        return [[f"{hub} PURCHASES", "", ""], ["", "MW", "PRICE"]] + [[f"c{i}", base + i, 1.5] for i in range(4)]

    rows = block("COB", 10) + [[]] + block("MIDC", 20) + [[]] + block("PV", 30)
    table = _tab_heads(rows, {1, 2, 8, 9, 15, 16}).tables[0]
    assert table.repeated_header_rows == (8, 9, 15, 16)
    assert [line.section for line in table.lines if line.row in (3, 10, 17)] == [("COB PURCHASES",), ("MIDC PURCHASES",), ("PV PURCHASES",)]
    assert [c.path for c in table.columns if c.letter in ("B", "C")] == [("MW",), ("PRICE",)], "the first hub is the first block's section, not part of a column's name"
    assert [text for _, text in table.bands] == ["COB PURCHASES", "MIDC PURCHASES", "PV PURCHASES"]


def test_a_repeat_after_a_band_keeps_the_bands_section():
    rows = [["ALPHA"], [], ["Area", "Device", "Amt"]] + [[f"a{i}", f"d{i}", i] for i in range(1, 6)] + [[], ["ESTATE"], [], ["Area", "Device name", "Amt"]] + [[f"e{i}", f"f{i}", i] for i in range(1, 6)]
    styles = [[0, 1, 1, 0, 0], [9, 1, 1, 0, 0]]
    table = _tab_heads(rows, {3, 12}, rowStyles=styles).tables[0]
    assert table.repeated_header_rows == (12,) and {line.section for line in table.lines if line.row > 12} == {("ESTATE",)}


def test_bands_under_a_titled_block_stand_under_its_title():
    # The Census Bureau's construction tables (fresh dev, 2026-11-29): "Table 5a - Seasonally adjusted" over the header,
    # "Table 5b - Not seasonally adjusted" over the header again, and in each a year band over its months. Each year band
    # replaced the block's title, so "the unadjusted figures for July 2026" could not tell the two Julys apart.
    head = ["Period", "Total", "One unit", "Two units"]
    rows = ([["Table 5a - Seasonally adjusted"], head, [], ["2025"], ["October", 140.0, 100.0, 40.0], ["November", 144.0, 101.0, 43.0], [],
             ["2026"], ["January", 143.0, 93.0, 50.0], ["February", 132.0, 92.0, 40.0], [], ["Table 5b - Not seasonally adjusted"], head, [],
             ["2025"], ["October", 12.3, 8.9, 3.4], ["November", 11.8, 8.4, 3.4], [], ["2026"], ["January", 9.8, 6.2, 3.6], ["February", 9.5, 6.7, 2.8]])
    table = _tab(rows).tables[0]
    sections = {line.row: line.section for line in table.lines}
    assert sections[5] == ("Table 5a - Seasonally adjusted", "2025") and sections[9] == ("Table 5a - Seasonally adjusted", "2026")
    assert sections[16] == ("Table 5b - Not seasonally adjusted", "2025") and sections[20] == ("Table 5b - Not seasonally adjusted", "2026")


def test_the_lone_title_over_a_header_is_the_first_band():
    # F9: the first section sits above the header and reads as a title, so "the NEWCO section" found nothing.
    rows = [["NEWCO"], [], ["Area", "Amt"]] + [[f"a{i}", i] for i in range(1, 5)] + [["ESTATE"]] + [[f"e{i}", i] for i in range(1, 5)]
    styles = [[0, 1, 1, 0, 0], [7, 1, 1, 0, 0]]
    model = _tab_heads(rows, {3}, rowStyles=styles)
    table = model.tables[0]
    assert [line.section for line in table.lines][:1] == [("NEWCO",)] and table.lines[-1].section == ("ESTATE",)
    assert [text for _, text in table.bands] == ["NEWCO", "ESTATE"]
    assert [t[1] for t in table.context.titles] == ["NEWCO"]
    # Read as the header's upper line by the model, it is still the first band, and names no column.
    both = _tab_heads(rows, {1, 3}, rowStyles=styles).tables[0]
    both_upper = _tab_heads(rows[:1] + rows[2:], {1, 2}, rowStyles=[[0, 1, 1, 0, 0], [6, 1, 1, 0, 0]]).tables[0]
    assert both.lines[0].section == ("NEWCO",) and both_upper.lines[0].section == ("NEWCO",) and both_upper.header_rows == (2,) and [c.name for c in both_upper.columns] == ["Area", "Amt"]
    # A title that looks nothing like the bands is only a title.
    table = _tab_heads(rows, {3}, rowStyles=[[7, 1, 1, 0, 0]]).tables[0]
    assert table.lines[0].section == () and table.lines[-1].section == ("ESTATE",)


def test_text_records_after_a_dated_title_stay_records():
    # F10: a date in a title counted as the table's last figure, so every wordy record under the header became a note in no table.
    rows = [["Report", 36892], [], ["Company", "City"], ["Enron Power Marketing Incorporated of Houston Texas", "Houston"], ["Duke", "Charlotte"], ["Calpine Corporation of San Jose in California", "San Jose"], ["Dynegy", "Houston"], ["Reliant", "Houston"]]
    model = _tab_heads(rows, {3}, columnFormats=[{"f": "General"}, {"f": "mm/dd/yy"}])
    assert model.tables[0].header_rows == (3,) and [line.row for line in model.tables[0].lines] == [4, 5, 6, 7, 8]
    rows = [["Name", "City", "Amt"], ["a", "x", 1], ["b", "y", 2], ["c", "z", 3], ["d", "x", ""], ["e", "y", ""], ["Prepared on the last day of the month by the desk"]]
    model = _tab(rows)
    assert [line.row for line in model.tables[0].lines] == [2, 3, 4, 5, 6] and _roles(model)[7] == NOTE


def test_a_last_record_with_a_long_name_and_no_figure_stays_a_record():
    """A contracts export ends on a line with a blank notice period and a file name of 68 characters: a line after the
    last figures filling two of three columns, with text over 60 characters, was read as a note under the table, and
    "number of contracts" counted 182 of 183. A line holding a text the records above hold in the same column
    ("termination") is one of them; a note under the table shares no value with them and stays a note."""
    name = "KUBIENT,INC_07_02_2020-EX-10.14-MASTER SERVICES AGREEMENT_Part1.pdf"
    rows = [["contract_name", "notice_days", "clause_type"], ["Alpha.pdf", 30, "termination"], ["Beta.pdf", 60, "renewal"],
            ["Gamma.pdf", 90, "termination"], ["Delta.pdf", "", "renewal"], [name, "", "termination"]]
    model = _tab(rows)
    assert [line.row for line in model.tables[0].lines] == [2, 3, 4, 5, 6]
    model = _tab(rows + [["Prepared on the last day of the month by the contracts desk of the legal team", "", "see the index"]])
    assert [line.row for line in model.tables[0].lines] == [2, 3, 4, 5, 6] and _roles(model)[7] == NOTE


def test_a_solid_block_ending_early_does_not_fill_down():
    # F3: a column filled on the first lines and blank after gave thousands of lines a value they never had.
    rows = [["ID", "Book", "Desk", "Amt"]] + [[f"i{k}", "P", "D", k] for k in range(1, 6)] + [[f"i{k}", "", "", k] for k in range(6, 30)]
    table = _tab(rows).tables[0]
    assert not any(c.role == SECTION_LABEL for c in table.columns)
    assert sum(1 for line in table.lines if 1 in line.cells) == 5
    rows = [["Book", "ID", "Amt"]] + [["P", f"i{k}", k] for k in range(1, 6)] + [["", f"i{k}", k] for k in range(6, 30)]
    table = _tab(rows).tables[0]
    assert not any(c.role == SECTION_LABEL for c in table.columns) and sum(1 for line in table.lines if 0 in line.cells) == 5


def test_a_sparse_comment_right_of_a_full_key_does_not_fill_down():
    # F3: a comment filled down onto other people's lines.
    rows = [["Name", "Comment", "Amount"], ["a", "check this", 1], ["b", "", 2], ["c", "", 3], ["d", "", 4], ["e", "late", 5], ["f", "", 6], ["g", "", 7], ["h", "", 8]]
    table = _tab(rows).tables[0]
    assert sum(1 for line in table.lines if 1 in line.cells) == 2 and table.columns[1].role != SECTION_LABEL


def test_continuation_lines_take_no_label():
    # F3: a record's further lines hold one text cell; filling its labels made a count off by four.
    rows = [["Org", "Type", "Vol", "Point"]]
    for i in range(1, 9):
        rows += [[f"Org{i}", "P", i * 100, f"pt{i}"], ["", "", "", f"pt{i}b"], ["", "", "", f"pt{i}c"], ["", "", "", f"pt{i}d"]]
    table = _tab(rows).tables[0]
    assert sum(1 for line in table.lines if 1 in line.cells) == 8 and table.columns[1].role != SECTION_LABEL
    filled = _tab([["Book", "Trader", "Amt"], ["West", "a", 1], ["", "b", 2], ["", "c", 3], ["East", "d", 4], ["", "e", 5], ["", "f", 6]]).tables[0]
    assert names.S_FILLED_DOWN in filled.lines[1].signals and names.S_FILLED_DOWN not in filled.lines[0].signals


def test_a_family_says_how_much_its_members_repeat_each_other():
    # F1: one list sorted two ways, and a tab that is the sum of two others, merge on column names; adding across them doubles.
    def tab(name, lines):
        return {"name": name, "rows": [["Deal", "Vol"]] + [[f"d{i}", i] for i in lines]}

    book = compile_workbook(workbook_from_json({"name": "w", "tabs": [tab("All", range(1, 21)), tab("Financial", range(1, 11)), tab("Physical", range(11, 21))]}))
    family = book.families[0]
    assert sum(line.cells[2].value for line in family.table.lines) == 2 * sum(range(1, 21))
    assert family.adds_twice
    by_member = {m.member: m for m in family.overlap}
    assert by_member["All"].repeated == 1.0 and by_member["Financial"].inside == ("All",) and by_member["All"].inside == ()
    # Day tabs of one template merge and do not repeat.
    def day(name, base):
        return {"name": name, "rows": [["Deal", "Vol"]] + [[f"d{i}", base + i] for i in range(12)]}

    book = compile_workbook(workbook_from_json({"name": "w", "tabs": [day("Jan 01", 100), day("Jan 02", 200), day("Jan 03", 300)]}))
    assert len(book.families) == 1 and not book.families[0].adds_twice and book.families[0].overlap[0].repeated == 0.0
    assert len(book.families[0].table.lines) == 36


def test_a_date_from_the_clock_is_no_as_of():
    # F11: =TODAY() read as the table's as-of date: a workbook of 2001 read 2014, and in a live sheet it moves every day.
    assert classify("=TODAY()", 1, 1).kind == names.FX_VOLATILE and classify("=NOW()-1", 1, 1).kind == names.FX_VOLATILE and classify('="as of "&TEXT(TODAY(),"m/d/y")', 1, 1).kind == names.FX_VOLATILE
    assert classify("=DATE(2001,1,1)", 1, 1).kind == "date"
    rows = [["Report", 41886], [], ["Pipe", "Vol"], ["a", 1], ["b", 2], ["c", 3]]
    formats = [{"f": "General"}, {"f": "mm/dd/yy"}]
    table = _tab_heads(rows, {3}, columnFormats=formats, formulas=[[0, 1, "=TODAY()"]]).tables[0]
    assert table.context.as_of is None and table.context.as_of_address == ""
    assert _tab_heads(rows, {3}, columnFormats=formats).tables[0].context.as_of_address == "B1"


def test_an_unchanged_sheet_keeps_its_hash_and_its_model():
    # N11, F11: a clock cell moves the hash daily; a host's budget must not change the model.
    from engine.sheet import payload as wire

    def raw(today, styles=None, **more):
        tab = {"name": "S", "rows": [["Report", today], [], ["Pipe", "Vol"], ["a", 1], ["b", 2], ["c", 3]], "columnFormats": [{"f": "General"}, {"f": "mm/dd/yy"}], "formulas": [[0, 1, "=TODAY()"]]}
        if styles is not None:
            tab["rowStyles"] = styles
        tab.update(more)
        return tab

    assert wire.tab_hash(tab_from_json(raw(41886))) == wire.tab_hash(tab_from_json(raw(45000)))
    assert wire.tab_hash(tab_from_json({**raw(41886), "rows": [["Report", 41886], [], ["Pipe", "Vol"], ["a", 9], ["b", 2], ["c", 3]]})) != wire.tab_hash(tab_from_json(raw(41886)))
    read = tab_from_json(raw(41886, [[2, 2, 2, 0, 0]]))
    none = tab_from_json(raw(41886, [[2, 2, 2, 0, 0]], styleRead=False))
    assert read.style_read and not none.style_read and not none.row_styles and wire.tab_hash(read) != wire.tab_hash(none)
    assert compile_tab(none).style_read is False
    # Above the limit the style sent does not count, so a clock cannot change what a host's reading gives.
    limit, wire.STYLE_CELL_LIMIT = wire.STYLE_CELL_LIMIT, 3
    try:
        big_with = tab_from_json(raw(41886, [[2, 2, 2, 0, 0]]))
        big_without = tab_from_json(raw(41886, [], styleRead=False))
    finally:
        wire.STYLE_CELL_LIMIT = limit
    assert not big_with.style_read and repr(compile_tab(big_with)) == repr(compile_tab(big_without))


def test_an_axis_holds_one_grain_and_no_totals():
    # F12: months and quarters in one axis, a typed total as a peer: top_col always answered a total.
    rows = [["Pipe", "2019-01", "2019-02", "2019-03", "Q1 19", "2019-04", "2019-05", "2019-06", "Q2 19", "2019"], ["a", 1, 2, 3, 6, 1, 1, 1, 3, 9], ["b", 2, 2, 2, 6, 2, 2, 2, 6, 12], ["c", 3, 3, 3, 9, 3, 3, 3, 9, 18]]
    table = _tab(rows).tables[0]
    assert [(a.kind, a.positions) for a in table.axes] == [(AXIS_PERIOD, (1, 2, 3, 5, 6, 7))]
    assert table.columns[4].role != PEER and table.columns[9].role != PEER
    rows = [["", "Actual", "", "", ""], ["Pipe", "Gas", "Oil", "Power", "Total"], ["a", 2, 1, 3, 6], ["b", 4, 9, 6, 19], ["c", 7, 3, 9, 19]]
    table = _tab_heads(rows, {1, 2}, merges=[{"s": {"r": 0, "c": 1}, "e": {"r": 0, "c": 4}}]).tables[0]
    assert [a.positions for a in table.axes] == [(1, 2, 3)] and table.columns[4].role == ROW_TOTAL
    # A column that adds up the others under no total word.
    rows = [["", "Actual", "", "", ""], ["Pipe", "Gas", "Oil", "Power", "All"], ["a", 2, 1, 3, 6], ["b", 4, 9, 6, 19], ["c", 7, 3, 9, 19]]
    table = _tab_heads(rows, {1, 2}, merges=[{"s": {"r": 0, "c": 1}, "e": {"r": 0, "c": 4}}]).tables[0]
    assert [a.positions for a in table.axes] == [(1, 2, 3)] and table.columns[4].role == ROW_TOTAL


def test_a_group_axis_needs_one_format():
    # F12: currency beside percents under one label read as peers.
    rows = [["", "2001 Actual", "", ""], ["Pipe", "Volume", "Price", "Share"], ["a", 2, 1.5, 0.1], ["b", 4, 2.5, 0.2], ["c", 7, 3.5, 0.3]]
    formats = [{"f": "General"}, {"f": "#,##0"}, {"f": "$#,##0.00"}, {"f": "0%"}]
    table = _tab_heads(rows, {1, 2}, columnFormats=formats, merges=[{"s": {"r": 0, "c": 1}, "e": {"r": 0, "c": 3}}]).tables[0]
    assert not table.axes and all(c.role != PEER for c in table.columns)


def test_a_tall_merge_over_a_number_is_one_figure():
    # N13: a tall merge over a number repeated it on every line, and a sum read it each time.
    rows = [["Pipe", "Item", "Cap"], ["a", "x", 100], ["a", "y", ""], ["a", "z", ""], ["b", "x", 50], ["b", "y", ""], ["b", "z", ""]]
    table = _tab(rows, merges=[{"s": {"r": 1, "c": 2}, "e": {"r": 3, "c": 2}}, {"s": {"r": 4, "c": 2}, "e": {"r": 6, "c": 2}}]).tables[0]
    assert sum(line.cells[2].value for line in table.lines if 2 in line.cells) == 150


def test_a_name_keeps_what_the_sheet_wrote():
    # N3: 7933047 was named 7.93305e+06 and "(1)" became -1, so a question's word no longer met it.
    rows = [["Pipe", 7933047, "(1)"], ["a", 1, 2], ["b", 3, 4], ["c", 5, 6]]
    table = _tab_heads(rows, {1}).tables[0]
    assert [c.name for c in table.columns] == ["Pipe", "7933047", "(1)"]


def test_a_chart_tab_and_empty_tabs_do_not_crash():
    book = compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": "Chart1", "sheetType": SHEET_CHART}, {"name": "Empty", "rows": []}, {"name": "Blank", "rows": [["", ""], ["", ""]]}, {"name": "One", "rows": [["only"]]}]}))
    assert [t.tables for t in book.tabs[:3]] == [[], [], []]
    assert book.tabs[0].sheet_type == SHEET_CHART and not book.families


def test_origin_shifts_addresses():
    table = _tab([["Pipe", "Vol"], ["a", 1], ["b", 2], ["c", 3]], origin={"r": 4, "c": 2}, formulas=[]).tables[0]
    assert table.header_rows == (5,) and table.columns[0].letter == "C"
    assert table.lines[0].cells[1].address == "D6"


def test_compile_is_deterministic():
    rows = [["Report"], [], ["Pipe", "Jan-01", "Feb-01", "Mar-01"], ["East"], ["a", 1, 2, 3], ["b", "#N/A", 5, 6], ["Total", 5, 7, 9], [], ["Trader", "Desk", "Pnl"], ["x", "d", 1], ["y", "d", 2], ["z", "e", 3]]
    first = repr(_tab(rows, formulas=[[6, 2, "=SUM(C5:C6)"]]))
    assert all(first == repr(_tab(rows, formulas=[[6, 2, "=SUM(C5:C6)"]])) for _ in range(3))


def test_every_fact_traces_to_a_cell():
    rows = [["Pipe", "Vol"], ["East"], ["a", 1], ["b", 2], ["Total", 3]]
    table = _tab(rows, rowStyles=[[1, 1, 1, 0, 0]]).tables[0]
    for line in table.lines + table.printed:
        assert all(cell.address.endswith(str(cell.row)) for cell in line.cells.values())
    assert table.columns[1].header_cells == ("B1",)


def test_header_decision_is_a_sum_over_named_features():
    grid = Grid(tab_from_json({"name": "S", "rows": CLEAN, "columnFormats": CLEAN_FORMATS}))
    facts = line_facts(grid)
    every = line_features(facts, grid)
    features = every[1]
    model = load_model()
    assert set(model["steps"]) <= set(FEATURES) and set(features) == set(FEATURES)
    parts = contributions(features)
    assert abs(model["base"] + sum(parts.values()) - header_score(features)) < 1e-9
    # The second reading is one too, over named coordinates of the first reading's scores.
    second = model["second"]
    assert set(second["steps"]) <= set(SECOND_FEATURES)
    values = second_features(facts, grid, {r: header_score(v, model) for r, v in every.items()})[1]
    assert values["score"] == header_score(features) and set(values) == set(SECOND_FEATURES)
    parts = contributions(values, second)
    assert abs(second["base"] + sum(parts.values()) - final_scores(facts, grid, every, model)[1]) < 1e-9


def test_the_line_model_artifact_is_small_pinned_and_retrains_the_same():
    import hashlib
    import json

    from engine.sheet.line_model import ARTIFACT
    from training.sheet.train import expand, fit, ranges

    with open(ARTIFACT, "rb") as source:
        data = source.read()
    assert b"\r" not in data and len(data) < 32_000
    manifest = json.load(open(os.path.join(os.path.dirname(ARTIFACT), "weights_manifest.json"), encoding="utf-8"))
    assert manifest["committed_artifacts"]["sheet_line_model.json"]["sha256"] == hashlib.sha256(data).hexdigest()
    rows = [[float(i % 7), float(i % 3)] for i in range(200)]
    targets = [int(i % 7 == 0) for i in range(200)]
    first, again = (fit(rows, targets, [1.0] * 200, 30, ("a", "b"), least_weight=0.1) for _ in range(2))
    assert first == again and first["steps"]["a"]["cuts"]
    assert expand(ranges({5, 1, 2, 3, 9})) == [1, 2, 3, 5, 9]


def test_training_labels_hold_row_numbers_and_hashes_only():
    import json

    from training.sheet.train import LABELS, expand

    labels = json.load(open(LABELS, encoding="utf-8"))["tabs"]
    assert {t["source"] for t in labels} == {"hand", "markup", "free"} and len(labels) > 1500
    for t in labels[:50] + labels[-50:]:
        assert set(t) == {"file", "tab", "source", "head", "other"} and len(t["file"]) == 16 and len(t["tab"]) == 16
        expand(t["head"]), expand(t["other"])


def test_xlsx_reader_builds_the_wire_payload():
    try:
        import openpyxl
        from openpyxl.styles import Font
    except ImportError:
        print("  SKIP  test_xlsx_reader_builds_the_wire_payload: openpyxl absent")
        return
    from engine.sheet.xlsx_reader import read_workbook

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["Pipe", "Date", "Vol"])
    ws["A1"].font = Font(bold=True)
    ws.append(["a", __import__("datetime").datetime(2001, 1, 1), 5])
    ws.append(["b", __import__("datetime").datetime(2001, 1, 2), 6])
    ws.append(["c", __import__("datetime").datetime(2001, 1, 3), 7])
    ws["D4"] = "=SUM(C2:C4)"
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = "A1:C4"
    ws.row_dimensions[3].hidden = True
    ws.column_dimensions["B"].hidden = True
    ws.merge_cells("F1:G1")
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "t.xlsx")
        wb.save(path)
        raw = read_workbook(path)
    tab = raw["tabs"][0]
    assert raw["name"] == "t.xlsx" and tab["name"] == "Data" and tab["sheetType"] == "grid"
    assert tab["rows"][1][1] == 36892 and tab["columnFormats"][1]["f"].lower().startswith("yy") and tab["formulas"] == [[3, 3, "=SUM(C2:C4)"]]
    assert tab["frozenRows"] == 1 and tab["autofilter"] == {"s": {"r": 0, "c": 0}, "e": {"r": 3, "c": 2}}
    assert tab["hiddenRows"] == [[2, 2]] and tab["hiddenColumns"] == [[1, 1]]
    assert tab["rowStyles"][0] == [0, 3, 1, 0, 0]
    assert tab["merges"] == [{"s": {"r": 0, "c": 5}, "e": {"r": 0, "c": 6}}]
    book = compile_workbook(workbook_from_json(raw))
    assert book.tabs[0].tables[0].columns[1].role == DATE and book.tabs[0].lines[0].role == HEADER


def _merge(r1, c1, r2, c2):
    """A merged region by its first and last cells, 1-based as the sheet counts, in the payload's 0-based form."""
    return {"s": {"r": r1 - 1, "c": c1 - 1}, "e": {"r": r2 - 1, "c": c2 - 1}}


def test_a_doubled_mark_is_no_value():
    # HiTab's tables (Statistics Canada) print ".." where a figure is not available; read as text, a line of them beside
    # one group's figures was taken for a header, and its figures named the columns of a second table ("59.5", "55").
    assert all(names.V_MARKER == _tab([["Name", "Rate"], ["a", mark], ["b", 2.0]]).tables[0].lines[0].cells[1].kind
               for mark in ("-", "--", "---", ".", "..", "...", "?", "??", "*", "**", "***"))
    head = ["", "%", "95% confidence interval", "", "%", "95% confidence interval", "", "%", "95% confidence interval", ""]
    rows = [["Prevalence of strong family network"], ["characteristics", "both sexes", "", "", "men", "", "", "women", "", ""], head,
            ["", "", "from", "to", "", "from", "to", "", "from", "to"], ["total", 54.0, 50.8, 57.2, 47.7, 43.3, 52.1, 59.5, 55.0, 63.7], ["sex"],
            ["men", 47.7, 43.3, 52.1] + [".."] * 6, ["women", 59.5, 55.0, 63.7] + [".."] * 6, ["age group"],
            ["45 to 54", 51.5, 46.4, 56.5, 44.8, 37.9, 52.0, 56.9, 50.2, 63.3], ["55 to 64", 50.7, 45.2, 56.2, 48.6, 41.2, 56.0, 52.7, 45.0, 60.3],
            ["65 or older", 65.6, 59.3, 71.4, 52.5, 43.2, 61.6, 77.6, 70.4, 83.4], ["aboriginal language"],
            ["speaks and/or understands well", 59.8, 47.2, 71.3, 58.4, 39.1, 75.4, 60.9, 44.7, 75.1], ["does not speak or understand well", 53.4, 50.0, 56.8, 47.0, 42.4, 51.7, 59.0, 54.3, 63.6]]
    merges = [_merge(*m) for m in ((1, 1, 1, 10), (2, 1, 4, 1), (2, 2, 2, 4), (2, 5, 2, 7), (2, 8, 2, 10), (3, 2, 4, 2), (3, 3, 3, 4), (3, 5, 4, 5), (3, 6, 3, 7),
                                   (3, 8, 4, 8), (3, 9, 3, 10), (6, 2, 6, 10), (9, 2, 9, 10), (13, 2, 13, 10))]
    indents = [[r, 3] for r in (6, 7, 9, 10, 11, 13, 14)]
    tables = _tab(rows, merges=merges, rowIndents=indents).tables
    assert len(tables) == 1 and [line.row for line in tables[0].lines if line.row in (7, 8, 10)] == [7, 8, 10], [(t.header_rows, [c.name for c in t.columns]) for t in tables]
    # A mark written four times, or two marks, is text.
    assert _tab([["Name", "Note"], ["a", "...."], ["b", "-?"]]).tables[0].lines[0].cells[1].kind == names.V_TEXT


def test_a_line_that_repeats_one_word_across_the_figures_is_a_record():
    # A line under a band whose every figure is withheld ("f", too unreliable to publish) read as a header, and opened a
    # second table whose columns were named "f", "f [C]", ...: the rest of the table lost its header.
    rows = [["Persons who reported driving"], ["selected characteristics", "on-road vehicle", "", "off-road vehicle", "", "all types", ""],
            ["", "number", "percent", "number", "percent", "number", "percent"], ["sex"], ["male", 483438, 7.5, 166899, 7.4, 579682, 8.8],
            ["female", 46904, 0.8, 16164, 1.1, 60721, 1.0], ["age group"], ["15 to 17 years", "f", "f", "f", "f", "f", "f"],
            ["18 to 24 years", 71788, 5.3, 31577, 6.2, 95466, 6.8], ["25 to 34 years", 134081, 6.4, 58864, 8.1, 166482, 7.8],
            ["35 to 44 years", 84856, 3.7, 33868, 4.9, 101548, 4.4], ["45 to 54 years", 103795, 4.6, 27539, 4.1, 124368, 5.5]]
    merges = [_merge(1, 1, 1, 7), _merge(2, 2, 2, 3), _merge(2, 4, 2, 5), _merge(2, 6, 2, 7), _merge(2, 1, 3, 1), _merge(4, 2, 4, 7), _merge(7, 2, 7, 7)]
    indents = [[r, 3] for r in (4, 5, 7, 8, 9, 10, 11)]     # the payload's rows count from 0
    tables = _tab(rows, merges=merges, rowIndents=indents).tables
    assert len(tables) == 1, [(t.header_rows, [c.name for c in t.columns]) for t in tables]
    table = tables[0]
    assert table.header_rows == (2, 3) and 8 in [line.row for line in table.lines] and "f" not in [c.name for c in table.columns]
    # Header lines under a first header that name each column apart still open a table of their own.
    second = [["Region", "Sales"], ["East", 10.0], ["West", 20.0], ["North", 30.0], [], ["Product", "Units", "Price"], ["pen", 3.0, 1.5], ["ink", 4.0, 2.5]]
    assert len(_tab_heads(second, {1, 6}).tables) == 2


def test_header_lines_one_merged_cell_joins_are_one_header():
    # A header whose first cell ("characteristic") is merged down over four lines, with "from" and "to" on the last under
    # "95% confidence interval": the two blank lines the merge covers parted the header, and the table had no line.
    rows = [["Prevalence of multiple sclerosis"], ["characteristic", "prevalence per 100,000", "95% confidence interval", ""], [], [], ["", "", "from", "to"],
            ["households"], ["total", 290.0, 258.0, 325.0], ["with children", 92.0, 71.0, 119.0], ["without children", 197.0, 175.0, 223.0],
            ["sex"], ["males", 159.0, 125.0, 201.0], ["females", 418.0, 367.0, 477.0]]
    merges = [_merge(1, 1, 1, 4), _merge(2, 1, 5, 1), _merge(2, 2, 5, 2), _merge(2, 3, 4, 4), _merge(6, 2, 6, 4), _merge(10, 2, 10, 4)]
    indents = [[6, 3], [7, 6], [8, 6], [9, 3], [10, 6], [11, 6]]
    tables = _tab(rows, merges=merges, rowIndents=indents).tables
    assert len(tables) == 1 and tables[0].header_rows == (2, 5), [(t.header_rows, len(t.lines)) for t in tables]
    assert [c.name for c in tables[0].columns][2:] == ["95% confidence interval from", "95% confidence interval to"]


def test_a_texts_share_of_digits_is_counted_without_a_pass_over_each_mark():
    """figure_share read a text mark by mark in Python, twice: 18 of the 48 seconds a sheet of 42,656 reviews took to
    compile (DataBench dev 061_Disneyland, 2026-12-16). A text of ASCII is counted in two passes of its bytes; the
    share is the same for every text, the spaces and digits outside ASCII read as before."""
    import time

    def by_mark(text):
        marks = [mark for mark in text if not mark.isspace()]
        return sum(mark.isdigit() for mark in marks) / len(marks) if marks else 0.0

    texts = ["", " \t\n", "3–2", "W 55-7", "12.9 (55.2)", "Apollo 13", "1996-97", "a\x1cb\x1d1\x1e2\x1f3", "\x0b7\x0c", "10\xa0000", "x² + 3",
             "٣ من ٥", "１２３ ４５", "1\u20282", "\u3000", "no figure at all", "0123456789", "We paid 120 dollars in 2019.\r\nThe queue was 95 minutes."]
    for text in texts:
        assert figure_share(text) == by_mark(text), (text, figure_share(text), by_mark(text))
    review = "We visited in 2019 and paid 120 dollars each; the queue for Space Mountain was 95 minutes. " * 200
    clock = time.perf_counter()
    for _ in range(40):
        by_mark(review)
    slow = time.perf_counter() - clock
    clock = time.perf_counter()
    for _ in range(40):
        figure_share(review)
    fast = time.perf_counter() - clock
    assert fast * 5 < slow, (fast, slow)      # 28 times measured: no pass of Python over each mark


def test_figures_add_left_to_right_under_every_interpreter():
    """Production's Python 3.11 adds a sheet's figures one after another, and from 3.12 builtin sum() compensates a run of
    floats: the bold shares 1/12, 7/12 and 1/12 of the three lines under a bold header average 0.25 under a compensated
    sum and just above it added in order, so the header was set apart from its lines under 3.14 and not under 3.11 (two
    Enron tabs of 5,750 swept, 2026-12-18: Tufco_May01 and Daily Treas By BU Q3). The compiler adds with sum_in_order,
    and builtins.sum's rounding, here 3.12's whatever interpreter runs the test, never reaches it."""
    import builtins
    real = builtins.sum

    def compensated(iterable, start=0):
        items = list(iterable)
        if not items or not all(type(x) is float for x in items):
            return real(items, start)
        total, carry = float(start), 0.0
        for x in items:
            moved = total + x
            carry += (total - moved) + x if abs(total) >= abs(x) else (x - moved) + total
            total = moved
        return total + carry

    assert sum_in_order([1 / 12, 7 / 12, 1 / 12]) == 0.7500000000000001 and compensated([1 / 12, 7 / 12, 1 / 12]) == 0.75
    tab = tab_from_json({"name": "S", "rows": [["Region", "Q1", "Q2"], ["a", 1, 2], ["b", 3, 4], ["c", 5, 6]],
                         "rowStyles": [[0, 3, 3, 0, 0], [1, 12, 1, 0, 0], [2, 12, 7, 0, 0], [3, 12, 1, 0, 0]]})
    builtins.sum = compensated
    try:
        facts = line_facts(Grid(tab, None))
    finally:
        builtins.sum = real
    assert facts[1].bold_next is False, "the header is read as production's 3.11 reads it"
    assert facts[3].bold_next is True


TESTS = [
    test_a_texts_share_of_digits_is_counted_without_a_pass_over_each_mark,
    test_number_parser, test_a_minus_that_touches_a_figure_is_its_sign_where_nothing_touches_it_on_the_left, test_period_parser, test_format_kinds, test_formula_shapes, test_clean_table_comes_out_unchanged, test_title_lines_give_context, test_multi_row_header_joins_with_merges, test_a_label_carried_right_stops_where_the_group_above_it_ends,
    test_total_lines_are_printed_and_never_records, test_total_word_inside_a_name_stays_a_record, test_total_word_in_prose_is_no_mark,
    test_a_total_printed_over_its_block_is_printed, test_totals_over_their_blocks_above_a_total_at_the_foot_are_printed, test_a_total_over_its_block_is_read_by_the_lines_under_it, test_a_lone_label_over_repeated_labels_is_a_panels_name, test_a_total_over_subtotals_and_loose_lines_is_printed, test_published_whole_numbers_tie_within_their_rounding,
    test_a_key_left_of_repeated_names_goes_with_every_block, test_all_names_alike_are_a_peer_run_not_blocks, test_a_label_spanning_the_key_beside_a_figure_is_printed, test_a_column_beyond_the_named_blocks_stays_in_a_table,
    test_the_line_model_artifact_is_small_pinned_and_retrains_the_same, test_training_labels_hold_row_numbers_and_hashes_only, test_a_units_line_repeating_over_new_names_opens_a_table, test_a_total_word_naming_a_column_can_be_a_header,
    test_a_closing_total_ends_its_table_when_records_resume, test_closing_totals_split_where_they_split_before_their_sums_were_bounded, test_a_tie_to_the_cent_holds_through_the_running_sums,
    test_a_column_read_in_its_unit_reads_the_blocks_again,
    test_the_columns_under_a_line_read_the_same_as_the_line_moves_down, test_a_total_of_plain_records_closes_its_table_over_a_summary_below_it, test_a_line_that_numbers_the_columns_names_none_of_them, test_titles_with_one_cell_a_block_part_side_by_side_blocks, test_titles_over_blocks_that_share_the_line_labels_are_a_header_level, test_each_side_by_side_list_has_its_own_bands, test_a_lone_label_between_a_total_and_figures_is_a_band, test_a_lone_label_where_a_band_stands_is_its_sibling, test_a_code_line_under_the_first_band_continues_the_header, test_a_lone_label_inside_the_header_is_the_first_band, test_a_block_beside_a_line_or_two_across_a_gutter_is_its_own_table, test_a_total_over_two_lines_ties_its_sums_beside_its_means, test_axes_cross_spacers_and_totals_and_reach_flag_columns,
    test_a_later_line_styled_as_the_header_is_a_header, test_rule_lines_are_spacers_and_never_names, test_a_label_columns_leader_dots_are_the_pages, test_a_lone_label_the_next_line_is_indented_under_is_a_band, test_one_long_tie_is_a_total_among_figures_that_do_not_add, test_a_published_total_need_not_be_the_exact_sum, test_a_published_total_over_withheld_cells_is_a_total, test_a_total_printed_at_both_ends_of_its_block, test_a_column_adding_up_the_columns_beside_it_is_a_row_total, test_a_subtotal_names_the_lines_it_adds_up, test_a_subtotal_under_a_band_heads_its_lines_one_level_down, test_a_label_indented_under_another_stands_under_it, test_a_total_over_a_total_and_loose_lines_names_them, test_a_total_under_blocks_their_totals_head_is_a_total, test_lines_indented_under_a_line_they_do_not_add_up_to_leave_it_a_record, test_of_which_lines_after_a_totals_breakdown_stand_under_nothing, test_numbers_set_flush_right_with_spaces_are_no_levels, test_a_line_printed_over_its_breakdown_and_its_parts_is_read_at_each_level, test_a_band_indented_under_a_band_stands_under_it, test_no_header_inside_the_filter_range, test_a_data_line_joined_to_a_repeated_header_stays_data, test_a_lone_data_line_called_a_header_stays_in_its_table,
    test_a_spacer_column_does_not_part_labels_from_their_figures, test_statistic_lines_under_a_date_key_are_printed, test_a_repeated_block_that_differs_opens_a_section, test_a_repeat_after_a_band_keeps_the_bands_section,
    test_bands_under_a_titled_block_stand_under_its_title, test_the_lone_title_over_a_header_is_the_first_band, test_text_records_after_a_dated_title_stay_records, test_a_last_record_with_a_long_name_and_no_figure_stays_a_record, test_a_solid_block_ending_early_does_not_fill_down, test_a_sparse_comment_right_of_a_full_key_does_not_fill_down,
    test_continuation_lines_take_no_label, test_a_family_says_how_much_its_members_repeat_each_other, test_a_date_from_the_clock_is_no_as_of, test_an_unchanged_sheet_keeps_its_hash_and_its_model,
    test_an_axis_holds_one_grain_and_no_totals, test_a_group_axis_needs_one_format, test_a_tall_merge_over_a_number_is_one_figure, test_a_name_keeps_what_the_sheet_wrote, test_published_decimals_tie_within_their_rounding, test_a_lone_label_over_a_breakdown_of_the_whole_heads_it, test_a_total_under_a_header_of_years_is_printed, test_a_header_of_codes_written_with_a_leading_zero_is_added_into_no_total, test_a_years_summary_line_adds_some_figures_and_averages_the_others, test_a_total_whose_figures_copy_other_cells_ties_its_blocks, test_running_balance_is_not_a_total, test_a_groups_subtotal_is_printed_wherever_it_stands, test_a_groups_subtotal_within_its_rounding_is_weighed_after_the_screen, test_a_groups_subtotal_tying_by_the_cent_is_weighed_after_the_screen, test_a_total_printed_at_both_ends_of_a_later_block_is_its_twin, test_a_foot_total_under_a_block_printed_at_both_ends_adds_its_lines_once, test_the_line_models_digit_reading_is_each_texts_own, test_a_block_total_at_the_edge_of_each_rule_is_weighed_after_the_reach, test_a_leader_is_found_over_a_texts_tail_as_over_the_whole_text, test_a_long_tables_total_over_the_lines_of_its_other_keys_is_printed, test_a_value_read_as_standing_for_its_columns_others_is_printed_where_no_sum_shows_it, test_a_tab_compiled_again_for_its_groups_reads_its_lines_once, test_a_long_tables_totals_name_the_lines_they_add, test_bands_give_sections,
    test_sparse_label_column_fills_down_and_traces_to_its_source, test_stacked_tables_split, test_repeated_header_continues_its_table, test_side_by_side_blocks_split, test_spacer_columns_do_not_split_one_table,
    test_repeated_blocks_merge_into_one_family, test_months_across_are_an_axis, test_sequence_and_group_axes, test_stray_cells_are_set_apart_by_kind, test_a_number_with_a_bracketed_aside_reads_as_its_number, test_a_column_of_one_unit_reads_as_numbers, test_hidden_lines_and_columns_are_kept_and_flagged,
    test_label_value_notes, test_tab_family_merges_with_the_tab_name_as_a_column, test_direct_markers_name_the_header, test_style_alone_never_moves_the_first_header, test_a_line_of_withheld_values_is_no_header, test_a_first_record_shaped_like_the_next_is_no_second_header_line, test_a_lone_year_after_a_gap_opens_a_section, test_a_month_under_its_headings_year_is_that_years_month, test_a_column_of_dates_written_in_digits_is_dates,
    test_a_label_and_value_the_records_hold_in_their_column_is_no_note, test_a_header_set_apart_from_its_units_line_by_blank_lines_is_one_header, test_a_value_spanning_columns_is_a_record_not_a_header, test_short_last_lines_under_their_records_are_records, test_a_chart_tab_and_empty_tabs_do_not_crash,
    test_origin_shifts_addresses, test_compile_is_deterministic, test_every_fact_traces_to_a_cell, test_header_decision_is_a_sum_over_named_features, test_xlsx_reader_builds_the_wire_payload,
    test_a_doubled_mark_is_no_value, test_a_line_that_repeats_one_word_across_the_figures_is_a_record,
    test_header_lines_one_merged_cell_joins_are_one_header, test_figures_add_left_to_right_under_every_interpreter,
]

if __name__ == "__main__":
    print("=== sheet compiler: one synthetic grid per shape ===")
    failed = 0
    for t in TESTS:
        try:
            t()
        except Exception as exc:                                     # noqa: BLE001
            failed += 1
            print(f"  FAIL  {t.__name__}: {type(exc).__name__}: {exc}")
    print(f"test_sheet_compile: {len(TESTS) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
