"""The sheet compiler on small synthetic grids, one per shape. Hermetic: no model training, no network, no Postgres; the xlsx reader's test skips where openpyxl is absent."""
from __future__ import annotations

import os
import sys
import tempfile

from engine.sheet import TimesRead, compile_tab, compile_workbook, line_roles, names
from engine.sheet.arranged import BY_CHANGE, BY_PERIOD, arranged
from engine.sheet.compiler import key_values, lone_labels
from engine.sheet.footnotes import pieces_of, statements
from engine.sheet.formulas import classify, column_letter
from engine.sheet.grid import Grid
from engine.sheet.line_facts import line_facts
from engine.sheet.line_model import FEATURES, SECOND_FEATURES, contributions, final_scores, header_score, line_features, load_model, second_features
from engine.sheet.lists import NUMBERS, ListForm, cell_items, form_by, numbers_apart, split_items, unsettled_mark
from engine.sheet.names import S_ALONE_STATED
from engine.sheet.names import (AXIS_GROUP, AXIS_PERIOD, AXIS_SEQUENCE, BAND, COLUMN_ROLES, DATE, F_CURRENCY, F_DATE, F_GENERAL, F_PERCENT, FX_AGG_COLUMN, FX_AGG_ROW, FX_LINK_COLUMN, FX_ROW_ARITH, HEADER, KEY, LABEL, LINE_ROLES,
                                MEASURE, NOTE, P_DAY, P_MONTH, P_YEAR, PEER, ROW_TOTAL, S_AUTOFILTER_TOP, S_FORMULA_TOTAL, S_FROZEN_LAST, S_SPANNED_KEY, SECTION_LABEL, SHEET_CHART, STRAY_ERROR,
                                STRAY_LABEL, STRAY_NUMBER_WITH_WORD, STRAY_REPEATED_HEADER, SUBTOTAL, TAB_NAME, TITLE, TOTAL, V_NUMBER, V_TEXT)
from engine.sheet.payload import WorkbookPayload, tab_from_json, workbook_from_json
from engine.sheet.values import cell_places, day_figures, days_first, figure_share, figures_of, format_kind, parse_number, parse_period, sum_in_order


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


def test_a_persons_name_in_two_columns_is_read_as_one_name_too():
    """"Who placed the most orders" over First Name and Last Name was answered "Maria", 43 orders of three different Marias
    (made-up sheets, 2026-12-25). The two columns the loading reads as one person's (compile_workbook ``people``) make a
    column of the whole name beside them, traced to the first name's cell. Contrastive: which columns may hold a part of
    a name at all goes by their cells: places and codes of one word do too, numbers, long texts and lists do not, and
    one such column makes no pair. Negative: a line with one part alone is called by it, a line with neither by nothing,
    and a printed line has a name only where it has both."""
    from engine.sheet.full_names import name_parts, paired
    rows = [["Order", "First Name", "Last Name", "City", "Note", "Amount"], ["a1", "Maria", "Lopez", "Hull", "called twice about the delivery, wants it left at the back door", 10.0], ["a2", "Maria", "Silva", "York", "", 20.0],
            ["a3", "Bo", "", "Hull", "", 5.0], ["a4", "", "", "Bath", "", 7.0], ["a5", "maria", "lopez", "Hull", "", 8.0], ["Total", "", "", "", "", 50.0]]
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Orders", "rows": rows}, {"name": "Rates", "rows": [["Kind", "Rate"], ["Basic", 1.0], ["Plus", 2.0]]}]})
    plain = compile_workbook(book)
    assert [column.name for column in name_parts(plain.tabs[0].tables[0])] == ["First Name", "Last Name", "City"] and not name_parts(plain.tabs[1].tables[0])
    table = compile_workbook(book, before=plain, people={"Orders": [(2, 3)]}).tabs[0].tables[0]
    whole = table.columns[-1]
    assert (whole.name, whole.col, whole.of, whole.role, whole.filled, whole.distinct) == ("First Name and Last Name", -1, (1, 2), LABEL, 4, 3), whole
    assert [line.cells[whole.position].value if whole.position in line.cells else None for line in table.lines] == ["Maria Lopez", "Maria Silva", "Bo", None, "maria lopez"]
    assert not any(whole.position in line.cells for line in table.printed) and table.printed
    first = table.lines[0].cells[whole.position]
    assert (first.row, first.col) == (table.lines[0].row, 2), "traced to the first name's cell"
    kept = compile_workbook(book, before=compile_workbook(book), people={"Rates": []}).tabs[0].tables[0]
    assert [column.name for column in kept.columns] == rows[0], "a tab with no such pair is as it was"
    # a teacher's two columns beside a student's two make two people, each first name with the last name nearest it
    assert paired([1, 5], [2, 6]) == [(1, 2), (5, 6)] and paired([2], [1]) == [(2, 1)] and paired([1, 2], [3]) == [(2, 3)] and paired([1], []) == []


def test_a_named_line_is_no_total_by_a_small_lucky_sum():
    """In a medal table "South Korea", three bronzes over three nations of one each, was set apart as their total, and a
    paytable lost "Flush" and "Straight", 5 and 4 credits for 1 and the sums of the hands under them on each of five
    columns that are one another's multiples (WikiTableQuestions 204-csv/320 and 203-csv/564, 2026-12-25). A line with a
    name of its own among lines of figures is a total only where the table would hold no such tie by chance: its ties
    are weighed by their size, and a column that is another's multiple or the line's own sum counts for nothing.
    Contrastive: the same small sum closing the table, or closing its block before an empty line, is a total, and so is
    a line that names nothing; large sums among the lines are totals wherever they stand. Negative: two columns each of
    its own are two ties."""
    def printed(rows, name="Sheet1"):
        tables = _tab(rows, name).tables
        return [line.label for table in tables for line in table.printed], sum(len(table.lines) for table in tables)
    medals = [["Rank", "Nation", "Gold", "Silver", "Bronze", "Total"], [1.0, "Aruba", 10.0, 5.0, 1.0, 16.0], [2.0, "Belize", 3.0, 3.0, 4.0, 10.0], [3.0, "Cuba", 1.0, 3.0, 3.0, 7.0], [4.0, "Dominica", 1.0, 1.0, 1.0, 3.0],
              [5.0, "Fiji", 0.0, 1.0, 0.0, 1.0], [6.0, "Guyana", 0.0, 0.0, 3.0, 3.0], [7.0, "Haiti", 0.0, 0.0, 1.0, 1.0], [7.0, "Jamaica", 0.0, 0.0, 1.0, 1.0], [7.0, "Kenya", 0.0, 0.0, 1.0, 1.0]]
    assert printed(medals) == ([], 9), printed(medals)
    assert printed([*medals, ["Total", "Total", 15.0, 13.0, 15.0, 43.0]]) == (["Total Total"], 9)
    hands = [["Hand", *(f"{at} credits" for at in range(1, 6))], *([name, *(float(pays * at) for at in range(1, 6))] for name, pays in (("Four", 50), ("Full house", 8), ("Flush", 5), ("Straight", 4), ("Three", 3), ("Two pair", 1), ("Jacks", 1)))]
    assert printed(hands) == ([], 7), printed(hands)
    # a sheet of two number columns: "Nunavut" changed by the sum of the changes over it, in the middle of the list
    change = [["Province", "Spent", "Change"], ["Ontario", 50.0, 2.0], ["Quebec", 40.0, -1.0], ["Yukon", 3.0, -4.0], ["Alberta", 20.0, 1.0], ["Nunavut", 4.0, -2.0], ["Manitoba", 95.0, -3.0]]
    assert printed(change) == ([], 6), printed(change)
    # contrastive: small sums where a total stands, a line that names nothing, and large ones among the lines
    small = [["Item", "Qty"], ["Pens", 2.0], ["Cups", 3.0], ["Hats", 1.0], ["All of it", 6.0]]
    assert printed(small) == (["All of it"], 3), printed(small)
    assert printed([*small, [], ["Bags", 4.0], ["Pins", 5.0], ["Caps", 2.0], ["And these", 11.0]]) == (["All of it", "And these"], 6)
    unnamed = [["Item", "Qty"], ["Pens", 2.0], ["Cups", 3.0], ["Hats", 1.0], [None, 6.0], ["Bags", 4.0], ["Pins", 5.0]]
    assert printed(unnamed)[1] == 5, printed(unnamed)
    large = [["Office", "Visits", "Cost"], ["Ash", 1210.0, 9120.0], ["Birch", 3405.0, 7244.0], ["Cedar", 2218.0, 1031.0], ["North", 6833.0, 17395.0], ["Dune", 4120.0, 6120.0], ["Elm", 5032.0, 2277.0], ["Fir", 1099.0, 8108.0], ["South", 10251.0, 16505.0]]
    assert printed(large) == (["North", "South"], 6), printed(large)


BILLS = [["Bill", "Amount"], ["Rent", 1385.0], ["Power", 240.0], ["Water", 95.0], ["Food", 1050.0]]


def _filled(rows, *lines):
    """The places of the filled cells of these lines of a sheet, by which the loading names the lines it keeps in their list."""
    return {(r, c) for r in lines for c, value in enumerate(rows[r - 1], 1) if value not in (None, "")}


def test_a_line_set_apart_by_a_sum_or_two_is_given_with_the_lines_it_adds_up():
    """"Which bill is the largest" was answered Food: Rent, 1,385, is as much as the three other bills together and was
    set apart as their total (made-up lists, 2026-12-25). No count of the figures tells it from a total. What it is
    called does, and the loading asks (tests/test_answer.py), so a line set apart on so little is given with its name,
    its figure and the lines it adds up: a donor of 500 under 200, 150 and 150, the last of four tasks, a student's
    marks, 家賃 among a month's costs, and a round ten million, whose zeros say nothing. Contrastive: "Gesamtsumme",
    "合計", "All fruit" and a region under its places are given just so, the line whose figures say the least first.
    Negative: never a line that names nothing, a total the sheet's own formula adds up, or figures that hold six powers
    of ten or more between them, which are a sum by no accident."""
    from engine.sheet.tied import tied_lines
    def given(rows, **more):
        (table,) = _tab(rows, **more).tables
        assert table.printed, "each of these is set apart as a total by the figures"
        return [([cell.value for cell in tied.names], tied.line.cells[tied.position].value, [line.label for line in tied.added], tied.every) for tied in tied_lines(table)]
    def closed_by(name, others=("Power", "Water", "Food")):
        return [["Item", "Amount"], *([other, amount] for other, amount in zip(others, (240.0, 95.0, 1050.0))), [name, 1385.0]]
    donors = [["Donor", "Gift"], ["Ann Low", 200.0], ["Bo Ray", 150.0], ["Cy Fox", 150.0], ["Dee Pike", 500.0], ["Ed Lane", 75.0], ["Fay Moss", 40.0]]
    tasks = [["Task", "Hours"], ["Paint", 2.0], ["Sand", 3.0], ["Prime", 1.0], ["Hang", 6.0]]
    marks = [["Student", "Quiz", "Exam"], ["Ann", 10.0, 40.0], ["Bo", 15.0, 35.0], ["Cy", 25.0, 75.0], ["Di", 18.0, 61.0], ["Ed", 9.0, 52.0]]
    def funds(*values):
        return [["Fund", "Value"], *([name, value] for name, value in zip(("Ash", "Birch", "Cedar", "North"), values))]
    for rows, name, figure, added, every in (
            (BILLS, "Rent", 1385.0, ["Power", "Water", "Food"], True), (donors, "Dee Pike", 500.0, ["Ann Low", "Bo Ray", "Cy Fox"], False), (tasks, "Hang", 6.0, ["Paint", "Sand", "Prime"], True),
            (marks, "Cy", 75.0, ["Ann", "Bo"], False), (funds(4500000.0, 3500000.0, 2000000.0, 10000000.0), "North", 10000000.0, ["Ash", "Birch", "Cedar"], True)):
        assert given(rows) == [([name], figure, added, every)], (name, given(rows))
    for name, *others in (("家賃", "電気", "水道", "食費"), ("合計", "電気", "水道", "食費"), ("Gesamtsumme", "Strom", "Wasser", "Essen"), ("All fruit", "Apples", "Pears", "Plums")):
        assert given(closed_by(name, others)) == [([name], 1385.0, others, True)], (name, given(closed_by(name, others)))
    places = [["Place", "Visits"], ["Hull", 240.0], ["York", 95.0], ["Leeds", 1050.0], ["Yorkshire", 1385.0], ["Bath", 30.0], ["Wells", 45.0], ["Frome", 25.0], ["Somerset", 100.0]]
    assert given(places) == [(["Somerset"], 100.0, ["Bath", "Wells", "Frome"], False), (["Yorkshire"], 1385.0, ["Hull", "York", "Leeds"], False)], given(places)
    offices = [["Office", "Spent", "Billed"], ["Ash", 2310.9, 4002.1], ["Birch", 3641.3, 2105.3], ["North", 5952.2, 6107.4], ["Cedar", 812.5, 1990.1], ["Dune", 1204.8, 713.6]]
    for why, rows, more in (("no name", closed_by(None), {}), ("a formula", closed_by("Everything"), {"formulas": [[4, 1, "=SUM(B2:B4)"]]}), ("two figures that say 9.6 between them", offices, {}),
                            ("one figure that says 6.5", funds(1204512.0, 2210345.0, 98124.0, 3512981.0), {})):
        assert given(rows, **more) == [], (why, given(rows, **more))
    assert given(funds(120451.0, 221034.0, 98123.0, 439608.0)) == [(["North"], 439608.0, ["Ash", "Birch", "Cedar"], True)], "one that says 5.6"


def test_a_line_that_adds_up_every_other_in_two_columns_is_their_total_whatever_it_is_called():
    """"What is the total value of all deals" was 6,070 for 3,035: "Dana", 12 deals of 3,035 over the three people she
    leads, was asked of by her name, which says nothing of a total, and stood as one more of them; so did "Kim" over the
    two units under it (the review of 2026-12-28). One line that is, in two columns or more, the sum of every other line
    of its list is their total by no accident, over them or under them, beside a column of their roles or not, and with a
    note under the list, which adds nothing up. "U.S." under its states was asked of by two shares so small that those
    of the three states over it come to them, while the capacity and the generation of all six are its own (fresh dev
    FD-0394). Contrastive: a line as much as all the others in one column alone ("Rent"), one whose columns are one
    price times a number ("Large"), one of figures so small that they may be as much by chance, and a lead of three with
    a fourth beside them are asked of as before. Two managers over all their people are asked of by nothing either, with
    a note under the list."""
    from engine.sheet.tied import tied_lines
    def read(rows):
        """(the lines, the printed totals, what is asked of)."""
        (table,) = _tab(rows).tables
        return [line.label for line in table.lines], [line.label for line in table.printed], [tied.line.label for tied in tied_lines(table)]
    head, people, lead = ["Rep", "Deals", "Value"], [["Ann", 3.0, 800.0], ["Bob", 4.0, 1120.0], ["Cy", 5.0, 1115.0]], ["Dana", 12.0, 3035.0]
    names, note = ["Ann", "Bob", "Cy"], ["Created:", "2025-03-27"]
    for rows in ([head, lead, *people], [head, *people, lead]):
        assert read(rows) == (names, ["Dana"], []), read(rows)
        assert read([*rows, note]) == ([*names, "Created: 2025-03-27"], ["Dana"], []), read([*rows, note])
    roles = [["Name", "Role", "Deals", "Value"], *([name, "Rep", *figures] for name, *figures in people), ["Dana", "Lead", 12.0, 3035.0]]
    assert read(roles) == (["Ann Rep", "Bob Rep", "Cy Rep"], ["Dana Lead"], []), read(roles)
    units = [["Unit", "Headcount", "Revenue", "Costs"], ["Kim", 20.0, 4100.0, 310.0], ["Lee", 12.0, 2900.0, 200.0], ["Moe", 8.0, 1200.0, 110.0]]
    assert read(units) == (["Lee", "Moe"], ["Kim"], []), read(units)
    names_of = ["Ash", "Birch", "Cedar", "Dune", "Elm", "Fir", "Gum", "Hazel", "Iris", "Juniper", "Kapok", "Larch", "Maple", "Nettle", "Oak"]
    held = [[name, round(2240.6 + 417.3 * at % 7001, 1), round(8004512.75 + 1310457.31 * at % 9900001, 2), round(0.1 + at * 0.037 % 0.3, 3), 0.01, 0.003] for at, name in enumerate(names_of)]
    held[-3][4:], held[-2][4:], held[-1][4:] = [0.001, 0.002], [0.002, 0.001], [0.001, 0.002]
    states = [["State", "Capacity", "Generation", "Coal", "Oil", "Other"], *held, ["U.S.", round(sum(row[1] for row in held), 1), round(sum(row[2] for row in held), 2), 0.208, 0.004, 0.005], note]
    assert read(states) == ([*names_of, "Created: 2025-03-27"], ["U.S."], []), read(states)
    managers = [head, ["Kim Shaw", 27.0, 2113.0], ["Ann Low", 15.0, 1234.0], ["Bo Ray", 12.0, 879.0], ["Lee Hart", 31.0, 2422.0], ["Cy Fox", 18.0, 1457.0], ["Dee Pike", 13.0, 965.0]]
    for rows in (managers, [*managers, note]):
        assert read(rows)[1:] == (["Kim Shaw", "Lee Hart"], []), read(rows)
    # contrastive
    bills = [["Bill", "Amount"], ["Rent", 1385.0], ["Power", 240.0], ["Water", 95.0], ["Food", 1050.0]]
    assert read(bills) == (["Power", "Water", "Food"], ["Rent"], ["Rent"]), read(bills)
    days = [["Ticket", "Child", "Adult", "Family"], ["Saturday", 125.0, 187.5, 312.5], ["Sunday", 103.0, 154.5, 257.5], ["Monday", 97.0, 145.5, 242.5], ["All days", 325.0, 487.5, 812.5]]
    assert read(days) == (["Saturday", "Sunday", "Monday"], ["All days"], ["All days"]), read(days)
    few = [head, ["Ann", 3.0, 8.0], ["Bob", 5.0, 12.0], ["Cy", 6.0, 15.0], ["Dana", 14.0, 35.0]]
    assert read(few) == (names, ["Dana"], ["Dana"]), read(few)
    parcels = [["Parcel", "Zone A", "Zone B", "Zone C"], ["Small", 4.5, 6.25, 9.75], ["Medium", 9.0, 12.5, 19.5], ["Large", 13.5, 18.75, 29.25]]
    assert read(parcels) == (["Small", "Medium", "Large"], [], ["Large"]), read(parcels)
    small = [head, ["Dana", 3.0, 12.0], ["Ann", 1.0, 5.0], ["Bob", 2.0, 7.0]]
    assert read(small) == (["Dana", "Ann", "Bob"], [], ["Dana"]), read(small)
    assert read([head, *people, lead, ["Eve", 2.0, 415.0]]) == ([*names, "Eve"], ["Dana"], ["Dana"]), read([head, *people, lead, ["Eve", 2.0, 415.0]])


def test_a_line_the_loading_keeps_in_its_list_is_a_record_whatever_it_adds_up_to():
    """The loading reads "Rent" as one more bill and compiles the sheet again with the places of its cells (``kept``): it
    is a record beside the other three, though its 1,385 is their sum (made-up lists, 2026-12-25). Kept, it leaves
    another line that adds up all four: the sheet's own "Total", which stood among the bills, or a fifth bill, which is
    asked of in its turn. Contrastive: told nothing, or told of another line or another tab, the sheet holds Rent a
    total. Of a list that a page breaks into two blocks side by side the line kept is the one whose cells are named, not
    the one beside it on its row."""
    from engine.sheet.names import S_OF_THE_LIST
    from engine.sheet.tied import tied_lines
    def read(rows, kept=(), tab="Sheet1"):
        (table,) = compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]}), kept={tab: kept}).tabs[0].tables
        assert [line.label for line in table.lines if S_OF_THE_LIST in line.signals] == [line.label for line in table.lines if any((cell.row, cell.col) in kept for cell in line.cells.values()) and tab == "Sheet1"], [(line.label, line.signals) for line in table.lines]
        return [line.label for line in table.lines], [line.label for line in table.printed], [tied.line.label for tied in tied_lines(table)]
    assert read(BILLS) == (["Power", "Water", "Food"], ["Rent"], ["Rent"]), read(BILLS)
    assert read(BILLS, _filled(BILLS, 2)) == (["Rent", "Power", "Water", "Food"], [], []), read(BILLS, _filled(BILLS, 2))
    assert read(BILLS, _filled(BILLS, 3)) == (["Power", "Water", "Food"], ["Rent"], ["Rent"]), "another line kept"
    assert read(BILLS, _filled(BILLS, 2), tab="Sheet2") == (["Power", "Water", "Food"], ["Rent"], ["Rent"]), "a line of another tab"
    for last in ("Total", "Car"):      # what adds up all four stands among them until Rent is one of them
        rows = [["Bill", "Amount"], ["Power", 240.0], ["Water", 95.0], ["Food", 1050.0], ["Rent", 1385.0], [last, 2770.0]]
        assert read(rows) == (["Power", "Water", "Food", last], ["Rent"], ["Rent"]), read(rows)
        assert read(rows, _filled(rows, 5)) == (["Power", "Water", "Food", "Rent"], [last], [last]), read(rows, _filled(rows, 5))
        assert read(rows, _filled(rows, 5, 6)) == (["Power", "Water", "Food", "Rent", last], [], []), read(rows, _filled(rows, 5, 6))
    marks = [["Student", "Quiz", "Exam"], ["Ann", 10.0, 40.0], ["Bo", 15.0, 35.0], ["Cy", 25.0, 75.0], ["Di", 18.0, 61.0], ["Ed", 9.0, 52.0]]
    assert read(marks) == (["Ann", "Bo", "Di", "Ed"], ["Cy"], ["Cy"]) and read(marks, _filled(marks, 4)) == (["Ann", "Bo", "Cy", "Di", "Ed"], [], []), (read(marks), read(marks, _filled(marks, 4)))
    broken = [["Bill", "Amount", "", "Bill", "Amount"], ["Power", 240.0, "", "Bus", 85.0], ["Water", 95.0, "", "Gym", 145.0], ["Food", 1050.0, "", "Gifts", 33.0], ["Phone", 60.0, "", "Rent", 1708.0]]
    others = ["Power", "Water", "Food", "Phone", "Bus", "Gym", "Gifts"]
    assert read(broken) == (others, ["Rent"], ["Rent"]), read(broken)
    assert read(broken, {(5, 4), (5, 5)}) == ([*others, "Rent"], [], []), read(broken, {(5, 4), (5, 5)})
    assert read(broken, {(5, 1), (5, 2)}) == (others, ["Rent"], ["Rent"]), "Phone, beside Rent on the sheet's row 5"


def test_a_total_under_a_line_kept_in_its_list_adds_up_its_own_lines():
    """Once Rent, as much as the three bills over it, was kept as one more bill, "All fruit", 102 under the apples, the
    pears and the plums that follow it, stood among them as a fruit, and the bills came to 2,974 for 2,872: the line was
    held against everything from the first bill on (a made-up list, 2026-12-26). A line that adds up those over it ends
    their block, kept or not, so what follows is added up by itself, and a total over the whole list still adds up every
    line, Rent with them. Contrastive: with nothing kept both are totals, and "All fruit", kept in its turn, is a fruit.
    Negative: the same list closed by a line that is no sum has no total."""
    def read(rows, *kept):
        (table,) = compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]}), kept={"Sheet1": _filled(rows, *kept)}).tabs[0].tables
        return [line.label for line in table.lines], [line.label for line in table.printed], sum(line.cells[1].value for line in table.lines)
    fruit = [["Apples", 31.0], ["Pears", 44.0], ["Plums", 27.0]]
    rows = [["Bill", "Amount"], ["Power", 240.0], ["Water", 95.0], ["Food", 1050.0], ["Rent", 1385.0], *fruit, ["All fruit", 102.0]]
    bills, fruits = ["Power", "Water", "Food", "Rent"], ["Apples", "Pears", "Plums"]
    assert read(rows, 5) == ([*bills, *fruits], ["All fruit"], 2872), read(rows, 5)
    travel = [["Bus", 85.0], ["Trains", 60.0], ["Ferry", 145.0], ["Travel", 290.0]]
    assert read([*rows, *travel], 5) == ([*bills, *fruits, "Bus", "Trains", "Ferry"], ["All fruit", "Travel"], 3162), read([*rows, *travel], 5)
    assert read([*rows, ["Everything", 2872.0]], 5) == ([*bills, *fruits], ["All fruit", "Everything"], 2872), read([*rows, ["Everything", 2872.0]], 5)
    assert read(rows) == ([*bills[:3], *fruits], ["Rent", "All fruit"], 1487), read(rows)
    assert read(rows, 5, 9) == ([*bills, *fruits, "All fruit"], [], 2974), read(rows, 5, 9)
    assert read([*rows[:-1], ["Cherries", 103.0]], 5) == ([*bills, *fruits, "Cherries"], [], 2975), read([*rows[:-1], ["Cherries", 103.0]], 5)


def test_a_line_that_adds_up_the_few_beside_it_is_one_of_the_list_until_the_loading_says_it_stands_for_them():
    """"What is the average size" of two teams of two, each with its "Total" under it, was that of six people: 11 under 7 and
    4 says too little to be set apart, for "Plums", 7 under 3 apples and 4 pears, is no total (made-up lists, 2026-12-26).
    Such a line stays in its list and is given to be asked of by its name, with the lines it adds up, all those since the
    last total, label alone or blank line, over it or under it. Told that it stands for them (``summed``), the sheet sets
    it apart, and what follows starts a block of its own. Contrastive: told nothing, or of one team alone, the other's
    total stays in the list; told that it is one of them (``kept``), it is given no more. Negative: running numbers, a
    figure beside that is no such sum, a sum of some of the lines alone and one line's figure again are not given."""
    from engine.sheet.tied import tied_lines
    def read(rows, name="Sheet1", **told):
        """(the lines' labels, the printed totals', [(a line of the list given to be asked of, the lines it adds up)])."""
        (table,) = compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": name, "rows": rows}]}), **{key: {"Sheet1": held} for key, held in told.items()}).tabs[0].tables
        assert all(tied.listed is any(tied.line is line for line in table.lines) for tied in tied_lines(table)), "each given as what the table holds it for"
        return [line.label for line in table.lines], [line.label for line in table.printed], [(tied.line.label, [line.label for line in tied.added]) for tied in tied_lines(table) if tied.listed]
    teams = [["Name", "Size"], ["Ann", 7.0], ["Bob", 4.0], ["Total", 11.0], ["Cy", 9.0], ["Dee", 3.0], ["Total", 12.0]]
    names, first, second = [row[0] for row in teams[1:]], ("Total", ["Ann", "Bob"]), ("Total", ["Cy", "Dee"])
    assert read(teams) == (names, [], [first, second]), read(teams)
    assert read(teams, summed={(4, 1): (2, 3), (7, 1): (5, 6)}) == (["Ann", "Bob", "Cy", "Dee"], ["Total", "Total"], []), read(teams, summed={(4, 1): (2, 3), (7, 1): (5, 6)})
    assert read(teams, summed={(4, 1): (2, 3)}) == (["Ann", "Bob", "Cy", "Dee", "Total"], ["Total"], [second]), read(teams, summed={(4, 1): (2, 3)})
    assert read(teams, kept=_filled(teams, 7)) == (names, [], [first]) and read(teams, "Sheet2", kept=_filled(teams, 7)) == (names, [], [first, second]), "one team's line kept, or another tab's"
    # of a sheet whose sizes are read by the comma its prices show, compiled again for it, the same: the line stood in the
    # list still, told or not, until 2026-12-26
    commas = [["Name", "Size", "Rate"], ["Ann", "7,0", "1.234,50"], ["Bob", "4,0", "850,25"], ["Total", "11,0", None], ["Cy", "9,0", "99,75"], ["Dee", "3,0", "12,20"], ["Total", "12,0", None]]
    assert read(commas) == (names, [], [first, second]) and read(commas, summed={(4, 1): (2, 3), (7, 1): (5, 6)}) == (["Ann", "Bob", "Cy", "Dee"], ["Total", "Total"], []), read(commas, summed={(4, 1): (2, 3), (7, 1): (5, 6)})
    over = [["Name", "Size"], ["Reds", 11.0], ["Ann", 7.0], ["Bob", 4.0], ["Blues", 12.0], ["Cy", 9.0], ["Dee", 3.0]]
    assert read(over)[2] == [("Reds", ["Ann", "Bob"]), ("Blues", ["Cy", "Dee"])], read(over)
    costs = [["Item", "2023", "2024"], ["Revenue"], ["Product", 10.0, 12.0], ["Service", 5.0, 6.0], ["Total revenue", 15.0, 18.0], ["Costs"], ["Wages", 7.0, 8.0], ["Rent", 2.0, 2.0], ["Total costs", 9.0, 10.0], ["Profit", 6.0, 8.0]]
    assert sorted(read(costs)[2]) == [("Total costs", ["Wages", "Rent"]), ("Total revenue", ["Product", "Service"])], read(costs)
    for why, rows in (("running numbers", [["No", "Name"], [1.0, "Ann"], [2.0, "Bo"], [3.0, "Cy"], [4.0, "Dee"]]), ("places", [["Name", "Place"], ["Ann", 1.0], ["Bo", 2.0], ["Cy", 3.0], ["Dee", 4.0]]),
                      ("the ages come to 11, not 12", [["Name", "Size", "Age"], ["Ann", 3.0, 7.0], ["Bob", 1.0, 4.0], ["Cy", 4.0, 12.0], ["Dee", 2.0, 9.0]]),
                      ("two of the three over it", [["Name", "Size"], ["Ann", 8.0], ["Bob", 4.0], ["Cy", 5.0], ["Dee", 9.0]]), ("one line again", [["Name", "Size"], ["Ann", 7.0], [], ["Bob", 4.0], ["Cy", 4.0], ["Dee", 9.0]])):
        assert read(rows)[1:] == ([], []), (why, read(rows))


def test_a_small_sum_that_its_kind_sets_apart_is_a_total_the_loading_may_keep():
    """A county of 6, 17 and 15 over its two towns is a small sum, held in the list and given as one of it; but "county", on two
    lines of large sums already set apart, then sets it apart too, and held one more of the list by its name it stayed a
    total all the same: it was still given as a line of the list, of which "beside" says nothing new (made-up rows,
    2026-12-26). What the table holds the line for when it is asked of decides: set apart by a later rule it is a total,
    and one the loading may keep. Contrastive: where no column tells the counties apart, it is a line of the list."""
    from engine.sheet.names import S_KIND_TIE, S_MAY_ADD_UP, SUBTOTAL
    from engine.sheet.tied import tied_lines
    counties = {"Ash": ((502, 109, 40), (258, 557, 224)), "Birch": ((4, 9, 6), (2, 8, 9)), "Cedar": ((9, 1, 6), (9, 6, 7)), "Dune": ((701, 189, 402), (527, 782, 126), (747, 629, 365)), "Elm": ((392, 410, 63), (14, 77, 429))}
    def read(levels, **told):
        """(the line of Birch, what it is given as: (one of the list, the lines it adds up), or None where it is not given)."""
        rows = [["Place", "Level", "Homes", "Shops", "Farms"]]
        for name, towns in counties.items():
            rows += [[name, "county", *map(sum, zip(*towns))], *([f"{name} {at}", "town", *figures] for at, figures in enumerate(towns, 1))]
        rows.append(["Elsewhere", "town", 12, 5, 33])      # under no county: a list its counties add up whole asks of none of them
        rows = rows if levels else [[row[0], *row[2:]] for row in rows]
        (table,) = compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]}), **told).tabs[0].tables
        (line,) = [line for line in (*table.lines, *table.printed) if line.cells[0].value == "Birch"]
        return line, next(((tied.listed, [one.cells[0].value for one in tied.added]) for tied in tied_lines(table) if tied.line is line), None)
    line, given = read(True)
    assert line.role == SUBTOTAL and {S_KIND_TIE, S_MAY_ADD_UP} <= set(line.signals) and given == (False, ["Birch 1", "Birch 2"]), (line, given)
    line, given = read(True, kept={"Sheet1": {(cell.row, cell.col) for cell in line.cells.values()}})
    assert (line.role, given) == (names.RECORD, None), (line, given)
    line, given = read(False)
    assert (line.role, given) == (names.RECORD, (True, ["Birch 1", "Birch 2"])), (line, given)


def test_a_total_written_as_its_lines_are_is_read_and_asked_of_as_they_are():
    """"Whole load", "1115 kg" under "900 kg" and "215 kg", was asked of by nobody, for no cell of it was a figure when the lines
    were read, and set apart as a total its own cell stayed a text and the two crates over it were too few to say what
    the column is written in: "what do the crates weigh in all" had no figures (made-up lists, 2026-12-26). Once a
    column's cells are read as figures, by their unit, by the letters of a magnitude or under the marks the sheet
    explains, a line that adds up those beside it is given to be asked of as one of plain figures is, however large its
    sum; and a total's cells are read as its lines' are, and count for the column's unit. Contrastive: told that it is one
    more of the list, or that one load alone stands for its crates, the others stay lines with their figures. Negative:
    what adds up nothing is not asked of, and a total in another unit is no figure of the column."""
    from engine.sheet.names import S_MAY_ADD_UP
    from engine.sheet.tied import tied_lines

    def read(rows, suffixes=None, **told):
        """(the second column's unit, {line: its figure}, {printed total: its figure}, {a line given to be asked of: the lines it adds up})."""
        more = {**{key: {"Sheet1": held} for key, held in told.items()}, **({"suffixes": {"Sheet1": {2: suffixes}}} if suffixes else {})}
        (table,) = compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]}), **more).tabs[0].tables
        figures = [{line.cells[0].value: line.cells[1].value for line in lines} for lines in (table.lines, table.printed)]
        assert all(S_MAY_ADD_UP in tied.line.signals for tied in tied_lines(table) if tied.listed), "asked of as a line of plain figures is"
        return table.columns[1].unit, *figures, {tied.line.cells[0].value: [line.cells[0].value for line in tied.added] for tied in tied_lines(table) if tied.listed}
    load = [["Crate", "Weight"], ["Anvils", "900 kg"], ["Bolts", "215 kg"], ["Whole load", "1115 kg"]]
    crates, whole = {"Anvils": 900.0, "Bolts": 215.0}, {"Whole load": 1115.0}
    assert read(load) == ("kg", {**crates, **whole}, {}, {"Whole load": ["Anvils", "Bolts"]}), read(load)
    assert read(load, summed={(4, 1): (2, 3)}) == ("kg", crates, whole, {}), read(load, summed={(4, 1): (2, 3)})
    loads = [["Crate", "Weight"], ["Anvils", "12,480 kg"], ["Bolts", "7,935 kg"], ["First load", "20,415 kg"], ["Chains", "3,317 kg"], ["Drills", "9,246 kg"], ["Second load", "12,563 kg"]]
    first, second = {"First load": ["Anvils", "Bolts"]}, {"Second load": ["Chains", "Drills"]}
    assert read(loads)[2:] == ({}, {**first, **second}), read(loads)
    pies = [["Pie", "Eaten"], ["Apple", "1 slice"], ["Plum", "7 slices"], ["Both", "8 slices"]]
    assert read(pies) == ("slices", {"Apple": 1.0, "Plum": 7.0, "Both": 8.0}, {}, {"Both": ["Apple", "Plum"]}), read(pies)
    # the letters of a magnitude, as the loading reads them, and marks a note explains
    funds = [["Fund", "Raised"], ["Oak", "€1.5M"], ["Elm", "€565K"], ["Ash", "€2.25M"], ["All funds", "€4.315M"]]
    assert read(funds, {"M": 6, "K": 3}, summed={(5, 1): (2, 4)})[1:] == ({"Oak": 1500000.0, "Elm": 565000.0, "Ash": 2250000.0}, {"All funds": 4315000.0}, {}), read(funds, {"M": 6, "K": 3}, summed={(5, 1): (2, 4)})
    towns = [["Town", "Homes"], ["Ash", "121*"], ["Bay", 45.0], ["Cove", "75*"], ["All towns", "241*"], [], ["* Estimated."]]
    assert read(towns)[3] == {"All towns": ["Ash", "Bay", "Cove"]} and read(towns, summed={(5, 1): (2, 4)})[1:] == ({"Ash": 121.0, "Bay": 45.0, "Cove": 75.0}, {"All towns": 241.0}, {}), read(towns, summed={(5, 1): (2, 4)})
    # contrastive: one more crate of the list, by the loading's word, and one load of the two
    assert read(load, kept=_filled(load, 4)) == ("kg", {**crates, **whole}, {}, {}), read(load, kept=_filled(load, 4))
    one = read(loads, summed={(4, 1): (2, 3)})
    assert one == ("kg", {"Anvils": 12480.0, "Bolts": 7935.0, "Chains": 3317.0, "Drills": 9246.0, "Second load": 12563.0}, {"First load": 20415.0}, second), one
    # negative: no sum, and a total in pounds of crates in kilograms
    assert read([*load[:3], ["Clamps", "1120 kg"]]) == ("kg", {**crates, "Clamps": 1120.0}, {}, {}), read([*load[:3], ["Clamps", "1120 kg"]])
    pounds = read([*load[:3], ["Copper", "88 kg"], ["Nails", "62 kg"], ["Whole load", "2789 lbs"]], summed={(6, 1): (2, 5)})
    assert pounds == ("kg", {**crates, "Copper": 88.0, "Nails": 62.0}, {"Whole load": "2789 lbs"}, {}), pounds
    tons = read([["Crate", "Weight"], ["Anvils", "450 kg"], ["Bolts", "380 kg"], ["Chains", "370 kg"], ["Total", "1.2 t"]], summed={(5, 1): (2, 4)})
    assert tons == ("kg", {"Anvils": 450.0, "Bolts": 380.0, "Chains": 370.0}, {"Total": "1.2 t"}, {}), ("three crates and their total are too few cells of one unit, the crates alone are not (2026-12-27)", tons)


def test_a_sheet_laid_out_anew_is_told_which_of_its_lines_are_records():
    """Laid out with each officer of a case a line, "Fir" of 170 days is as much as the three lines over it, Elm's 40 of
    either officer and Oak's 90, and was set apart there as their total; on the sheet it adds up nothing (made-up rows,
    2026-12-25). Each line laid out from records alone is named to the compile (Layout.kept) and is one there too.
    Contrastive: compiled without them, the sum sets it apart. Negative: a line laid out from a total of the sheet is
    not named, and is a total again."""
    from engine.sheet.arranged import BY_ITEM, BY_PAIR, WITH_HEADINGS
    def laid(rows, way, compiled=compile_workbook, headings=()):
        book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})
        _payload, model, of = arranged(compile_workbook(book, headings={"Sheet1": headings}), book, compiled)[way]
        ((tab, layout),), (table,) = of.items(), model.tabs[0].tables
        assert tab == model.tabs[0].name, tab
        return [line.label for line in table.lines], [line.label for line in table.printed], sorted({row for row, _col in layout.kept})
    cases = [["Case", "Officers", "Days"], ["Elm", "Ann, Bo", 40.0], ["Oak", "Ann", 90.0], ["Fir", "Cy", 170.0], ["Ash", "Di, Ann", 55.0], ["Yew", "Bo", 70.0], ["Box", "Ann, Cy", 30.0]]
    lines = ["Elm Ann", "Elm Bo", "Oak Ann", "Fir Cy", "Ash Di", "Ash Ann", "Yew Bo", "Box Ann", "Box Cy"]
    assert not _tab(cases).tables[0].printed and laid(cases, BY_ITEM) == (lines, [], list(range(2, 11))), laid(cases, BY_ITEM)
    assert laid(cases, BY_PAIR)[1:] == ([], list(range(2, 11))), laid(cases, BY_PAIR)
    untold = laid(cases, BY_ITEM, lambda payload, **_known: compile_workbook(payload))
    assert untold[:2] == ([line for line in lines if line != "Fir Cy"], ["Fir Cy"]), untold
    teams = [["Player", "Goals"], ["Reds"], ["Ann", 120.0], ["Bo", 230.0], ["Cy", 350.0], ["Di", 100.0], ["All Reds", 800.0], ["Blues"], ["Ed", 410.0], ["Flo", 275.0], ["Gus", 90.0], ["All Blues", 775.0]]
    _lines, printed, kept = laid(teams, WITH_HEADINGS, headings=((2, 1), (8, 1)))
    assert printed == ["Reds All Reds", "Blues All Blues"] and kept == [2, 3, 4, 5, 7, 8, 9], (printed, kept)


def test_a_total_the_sheet_prints_stays_one_where_it_is_laid_out_with_its_headings():
    """"Reds", Ann 7, Bob 4, "Total" 11, and the Blues' 9 and 3 with theirs: laid out with its headings a column before the
    names, the sheet held each "Total" as one more player, the points came to 46 for 23 and "the average points of each
    team" were 7.33 and 8 (made-up lists, 2026-12-26). Such small sums say nothing by themselves there, so each line that is
    a total of the table is told to the layout's compile with the lines it stands for (Layout.summed, arranged.lines_known),
    under its lines or over them. Contrastive: a line of the list that the table keeps is a line of the layout as well.
    Negative: a sheet of no such line tells of none, and a total that stands for no line right beside it is told as none."""
    from engine.sheet.arranged import WITH_HEADINGS, _stands_for, lines_known
    from engine.sheet.model import Line
    from engine.sheet.names import RECORD

    def laid(rows, headings, compiled=compile_workbook, **told):
        """([(the lines, team and name), (the totals)], what the compile of the layout is told of its totals)."""
        book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})
        _payload, model, of = arranged(compile_workbook(book, headings={"Sheet1": headings}, **{key: {"Sheet1": held} for key, held in told.items()}), book, compiled)[WITH_HEADINGS]
        table, ((tab, layout),) = model.tabs[0].tables[0], of.items()
        assert lines_known(of) == {"kept": {tab: layout.kept}, "summed": {tab: layout.summed} if layout.summed else {}, "marks": {}, "totals": {}}
        return [line.label for line in table.lines], [line.label for line in table.printed], {row: span for (row, _col), span in layout.summed.items()}
    under = [["Name", "Points"], ["Reds"], ["Ann", 7.0], ["Bob", 4.0], ["Total", 11.0], ["Blues"], ["Cy", 9.0], ["Dee", 3.0], ["Total", 12.0]]
    over = [["Name", "Points"], ["Reds"], ["Total", 11.0], ["Ann", 7.0], ["Bob", 4.0], ["Blues"], ["Total", 12.0], ["Cy", 9.0], ["Dee", 3.0]]
    players, totals, heads = ["Reds Ann", "Reds Bob", "Blues Cy", "Blues Dee"], ["Reds Total", "Blues Total"], {(2, 1), (6, 1)}
    at_foot, at_head = {(5, 1): (3, 4), (9, 1): (7, 8)}, {(3, 1): (4, 5), (7, 1): (8, 9)}
    assert laid(under, heads, summed=at_foot) == (players, totals, {4: (2, 3), 7: (5, 6)}), laid(under, heads, summed=at_foot)
    assert laid(over, heads, summed=at_head) == (players, totals, {2: (3, 4), 5: (6, 7)}), laid(over, heads, summed=at_head)
    untold = laid(under, heads, lambda payload, kept, **_known: compile_workbook(payload, kept=kept), summed=at_foot)
    assert untold[:2] == (["Reds Ann", "Reds Bob", "Reds Total", "Blues Cy", "Blues Dee", "Blues Total"], []), "its figures alone set none apart there"
    # contrastive: a line the table holds as one more of its list; one total alone; negative: no total at all
    assert laid(under, heads)[2] == {} and laid(under, heads)[1] == [], laid(under, heads)
    assert laid(under, heads, summed={(9, 1): (7, 8)}) == (["Reds Ann", "Reds Bob", "Reds Total", "Blues Cy", "Blues Dee"], ["Blues Total"], {7: (5, 6)}), laid(under, heads, summed={(9, 1): (7, 8)})
    line = lambda role, *section: Line(tab="Sheet1", row=1, role=role, cells={}, signals=(), section=section)     # noqa: E731
    reds, blues = line(RECORD, "Reds"), line(RECORD, "Blues")
    closing = [reds, reds, line(SUBTOTAL, "Reds"), line(SUBTOTAL, "Reds"), blues]
    assert [_stands_for(closing, at) for at in (2, 3)] == [(0, 1), None], "the second right under a total: no line of its own"


def test_a_line_set_apart_is_a_total_where_its_sheet_is_laid_out_with_its_lines_across():
    """"How many deals were closed in all?" was 24 for 12 with no warning: where the sheet of a team is laid out by its
    columns, its lead "Dana", whom the sheet sets apart as the sum of the three people over her, was one more column to
    add up (the review of 2026-12-28). A line the table holds as a total is one there too, a row total that adds up the
    columns of the lines it stands for, one figure or several under each line, and so is a repeated label's column where
    it is a total under every heading and a heading's own figure where the heading is a line set apart. Contrastive: a
    line kept in its list is one more column; negative: a table that prints no total tells of none."""
    from engine.program.catalog import Catalog
    from engine.program.index import index_of
    from engine.sheet.arranged import BY_COLUMN, BY_GROUP, BY_HEADING, lines_known
    from engine.sheet.names import MEASURE, ROW_TOTAL

    def laid(rows, way, **told):
        """({a column that is a total: what it adds up}, the other columns of figures, the sets of columns read across)."""
        book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})
        _payload, model, of = arranged(compile_workbook(book, **{key: {"Sheet1": held} for key, held in told.items()}), book, compile_workbook)[way]
        (table,) = Catalog.from_model(model).tables
        names = [column.name for column in table.columns]
        totals = {column.name: [names[at] for at in column.adds] for column in table.columns if column.role == ROW_TOTAL}
        assert bool(lines_known(of)["totals"]) == bool(totals), lines_known(of)
        return totals, [column.name for column in table.columns if column.role == MEASURE and column.name != "Year"], [[names[at] for at in held if names[at] != "Year"] for held in index_of(table).peer_sets]
    team = [["Rep", "Deals", "Value"], ["Ann", 3.0, 800.0], ["Bob", 4.0, 1120.0], ["Cy", 5.0, 1115.0], ["Dana", 12.0, 3035.0]]
    people = ["Ann", "Bob", "Cy"]
    assert laid(team, BY_COLUMN) == ({"Dana": people}, people, [people]), laid(team, BY_COLUMN)
    assert laid([team[0], team[-1], *team[1:-1]], BY_COLUMN) == ({"Dana": people}, people, [people])
    managers = [team[0], ["Kim Shaw", 27.0, 2113.0], ["Ann Low", 15.0, 1234.0], ["Bo Ray", 12.0, 879.0], ["Lee Hart", 31.0, 2422.0], ["Cy Fox", 18.0, 1457.0], ["Dee Pike", 13.0, 965.0]]
    totals, others, across = laid(managers, BY_COLUMN)
    assert totals == {"Kim Shaw": ["Kim Shaw: Ann Low", "Kim Shaw: Bo Ray"], "Lee Hart": ["Lee Hart: Cy Fox", "Lee Hart: Dee Pike"]} and across == [others] and len(others) == 4, (totals, others, across)
    regions = [["Region", "2023", "2024"], ["North"], ["Hull", 1210.0, 1420.0], ["York", 3405.0, 3611.0], ["Goole", 977.0, 1015.0], ["Total", 5592.0, 6046.0], ["South"], ["Bath", 2218.0, 2030.0], ["Wells", 1099.0, 1187.0], ["Total", 3317.0, 3217.0]]
    totals, others, across = laid(regions, BY_COLUMN)
    assert totals == {"North: Total": ["North: Hull", "North: York", "North: Goole"], "South: Total": ["South: Bath", "South: Wells"]}, totals
    assert others in across and ["North: Hull", "North: York", "North: Goole"] in across and not any({"North: Total", "South: Total"} & set(held) for held in across), across
    halves = [["Rep", "Men", "", "Women", ""], ["", "Deals", "Value", "Deals", "Value"], *([name, *figures, *more] for (name, *figures), more in zip(team[1:], ([2.0, 410.0], [6.0, 905.0], [1.0, 215.0], [9.0, 1530.0])))]
    totals, others, across = laid(halves, BY_GROUP)
    assert totals == {f"Dana: {what}": [f"{name}: {what}" for name in people] for what in ("Deals", "Value")} and all([f"{name}: {what}" for name in people] in across for what in ("Deals", "Value")), (totals, across)
    mines = [["State", "Mines", "Output"], ["Alabama", 41.0, 9120.0], ["Surface", 30.0, 5100.0], ["Underground", 11.0, 4020.0], ["Kentucky", 212.0, 39450.0], ["Surface", 120.0, 21300.0], ["Underground", 92.0, 18150.0],
             ["Ohio", 33.0, 7755.0], ["Surface", 21.0, 4110.0], ["Underground", 12.0, 3645.0]]
    assert laid(mines, BY_HEADING)[0] == {what: [f"Surface: {what}", f"Underground: {what}"] for what in ("Mines", "Output")}, laid(mines, BY_HEADING)
    # contrastive: the loading held her one more of the list; negative: no total at all
    assert laid(team, BY_COLUMN, kept={(5, 1)}) == ({}, [*people, "Dana"], [[*people, "Dana"]]), laid(team, BY_COLUMN, kept={(5, 1)})
    assert laid(team[:-1], BY_COLUMN) == ({}, people, [people]), laid(team[:-1], BY_COLUMN)


def test_a_total_printed_over_its_lines_stands_for_those_and_not_for_the_block_before():
    """"Kim Shaw" over her two people and "Lee Hart" over his: laid out with a column for the headings, the sheet was told
    that Lee Hart's 31 deals are those of Kim Shaw's people, who stand right over him, and held his own two under no one
    (made-up lists, 2026-12-28). Each total is told of with the lines that are named as its own, over it or under it.
    Contrastive: totals under their lines stand for those as before, and so does one whose lines name nothing."""
    from engine.sheet.arranged import WITH_HEADINGS
    def laid(rows):
        """[(a line, the lines it stands under)] of the sheet laid out with its headings, the totals after a mark."""
        book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})
        table = arranged(compile_workbook(book), book, compile_workbook)[WITH_HEADINGS][1].tabs[0].tables[0]
        return [(line.label, line.section) for line in table.lines], [line.label for line in table.printed]
    head, first, second = ["Rep", "Deals", "Value"], [["Ann Low", 15.0, 1234.0], ["Bo Ray", 12.0, 879.0]], [["Cy Fox", 18.0, 1457.0], ["Dee Pike", 13.0, 965.0]]
    kim, lee = ["Kim Shaw", 27.0, 2113.0], ["Lee Hart", 31.0, 2422.0]
    named = [("Kim Shaw Ann Low", ("Kim Shaw",)), ("Kim Shaw Bo Ray", ("Kim Shaw",)), ("Lee Hart Cy Fox", ("Lee Hart",)), ("Lee Hart Dee Pike", ("Lee Hart",))]
    for rows in ([head, kim, *first, lee, *second], [head, *first, kim, *second, lee]):
        assert laid(rows) == (named, ["Kim Shaw", "Lee Hart"]), laid(rows)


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


FIGURES = [1234.56, 980.5, 12045.0, 7.25, 330.1, 15600.99, 48.0, 2210.4]


def _uploaded(cells, header="Amount", beside=("Customer", "K"), name="Data"):
    """One table as a client uploads it, its cells as text (engine/tables.py table_grid): (its model's tab, the column)."""
    from engine.tables import table_grid
    lines = [f"{beside[0]},{header}", *(f'{beside[1]}{at},"{cell}"' for at, cell in enumerate(cells))]
    tab = compile_workbook(workbook_from_json({"name": "book", "tabs": [table_grid(name, "\n".join(lines) + "\n")]})).tabs[0]
    return tab, tab.tables[0].columns[1]


def _numbers(tab, position=1):
    return [cell.value if (cell := line.cells.get(position)) is not None and cell.kind == V_NUMBER else None for line in tab.tables[0].lines]


def test_a_columns_numbers_are_read_however_its_country_writes_them():
    """A sheet whose numbers another country writes was read as text, or a thousand times too small: of 39 ways of writing an
    amount 9 were read right, "1.234,56 €" as text and "1.250" as one and a quarter (2026-12-25; o6 of the outside set,
    "Berapa total penjualan semua nota?", served with no warning). A column's cells show the mark that stands before its
    decimals, and it is read by that mark; a unit or a currency beside the number stays the column's."""
    def swapped(text):
        return text.translate(str.maketrans(",.", ".,"))
    thin, hard = "\u202f", "\u00a0"
    ways = {"1,234.56": lambda v: f"{v:,.2f}", "$1,234.56": lambda v: f"${v:,.2f}", "1,234.56 USD": lambda v: f"{v:,.2f} USD", "Rs. 1,234.56": lambda v: f"Rs. {v:,.2f}",
            "1.234,56": lambda v: swapped(f"{v:,.2f}"), "1.234,56 €": lambda v: swapped(f"{v:,.2f}") + " €", "€ 1.234,56": lambda v: "€ " + swapped(f"{v:,.2f}"), "R$ 1.234,56": lambda v: "R$ " + swapped(f"{v:,.2f}"),
            "1234,56": lambda v: f"{v:.2f}".replace(".", ","), "1 234,56": lambda v: f"{v:,.2f}".replace(",", " ").replace(".", ","), "1 234,56 zł": lambda v: f"{v:,.2f}".replace(",", " ").replace(".", ",") + " zł",
            "1 234,56 € (narrow)": lambda v: f"{v:,.2f}".replace(",", thin).replace(".", ",") + hard + "€", "kr 1 234,56": lambda v: "kr " + f"{v:,.2f}".replace(",", hard).replace(".", ","),
            "1'234.56": lambda v: f"{v:,.2f}".replace(",", "'"), "CHF 1\u2019234.56": lambda v: "CHF " + f"{v:,.2f}".replace(",", "\u2019"), "１,２３４.５６": lambda v: "".join(chr(ord(c) + 0xfee0) if c.isdigit() else c for c in f"{v:,.2f}")}
    for name, write in ways.items():
        tab, column = _uploaded([write(v) for v in FIGURES])
        assert column.kind == V_NUMBER and _numbers(tab) == FIGURES and not tab.open, (name, _numbers(tab), tab.open)
    # India's groups, a percent, a dash for no decimals, a minus after the number, the Arabic digits
    assert _numbers(_uploaded(["₹1,50,000.00", "₹2,75,500.50", "₹980.00"])[0]) == [150000.0, 275500.5, 980.0]
    assert _numbers(_uploaded(["12,5 %", "7 %", "0,4 %"])[0]) == [0.125, 0.07, 0.004]
    assert _numbers(_uploaded(["12,- €", "1.250,- €", "7,50 €"])[0]) == [12.0, 1250.0, 7.5]
    assert _numbers(_uploaded(["1.234,56-", "980,50", "12.045,00-"])[0]) == [-1234.56, 980.5, -12045.0]
    assert _numbers(_uploaded(["١٢٣٤٫٥", "٩٨٠٫٢٥", "٧٫٥"])[0]) == [1234.5, 980.25, 7.5]
    # one cell shows the mark for its column: whole thousands beside it are thousands, by either mark
    assert _numbers(_uploaded(["1.250", "980,50", "12.045"])[0]) == [1250.0, 980.5, 12045.0]
    assert _numbers(_uploaded(["1,250", "980.50", "12,045"])[0]) == [1250.0, 980.5, 12045.0]
    assert _numbers(_uploaded(["1.250", "980.5", "12.045"])[0]) == [1.25, 980.5, 12.045]
    assert _numbers(_uploaded(["1.234.567", "2.345.678", "980.500"])[0]) == [1234567.0, 2345678.0, 980500.0]
    assert _numbers(_uploaded(["1 234", "12,5", "980"])[0]) == [1234.0, 12.5, 980.0] and _numbers(_uploaded(["1.234.567", "980,50", "12,5"])[0]) == [1234567.0, 980.5, 12.5]
    assert _uploaded(["1,234", "12,5", "980"])[0].open[2][0] == "12,5", "the comma between thousands in one cell, before a decimal in another: asked"
    # a slip among many is none: one cell in twenty shows a mark, one in fifty does not, and it asks nothing
    for slip in ("1,1024", "980,05"):
        tab, _column = _uploaded([*(f"{at},{250 + at}" for at in range(10, 60)), slip])
        assert _numbers(tab)[:2] == [10260.0, 11261.0] and _numbers(tab)[-1] is None and not tab.open, (slip, _numbers(tab)[:2], tab.open)
    # an English sheet of whole thousands is read as it always was, and asks nothing
    assert _numbers(_uploaded(["1,234", "12,345", "980"])[0]) == [1234.0, 12345.0, 980.0] and not _uploaded(["1,234", "12,345", "980"])[0].open


def test_what_is_no_number_stays_as_the_sheet_writes_it():
    """The other side of the same marks: sizes, versions, parts of a contract, telephone numbers, codes and names hold digits
    with points, commas and spaces between them and are no amount."""
    for cells in (["38,40,42", "36,38", "40,42,44"], ["3.0.800", "3.1.2", "2.9.14"], ["244 434 787", "244 434 981", "244 778 213"], ["+34 612 345 678", "+34 655 201 334", "+34 699 120 457"],
                  ["Table 1", "Table 12", "Table 3"], ["District 18", "District 2", "District 7"], ["T00", "T12", "T3"], ["10.0.0.1", "10.0.0.12", "192.168.1.4"], ["Sec. 4.12", "Sec. 4.13", "Sec. 5.10"],
                  ["2,1", "0,1", "3,0"], ["100.234.567", "100.234.981", "100.778.213"]):
        tab, column = _uploaded(cells)
        assert column.kind == V_TEXT and [line.cells[1].raw for line in tab.tables[0].lines] == cells and not any(_numbers(tab)), (cells, column.kind, _numbers(tab))
    # neither a list beside its pairs nor a column of names that holds one such cell asks anything
    assert not _uploaded(["38,40,42", "36,38", "40,42"])[0].open and not _uploaded(["Main St", "Sec. 4.12", "North Rd", "Oak Ln", "East Ave"])[0].open
    # what nothing says is left open: the three that may be numbers or not, and "1.234", which is one either way
    assert {cells[0]: _uploaded(cells)[0].open[2][0] for cells in (["244 434 787", "244 434 981"], ["Sec. 4.12", "Sec. 4.13"], ["2,1", "0,1"], ["100.234.567", "100.234.981"], ["2.632", "3.915"])} == {
        "244 434 787": "1 234", "Sec. 4.12": "Rs. 12.50", "2,1": "12,5", "100.234.567": "1.234.567", "2.632": "1.234"}
    tab, column = _uploaded(["2.632", "3", "3.915", "2.632", "4", "3.250", "2.875", "3.125", "3.375"])
    assert column.kind == V_NUMBER and _numbers(tab)[:3] == [2.632, 3.0, 3.915] and tab.open == {2: ("1.234", ("2.632", "3.915", "3.250", "2.875", "3.125", "3", "4"))}, tab.open
    # a real number, as every workbook's cells come, was read when it was typed: nothing is open
    assert not _tab([["Student", "GPA"], ["Ann", 2.632], ["Bob", 3.915], ["Cid", 3.004]]).open


def test_a_column_that_leaves_open_what_it_writes_is_read_as_the_workbooks_others_are():
    """"12,5" and "9,8" are numbers on a sheet that writes "1.234,56 €" beside them, on another tab too; "1.250" is 1,250 there
    and one and a quarter beside "$2,937.44". Nothing is taken from a workbook that shows both marks, or whose own numbers
    come with fractions, and pairs that all ascend ("38,40", "39,41") may be sizes beside a price."""
    from engine.tables import table_grid

    def book(*tabs):
        return compile_workbook(workbook_from_json({"name": "book", "tabs": [table_grid(name, "\n".join(",".join(f'"{cell}"' for cell in row) for row in rows) + "\n") if isinstance(rows[1][1], str) else {"name": name, "rows": rows} for name, rows in tabs]}))
    areas = ("Areas", [["Store", "Area", "Visitors"], ["Ulm", "12,5", "1.250"], ["Kiel", "9,8", "3.400"], ["Bonn", "31,2", "980"]])
    german = ("Sales", [["Store", "Sales"], ["Ulm", "1.234,56 €"], ["Kiel", "980,50 €"], ["Bonn", "2.210,40 €"]])
    english = ("Sales", [["Store", "Sales"], ["Ulm", "$2,937.44"], ["Kiel", "$980.50"], ["Bonn", "$1,210.40"]])
    typed = ("Sales", [["Store", "Sales"], ["Ulm", 1234.56], ["Kiel", 980.5], ["Bonn", 2210.4]])
    alone = book(areas).tabs[0]
    assert sorted(alone.open) == [2, 3] and alone.tables[0].columns[1].kind == V_TEXT and _numbers(alone, 2) == [1.25, 3.4, 980.0]
    beside = book(areas, german).tabs[0]
    assert not beside.open and _numbers(beside) == [12.5, 9.8, 31.2] and _numbers(beside, 2) == [1250.0, 3400.0, 980.0]
    points = book(areas, english).tabs[0]
    assert not points.open and points.tables[0].columns[1].kind == V_TEXT and _numbers(points, 2) == [1.25, 3.4, 980.0]
    assert sorted(book(areas, german, english).tabs[0].open) == [2, 3], "both marks shown: asked"
    assert sorted(book(areas, typed).tabs[0].open) == sorted(book(areas, german, typed).tabs[0].open) == [2, 3], "numbers typed as numbers, a point before their fractions: asked"
    shoes = ("Shoes", [["Model", "Sizes", "Price"], ["Clog", "38,40", "48,50 €"], ["Boot", "39,41", "1.089,95 €"], ["Loafer", "42", "64,99 €"]])
    assert book(shoes).tabs[0].open == {2: ("12,5", ("38,40", "39,41", "42"))} and _numbers(book(shoes).tabs[0], 2) == [48.5, 1089.95, 64.99]


def test_a_mark_the_loading_asked_for_reads_its_column_again_and_stays_with_it():
    """What the loading's question says of a column (engine/program/closed.py column_marks) is laid on the first compile: a tab
    whose cells it reads otherwise is compiled again, one read so already is not, and how sure the reading is stands on the
    column in this compile and in the next, on a family's column the least of its tabs'."""
    from engine.tables import table_grid
    months = [(name, "\n".join(["Store,Sales", *(f'{store},"{cell}"' for store, cell in zip(("Ulm", "Kiel", "Bonn"), cells))]) + "\n")
              for name, cells in (("Januar", ("12.045", "18.230", "980")), ("Februar", ("13.150", "17.900", "875")))]
    workbook = workbook_from_json({"name": "book", "tabs": [table_grid(name, text) for name, text in months] + [table_grid("Marks", 'Student,GPA\nAnn,"2.632"\nBob,"3.915"\nCid,"3.004"\n')]})
    roles: dict[int, dict] = {}
    before = compile_workbook(workbook, roles=roles)
    first = list(before.tabs)
    assert [sorted(tab.open) for tab in first] == [[2], [2], [2]] and _numbers(first[0]) == [12.045, 18.23, 980.0]
    marks = {"Januar": {2: (",", 0.8)}, "Februar": {2: (",", 0.9)}, "Marks": {2: (".", 0.7)}}
    after = compile_workbook(workbook, before=before, marks=marks, roles=roles, release=True)
    assert before.tabs[:2] == [None, None] and after.tabs[2] is first[2], "read by the point already, its tab stands"
    assert _numbers(after.tabs[0]) == [12045.0, 18230.0, 980.0] and _numbers(after.tabs[2]) == [2.632, 3.915, 3.004] and not after.tabs[0].open
    assert [tab.tables[0].columns[1].sure for tab in after.tabs] == [0.8, 0.9, 0.7] and after.tabs[0].tables[0].columns[0].sure == 1.0
    merged = after.families[0].table
    assert [column.sure for column in merged.columns] == [1.0, 1.0, 0.8]
    # compiled again for its dates or its groups, a tab keeps its marks and how sure they are
    again = compile_workbook(workbook, before=after, groups={"Januar": {1: {}}}, roles=roles, release=True)
    assert _numbers(again.tabs[0]) == [12045.0, 18230.0, 980.0] and again.tabs[0].tables[0].columns[1].sure == 0.8 and again.tabs[1].tables[0].columns[1].sure == 0.9


def test_a_minus_that_touches_a_figure_is_its_sign_where_nothing_touches_it_on_the_left():
    """An en dash writes a minus as typeset tables print it, and a minus after a bracket or a comma signs its figure.
    Before, a golf table's "To par" of "–6" was no number, "268 (–12)" read 12 and a coordinate pair
    "(40.880512, -73.881538)" read its longitude east (WikiTableQuestions csv/203-csv/134.csv, csv/203-csv/531.csv;
    the fresh dev set's georeferenced columns; 2026-12-03)."""
    def figures(text): return tuple(value for value, _start, _end in figures_of(text))
    assert parse_number("–6").value == -6 and parse_number("–0.4%").value == -0.004
    assert parse_number("−7").value == -7 and parse_number("+2").value == 2
    assert figures("268 (–12)") == (268.0, -12.0)
    assert figures("(40.880512, -73.881538)") == (40.880512, -73.881538)
    assert figures("Texas (31.827233, -99.423022)") == (31.827233, -99.423022)
    assert figures("−10 pts\n−15 pts") == (-10.0, -15.0) and figures("+12/-5") == (12.0, -5.0)
    # the same marks between two figures join them
    assert figures("3–2") == (3.0, 2.0) and figures("W 55-7") == (55.0, 7.0) and figures("10 -20") == (10.0, 20.0)
    assert figures("1996–97") == (1996.0, 1997.0) and figures("1913–1973") == (1913.0, 1973.0)
    assert figures("3 – 2") == (3.0, 2.0)
    # a dash before a bare year opens a span whose start is unwritten: no negative number
    assert parse_number("–1954") is None and [place.value for place in cell_places("–1954")] == [1954.0]
    # a code that only ends in a figure still measures nothing, and a lone dash is no number
    assert cell_places("A-123") == () and parse_number("–") is None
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


def test_a_day_in_digits_is_read_whatever_words_stand_beside_its_time():
    """A day written in digits with its year last is that day whatever short words stand beside its time of day, in any
    language's letters, and whatever zone it names: "6/8/2024 5:20 PM" was no day to the first compile, so its sheet was
    compiled again for it (a sheet of 122,676 lines took 32 seconds more, 2026-12-25). What the words say of the time is
    read when the workbook is loaded (engine/program/dates.py), never here: the period gives its day alone. Contrast: a
    line of text that opens with a day, a stretch of time, a day with a word and no time, a time alone and a day no
    calendar holds are no such day; a time after the figures that are no date is none either."""
    for text in ("6/8/2024 5:20 PM", "06/08/2024 05:20:11 PM", "6/8/2024 5:20PM", "6/8/2024 5:20 p. m.", "6/8/2024 5:20 p.m. EST", "6/8/2024 5:20 PM (UTC)", "6/8/2024, 17:20", "6/8/2024 17:20 -0500",
                 "6/8/2024 5:20 PM +02:00", "6/8/2024 17:20:11.250", "6/8/2024 5:20 μ.μ.", "6/8/2024 5:20 오후", "6/8/24 5:20 PM", "6/8/2024 17:20"):
        period = parse_period(text)
        assert period is not None and (period.kind, period.start, period.end, period.clock) == (P_DAY, "2024-06-08", "2024-06-08", None), (text, period)
    assert parse_period("16.05.2024 21:48 Uhr").start == "2024-05-16" and parse_period("16.05.2024, 21:48").start == "2024-05-16"
    for text in ("6/8/2024 5:20 PM - 6:30 PM", "6/8/2024 5:20 PM meeting with John", "6/8/2024 5:20 PM on 3 floors", "6/8/2024 meeting at 5:20 PM", "6/8/2024 PM", "13/14/2024 5:20 PM", "5:20 PM"):
        assert parse_period(text) is None, (text, parse_period(text))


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
    # each total is read by the lines under it alone (_totals_alone): a foot that ties nothing is a record, the totals stay printed
    rows[-1] = ["Total", 99, 98, 97, 96]
    table = _tab(rows).tables[0]
    assert [line.row for line in table.printed] == [2, 6] and 9 in [line.row for line in table.lines]


def test_a_total_under_its_lines_is_read_by_the_lines_right_over_it():
    """Medicare's contract summary (gv_cms, 2026-12-25) prints the total of all plans first and each group's subtotal
    under its plans. Read as the sum of every line since the last total, the first subtotal held the grand total as
    well, tied nothing and was a plan like the others: a total over the plans counted each of them twice. Of 2,522 lines
    that a column sum closes in 1,500 office workbooks, read without their formulas as an upload sends them, 1,095 were
    totals; 1,324 are now."""
    rows = [["Plan type", "Contracts", "Members"], ["All plans", 922, 36351], ["Local", 682, 35839], ["Fee plans", 4, 34], ["Savings", 2, 3], ["Regional", 15, 149],
            ["Advantage plans", 703, 36025], ["Cost", 6, 197], ["Health plans", 5, 47], ["Elderly care", 208, 82], ["Other plans", 219, 326], ["Drug plans", 48, 25481]]

    def read(rows, **more):
        table = _tab_heads(rows, {1}, **more).tables[0]
        return [line.label for line in table.printed], {line.label: line.section for line in table.lines}
    printed, under = read(rows)
    assert {"Advantage plans", "Other plans"} <= set(printed), printed
    assert under["Savings"] == ("Advantage plans",) and under["Elderly care"] == ("Other plans",), under
    # a line with figures in some years only is of the block too: with it every year adds up, without it the first two
    rows = [["Certificate", "1980", "1990", "2000", "2010"], ["All airmen", 9421, 8230, 7755, 7308], ["Student", 1998, 1286, 931, 1192], ["Recreational", "", "", 34, 52],
            ["Private", 3572, 2995, 2519, 2021], ["Commercial", 1831, 1497, 1216, 1238], ["Airline", 696, 1076, 1415, 1422], ["All but students", 6099, 5568, 5184, 4733], ["Instructors", 604, 637, 802, 966]]
    printed, under = read(rows)
    assert printed == ["All but students"] and under["Recreational"] == under["Airline"] == ("All but students",) and under["Student"] == (), (printed, under)
    # near neighbours, whose figures add up and say nothing by it: the same round figure on every line of a credit form,
    # a tax table's steps, two shares of a hundred, and a line that opens a heading of its own
    rows = [["Term", "Party A", "Party B"], ["Rate", 7, 9], ["Threshold", 100000, 100000], ["Minimum", 150000, 150000], ["Delivery amount", 250000, 250000], ["Return amount", 250000, 250000]]
    assert read(rows)[0] == [], read(rows)
    rows = [["Pay in 2008", "2009", "2010", "2011"], ["$5,000", 5000, 5670, 6020], ["$10,000", 10000, 11340, 12040], ["$20,000", 20000, 22680, 24080], ["$30,000", 30000, 34020, 36120], ["$40,000", 40000, 45370, 48160]]
    assert read(rows)[0] == [], read(rows)
    rows = [["Homes", "1990", "2000", "2010"], ["Garage", 71, 78, 83], ["With", 76, 85, 89], ["Without", 24, 15, 11], ["Fireplace", 100, 100, 100], ["None", 34, 40, 45]]
    assert read(rows)[0] == [], read(rows)
    rows = [["Households", "All", "Family"], ["Homes", 9114, 8803], ["Without elderly", 61843, 45149], ["With elderly", 16990, 13261], ["Marital status:"], ["Married", 78833, 58410], ["Single", 2766, 141]]
    assert "Married" in read(rows)[1], read(rows)
    # negative: a subtotal the lines over it do not add up to is a line
    rows = [["Plan type", "Contracts", "Members"], ["All plans", 922, 36351], ["Local", 682, 35839], ["Fee plans", 4, 34], ["Savings", 2, 3], ["Regional", 15, 149], ["Other names", 741, 38025], ["Cost", 6, 197]]
    assert read(rows)[0] == [], read(rows)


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


def test_a_lone_figure_over_repeated_labels_is_a_panels_name():
    """A survey's spending groups, "$0", "$1 to $50", "$51 to $250", each alone on its line over the same sources: "$0"
    is a number, so it was a line of its own with every figure blank, the sources under it stood under the heading
    above, and a listing by group named that heading for "$0" (the generated sweep, 2026-12-25). What stands over the
    labels the other groups stand over is their sibling, whatever its own text says; a source whose figures are
    withheld is a line of the group all the same."""
    rows = [["", "Before", "After"], ["Spent in three months", "", ""],
            ["$0", "", ""], ["grown", 10, 14], ["legal", 7, 12], ["other", 3, 4],
            ["$1 to $50", "", ""], ["grown", 5, 7], ["legal", 19, 64], ["other", "f", "f"],
            ["$51 to $250", "", ""], ["grown", 8, 9], ["legal", 21, 40], ["other", 2, 1]]
    table = _tab(rows).tables[0]
    sections = {line.row: line.section for line in table.lines}
    assert 3 not in sections and sections[4][-1] == "$0" and sections[8] == ("$1 to $50",) and sections[14] == ("$51 to $250",), sections
    # contrastive: a lone figure over labels that stand under no other lone cell is a line of the list
    rows = [["", "Before", "After"], ["$0", "", ""], ["grown", 10, 14], ["legal", 7, 12], ["$1 to $50", "", ""], ["bought", 5, 7], ["found", 19, 64]]
    assert 2 in [line.row for line in _tab(rows).tables[0].lines]
    # negative: a lone figure in a column of figures heads nothing
    rows = [["Year", "All"], [1953, 5160], [1946, ""], [1954, 5621], [1955, 6185], [1947, ""], [1954, 5621], [1955, 6185]]
    assert not _tab(rows).tables[0].bands


def test_labels_over_the_middle_of_their_groups_name_the_whole_group():
    """The Census Bureau's trade history types "Balance", "Exports" and "Imports" over the second of the three columns
    each names (Total | Goods | Services). A label names the columns from its own on, so the total of the exports was
    "Balance Total" and "Exports Total" was the imports' (616,882 for 656,094 of 1992: the generated sweep, 2026-12-25).
    The names below say where the groups begin: they are whole only from the column before each label on."""
    three = ["Total", "Goods", "Services"]
    body = [[f"y{i}", *(10 * i + j for j in range(9))] for i in range(1, 5)]
    names = lambda rows: [column.name for column in _tab_heads(rows, (1, 2)).tables[0].columns]
    whole = ["Period", *(f"{group} {name}" for group in ("Balance", "Exports", "Imports") for name in three)]
    middle = ["", "", "Balance", "", "", "Exports", "", "", "Imports", ""]
    assert names([middle, ["Period", *three * 3], *body]) == whole
    # the same with an empty column between the groups
    spaced = [["", "", "Balance", "", "", "", "Exports", "", "", "", "Imports", ""], ["Period", *three, "", *three, "", *three],
              *([row[0], *row[1:4], "", *row[4:7], "", *row[7:10]] for row in body)]
    assert names(spaced) == whole
    # contrastive: labels at the first columns name from there on, and a lone total before whole groups is no part of one
    assert names([["", "Balance", "", "", "Exports", "", "", "Imports", "", ""], ["Period", *three * 3], *body]) == whole
    lone = [["", "", "Men", "", "", "Women", "", ""], ["Period", "Total", "Young", "Old", "Total", "Young", "Old", "Total"], *(row[:8] for row in body)]
    assert names(lone) == ["Period", "Total", "Men Young", "Men Old", "Men Total", "Women Young", "Women Old", "Women Total"]
    # negative: names that repeat in no group say nothing of where a group begins
    plain = [["", "", "Balance", "", "", "Exports", ""], ["Period", "Total", "Goods", "Services", "All", "Things", "Work"], *(row[:7] for row in body)]
    assert names(plain) == ["Period", "Total", "Balance Goods", "Balance Services", "Balance All", "Exports Things", "Exports Work"]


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

    def counted(grid, *level):
        reads.append(grid.tab.name)
        return read_roles(grid, *level)

    def shape(tab):
        return ([(line.row, line.role, line.signals, line.section) for line in tab.lines],
                [([(line.row, line.role, line.signals, line.section) for line in table.lines], [(line.row, line.role, line.signals) for line in table.printed],
                  [(column.name, column.role, column.kind) for column in table.columns]) for table in tab.tables])
    compiler.read_roles = counted
    try:
        roles: dict[int, dict] = {}
        before = compile_workbook(book, roles=roles)
        assert reads == ["Rates", "Dated", "Other"] and sorted(roles) == [0, 1, 2]
        kept = {at: {place: dict(held) for place, held in lists.items()} for at, lists in roles.items()}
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
        # a tab told that a line of its is of the list reads its lines again, and what is kept is that reading: a compile
        # after it for groups alone takes the lines as this one read them, not as the first did
        bills, roles, said = workbook_from_json({"name": "book", "tabs": [{"name": "Bills", "rows": BILLS}]}), {}, {"kept": {"Bills": _filled(BILLS, 2)}}
        first = compile_workbook(bills, roles=roles)
        listed = compile_workbook(bills, before=first, roles=roles, **said)
        again = compile_workbook(bills, before=listed, groups={"Bills": {1: {}}}, roles=roles, **said)
        held = [[line.label for line in model.tabs[0].tables[0].lines] for model in (first, listed, again)]
        assert held == [["Power", "Water", "Food"], *[["Rent", "Power", "Water", "Food"]] * 2], held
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
        assert kept_plants[0][10][0] == names.HEADER and first.lines[9].role == names.RECORD, "read a header, set a record by the regions"
        read = {at: dict(held) for at, held in kept_plants.items()}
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
    all codes written with a leading zero is a header's axis, added into no sum. Written without the zeros, the same
    header is the count 1 to 12 it reads as: no line's figures are the sum of all over it, and each year's Total is
    read by the two lines right over it alone (2026-12-25)."""
    def book(grades):
        rows = [["Year", "Sector", "K", *grades, "Total"]]
        for at, year in enumerate(("2020 - 2021", "2021 - 2022", "2022 - 2023")):
            public = [100 + at + g for g in range(13)]
            private = [10 + g for g in range(13)]
            rows += [[year, "Public", *public, sum(public)], ["", "PNPE", *private, sum(private)], ["", "Total", *(a + b for a, b in zip(public, private)), sum(public) + sum(private)]]
        return [line for table in _tab(rows).tables for line in table.printed]
    printed = book([f"{g:03d}" for g in range(1, 13)])
    assert [line.cells[1].value for line in printed] == ["Total"] * 3, [line.row for line in printed]
    printed = book(list(range(1, 13)))
    assert [line.cells[1].value for line in printed] == ["Total"] * 3, [line.row for line in printed]


def test_digits_a_number_does_not_give_back_are_kept_as_written():
    """Five accounts of nineteen digits that differ in their last were counted as two, and a postcode "02139" was given
    as 2139 (review, 2026-12-25). A cell with digits a number does not give back, a zero before them or more of them than
    a number keeps apart, holds them as written, typed as a text or as an integer, and still counts as the number it
    says: a header "001" ... "012" is the axis of one to twelve, under its own names. Contrastive: fifteen digits or
    fewer, and more of them that a number does give back, are held as before. Negative: "2,139", "0", "0.5" and a word
    are no such digits, and a whole number of four hundred digits is a text and raises nothing. A bin "1E2" was shown as
    100 and held the items of bin 100 (2026-12-26): whole digits, a letter e and whole digits are such a code, and still
    count as the number they read as. Contrastive: "1.5E+05", "1E+05" and "2.0E5" are numbers as a program writes them."""
    from engine.program.semantics import cell_text
    from engine.sheet.values import digits_kept
    for text, kept in (("02139", True), ("0452", True), ("07700900123", True), ("-0012", True), ("1234567890123456789", True), ("9007199254740993", True), ("9" * 400, True),
                       ("1E2", True), ("12e4", True), ("1.5E+05", False), ("1E+05", False), ("2.0E5", False), ("1E-2", False), ("E2", False),
                       ("2139", False), ("2,139", False), ("0", False), ("0.5", False), ("00.5", False), ("007A", False), ("123456789012345", False), ("1234567890123456", False), ("10000000000000000", False)):
        assert digits_kept(text) is kept, (text[:20], len(text))
    account, other = 1234567890123456781, 1234567890123456783
    table = _tab([["Name", "Account", "Zip"], ["Ann", account, "02139"], ["Bo", str(other), "02140"], ["Cy", 17, "2139"], ["Dee", 1234567890123456, 1002]]).tables[0]
    assert [column.kind for column in table.columns] == [V_TEXT, V_NUMBER, V_NUMBER], [column.kind for column in table.columns]
    assert [cell_text(line.cells[1]) for line in table.lines] == [str(account), str(other), "17", "1234567890123456"], [cell_text(line.cells[1]) for line in table.lines]
    assert [cell_text(line.cells[2]) for line in table.lines] == ["02139", "02140", "2139", "1002"], [cell_text(line.cells[2]) for line in table.lines]
    counted = [(line.cells[1].value, line.cells[2].value) for line in table.lines]
    assert counted == [(float(account), 2139.0), (float(other), 2140.0), (17.0, 2139.0), (1234567890123456.0, 1002.0)], counted
    bins = _tab([["Item", "Bin", "Volts"], ["bolt", "1E2", "1.5E+05"], ["nut", "100", "2E+03"], ["gear", "3E1", 40.0], ["cam", 30.0, "1200"]]).tables[0]
    assert [[(cell_text(line.cells[at]), line.cells[at].value) for line in bins.lines] for at in (1, 2)] == [[("1E2", 100.0), ("100", 100.0), ("3E1", 30.0), ("30", 30.0)], [("150000", 150000.0), ("2000", 2000.0), ("40", 40.0), ("1200", 1200.0)]]
    grades = [f"{grade:03d}" for grade in range(1, 13)]
    for header, named in ((grades, grades), (list(range(1, 13)), [str(grade) for grade in range(1, 13)])):
        table = _tab([["School", *header], ["Elm", *(100 + at for at in range(12))], ["Oak", *(140 + 3 * at for at in range(12))], ["Fir", *(90 + 2 * at for at in range(12))]]).tables[0]
        assert table.header_rows == (1,) and [axis.kind for axis in table.axes] == [AXIS_SEQUENCE] and [column.name for column in table.columns[1:]] == named, (header, table.header_rows, [axis.kind for axis in table.axes])
    huge = _tab([["Name", "Number"], ["Ann", int("9" * 400)], ["Bo", 12], ["Cy", 9]]).tables[0]
    assert [(line.cells[1].kind, line.cells[1].value) for line in huge.lines] == [(V_TEXT, "9" * 400), (V_NUMBER, 12.0), (V_NUMBER, 9.0)], [line.cells[1].kind for line in huge.lines]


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
    """Two lists of the same things under one header: a table each, and one family of both."""
    rows = [["Pipe", "Vol", "", "Pipe", "Vol"], ["a", 1, "", "a", 5], ["b", 2, "", "b", 6], ["c", 3, "", "c", 7]]
    book = compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": "S", "rows": rows}]}))
    assert len(book.tabs[0].tables) == 2
    family = book.families[0]
    assert family.basis == "repeated_blocks" and len(family.table.lines) == 6
    assert family.table.lines[3].cells[1].address == "D2"


def _addressed(table):
    """Each line's cells as (address, what the sheet wrote), columns in order."""
    return [[(cell.address, cell.raw) for _, cell in sorted(line.cells.items())] for line in table.lines]


def test_a_list_broken_into_blocks_side_by_side_is_one_table():
    """A page breaks a long list into blocks beside each other and says the header again over each: "where does Ohio rank
    among the states by size of its economy" was ranked among half of them, and the top five of the first half were
    served as the top five (the generated sweep, 2026-12-25; 12 of WikiTableQuestions' 2,108 training and dev tables are
    broken so). The later blocks' lines go on under the first's, so a total printed over the first ties the whole
    list; every cell keeps its address, and a column of marks the header names nothing of keeps its marks."""
    rows = [["State", "Output", "Sites", "", "State", "Output", "Sites", ""],
            ["All states", 340, 41, "", "Dunmere", 15, 3, ""], ["Ardale", 40, 5, "", "Eastlin", 60, 8, "e"], ["Bexford", 25, 6, "", "Farrow", 35, 2, ""], ["Corwen", 90, 10, "", "Gilden", 75, 7, ""]]
    model = _tab(rows)
    assert len(model.tables) == 1
    table = model.tables[0]
    assert [c.name for c in table.columns][:3] == ["State", "Output", "Sites"]
    assert [line.cells[0].raw for line in table.lines] == ["Ardale", "Bexford", "Corwen", "Dunmere", "Eastlin", "Farrow", "Gilden"]
    assert [line.label for line in table.printed] == ["All states"], "the total of the whole list"
    assert _addressed(table)[3:5] == [[("E2", "Dunmere"), ("F2", 15), ("G2", 3)], [("E3", "Eastlin"), ("F3", 60), ("G3", 8), ("H3", "e")]]
    assert table.wrapped and [line.row for line in table.lines] == [3, 4, 5, 6, 7, 8, 9], "its lines are numbered as they go on"
    book = compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": "S", "rows": rows}]}))
    assert not book.families and len(book.tabs[0].tables) == 1
    # A percent keeps its format under a column of plain numbers, a merge and a note below their places.
    rows = [["Growth by state"], ["State", "Growth", "State", "Growth"], ["Ardale", 0.25, "Corwen", 0.5], ["Bexford", 0.75, "Dunmere", 0.125], ["Source: a survey"]]
    model = _tab(rows, merges=[{"s": {"r": 0, "c": 0}, "e": {"r": 0, "c": 3}}], columnFormats=[{"f": "General"}, {"f": "0%"}, {"f": "General"}, {"f": "0%"}])
    table = model.tables[0]
    assert len(model.tables) == 1 and [cell[1] for cell in _addressed(table)] == [("B3", 0.25), ("B4", 0.75), ("D3", 0.5), ("D4", 0.125)]
    assert table.columns[1].format_kind == F_PERCENT and table.context.titles == (("A1", "Growth by state"),)


def test_a_broken_list_goes_on_in_its_own_order():
    """A list of years goes on down each block, or reads across the blocks, as its years say; one in no order goes on
    down. A line of names in its midst, read as a header, is one of its lines."""
    down = [["Year", "Winner", "Year", "Winner"], [1990, "ann", 1994, "eve"], [1991, "bob", 1995, "fay"], [1992, "cal", 1996, "gus"], [1993, "dee", 1997, "hal"]]
    across = [["Year", "Winner", "Year", "Winner"], [1990, "ann", 1991, "bob"], [1992, "cal", 1993, "dee"], [1994, "eve", 1995, "fay"], [1996, "gus", 1997, "hal"]]
    for rows in (down, across):
        table, = _tab(rows).tables
        assert [line.cells[0].raw for line in table.lines] == list(range(1990, 1998)) and [line.cells[1].raw for line in table.lines] == ["ann", "bob", "cal", "dee", "eve", "fay", "gus", "hal"]
    table, = _tab([["Name", "Height", "Name", "Height"], ["Tor", 9, "Pike", 6], ["Fell", 8, "Knott", 5], ["Crag", 7, "Seat", 4]]).tables
    assert [line.cells[0].raw for line in table.lines] == ["Tor", "Fell", "Crag", "Pike", "Knott", "Seat"]
    rows = [["Code", "Year", "Code", "Year"], ["A", 1951, "A1", 1957], ["B", 1952, "B1", 1958], ["BB", 1953, "BB1", "none"], ["C", 1954, "C1", 1960], ["D", 1955, "D1", 1961]]
    held = line_roles.header_lines
    heads = {("Code", 4), ("BB", 4), ("Year", 4), ("Plant", 4), ("Code", 2), ("Year", 2), ("Plant", 2)}      # the lines read as headers, by their first cell, on the sheet and laid out
    line_roles.header_lines = lambda grid, facts, printed: {r: [] for r, line in grid.rows.items() if 1 in line and (line[1].raw, max(line)) in heads}
    try:
        table, = _tab(rows).tables
        assert [line.cells[0].raw for line in table.lines] == ["A", "B", "BB", "C", "D", "A1", "B1", "BB1", "C1", "D1"]
        # Two broken lists, one under the other with a header of its own: each is one list.
        first, second = _tab([*down, [], ["Plant", "Cost", "Plant", "Cost"], ["Ash", 12, "Elm", 15], ["Birch", 13, "Fir", 11], ["Cedar", 14, "", ""]]).tables
        assert len(first.lines) == 8 and [c.name for c in second.columns] == ["Plant", "Cost"]
        assert _addressed(second) == [[("A8", "Ash"), ("B8", 12)], [("A9", "Birch"), ("B9", 13)], [("A10", "Cedar"), ("B10", 14)], [("C8", "Elm"), ("D8", 15)], [("C9", "Fir"), ("D9", 11)]]
    finally:
        line_roles.header_lines = held


def test_a_small_total_of_a_list_in_blocks_side_by_side_is_told_of_its_own_blocks_lines():
    """A list a page wraps into two blocks beside each other is compiled a second time, laid out as the one list it is, and
    what the loading read of its lines went lost on the way: "Team A", 11 under Ann's 7 and Bob's 4, told to stand for
    them, was a player again, and so was "Team B" beside it (made-up lists, 2026-12-26). Each such line is told there too,
    with the rows its own block's lines stand on (compiler._summed_there). Contrastive: told of one block alone, the
    other's stays in the list, and so do both where nothing is told; a list in one block is as before. Negative: a line
    whose own column holds nothing on the rows it is said to stand for is no total."""
    from engine.sheet.compiler import _summed_there

    def read(rows, summed=None):
        (table,) = compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]}), summed={"Sheet1": summed} if summed else None).tabs[0].tables
        return {line.label: line.section for line in table.lines}, [line.label for line in table.printed]
    blocks = [["Name", "Size", "", "Name", "Size"], ["Ann", 7.0, "", "Cy", 9.0], ["Bob", 4.0, "", "Dee", 3.0], ["Team A", 11.0, "", "Team B", 12.0]]
    of_a, of_b = {(4, 1): (2, 3), (4, 2): (2, 3)}, {(4, 4): (2, 3), (4, 5): (2, 3)}
    in_a, in_b, teams = dict.fromkeys(("Ann", "Bob"), ("Team A",)), dict.fromkeys(("Cy", "Dee"), ("Team B",)), ["Team A", "Team B"]
    assert read(blocks, {**of_a, **of_b}) == ({**in_a, **in_b}, teams), read(blocks, {**of_a, **of_b})
    assert read(blocks, of_a) == ({**in_a, "Cy": (), "Dee": (), "Team B": ()}, ["Team A"]), read(blocks, of_a)
    lines, printed = read(blocks, of_b)
    assert (sorted(lines), printed) == (["Ann", "Bob", "Cy", "Dee", "Team A"], ["Team B"]) and read(blocks) == (dict.fromkeys(("Ann", "Bob", "Cy", "Dee", "Team A", "Team B"), ()), []), (lines, printed, read(blocks))
    down = [[row[0], row[1]] for row in blocks] + [[row[3], row[4]] for row in blocks[1:]]
    assert read(down, {(4, 1): (2, 3), (7, 1): (5, 6)}) == ({**in_a, **in_b}, teams), "one block, one line under the other"
    # negative: where each cell of the list laid out stands on the tab, of a line that is nowhere in it and of rows no line of its block is on
    stood = {(2, 1): (2, 1), (3, 1): (3, 1), (4, 1): (4, 1), (5, 1): (2, 4), (6, 1): (3, 4), (7, 1): (4, 4)}
    assert _summed_there({(4, 1): (2, 3), (4, 4): (2, 3)}, stood) == {(4, 1): (2, 3), (7, 1): (5, 6)}
    assert _summed_there({(9, 1): (2, 3), (4, 4): (8, 9)}, stood) == {} == _summed_there({}, stood)


def test_blocks_side_by_side_that_are_no_one_list_stay_tables():
    """Two tables beside each other are no list broken in two: a title over each, or over the later alone; the same things
    in both; figures with no key; a longer block after a shorter; a column that compares them line by line; a block
    with no line yet."""
    def tables(rows, **more):
        return [[c.name for c in table.columns] for table in _tab(rows, **more).tables]

    names = ["Trader", "Pnl", "", "Trader", "Pnl"]
    lines = [["ann", 5, "", "eve", 8], ["bob", 6, "", "fay", 9], ["cal", 7, "", "gus", 3]]
    assert tables([names, *lines]) == [["Trader", "Pnl"]]
    assert len(tables([["North desk", "", "", "South desk", ""], names, *lines])) == 2
    assert len(tables([["", "", "", "South desk", ""], names, *lines])) == 2
    assert len(tables([names, ["ann", 5, "", "cal", 8], ["bob", 6, "", "bob", 9], ["cal", 7, "", "ann", 3]])) == 2
    assert len(tables([names, *lines, ["", "", "", "hal", 4]])) == 2
    assert len(tables([[*names, ""], *([*line, line[4] - line[1]] for line in lines)])) == 2
    assert len(tables([["MW", "Price", "MW", "Price"], [40, 2.5, 35, 3.5], [10, 2.25, 80, 3.25], [70, 2.75, 5, 3.75], [20, 2.0, 60, 3.0], [55, 2.1, 15, 3.1]])) == 2


def test_two_lists_side_by_side_are_one_only_where_their_figures_are_of_one_unit():
    """Flour, sugar and salt in kg ("5000 kg") beside bowls, plates and cups by the piece ("2500"), under one header said
    twice, were read as one list of six that a page breaks in two, its figures in no unit (a made-up sheet,
    2026-12-25). Two blocks whose figures state different units, or the one a unit and the other none, are two tables,
    each column in its own unit. Contrastive: the second block in kg too is the rest of one list, and so are states whose
    output stands in two blocks, in tons or as plain numbers. A unit in a word's forms is one: of eight scorers on two
    halves of a page, "5 goals" over "3 goals" beside "2 goals" over "1 goal", four were counted (a made-up sheet,
    2026-12-26); the halves in goals and in cards are two lists. Negative: a block of fewer than three figures states no
    unit, and a dash is none."""
    def read(one, other, head=("Item", "In stock")):
        rows = [[*head, "", *head], *([*left, "", *right] for left, right in zip(one, other))]
        return [(table.columns[1].unit, _cells(table, table.columns[0].name)[0]) for table in _tab(rows).tables]
    weighed = [("Flour", "5000 kg"), ("Sugar", "1200 kg"), ("Salt", "340 kg")]
    names, others = ["Flour", "Sugar", "Salt"], ["Bowls", "Plates", "Cups"]
    counted = list(zip(others, ("2500", "1800", "960")))
    assert read(weighed, counted) == [("kg", names), ("", others)], read(weighed, counted)
    assert read(counted, weighed) == [("", others), ("kg", names)], "either way round"
    assert read(weighed, [(name, float(figure)) for name, figure in counted]) == [("kg", names), ("", others)], "typed as numbers"
    for beside, tables in (([("Oil", "2500 l"), ("Milk", "1800 l"), ("Wine", "960 l")], [("kg", names), ("l", ["Oil", "Milk", "Wine"])]), ([("Rice", "2500 kg"), ("Oats", "1800 kg"), ("Beans", "960 kg")], [("kg", [*names, "Rice", "Oats", "Beans"])])):
        assert read(weighed, beside) == tables, (beside, read(weighed, beside))
    left, right = [("Ardale", 40), ("Bexford", 25), ("Clifton", 31), ("Cray", 12)], [("Corwen", 90), ("Dunmere", 15), ("Eastlin", 60), ("Farrow", 35)]
    states = [name for name, _output in (*left, *right)]
    tons = lambda block: [(name, f"{output} tons") for name, output in block]     # noqa: E731
    assert read(left, right, ("State", "Output")) == [("", states)] and read(tons(left), tons(right), ("State", "Output")) == [("tons", states)], (read(left, right, ("State", "Output")), read(tons(left), tons(right), ("State", "Output")))
    assert read(tons(left), [*tons(right[:1]), *((name, "-") for name, _output in right[1:])], ("State", "Output")) == [("tons", states)], "a dash is no figure of another unit"
    assert [held for _unit, held in read(weighed, [*counted[:2], ("", "")])] == [[*names, "Bowls", "Plates"]], "two figures state no unit"
    scorers, late = ["Ann", "Bo", "Cy", "Dee"], ["Eve", "Flo", "Gus", "Hal"]
    first = list(zip(scorers, ("5 goals", "4 goals", "3 goals", "3 goals")))
    for tallies in (("2 goals", "1 goal", "1 goal", "1 goal"), ("2 goals", "2 goals", "2 goals", "1 goal")):
        assert read(first, list(zip(late, tallies)), ("Player", "Tally")) == [("goals", [*scorers, *late])], (tallies, read(first, list(zip(late, tallies)), ("Player", "Tally")))
    cards = read(first, list(zip(late, ("2 cards", "2 cards", "1 card", "1 card"))), ("Player", "Tally"))
    assert [held for _unit, held in cards] == [scorers, late] and [unit[:4] for unit, _held in cards] == ["goal", "card"], cards


def test_halves_of_a_table_are_one_family_whatever_column_has_no_header():
    """A list of states runs down the left half of a page and on down the right, a column of footnote marks beside the
    figures there: "which state spent the least" was read of one half (2026-12-25). Where the halves are no one list laid
    in two (the right one runs longer), they are one family by the headers they show."""
    head = ["State", "Spent", "Share"]
    left = [["Kano", 802, 0.4], ["Lagos", 33, 0.1], ["Oyo", 4036, 1.5], ["Osun", 310, 0.3]]
    right = [["Edo", 73, "e", 0.2], ["Delta", 577, "", 0.5], ["Kogi", 21, "e", 0.1], ["Benue", 811, "", 1.2], ["Imo", 64, "", 0.3]]
    rows = [[*head, "State", "Spent", "", "Share"], *[[*one, *other] for one, other in zip([*left, ["", "", ""]], right)]]
    book = compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": "S", "rows": rows}]}))
    family, = book.families
    assert family.basis == "repeated_blocks" and [column.name for column in family.table.columns] == ["", *head, "F"]
    assert [line.cells[1].raw for line in family.table.lines] == [line[0] for line in (*left, *right)]
    assert family.table.lines[4].cells[3].address == "G2" and family.table.lines[4].cells[4].raw == "e" and 4 not in family.table.lines[0].cells
    # contrastive: a named column only one of them has is another table's
    rows[0][5] = "Grade"
    assert not compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": "S", "rows": rows}]})).families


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
    assert [(column.name, column.kind) for column in table.columns] == [("Player", V_TEXT), ("-1967", V_NUMBER), ("Total", V_NUMBER), ("-1967 #2", V_NUMBER), ("Total #2", V_NUMBER)]
    assert [line.cells[2].value for line in table.lines] == [45.0, 40.0, 48.0] and cell_text(table.lines[0].cells[2]) == "45(11)"
    assert [line.cells[4].value for line in table.lines] == [11.0, 2.0, 1.0]      # what the bracket holds is a column of its own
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
    # a bracket left open holds its figure too: read as text, the two lines of coefficients were lines of the header
    model = [["", "high-growth firms", "low-growth firms"], ["", "tobit model", "tobit model"], ["size", "0.796 (0.161", "0.307 (0.135"], ["age", "-0.027 (0.192", "0.002 (0.169"], ["pseudo r2", 0.234, 0.116], ["firms", 895, 302]]
    table = _tab(model).tables[0]
    assert table.header_rows == (1, 2) and [line.cells[1].value for line in table.lines] == [0.796, -0.027, 0.234, 895], (table.header_rows, [line.cells for line in table.lines])
    # contrastive: a bracket holding words is no aside, closed or left open, and an accounting negative still reads negative
    rows = [["Team", "Best"], ["a", "4 (last: 1958)"], ["b", "2 (first: 1950)"], ["c", "1 (last: 1949"], ["d", "(1,234)"]]
    table = _tab(rows).tables[0]
    assert table.columns[1].kind != V_NUMBER and table.lines[3].cells[1].value == -1234.0
    # negative: a plain text column stays text
    rows = [["Code", "Name"], ["a", "Region (North)"], ["b", "Region (South)"], ["c", "Region (East)"]]
    assert _tab(rows).tables[0].columns[1].kind == V_TEXT


def test_a_number_is_read_under_any_currency_mark():
    """A pay column written "US$57,500.00" was text (a staff workbook's three pay columns, 2026-12-25): no question could
    add it, average it or set it beside another. Any currency sign is read, with up to three letters before it, on either
    side of the figure. Contrastive: letters with no sign are words, a cent sign writes a hundredth, a mark on both sides
    is no number. "1.200 €" is 1.2 by the point and 1,200 by the comma: its column says which. Negative: the figure alone reads as before."""
    for text, value in (("US$57,500.00", 57500), ("A$728", 728), ("HK$ 1,200", 1200), ("R$12.50", 12.5), ("₹1,200", 1200), ("₩ 900", 900), ("-US$5.5", -5.5), ("(US$1,200)", -1200),
                        ("500 €", 500), ("1,200.50€", 1200.5), ("0.5 €", 0.5), ("$1,234", 1234), ("1,234", 1234), ("us$5", 5), ("Mex$ 1,200", 1200)):
        assert parse_number(text) is not None and parse_number(text).value == value, (text, parse_number(text))
    assert parse_number("US$5").currency == "US$" and parse_number("5 €").currency == "€"
    for text in ("USD 500", "ABCD$5", "50¢", "$5 €", "5 € 6"):
        assert parse_number(text) is None, text
    rows = [["Name", "Pay", "Bonus", "Shift"], ["Ann", "US$57,500.00", "€5 million", "USD 4"], ["Bob", "US$19,500.00", "€2 million", "EUR 5"], ["Cal", "US$9,000.00", "−€3 million", "day"],
            ["Dee", "US$100,000.00", "€4 million", "night"]]
    table = _tab(rows).tables[0]
    assert [(c.kind, c.unit) for c in table.columns] == [(V_TEXT, ""), (V_NUMBER, ""), (V_NUMBER, "million"), (V_TEXT, "")], table.columns
    assert [line.cells[1].value for line in table.lines] == [57500.0, 19500.0, 9000.0, 100000.0] and [line.cells[2].value for line in table.lines] == [5.0, 2.0, -3.0, 4.0]


def test_a_number_with_marks_set_on_it_is_read_in_a_column_of_numbers():
    """Printed tables set marks on a figure: a note's sign ("43*", "2008†", "1,234[5]"), a tie ("2="), a doubt ("4?"), "and
    more" ("2,000+"), "number" ("#14"), "about" ("~6", "±15"). In a column of numbers, or where 4 in 5 cells are numbers
    or marked ones, each is its number and still shows what the sheet wrote; before, each was a stray left out of every
    figure, and a column of ranks "#14" was text (WikiTableQuestions, 104 columns of 80 training tables, 2026-12-25).
    Contrastive: a bound ("<5", "> 20") says no value, a column of names a mark opens stays text, and so do an export's
    order names "#1001", which are no places. Negative: two marked cells of six among words change nothing."""
    from engine.program.semantics import cell_text
    from engine.sheet.values import marked_number
    for text, value in (("43*", 43), ("2008†", 2008), ("2=", 2), ("=4", 4), ("4?", 4), ("2,000+", 2000), ("1,234[5]", 1234), ("7 ^", 7), ("12¹", 12), ("#14", 14), ("~ 6", 6), ("± 4.5%", 0.045), ("US$5,000**", 5000)):
        assert marked_number(text) is not None and marked_number(text).value == value, (text, marked_number(text))
    for text in ("43", "<5", ">0.01", "≥3", "*", "#", "#21 Elm St", "12a", "?", "3-4*", "[5]"):
        assert marked_number(text) is None, text
    rows = [["Rider", "Rank", "Points", "Chart", "Bay"], ["Ann", 1, "43*", "#14", "#21 Elm"], ["Bob", "2=", "51", "#9", "#22 Oak"], ["Cal", "2=", "<5", "#30", "#23 Fir"], ["Dee", 4, "38[2]", "-", "#24 Ash"],
            ["Eve", 5, 12, "#2", "#25 Yew"]]
    table = _tab(rows).tables[0]
    assert [c.kind for c in table.columns] == [V_TEXT, V_NUMBER, V_NUMBER, V_NUMBER, V_TEXT], table.columns
    assert [line.cells[1].value for line in table.lines] == [1.0, 2.0, 2.0, 4.0, 5.0] and [cell_text(line.cells[1]) for line in table.lines] == ["1", "2=", "2=", "4", "5"]
    assert [line.cells[2].value for line in table.lines] == [43.0, 51.0, "<5", 38.0, 12.0] and [s.address for s in table.strays if s.position == 2] == ["C4"], table.strays
    assert [line.cells[3].value for line in table.lines] == [14.0, 9.0, 30.0, "-", 2.0]
    orders = _tab([["Name", "Total"], ["#1001", 20], ["#1002", 35], ["#1002", 5], ["#1003", 12], ["#1004", 80]]).tables[0]
    assert orders.columns[0].kind == V_TEXT, orders.columns
    words = _tab([["Item", "Note"], ["a", "5*"], ["b", "new"], ["c", "old"], ["d", "7*"], ["e", "worn"], ["f", "lost"]]).tables[0]
    assert words.columns[1].kind == V_TEXT and [line.cells[1].kind for line in words.lines] == [V_TEXT] * 6


def test_the_layout_of_changes_counts_no_years_between_whole_days():
    """A race's "Year" column holds each edition's day ("October 14, 2012") beside a figure: the layout of each figure less
    the one before it took the header at its word, counted years between the days and raised, so no question of that
    sheet had an answer (WikiTableQuestions csv/203-csv/26.csv, once its editions "30th", "29th" read as numbers,
    2026-12-25). Days are no years: the change is from the line before. Contrastive: a "Year" column of years, one after
    another, still says the year before."""
    from engine.sheet.arranged import BY_CHANGE, arranged

    def heads(days):
        rows = [["Edition", "Year", "Winner", "Runners"], *([f"{at + 1}", day, winner, runners] for at, (day, winner, runners) in enumerate(zip(days, ("Ann", "Bo", "Cy", "Di"), (120, 180, 210, 190))))]
        book = workbook_from_json({"name": "book", "tabs": [{"name": "Race", "rows": rows}]})
        return arranged(compile_workbook(book), book, compile_workbook)[BY_CHANGE][0].tabs[0].rows[0]
    assert any("Runners: change from the line before" in str(head) for head in heads(["2010-10-03", "2011-10-09", "2012-10-14", "2013-10-13"]))
    assert any("Runners: change from the year before" in str(head) for head in heads([2010, 2011, 2012, 2013]))


def test_a_column_of_places_written_as_ordinals_reads_as_numbers():
    """A "Position" column writes "1st", "18th (q)", "7th" (125 columns of WikiTableQuestions' training tables,
    2026-12-25): text, with a second column "Position #1" for its figure, so the best finish could be asked of the one
    and how often they came 1st of the other. The letters the number takes are a mark on it, as the raised ones of "3ª"
    are, and so is a note in brackets: the column is one of numbers, shows what the sheet wrote and has no second
    column. Contrastive: letters that number does not take ("18rd"), an ordinal that opens a name ("5th Avenue") and a
    bracket that holds a figure of its own write no such number; a column with two of them among words stays text."""
    from engine.program.semantics import cell_text
    from engine.sheet.values import marked_number
    for text, value in (("18th", 18), ("1st", 1), ("22ND", 22), ("13th", 13), ("1,021st", 1021), ("4th (t)", 4), ("18th (q)", 18), ("27thq", 27), ("11th*", 11), ("2nd[a]", 2), ("3ª", 3), ("1º", 1)):
        assert marked_number(text) is not None and marked_number(text).value == value, (text, marked_number(text))
    for text in ("18rd", "11st", "5th Avenue", "21st century", "3rd (2 pts)", "th", "2ªB"):
        assert marked_number(text) is None, (text, marked_number(text))
    rows = [["Year", "Finish", "Street"], [2001, "1st", "5th Avenue"], [2002, "18th (q)", "7th Street"], [2003, "DNF", "2nd Street"], [2004, "7th", "1st Avenue"], [2005, "2nd", "3rd Street"], [2006, "3rd", "9th Avenue"]]
    table = _tab(rows).tables[0]
    assert [(c.name, c.kind) for c in table.columns][:2] == [("Year", V_NUMBER), ("Finish", V_NUMBER)] and table.columns[2].kind == V_TEXT, table.columns
    assert not any(c.name.startswith("Finish ") for c in table.columns), table.columns
    assert [line.cells[1].value for line in table.lines] == [1.0, 18.0, "DNF", 7.0, 2.0, 3.0] and [cell_text(line.cells[1]) for line in table.lines] == [row[1] for row in rows[1:]]
    words = _tab([["Item", "Note"], ["a", "1st"], ["b", "new"], ["c", "old"], ["d", "2nd"], ["e", "worn"], ["f", "lost"]]).tables[0]
    assert words.columns[1].kind == V_TEXT and [line.cells[1].kind for line in words.lines] == [V_TEXT] * 6


def test_a_column_says_how_it_sets_its_thousands_and_decimals_apart():
    """"627 848" births a year were two figures, 627 and 848, and a fertility rate "4,02" two, 4 and 2
    (WikiTableQuestions' training tables, 13 columns and 5, 2026-12-25). One cell says neither: "555 123" is a
    telephone's and "1,234" is 1,234 as often as 1.234. A column does: 4 in 5 of its cells, three or more, written so.
    With decimals after a comma its other cells read so too ("1,385" as 1.385, "1.200" as 1,200). Contrastive: pairs in
    order ("1,2", "3,4", the episodes of a disc) are no decimals, and one odd cell among grouped thousands turns none of
    them. Negative: a number spaced any other way, or a comma with no digit on one side, is no number."""
    from engine.program.semantics import cell_text
    from engine.sheet.values import COMMA, marked_number, parse_number
    for text, value in (("18 520", 18520), ("1 420 436", 1420436), ("-12 500", -12500), ("12\u00a0500 €", 12500), ("2\u202f396\u202f447*", 2396447)):
        assert (parse_number(text) or marked_number(text)).value == value, (text, parse_number(text), marked_number(text))
    for text in ("555 1234", "3 12 500", "18 5200", "12 5", "1 234 56"):
        assert parse_number(text) is None and marked_number(text) is None, (text, parse_number(text), marked_number(text))
    for text, value in (("4,02", 4.02), ("39,6", 39.6), ("1.234,56", 1234.56), ("1.234.567", 1234567), ("-0,5%", -0.005), ("12,50 €", 12.5)):
        assert parse_number(text, COMMA) is not None and abs(parse_number(text, COMMA).value - value) < 1e-9, (text, parse_number(text, COMMA))
    for text in ("1.38", "1,2,3", "4, 5", "5,", "4,5 km"):
        assert parse_number(text, COMMA) is None, (text, parse_number(text, COMMA))
    rows = [["Town", "People", "Rate", "Discs", "Paid"], ["Elm", "1 420 436", "4,02", "1,2", "1,234"], ["Oak", "317 169", "3,9", "3,4", "2,500"], ["Fir", "850", "12,41", "5,6", "12,5"], ["Ash", "87 850", "1,385", "7,8", "9,750"],
            ["Yew", "1 586", "1.200", "9,10", "3,150"]]
    table = _tab(rows).tables[0]
    assert [c.kind for c in table.columns[:5]] == [V_TEXT, V_NUMBER, V_NUMBER, V_TEXT, V_NUMBER], table.columns
    assert [line.cells[1].value for line in table.lines] == [1420436.0, 317169.0, 850.0, 87850.0, 1586.0] and cell_text(table.lines[0].cells[1]) == "1420436", "as 1,420,436 is shown"
    assert [line.cells[2].value for line in table.lines] == [4.02, 3.9, 12.41, 1.385, 1200.0] and [cell_text(line.cells[2]) for line in table.lines] == ["4.02", "3.9", "12.41", "1.385", "1200"]
    assert [line.cells[4].value for line in table.lines] == [1234.0, 2500.0, "12,5", 9750.0, 3150.0]
    assert not any(c.name.startswith(("People ", "Rate ")) for c in table.columns), table.columns


def test_a_fraction_written_as_one_sign_is_part_of_its_number():
    """A baseball table's games behind write "32.0" and "36½": the halves were strays, so the furthest behind was 33
    (WikiTableQuestions csv/204-csv/319.csv, 2026-12-25). A half, a quarter or a third written as one sign adds to the
    whole number before it, or stands alone. Contrastive: in a height ("5-8½") and before a word ("1½ miles") it is no
    column's number; "1/2" is three marks that write a date or a score as often."""
    from engine.program.semantics import cell_text
    from engine.sheet.values import marked_number
    for text, value in (("6½", 6.5), ("½", 0.5), ("2 ¾", 2.75), ("-1¼", -1.25), ("36½*", 36.5)):
        assert marked_number(text) is not None and marked_number(text).value == value, (text, marked_number(text))
    for text in ("5-8½", "1½ miles", "Elm ½", "1/2"):
        assert marked_number(text) is None, (text, marked_number(text))
    table = _tab([["Club", "Behind", "Height"], ["Elm", 33.0, "5-8½"], ["Oak", "36½", "6-0"], ["Fir", "—", "5-11"], ["Ash", 12.0, "6-1"], ["Yew", "½", "5-9½"]]).tables[0]
    assert table.columns[1].kind == V_NUMBER and [line.cells[1].value for line in table.lines if line.cells[1].kind == V_NUMBER] == [33.0, 36.5, 12.0, 0.5] and cell_text(table.lines[1].cells[1]) == "36½"
    assert table.columns[2].kind == V_TEXT


def test_a_column_of_magnitudes_reads_each_number_in_full():
    """A column of players' values writes "€110.5M" and "€565K": it was text, so no dearest and no total could be asked of
    it, and where most cells wrote one kind the others were left out of both (2026-12-25; the rows are made up, no open
    set holds such a column). What the letters say is read at the workbook's loading: magnitudes are put on the numbers,
    each cell still shows what the sheet wrote, and letters that are one unit leave their numbers as they stand.
    Contrastive: letters nothing was read of, two units, and a unit beside a magnitude stand on no one scale, and a
    column mostly of words holds no figures: each stays as it was."""
    from engine.program.semantics import cell_text
    from engine.sheet.arranged import BY_ITEM, arranged
    from engine.sheet.values import suffixed_number, unsettled_suffixes
    for text, read in (("€110.5M", (110.5, "M", True)), ("565K", (565.0, "K", True)), ("$1.2 billion", (1.2, "billion", False)), ("565 Mio. €", (565.0, "Mio.", False)), ("-2.4m", (-2.4, "m", True))):
        assert suffixed_number(text) == read, (text, suffixed_number(text))
    for text in ("18th", "27thq", "3ª", "M5", "10 Elm St", "2-3M", "565", "Elm"):
        assert suffixed_number(text) is None, (text, suffixed_number(text))
    values = ["€110.5M", "€565K", "€2M", "€0", "€900K", "€1.1M"]
    assert unsettled_suffixes(values + ["-", "€2M"]) == {"M": ["€110.5M", "€2M", "€1.1M"], "K": ["€565K", "€900K"]}
    assert unsettled_suffixes(["2.4m", "3m", "1.1m"]) == {"m": ["2.4m", "3m", "1.1m"]}
    assert unsettled_suffixes(["1 week", "3 days", "2 days"]) == {"days": ["3 days", "2 days"], "week": ["1 week"]}
    # one word apart after every number may be a magnitude too ("$1.2 million", 2026-12-26): what it is is asked of every column
    assert unsettled_suffixes(["1,370 tons", "20 tons", "3 tons"]) == {"tons": ["1,370 tons", "20 tons", "3 tons"]}
    assert unsettled_suffixes(["$1.2 million", "$3 million", "$500 million"]) == {"million": ["$1.2 million", "$3 million", "$500 million"]}
    for texts in (["1st", "2nd", "3rd", "4th"], ["1a", "2b", "3c", "4d", "5e", "6f", "7g"], ["Elm", "Oak", "Fir", "Yew", "2M", "3M", "4M"], ["2M", "3M"], [12.0, 3.0]):
        assert unsettled_suffixes(map(str, texts)) == {}, (texts, unsettled_suffixes(map(str, texts)))

    def column(cells, says=None):
        book = workbook_from_json({"name": "book", "tabs": [{"name": "Tab", "rows": [["Player", "Value"], *([f"p{at}", cell] for at, cell in enumerate(cells))]}]})
        table = compile_workbook(book, suffixes={"Tab": {2: says}} if says else None).tabs[0].tables[0]
        return table.columns[1], [line.cells[1].value for line in table.lines], [cell_text(line.cells[1]) for line in table.lines], [c.name for c in table.columns[2:]]
    read, numbers, shown, parts = column(values, {"M": 6, "K": 3})
    assert (read.kind, read.unit, parts) == (V_NUMBER, "", []) and numbers == [110_500_000.0, 565_000.0, 2_000_000.0, 0.0, 900_000.0, 1_100_000.0], (read, numbers, parts)
    assert shown[:3] == values[:3], shown
    fewer = ["850", "12.4K", "9.8K", "730", "640", "2.1M"]
    assert column(fewer, {"K": 3, "M": 6})[1] == [850.0, 12_400.0, 9_800.0, 730.0, 640.0, 2_100_000.0]
    metres, numbers, _shown, parts = column(["2.4m", "3m", "1.1m"], {"m": 0})
    assert (metres.kind, metres.unit, numbers, parts) == (V_NUMBER, "m", [2.4, 3.0, 1.1], []), (metres, numbers, parts)
    assert column(["3days", "1day", "7days", "1day"], {"days": 0, "day": 0})[1] == [3.0, 1.0, 7.0, 1.0]
    millions, numbers, shown, parts = column(["$1.2 million", "$3 million", "$0.5 million"], {"million": 6})
    assert (millions.kind, numbers, shown[0], parts) == (V_NUMBER, [1_200_000.0, 3_000_000.0, 500_000.0], "$1.2 million", []), (millions, numbers, shown, parts)
    tons, numbers, _shown, parts = column(["1,370 tons", "20 tons", "1 ton"], {"tons": 0, "ton": 0})      # a unit, in a word's forms: read as without the question
    assert (tons.kind, tons.unit, numbers, parts) == (V_NUMBER, "tons", [1370.0, 20.0, 1.0], []), (tons, numbers, parts)
    assert column(values)[0].kind == V_TEXT and column(["1R", "2R", "1R"], None)[0].kind == V_TEXT
    # the sheet laid out by its items is compiled by its cells alone: a number read so stands there in full, "20 tons" as written
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Sold", "rows": [["Players", "Fee", "Load"], ["Ann, Bo", "€1.1M", "20 tons"], ["Bo", "€900K", "35 tons"], ["Cy, Ann", "€2M", "4 tons"], ["Di", "€3M", "9 tons"], ["Ann, Di", "€5K", "7 tons"]]}]})
    laid = arranged(compile_workbook(book, suffixes={"Sold": {2: {"M": 6, "K": 3}}}), book, compile_workbook)[BY_ITEM][0].tabs[0].rows
    assert laid[1] == ["Ann", 1_100_000.0, "20 tons"] and laid[3] == ["Bo", 900_000.0, "35 tons"], laid
    for cells, says in ((["5 km", "800 m", "3 km", "2 km"], {"km": 0, "m": 0}), (["5m", "800K", "3m", "2K"], {"m": 0, "K": 3}), (["2M", "free", "3M", "sold", "lent"], {"M": 6})):
        assert column(cells, says)[1:] == column(cells)[1:], (cells, column(cells, says), column(cells))


def _places(cells: list, header: str = "Held") -> dict:
    """{part column: its cells' values, None where a cell holds none} of one column of cells beside a key."""
    table = _tab([["Key", header]] + [[f"k{at} {'abcdefgh'[at % 8]}", cell] for at, cell in enumerate(cells)]).tables[0]
    return {column.name: [line.cells[column.position].value if column.position in line.cells else None for line in table.lines]
            for column in table.columns if column.col < 0 and column.kind == V_NUMBER}


def test_a_cells_figures_are_columns_named_by_the_words_beside_them():
    """"What's the average length, in km, of the streams that join from the right bank?" was served 93.0, from the
    streams' coordinates: "3 miles (4.8 km)" is three tenths digits at the most and gave no column (WikiTableQuestions
    csv/203-csv/41.csv, 2026-12-25). Each figure a column's cells write beside the same word is a column that goes by the
    word, whatever share of the cell its digits are; the forms of one word ("1 mile") are one unit, and the column itself is
    the figures of the one every cell leads with; a cell that holds none has none, and a longer text a cell or two add
    names nothing."""
    streams = ["3 miles (4.8 km)", "1 mile (1.6 km)", "5 miles (8.0 km)", "N/A", "2.8 miles (4.5 km)"]
    assert _places(streams, "Length") == {"Length km": [4.8, 1.6, 8.0, None, 4.5]}
    length = _tab([["Key", "Length"], *([f"k{at} {'abcde'[at]}", cell] for at, cell in enumerate(streams))]).tables[0]
    assert (length.columns[1].kind, length.columns[1].unit) == (V_NUMBER, "miles") and [line.cells[1].value for line in length.lines if line.cells[1].kind == V_NUMBER] == [3.0, 1.0, 5.0, 2.8], length.columns[1]
    assert _places(["68 years, 3 days", "62 years, 126 days", "1 year, 1 day", "9 years"], "Reigned") == {
        "Reigned years": [68.0, 62.0, 1.0, 9.0], "Reigned days": [3.0, 126.0, 1.0, None]}
    # where two texts share a head, the common place still makes a column, and a cell with both words has both
    assert _places(["8 episodes", "8 episodes; 16 episodes total", "6 episodes", "4 episodes; 20 episodes total", "8 episodes", "10 episodes; 30 episodes total"], "Notes") == {
        "Notes episodes": [8.0, 8.0, 6.0, 4.0, 8.0, 10.0], "Notes episodes total": [None, 16.0, None, 20.0, None, 30.0]}
    assert _places(["Season 4, Episode 12", "Season 4, Episode 13", "Season 5, Episode 1"], "Part") == {"Part Season": [4.0, 4.0, 5.0], "Part Episode": [12.0, 13.0, 1.0]}
    assert _places(["229,568 (40.5%)", "101,200 (17.9%)", "88,001 (15.5%)"], "Votes") == {"Votes %": [0.405, 0.179, 0.155]}      # the votes themselves are the column's numbers
    # the figure a cell opens with, set apart by one mark, and what a bracket holds beside a figure
    assert _places(["1843 (completed)", "1847 (completed), 1922 (rebuilt)", "1690 (battle)", "1874 (city incorporated)"], "Date(s)")["Date(s) #1"] == [1843.0, 1847.0, 1690.0, 1874.0]
    assert _places(["3,570 (7,725)", "4,743\n(6,197)", "5,010 (6,480)", "2,100"], "Size") == {"Size #2": [7725.0, 6197.0, 6480.0, None]}
    assert _places(["4 - 3", "9 - 4", "2 - 1 (10)", "1 - 0 (12)", "5 - 4 (11)", "8 - 2"], "Score") == {
        "Score #1": [4.0, 9.0, 2.0, 1.0, 5.0, 8.0], "Score #2": [3.0, 4.0, 1.0, 0.0, 4.0, 2.0], "Score #3": [None, None, 10.0, 12.0, 11.0, None]}
    # contrastive: a house number, a code, a name that holds a figure and prose are no figures in a place
    for cells in (["10 Main St", "22 Oak Ave", "7 Elm Rd", "15 Pine Ct"], ["#21 Elm", "#14 Oak", "#7 Fir"], ["Apollo 13", "Apollo 14", "Apollo 15"], ["2014 World Cup", "2010 World Cup", "2006 World Cup"],
                  ["Moved to a hall of 300 seats in 1954 and closed again within the year for want of an audience to fill it, as the town had hoped",
                   "Opened with 200 seats in 1921, rebuilt after the fire with fewer than it had before and never as well attended as the first",
                   "Seated 150 in 1930 when the company moved in, and somewhat more after the balcony was added the following spring"]):
        assert _places(cells) == {}, (cells, _places(cells))
    # a table that prints every month in two units says so once: its brackets are no columns
    months = [["Month", "Jan", "Feb", "Mar", "Apr"], ["High", "38 (100)", "40 (104)", "43 (109)", "48 (118)"], ["Mean", "21 (70)", "22 (72)", "25 (77)", "30 (86)"], ["Low", "7 (45)", "8 (46)", "11 (52)", "15 (59)"]]
    assert [column.name for column in _tab(months).tables[0].columns] == ["Month", "Jan", "Feb", "Mar", "Apr"]
    # negative: plain numbers and plain names
    assert _places([4, 5, 6]) == {} and _places(["Elm", "Oak", "Fir"]) == {}


def test_a_figure_a_bracket_sets_beside_a_name_is_a_column():
    """"How many saves did he pick up?" of "Lane (4)" and "6-7" of a pitcher's "Moore (6-7)" had no column: only a cell a
    figure opens gave one (WikiTableQuestions csv/203-csv/336.csv, 2026-12-25). A figure its bracket sets apart from the
    name beside it is a place too, and a lone dash is no cell without one. Contrastive: a bracket of words, or of words and
    a figure, sets none apart."""
    assert _places(["Ann Lee (18)", "Bo Day (3)", "Cy Fox (1)", "Ann Lee (19)"], "Winner") == {"Winner #1": [18.0, 3.0, 1.0, 19.0]}
    assert _places(["Lee (6-7)", "Day (4–3)", "—", "Fox (1-2)", "—", "—"], "Win") == {"Win #1": [6.0, 4.0, None, 1.0, None, None], "Win #2": [7.0, 3.0, None, 2.0, None, None]}
    assert _places(["Elm (IN)", "Oak (IL)", "Fir (IN)"]) == {} and _places(["Hall (est. 1954)", "Barn (est. 1921)", "Mill (est. 1888)"]) == {}


def test_a_figure_behind_a_bracket_or_under_a_name_is_a_column():
    """A meeting's winners written "Ann Lee (USA) 11.03" had neither a mark nor a land to ask for: "how much faster was
    she in Rome than in Oslo" and "name all the Kenyan winners" had no column (WikiTableQuestions csv/204-csv/766.csv,
    2026-12-25). A figure that a bracket's end or a line break parts from the cell's last word is set apart from the name
    as one in the bracket is, and the bracket before it holds a fact in words as one the cell ends in does. A winner whose
    figure is a time has none, and takes none from the others. Contrastive: a number a name ends in is of the name."""
    winners = ["Ann Lee (USA) 11.03", "Bo Day (FRA) 11.10", "Ann Lee (USA) 10.98", "Di Orr (FRA) 11.21"]
    assert _places(winners, "Winner") == {"Winner #1": [11.03, 11.1, 10.98, 11.21]}
    assert _places([*winners, "Uma Roe (USA) 8:33.95"], "Winner") == {"Winner #1": [11.03, 11.1, 10.98, 11.21, None]}
    assert _places(["Ann Lee (R) 2017", "Bo Day (D) 2013", "Cy Fox (I) 2015", "Di Orr (R) 2013"], "Senator") == {"Senator #1": [2017.0, 2013.0, 2015.0, 2013.0]}
    assert _places(["Rome\n11.03", "Oslo\n11.10", "Rome\n10.98", "Oslo\n11.21"], "Best") == {"Best #1": [11.03, 11.1, 10.98, 11.21]}
    table = _tab([["Case", "Winner"], *([f"c{at}", cell] for at, cell in enumerate([*winners, "Uma Roe (USA) 8:33.95"]))]).tables[0]
    lands = next(column for column in table.columns if column.name == "Winner (#)")
    assert [line.cells[lands.position].raw for line in table.lines] == ["USA", "FRA", "USA", "FRA", "USA"]
    assert _places(["Apollo 13", "Apollo 14", "Gemini 8", "Gemini 9"], "Flight") == {}


def test_a_figures_word_is_its_own():
    """"2003 Q2" was read as the figure 2003 in the unit "Q2", as "27 km2" is 27 in "km2", so a table of quarters lost its
    quarter; a file's hash and a part's code gave units of their letters, and "$25,000 to $50,000" the unit "to" (dev
    sheets, 2026-12-25). Letters a column writes with several numbers have a figure after them, letters inside a code are no
    unit, a word before another figure says what neither counts, and one that touches its figure is its unit."""
    assert _places(["2003 Q1", "2003 Q2", "2004 Q3", "2004 Q4"], "Quarter") == {"Quarter #1": [2003.0, 2003.0, 2004.0, 2004.0], "Quarter #2": [1.0, 2.0, 3.0, 4.0]}
    assert _places(["27.6 km2 (10 sq mi)", "14 km2 (5.4 sq mi)", "3 km2 (1.2 sq mi)"], "Area") == {"Area km2": [27.6, 14.0, 3.0], "Area sq mi": [10.0, 5.4, 1.2]}
    assert _places(["$25,000 to $50,000", "$50,000 to $75,000", "$75,000 to $100,000"], "Income") == {"Income #1": [25000.0, 50000.0, 75000.0], "Income #2": [50000.0, 75000.0, 100000.0]}
    assert _places(["Toledo 4p.", "Leon 5p.", "Ibiza 3p.", "Altea 5p."], "Car") == {"Car p": [4.0, 5.0, 3.0, 5.0]}
    # words a cell or two add beside the one every cell writes name nothing
    assert _places(["Toledo 1.5 TDCi 100cv", *(f"Leon {90 + at}cv" for at in range(11))], "Car") == {"Car cv": [100.0, *(90.0 + at for at in range(11))]}
    # contrastive: the letters of a hash or a code are no unit
    assert not any(name.split()[-1].isalpha() for name in _places(["9881bc3a", "52d1f07c", "1f3a9b0d", "77aa01c2"], "File"))
    assert _places(["5C-DRV", "6C-DRV", "7D-DRV", "5D-DRV"], "Part") == {}


def test_digits_written_in_groups_hold_no_figures_of_their_own() -> None:
    """"What is Omar's phone number" had "Phone #1", "Phone #2" and "Phone #3" to answer by, 20, 5550 and 101 of "020 5550
    0101", and "who is older than Dan" was read of the third (a made-up club list, 2026-12-26). Digits in groups that say no
    amounts, as a telephone number's and a serial number's, are one name: a group in one cell of twenty or more begins with
    a zero, or every cell writes groups of the same lengths, seven digits and more, with spaces, hyphens and brackets alone
    between them. Contrastive: a score "3–2", the votes for and against "1204-987", the years "1990-1994", "12.9 (55.2)",
    medals "10 12 14" and a board "1200 x 600 x 150" are figures, each in its place, beside a telephone number too.
    Negative: one score of forty written "099-120" says nothing of the others."""
    for cells in (["020 5550 0101", "020 5550 0142", "020 5550 0187", "020 5550 0116"], ["(555) 234-5678", "(555) 867-5309", "(415) 555-1134", "(212) 555-2177"], ["555-2345", "867-5309", "555-1340", "555-1770"],
                  ["+1 555 234 5678", "+44 20 5550 0101", "+1 212 555 0177", "+33 6 12 34 56 78"], ["Tel. 020 5550 0101", "Tel. 020 5550 0142", "Tel. 020 5550 0187", "Tel. 020 5550 0116"],
                  ["1204 5561 9320", "1204 5561 9870", "1204 5562 1100", "1204 5562 1020"], ["123-45-6789", "219-19-9999", "457-55-5462", "278-15-1120"], ["12-34-56", "20-11-81", "40-02-14", "60-16-13"]):
        assert _places(cells, "Contact") == {}, (cells, _places(cells, "Contact"))
    club = _tab([["Name", "Phone", "Best", "Age"], ["Ann", "020 5550 0101", "21-18", 41], ["Bo", "020 5550 0142", "21-19", 38], ["Cy", "020 5550 0187", "30-28", 52], ["Omar", "020 5550 0116", "21-9", 29]]).tables[0]
    assert [column.name for column in club.columns] == ["Name", "Phone", "Best", "Age", "Best #1", "Best #2"], [column.name for column in club.columns]
    for cells, parts in ((["3–2", "1–0", "4–3", "2–2"], [[3.0, 1.0, 4.0, 2.0], [2.0, 0.0, 3.0, 2.0]]), (["1204-987", "998-1002", "1130-871", "640-1355"], [[1204.0, 998.0, 1130.0, 640.0], [987.0, 1002.0, 871.0, 1355.0]]),
                         (["1990-1994", "1995-1998", "1999-2003", "2004-2010"], [[1990.0, 1995.0, 1999.0, 2004.0], [1994.0, 1998.0, 2003.0, 2010.0]]),
                         (["10 12 14", "18 13 15", "24 14 19", "11 10 12"], [[10.0, 18.0, 24.0, 11.0], [12.0, 13.0, 14.0, 10.0], [14.0, 15.0, 19.0, 12.0]]),
                         (["1200 x 600 x 150", "1800 x 900 x 200", "2400 x 600 x 150", "1200 x 900 x 100"], [[1200.0, 1800.0, 2400.0, 1200.0], [600.0, 900.0, 600.0, 900.0], [150.0, 200.0, 150.0, 100.0]])):
        assert _places(cells, "Result") == {f"Result #{at}": values for at, values in enumerate(parts, 1)}, (cells, _places(cells, "Result"))
    assert _places(["12.9 (55.2)", "14.1 (57.4)", "9.8 (49.6)", "11.0 (51.8)"], "High") == {"High #2": [55.2, 57.4, 49.6, 51.8]}      # the first figure is the column's own number
    scores = _places([*(f"{101 + at}-{98 - at}" for at in range(39)), "099-120"], "Score")
    assert {name: (values[0], values[-1]) for name, values in scores.items()} == {"Score #1": (101.0, 99.0), "Score #2": (98.0, 120.0)}, scores


def _column(cells, header="Officers", **more):
    """The compiled column of these cells, beside a key, and what each of its cells reads."""
    model = compile_tab(tab_from_json({"name": "Sheet1", "rows": [["Case", header], *([f"c{at:02d}", cell] for at, cell in enumerate(cells))]}), **more)
    column = next(column for column in model.tables[0].columns if column.name == header)
    return column, [line.cells[column.position].raw if column.position in line.cells else None for line in model.tables[0].lines]


def test_a_columns_cells_show_that_they_list_things_and_by_which_mark():
    """"Who is named on the most investigations?" of officers written "Ann Lee, Bo Day" was the cell most lines hold: only
    a list in brackets ("['a', 'b']") was one (the generated sweep, 2026-12-25). What a mark parts are things of their own
    where they come back in other cells and change their place there, or stand in a cell of their own. Contrastive: a town
    and its state, a surname and a first name and an address hold a mark between the parts of one thing, which keep their
    places; "2008 / 2011" is two facts; "Centre-right" is one word."""
    for mark, cells in {",": ["Ann Lee, Bo Day", "Bo Day", "Cy Fox, Ann Lee", "Di Orr", "Ann Lee, Cy Fox, Bo Day"],
                        ";": ["Ann Lee; Bo Day", "Bo Day", "Cy Fox; Ann Lee", "Di Orr", "Ann Lee; Cy Fox; Bo Day"],
                        "/": ["red/blue", "blue", "green/red", "white", "blue/green/red"],
                        "&": ["Elm & Oak", "Oak", "Fir & Elm", "Ash", "Oak & Fir"],
                        "-": ["MN-WI", "WI", "IA-MN", "OH", "WI-IA"]}.items():
        assert _column(cells)[0].items == ListForm(mark), (mark, cells)
    # a bracket that follows some items is none of their name, and one that always does is
    assert _column(["Day, Lee (2)", "Lee", "Fox (3), Day", "Orr", "Day (2), Fox"])[0].items == ListForm(",", bare=True)
    assert _column(["Elm (IN), Oak (IL)", "Oak (IL)", "Fir (IN), Elm (IN)", "Ash (OH)", "Oak (IL), Fir (IN)"])[0].items == ListForm(",")
    assert split_items("Ann (Elm, Oak), Bo", ",") == ("Ann (Elm, Oak)", "Bo") and split_items("1,500 seats, a stage", ",") == ("1,500 seats", "a stage")
    # the first of the numbers a list in brackets holds is no column, the first of a match's sets is
    mentions = _tab([["Post", "Mentions"], *([f"p{at}", f"[{101 + at}, {202 + at}, {303 - at}]" if at % 2 else f"[{101 + at}]"] for at in range(6))]).tables[0]
    assert mentions.columns[1].items == ListForm("'") and [column.name for column in mentions.columns] == ["Post", "Mentions"]
    sets = _tab([["Match", "Score"], ["m1", "6–4, 6–3"], ["m2", "3–6, 6–4"], ["m3", "6–4, 7–5"], ["m4", "6–3, 6–4"], ["m5", "7–5, 6–3"]]).tables[0]
    assert "Score #1" in [column.name for column in sets.columns], [column.name for column in sets.columns]
    for cells in (["Elm, Ohio", "Oak, Ohio", "Fir, Iowa", "Ash, Iowa", "Elm, Iowa", "Yew, Ohio"], ["Day, Ann", "Lee, Bo", "Day, Cy", "Fox, Ann", "Orr, Di"],
                  ["10 Main St, Elm", "12 Main St, Elm", "3 Mill Rd, Oak", "4 Mill Rd, Elm", "7 High St, Oak"], ["2008 / 2011", "2011 / 2014", "2008 / 2014", "2014 / 2008"],
                  ["Centre-right", "Centre-left", "Far-right", "Centre", "Right-wing"], ["Hall\n(Elm)", "Barn\n(Elm)", "Mill\n(Oak)", "Hall\n(Oak)"]):
        assert _column(cells)[0].items is None, cells


def test_cells_that_each_hold_as_many_parts_may_write_one_thing_by_them():
    """A column of exchange rates "EUR/USD", "USD/JPY", "JPY/EUR" was a list of currencies, each counted on its own, for its
    parts come back and change their places (2026-12-25). Where every cell holds as many parts as the next, each
    may write one thing by them, a pair, a flight "LAX-JFK", a surname and a first name "Smith, John": no list by the cells
    alone, and one where the loading, asked what the parts say, reads it as one; codes joined by a hyphen are never asked
    of. Contrastive: "MN" alone beside "MN-WI", and one cell of three names among pairs, show lists. Negative: a semicolon
    and a line of the cell part no name or code, so two names in every cell are lists."""
    pairs = ["EUR/USD", "USD/JPY", "EUR/JPY", "JPY/EUR", "USD/EUR"]
    for cells, asked in ((pairs, "/"), (["Smith, John", "John, Smith", "Lee, Smith", "John, Lee", "Smith, Lee"], ","), (["LAX-JFK", "JFK-LAX", "SFO-LAX", "JFK-SFO", "LAX-SFO"], None)):
        column, held = _column(cells)
        assert column.items is None and held == cells and unsettled_mark(cells) == asked, (cells, column.items, unsettled_mark(cells))
    column, _cells_held = _column(pairs)
    assert _column(pairs, lists={column.col: "/"})[0].items == ListForm("/"), "read as one at the loading"
    for cells, form in ((["MN-WI", "MN", "WI-IA", "IA-MN", "WI"], ListForm("-")), (["Ann Lee, Bo Day", "Bo Day, Cy Fox", "Cy Fox, Ann Lee", "Di Orr, Bo Day, Ann Lee"], ListForm(",")),
                        (["Ann Lee; Bo Day", "Bo Day; Cy Fox", "Cy Fox; Ann Lee", "Di Orr; Bo Day", "Ann Lee; Di Orr"], ListForm(";")),
                        (["Ann Lee\nBo Day", "Bo Day\nCy Fox", "Cy Fox\nAnn Lee", "Di Orr\nBo Day", "Ann Lee\nDi Orr"], ListForm(";", breaks=True))):
        assert _column(cells)[0].items == form, (cells, _column(cells)[0].items)


def test_the_word_before_the_last_item_is_no_part_of_it():
    """"Who starred with Ann Lee?" answered "and Bo Day", and a cast of two written "Ann Lee and Bo Day" was one name
    (WikiTableQuestions csv/202-csv/122.csv, 2026-12-25). The word or sign most of a column's longer lists open their last
    piece with joins the items, in any language, and joins two alone too. Contrastive: a name that holds the word inside
    an earlier piece keeps it; a word that opens other pieces as well is part of a name; lists without one have none.
    "French, German and English" was French and the one language "German and English": the word stands inside the last piece
    there, with a thing the other cells list on either side of it. Contrastive: "Bosnia and Herzegovina" and "rock and
    roll", neither half of which any cell lists, are one name each."""
    casts = ["Ann Lee, Bo Day, and Cy Fox", "Di Orr, Ann Lee, and Eve Ash", "Cy Fox, Di Orr, Bo Day, and Ann Lee", "Ann Lee and Bo Day", "Sun and Moon Band, Bo Day, and Eve Ash", "Eve Ash"]
    form = _column(casts, "Cast")[0].items
    assert form == ListForm(",", joint="and", whole=frozenset({"sun and moon band"}))
    assert [[name for name, _number in cell_items(cast, form)] for cast in casts] == [["Ann Lee", "Bo Day", "Cy Fox"], ["Di Orr", "Ann Lee", "Eve Ash"], ["Cy Fox", "Di Orr", "Bo Day", "Ann Lee"],
                                                                                      ["Ann Lee", "Bo Day"], ["Sun and Moon Band", "Bo Day", "Eve Ash"], ["Eve Ash"]]
    assert form_by([cast.replace(" and ", " y ") for cast in casts], ",").joint == "y" and form_by([cast.replace(" and ", " & ") for cast in casts], ",").joint == "&"
    assert form_by(["van Dal, Lee, van Orr", "Fox, van Dal, van Ek", "van Orr, Day, van Dal", "Day, Lee, Fox"], ",").joint == "", "a word of the names"
    assert form_by([cast.replace(", and ", ", ") for cast in casts], ",").joint == "and", "the two of the fourth cast are named in others"
    assert form_by([cast.replace(", and ", ", ") for cast in casts if cast != "Ann Lee and Bo Day"], ",").joint == "" and form_by(["Ann Lee, Bo Day", "Bo Day, Cy Fox"], ",").joint == ""
    for spoken, last in ((["English, French", "English", "French, German and English", "German", "Spanish, French"], ["French", "German", "English"]),
                         (["Anglais, Français", "Allemand et Français", "Allemand", "Français, Anglais", "Anglais, Français et Allemand"], ["Anglais", "Français", "Allemand"])):
        held = _column(spoken, "Languages")[0].items
        assert held is not None and [name for name, _number in cell_items(max(spoken, key=len), held)] == last, (held, spoken)
    for one in (["Croatia, Serbia", "Bosnia and Herzegovina, Serbia", "Serbia, Croatia, Bosnia and Herzegovina", "Croatia"], ["pop, rock", "rock, pop, jazz", "jazz, drum and bass", "pop, jazz"]):
        assert form_by(one, ",").joint == "", one


def test_an_item_whose_own_name_holds_the_joining_word_stays_whole():
    """"How many tours had Hall and Oates?" was asked of cells that listed Hall and Oates as two acts, 0 for 3 (made-up sheet
    of the review, 2026-12-26): the word that joins the last act to the others stands in that name too. A piece that holds
    the word and is not its cell's last, where the word joins nothing, is one name, and stays one wherever it stands: first,
    last, after another act, or in a cell of its own, in any language, and with a sign for the word. Contrastive: the word
    between two things that no cell shows to be one name still joins them. Negative: lists no word joins hold no such name."""
    tours = ["Queen, Abba and Kiss", "Abba, Kiss and Queen", "Kiss, Queen and Abba", "Hall and Oates, Queen and Abba", "Queen, Kiss and Hall and Oates", "Abba and Queen", "Hall and Oates", "Abba and Hall and Oates"]
    acts = [["Queen", "Abba", "Kiss"], ["Abba", "Kiss", "Queen"], ["Kiss", "Queen", "Abba"], ["Hall and Oates", "Queen", "Abba"], ["Queen", "Kiss", "Hall and Oates"], ["Abba", "Queen"], ["Hall and Oates"], ["Abba", "Hall and Oates"]]
    for word, shown in (("and", tours), ("y", tours), ("&", [cell for cell in tours if cell != "Hall and Oates"])):
        cells = [cell.replace(" and ", f" {word} ") for cell in shown]
        form = _column(cells, "Acts")[0].items
        assert form == ListForm(",", joint=word, whole=frozenset({f"hall {word} oates"})), (word, form)
        assert [[name.replace(f" {word} ", " and ") for name, _number in cell_items(cell, form)] for cell in cells] == [acts[tours.index(cell)] for cell in shown], word
    # the longest name first: a shorter one inside it is no name there
    held = {"hall and oates", "hall and oates and co"}
    assert split_items("Queen, Kiss and Hall and Oates and Co", ",", "and", held) == ("Queen", "Kiss", "Hall and Oates and Co") and split_items("Hall and Oates and Kiss", ",", "and", held) == ("Hall and Oates", "Kiss")
    # contrastive: nowhere before a mark, so the word joins two
    assert split_items("Queen, Hall and Oates", ",", "and") == ("Queen", "Hall", "Oates")
    plain = form_by(tours[:3] + ["Oates, Queen and Hall", "Hall and Oates"], ",")
    assert plain == ListForm(",", joint="and") and [name for name, _number in cell_items("Hall and Oates", plain)] == ["Hall", "Oates"], plain
    # negative: lists that no word joins
    for cells in (["Rock and Roll, Jazz", "Jazz, Pop", "Pop, Rock and Roll", "Pop"], ["Ann Lee, Bo Day", "Bo Day", "Cy Fox, Ann Lee", "Ann Lee, Cy Fox"]):
        assert form_by(cells, ",") == ListForm(","), (cells, form_by(cells, ","))


def test_lists_typed_with_several_signs_are_asked_of_by_all_of_them():
    """"Which skill is the most common?" over "Python, SQL and Excel", "Excel and Word", "Python & R" and "SQL, Python,
    Tableau" was any of the four cells (made-up sheet of the review, 2026-12-26): no one mark parts three of them, so the
    loading was asked nothing. The comma is asked of with the words and signs that join parts beside it, and read as lists
    each part is an item, one with "and" or "&" in its own name kept whole. Contrastive: words that only stand between
    others ("Research and Development", "Health, Safety and Environment", "Bank of Leeds", "Best Actress in a Play") are
    joined by none of them, for no other cell writes their halves; nor are sentences, whose words other cells repeat.
    Negative: a sign beside a comma where no word or sign ends a list, one list alone, two cells."""
    skills = ["Python, SQL and Excel", "Excel and Word", "Python & R", "SQL, Python, Tableau"]
    lists = [["Python", "SQL", "Excel"], ["Excel", "Word"], ["Python", "R"], ["SQL", "Python", "Tableau"]]
    column, held = _column(skills, "Skills")
    assert column.items is None and held == skills and unsettled_mark(skills) == ", and &", (column.items, unsettled_mark(skills))
    column, held = _column(skills, "Skills", lists={column.col: ", and &"})
    assert column.items == ListForm(",", joint="and &") and held == skills and [[name for name, _number in cell_items(cell, column.items)] for cell in skills] == lists, column.items
    for cells, mark, items in ((["Ann, Bo & Cy", "Bo, Cy", "Cy & Ann", "Ann"], ", &", [["Ann", "Bo", "Cy"], ["Bo", "Cy"], ["Cy", "Ann"], ["Ann"]]),
                               (["ABBA, Queen and Hall and Oates", "Hall and Oates, Kiss and ABBA", "ABBA and Queen", "Kiss"], ", and", [["ABBA", "Queen", "Hall and Oates"], ["Hall and Oates", "Kiss", "ABBA"], ["ABBA", "Queen"], ["Kiss"]]),
                               (["Anglais, Français et Allemand", "Allemand et Français", "Anglais, Grec", "Grec"], ", et", [["Anglais", "Français", "Allemand"], ["Allemand", "Français"], ["Anglais", "Grec"], ["Grec"]])):
        assert unsettled_mark(cells) == mark, (cells, unsettled_mark(cells))
        assert [[name for name, _number in cell_items(cell, form_by(cells, mark))] for cell in cells] == items, (cells, form_by(cells, mark))
    for one in (["Research and Development", "Sales and Marketing", "Finance", "Health, Safety and Environment", "Legal, Risk and Compliance"], ["Bank of Leeds", "Bank of York", "Town of Leeds, Yorkshire", "Bank of Hull, Humberside", "Leeds"],
                ["Closed, sold and let", "Late, no reply and refund due", "Paid and closed", "Late, no reply and refund due", "Paid and closed"],
                ["Python, SQL", "R & D", "Excel, Word", "Sales & Ops"], ["Python, SQL and Excel", "Excel", "SQL"], ["Python, SQL and Excel", "Excel and SQL, Python"]):
        assert unsettled_mark(one) is None and _column(one, "Kind")[0].items is None, (one, unsettled_mark(one))
    # where one mark parts them, a word that other cells only repeat is none of the marks
    for one in (["Best Actress in a Play, Leeds", "Best Actor in a Play, York", "Best Play, Hull"], [f"{what}, when the council gave it to the school" for what in ("Closed", "Sold in May", "Empty", "Let")]):
        assert unsettled_mark(one) == "," and form_by(one, ",").joint == "", (one, unsettled_mark(one))


def test_a_bare_figure_among_percents_is_a_percent():
    """"What is the average rate?" of the cells "45%", "50", "62%", "38" and "71%" was 17.96 for 53.2%, likely correct (the
    outside review, 2026-12-26): the two without a sign were read as 50 and 38, the others as shares of one. In a column of
    percents, two signed cells or more and half of its numbers at least, the others all above 1 and at most 100, or 0, are
    percents too, whether the sheet holds them as numbers or as texts, and each cell keeps what it writes. Contrastive: an
    amount over 100, a fraction, a 1 or a figure below zero among them says that the column holds two kinds of figure, and
    all of it is left as it is. Negative: one signed cell alone, more bare figures than signed ones, no sign at all."""
    def read(*cells):
        column = _tab([["Survey", "Rate"], *([f"s{at}", cell] for at, cell in enumerate(cells))]).tables[0]
        held = [line.cells[1] for line in column.lines]
        assert [cell.raw for cell in held] == list(cells) and all(cell.kind == V_NUMBER for cell in held), held
        return [round(cell.value, 6) for cell in held], [cell.format_kind == F_PERCENT for cell in held], column.columns[1].format_kind == F_PERCENT
    for cells, values in ((("45%", "50", "62%", "38", "71%"), [0.45, 0.5, 0.62, 0.38, 0.71]), (("45%", 50.0, "62%", 38.0, "71%"), [0.45, 0.5, 0.62, 0.38, 0.71]), (("45%", 0.0, "62%", 100.0), [0.45, 0.0, 0.62, 1.0]),
                          (("4.5%", 7.25, "12%"), [0.045, 0.0725, 0.12])):
        assert read(*cells) == (values, [True] * len(cells), True), (cells, read(*cells))
    for other, value in ((250.0, 250.0), (0.5, 0.5), (1.0, 1.0), (-5.0, -5.0), ("101", 101.0)):     # the 38 beside it is left as it is too
        assert read("45%", other, "62%", 38.0, "71%") == ([0.45, value, 0.62, 38.0, 0.71], [True, False, True, False, True], True), other
    for cells, values in ((("45%", 50.0, 62.0), [0.45, 50.0, 62.0]), (("45%", 50.0), [0.45, 50.0]), (("45%", "62%", 50.0, 38.0, 71.0), [0.45, 0.62, 50.0, 38.0, 71.0]), ((45.0, 50.0, 62.0), [45.0, 50.0, 62.0])):
        assert read(*cells) == (values, [isinstance(cell, str) for cell in cells], False), (cells, read(*cells))


def test_an_item_to_a_line_of_a_cell_reads_set_apart():
    """A line break reads as a space, so "Ann Lee" and "Bo Day" on two lines of a cell were the one name "Ann Lee Bo Day"
    (WikiTableQuestions csv/202-csv/218.csv, 2026-12-25). Items a line each read set apart by a mark the column writes
    nowhere. Contrastive: two facts of one thing on two lines ("2.7 in" over "230 kpixel") stay as the sheet writes them."""
    column, cells = _column(["Ann Lee\nBo Day", "Bo Day", "Cy Fox\nAnn Lee", "Di Orr", "Ann Lee\nCy Fox"])
    assert column.items == ListForm(";", breaks=True) and cells == ["Ann Lee; Bo Day", "Bo Day", "Cy Fox; Ann Lee", "Di Orr", "Ann Lee; Cy Fox"]
    column, cells = _column(["Ann Lee; aged 9\nBo Day", "Bo Day", "Cy Fox\nAnn Lee; aged 9", "Di Orr", "Ann Lee; aged 9\nCy Fox"])
    assert column.items == ListForm("|", breaks=True) and cells[0] == "Ann Lee; aged 9| Bo Day"
    column, cells = _column(["2.7 in\n230 kpixel", "3.0 in\n460 kpixel", "2.7 in\n460 kpixel", "3.5 in\n921 kpixel"], "Display")
    assert column.items is None and cells[0] == "2.7 in\n230 kpixel"


def test_a_column_the_loading_reads_as_lists_is_one():
    """Medalists on two lines of a cell, each named once: nothing in the cells says "Ann Lee" and "Bo Day" are two people
    where "Elm" and "Hall" are a town and its stadium, and "how many bronze medals were handed out" counted cells
    (WikiTableQuestions csv/204-csv/765.csv, 2026-12-25). The workbook's loading asks (closed.listing_records) and the
    compile again holds the answer, on its tab and column alone and on the family its tab stands in. Contrastive: figures
    in two parts and sentences ask nothing."""
    medalists = ["Ann Lee\nBo Day", "Cy Fox\nDi Orr", "Eve Ash\nFay Elm", "Gil Oak\nHal Fir", "Ida Yew\nJo Hay", "Kay Rye"]
    column, cells = _column(medalists, "Bronze")
    assert column.items is None and unsettled_mark(medalists) == "\n" and cells[0] == medalists[0]
    column, cells = _column(medalists, "Bronze", lists={column.col: "\n"})
    assert column.items == ListForm(";", breaks=True) and cells == ["Ann Lee; Bo Day", "Cy Fox; Di Orr", "Eve Ash; Fay Elm", "Gil Oak; Hal Fir", "Ida Yew; Jo Hay", "Kay Rye"]
    assert unsettled_mark(["12, 14", "9, 11", "10, 3", "4, 7"]) is None and unsettled_mark(["Elm", "Oak, Ohio", "Fir"]) is None
    assert unsettled_mark([f"The hall of ward {at} stood empty until the fire of that year, when the council gave it to the school" for at in range(5)]) is None
    book = workbook_from_json({"name": "Games", "tabs": [{"name": year, "rows": [["Games", "Bronze"], *([f"{year} {at}", cell] for at, cell in enumerate(medalists))]} for year in ("2019", "2020")]})
    model = compile_workbook(book, lists={"2019": {column.col: "\n"}, "2020": {column.col: "\n"}})
    assert [tab.tables[0].columns[1].items for tab in model.tabs] == [ListForm(";", breaks=True)] * 2
    assert next(column.items for column in model.families[0].table.columns if column.name == "Bronze") == ListForm(";", breaks=True)
    # only the tab an answer names is compiled again
    first = compile_workbook(book)
    again = compile_workbook(book, before=first, lists={"2020": {column.col: "\n"}})
    assert again.tabs[0] is first.tabs[0] and again.tabs[1] is not first.tabs[1]


def test_the_words_a_name_ends_in_are_a_column_where_lines_share_them():
    """"How many of these areas are in more than one state?" of areas written "Elm Park, OH" had no state to count, "total
    tries for each club" of "2004 (Rovers)" none to group by, and of winners written "Ann Lee (18)" and "Ann Lee" one
    player stood under two names (the generated sweep, 2026-12-25). What stands after the last comma, in the bracket a
    cell ends in, or before it is a column where most cells write it, no figure stands in it and lines share it.
    Contrastive: a bracket that only spells its own cell again, a list, and a name each line has to itself give none."""
    def words(cells, header="Area"):
        table = _tab([["Case", header], *([f"c{at:02d}", cell] for at, cell in enumerate(cells))]).tables[0]
        return {column.name: [line.cells[column.position].raw if column.position in line.cells else None for line in table.lines]
                for column in table.columns if column.col < 0 and column.kind == V_TEXT}
    assert words(["Elm Park, OH", "Oak Hill, OH", "Fir, MN-WI", "Ash, WI", "Yew, OH", "Rye, MN-WI"]) == {"Area, #": ["OH", "OH", "MN-WI", "WI", "OH", "MN-WI"]}
    assert words(["Hall (Elm)", "Barn (Elm)", "Mill (Oak)", "Shed (Oak)", "Forge (Elm)", "Well (Elm)"], "Venue") == {"Venue (#)": ["Elm", "Elm", "Oak", "Oak", "Elm", "Elm"]}
    assert words(["Ann Lee (18)", "Bo Day (3)", "Ann Lee", "Cy Fox (1)", "Bo Day", "Ann Lee (19)", "Di Orr (2)"], "Winner")["Winner #"] == ["Ann Lee", "Bo Day", "Ann Lee", "Cy Fox", "Bo Day", "Ann Lee", "Di Orr"]
    assert words(["Sweden (SWE)", "Norway (NOR)", "Italy (ITA)", "Spain (ESP)", "Chile (CHI)", "Peru (PER)"], "Team") == {}
    assert words(["Ann Lee, Bo Day", "Bo Day", "Cy Fox, Ann Lee", "Di Orr, Bo Day", "Ann Lee, Cy Fox", "Cy Fox, Bo Day"], "Officers") == {}
    assert words([f"Item {name}, {name}" for name in ("Elm", "Oak", "Fir", "Ash", "Yew", "Rye")]) == {}


def test_a_mark_tells_some_of_a_columns_cells_from_the_others():
    """"What was the average attendance for the road games?" of opponents written "@ Elm" and "Elm" read the lines of two
    of them, and one opponent stood under two names (WikiTableQuestions csv/203-csv/336.csv, the generated sweep,
    2026-12-25). A sign before a name or after it, or a word in small letters before one, that some cells have and as many
    have not is a mark of the column, and the name without it a column where cells of one name differ in it alone.
    Contrastive: a word the names open with in capitals, one that every cell opens with and one among cells that open in
    small letters are no marks. Negative: a figure's own sign, a mark of two cells, and one of a single name."""
    def marked(cells, header="Opponent"):
        table = _tab([["Game", header], *([f"g{at:02d}", cell] for at, cell in enumerate(cells))]).tables[0]
        parts = [column for column in table.columns if column.col < 0]
        return table.columns[1].marks, {column.name: [line.cells[column.position].raw for line in table.lines] for column in parts}
    names_ = ["Elm", "Oak", "Elm", "Atlas", "Fir", "Oak", "Atlas", "Fir"]
    home = {"Opponent #": names_}
    away = (1, 2, 3, 5)
    assert marked([f"@ {name}" if at in away else name for at, name in enumerate(names_)]) == (((("@", names.STARTS),)), home)
    assert marked([f"at {name}" if at in away else name for at, name in enumerate(names_)]) == (((("at", names.OPENS),)), home)
    assert marked([f"{name}*" if at in away else name for at, name in enumerate(names_)]) == (((("*", names.ENDS),)), home)
    assert marked([f"vs. {name}" if at in away else f"at {name}" if at in (0, 4, 6) else name for at, name in enumerate(names_)])[0] == (("vs.", names.OPENS), ("at", names.OPENS))
    assert marked(["c. 1850", 1862.0, "c. 1790", 1801.0, "c. 1810 BC", 1815.0], "Built")[0] == (("c.", names.OPENS),)
    assert marked(["43*", 12.0, 7.0, "102*", 61.0, "9*", 0.0], "Runs") == ((("*", names.ENDS),), {}), "a figure keeps its sign, and is no name"
    for cells in (["North Elm", "North Oak", "North Fir", "Elm", "Oak", "Fir"], ["at Elm", "at Oak", "at Fir", "at Ash", "at Yew", "at Rye"],
                  ["the elm hall", "the oak hall", "the fir hall", "an ash hall", "a yew hall", "my rye hall"], ["+1:06", "+1:07", "+1:09", "1:02", "1:03", "1:04"],
                  ["#14 Elm", "#15 Oak", "#16 Fir", "Ash", "Yew", "Rye"], ["@ Elm", "@ Oak", "Fir", "Ash", "Yew", "Rye"], ["Elm*", "Elm*", "Elm*", "Ash", "Yew", "Rye"],
                  ["A+", "B+", "C+", "A", "B", "C"], ["65+", "70+", "75+", "0-64", "20-64", "18-64"]):
        assert marked(cells)[0] == (), cells


def test_a_lines_one_amount_written_in_one_of_several_columns_is_a_column_too():
    """"How many transactions were over 100?" counted those of the one column a statement writes its payments in, 7 where
    there are 11: a bound was held to one of the two (made-up accounts, 2026-12-29). The columns the
    loading reads as holding one amount between them (compile_workbook ``split``) make a column of it beside them, each cell
    the sheet's own. 0 beside an amount is a blank, a line without either has none, and a printed line that fills two, the
    total of either side, has none. As many stand together as fill no line twice, those of the most lines where a fee is
    written now and then beside them. Contrastive: without the loading's word no table has such a column. Negative: a line
    that fills two; another number column between them; the 1 of the one of several groups a line is in; shares; two
    units; amounts in several currencies; a column beside them that has each line's already; one side written below 0; the
    figures of several years; two lines alone; more lines without any than a list opens and closes with. Columns under one
    heading are named by it once, one without a header by its letter, and one that holds nothing but 0 is none of them."""
    from engine.sheet.split_amounts import headers_of, split_columns
    from engine.sheet.values import POINT

    def table_of(rows, **told):
        return compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "October", "rows": rows}]}), **told).tabs[0].tables[0]

    def named(rows, **told):
        return [tuple(column.name for column in run) for run in split_columns(table_of(rows, **told))]
    out, into = "Money out", "Money in"
    said = frozenset({("money out", "money in")})
    rows = [["Date", "Details", out, into, "Balance"], [36892, "Balance brought forward", None, None, 500.0], [36893, "Rent", 312.5, None, 187.5], [36894, "Refund", None, 40.0, 227.5],
            [36895, "Fuel", 41.2, None, 186.3], [36896, "Pay", None, 902.75, 1089.05], [36897, "Balance carried forward", None, None, 1089.05]]
    assert named(rows) == [(out, into)] and len(table_of(rows).columns) == 5
    table = table_of(rows, split=said)
    amount = table.columns[-1]
    assert (amount.name, amount.path, amount.col, amount.of, amount.either, amount.role, amount.kind, amount.filled, amount.distinct) == (f"{out} or {into}", (f"{out} or {into}",), -1, (2, 3), True, MEASURE, "number", 4, 4), amount
    assert [line.cells[5].value if 5 in line.cells else None for line in table.lines] == [None, 312.5, 40.0, 41.2, 902.75, None]
    assert all(line.cells[5] is line.cells.get(2, line.cells.get(3)) for line in table.lines if 5 in line.cells), "each its own cell of the sheet"
    assert len(table_of(rows, split=frozenset({("debit", "credit")})).columns) == 5 and not table_of(rows, split=said).columns[2].either
    # a 0 beside an amount; an amount of 0; the totals of either side on one printed line, and one of a side alone
    listed = [["Date", "Details", "Debit", "Credit"], [46143, "Rent", 312.5, 0], [46144, "Pay", 0, 902.75], [46145, "Correction", 0, 0], [46146, "Fuel", 41.25, 0], [46147, "Refund", 0, 40.0]]
    table = table_of([*listed, ["Total", None, 353.75, 942.75]], split=frozenset({("debit", "credit")}))
    assert [line.cells[4].value for line in table.lines] == [312.5, 902.75, 0.0, 41.25, 40.0] and len(table.printed) == 1 and 4 not in table.printed[0].cells
    table = table_of([*listed, ["Total debits", None, 353.75, None], ["Total credits", None, None, 942.75]], split=frozenset({("debit", "credit")}))
    assert [line.cells[4].value for line in table.printed] == [353.75, 942.75], table.printed
    # as many as fill no line twice, in the unit one of them states
    takings = [["Date", "Cash", "Card", "Online"], [46144, 12.5, None, None], [46144, None, 38.0, None], [46145, None, None, 61.2], [46146, 9.75, None, None], [46147, None, 14.4, None]]
    table = table_of(takings, split=frozenset({("cash", "card", "online")}))
    assert table.columns[-1].name == "Cash, Card or Online" and [line.cells[4].value for line in table.lines] == [12.5, 38.0, 61.2, 9.75, 14.4]
    for heads in (("Paid ($)", "Received"), ("Paid", "Received ($)")):
        dollars = [["Date", *heads], *([day, *amounts] for day, *amounts in ((36892, 5.5, None), (36893, None, 7.0), (36894, 3.25, None)))]
        (columns,) = split_columns(table_of(dollars))
        assert table_of(dollars, split=frozenset({headers_of(columns)})).columns[-1].unit == max(column.unit for column in columns) != "", heads
    # as sure as the least sure of them (Column.sure)
    meters = [["Day", "Out", "In"], *([46143 + at, *amounts] for at, amounts in enumerate((("1.250", None), (None, "2.125"), ("3.375", None), (None, "4.500"))))]
    assert table_of(meters, marks={"October": {3: (POINT, 0.8)}}, split=frozenset({("out", "in")})).columns[-1].sure == 0.8
    # negatives
    both = [rows[0], *([day, what, 3.5 if what == "Pay" else one, other, left] for day, what, one, other, left in rows[1:])]
    assert named(both) == [] and len(table_of(both, split=said).columns) == 5
    between = [["Date", out, "Fee", into], *([36892 + at, 10.5 + at if at % 2 else None, 0.5 + at, None if at % 2 else 20.25 + at] for at in range(6))]
    assert named(between) == []
    groups = [["Name", "North", "South", "East"], *([f"n{at}", *(1 if at % 3 == place else None for place in range(3))] for at in range(9))]
    assert named(groups) == [] and named([[name, *(cell and cell * (at + 1) for cell in cells)] if at else [name, *cells] for at, (name, *cells) in enumerate(groups)]) == [("North", "South", "East")]
    assert named([["Name", "Won", "Lost"], ["a", "12%", None], ["b", None, "7%"], ["c", "31%", None], ["d", None, "4%"]]) == []
    assert named([["Name", "Weight (kg)", "Length (cm)"], ["a", 12.5, None], ["b", None, 7.0], ["c", 31.0, None], ["d", None, 4.5]]) == []
    abroad = [["Date", "Details", out, into], [36892, "Hotel", "€120.50", None], [36893, "Pay", None, "£900.00"], [36894, "Taxi", "£14.00", None], [36895, "Refund", None, "€20.00"], [36896, "Rent", "£312.00", None]]
    money = {"€": "EUR", "£": "GBP"}
    assert table_of(abroad, money=money).columns[-1].currencies and named(abroad, money=money) == [], "two currencies are one amount of no line's"
    listed = lambda *columns: [["Day", *(name for name, _held in columns)], *([46143 + at, *amounts] for at, amounts in enumerate(zip(*(held for _name, held in columns))))]     # noqa: E731
    debit, credit = ("Debit", [312.5, None, 41.25, None, 11.75]), ("Credit", [None, 902.75, None, 40.5, None])
    for fee in ([None, 1.5, None, None, None], [1.5, None, None, None, None]):
        assert named(listed(("Fee", fee), debit, credit)) == named(listed(debit, credit, ("Fee", fee))) == [("Debit", "Credit")], fee
    each = ("Amount", [312.5, 902.75, 41.25, 40.5, 11.75])
    assert named(listed(debit, credit, each)) == named(listed(each, debit, credit)) == [] and named(listed(debit, credit, ("Amount", [312.5, 902.75, 41.25, 40.5, 12.0]))) == [("Debit", "Credit")]
    assert named(listed(("Out", [-312.5, None, -41.25, None, -11.75]), credit)) == [] and named(listed(("Out", [312.5, None, 41.25, None, -11.75]), credit)) == [("Out", "Credit")]
    assert named(listed(debit, credit, ("Cheque", [0, 0, 0, 0, 0]))) == [("Debit", "Credit")] and named(listed(("Debit", [312.5, None]), ("Credit", [None, 902.75]))) == []
    kinds = lambda over, *heads: [["What", over, *([None] * (len(heads) - 1))], [None, *heads], *([f"thing {at}", *(10.5 + at if at % len(heads) == own else None for own in range(len(heads)))] for at in range(9))]     # noqa: E731
    assert named(kinds("Expenses", "Travel", "Food", "Office")) == [("Expenses Travel", "Expenses Food", "Expenses Office")] and named(kinds("Expenses", "2023", "2024", "2025")) == named(kinds("Round", 1, 2, 3)) == []
    spent = table_of(kinds("Expenses", "Travel", "Food", "Office"), split=frozenset({("expenses travel", "expenses food", "expenses office")}))
    assert [column.name for column in spent.columns if column.either] == ["Expenses Travel, Food or Office"], [column.name for column in spent.columns]
    for heads, name in (((None, None), "B or C"), (("Out", None), "Out or C"), ((None, "In"), "B or In"), (("Amount", "Amount"), "Amount or Amount [C]"), (None, "B or C")):
        bare = [*([] if heads is None else [["Day", *heads]]), *listed(debit, credit)[1:]]
        (columns,) = split_columns(table_of(bare))
        assert table_of(bare, split=frozenset({headers_of(columns)})).columns[-1].name == name, heads
    side = [["Day", "Debit or Credit", "Debit", "Credit"], *([46143 + at, "C" if one is None else "D", one, other] for at, (one, other) in enumerate(zip(debit[1], credit[1])))]
    assert named(side) == [("Debit", "Credit")] and len(table_of(side, split=frozenset({("debit", "credit")})).columns) == 4, "the sheet's own column has that name"
    sparse = [["Nation", "Gold", "Silver"], *([f"n{at}", at + 1.0 if at in (1, 4) else None, at + 2.0 if at in (2, 7) else None] for at in range(12))]
    assert named(sparse) == []


def test_a_lines_one_amount_is_a_column_of_the_tabs_it_stands_on_and_of_the_table_that_merges_them():
    """Months on their own tabs are read as one table, and "the largest transaction of the year" is asked of that: it has a
    line's one amount too, by its own lines, two of each tab without any at most, and each month's stands in it (Family.held).
    Negative: a month a line of which fills both has none and leaves the merged table none, while the other months keep theirs."""
    from engine.sheet.split_amounts import split_columns
    header, said = ["Date", "Details", "Money out", "Money in", "Balance"], frozenset({("money out", "money in")})

    def tab(name, day, *entries):
        balance, rows = 500.0, [[day, "Opening balance", None, None, 500.0]]
        for at, (what, out, into) in enumerate(entries, 1):
            balance += (into or 0) - (out or 0)
            rows.append([day + at, what, out, into, balance])
        return {"name": name, "rows": [header, *rows, [day + len(entries) + 1, "Closing balance", None, None, balance]]}
    january = tab("January", 45292, ("Rent", 312.5, None), ("Pay", None, 902.75), ("Fuel", 41.25, None), ("Refund", None, 40.5))
    february = tab("February", 45323, ("Rent", 312.5, None), ("Pay", None, 910.0), ("Phone", 18.75, None), ("Gift", None, 25.25))
    march = tab("March", 45352, ("Rent", 312.5, None), ("Pay", None, 899.0), ("Fuel", 38.0, None), ("Tax", None, 61.25))
    model = compile_workbook(workbook_from_json({"name": "book", "tabs": [january, february, march]}), split=said)
    (family,) = model.families
    amount = next(column for column in family.table.columns if column.either)
    assert [table.columns[-1].name for each in model.tabs for table in each.tables] == ["Money out or Money in"] * 3 and amount.name == "Money out or Money in"
    values = [line.cells[amount.position].value for line in family.table.lines if amount.position in line.cells]
    assert sorted(values) == sorted([312.5, 902.75, 41.25, 40.5, 312.5, 910.0, 18.75, 25.25, 312.5, 899.0, 38.0, 61.25]), values
    for each, held in zip(model.tabs, family.held):
        (table,) = each.tables
        assert held[table.columns[-1].position] == amount.position and tuple(held[at] for at in table.columns[-1].of) == amount.of
    assert sum(amount.position not in line.cells for line in family.table.lines) == 6 and split_columns(family.table) == [], "two lines of each month hold no amount, a third of them all"
    odd = tab("March", 45352, ("Rent", 312.5, None), ("Pay", 1.5, 899.0), ("Fuel", 38.0, None), ("Tax", None, 61.25))
    model = compile_workbook(workbook_from_json({"name": "book", "tabs": [january, february, odd]}), split=said)
    assert [any(column.either for column in table.columns) for each in model.tabs for table in each.tables] == [True, True, False]
    (family,) = model.families
    assert not any(column.either for column in family.table.columns) and all(at < len(family.table.columns) for held in family.held for at in held.values())


def test_a_table_of_lists_is_laid_out_by_its_items():
    """"How many goals did Lee score?" of scorers written "Day, Lee (2)" counted the lines of some cells that hold him, 7
    for 13, and "who has worked with Ann Lee?" gave the cells that name her (the generated sweep, 2026-12-25). Laid out by
    item, each stands on a line of its own beside its line's other cells, with the number its bracket holds: 1 where a
    tally leaves the single one unwritten, nothing where the brackets hold another fact. By pair, each stands beside each
    other one of its cell. Contrastive: a table of plain cells is laid out by neither way."""
    from engine.sheet.arranged import BY_ITEM, BY_PAIR, arranged

    def laid(cells, header, way, more=()):
        book = workbook_from_json({"name": "B", "tabs": [{"name": "Games", "rows": [["Case", header, "Crowd"], *([f"c{at:02d}", cell, 100.0 * (at + 1)] for at, cell in enumerate(cells))]}]})
        out = arranged(compile_workbook(book), book, compile_workbook).get(way)
        return None if out is None else [(tab.name, [list(row) for row in tab.rows]) for tab in out[0].tabs]
    scorers = ["Day, Lee (2)", "Lee", "Fox (3), Day", None, "Day (2), Fox"]
    [(name, rows)] = laid(scorers, "Scorers", BY_ITEM)
    assert name == "Games by item of Scorers" and rows == [
        ["Case", "Scorers", "Scorers: number in brackets", "Crowd"], ["c00", "Day", 1, 100.0], ["c00", "Lee", 2.0, 100.0], ["c01", "Lee", 1, 200.0], ["c02", "Fox", 3.0, 300.0], ["c02", "Day", 1, 300.0],
        ["c04", "Day", 2.0, 500.0], ["c04", "Fox", 1, 500.0]], rows
    [(name, rows)] = laid(scorers, "Scorers", BY_PAIR)
    assert name == "Games by pair of Scorers" and rows == [
        ["Case", "Scorers", "Other Scorers", "Crowd"], ["c00", "Day", "Lee", 100.0], ["c00", "Lee", "Day", 100.0], ["c01", "Lee", "", 200.0], ["c02", "Fox", "Day", 300.0], ["c02", "Day", "Fox", 300.0],
        ["c04", "Day", "Fox", 500.0], ["c04", "Fox", "Day", 500.0]], rows
    [(_name, rows)] = laid(["Day (31), Lee (28)", "Lee", "Fox (19), Day (31)", "Orr", "Lee (28), Fox (19)"], "Crew", BY_ITEM)
    assert [row[1:3] for row in rows[1:]] == [["Day", 31.0], ["Lee", 28.0], ["Lee", ""], ["Fox", 19.0], ["Day", 31.0], ["Orr", ""], ["Lee", 28.0], ["Fox", 19.0]], "ages: none written is none known"
    [(_name, rows)] = laid(["Ann Lee, Bo Day", "Bo Day", "Cy Fox, Ann Lee", "Di Orr", "Ann Lee, Cy Fox"], "Officers", BY_ITEM)
    assert rows[0] == ["Case", "Officers", "Crowd"] and len(rows) == 9
    assert laid(["Ann Lee", "Bo Day", "Cy Fox", "Di Orr", "Ann Lee"], "Officer", BY_ITEM) is None
    # the table's first column, naming what each line is of: "housework, home maintenance" is one kind of help, and its
    # two words, each a line of 59 hours, led the ranking of them (2026-12-25). An item on two lines is a thing of its own
    lists = {"Help": {1: ","}}
    def by_item(names):
        book = workbook_from_json({"name": "B", "tabs": [{"name": "Help", "rows": [["Kind", "Hours"], *([name, 10.0 * (at + 1)] for at, name in enumerate(names))]}]})
        read = lambda workbook: compile_workbook(workbook, lists=lists)     # noqa: E731
        assert read(book).tabs[0].tables[0].columns[0].items is not None, "the loading reads the column as lists"
        return arranged(read(book), book, compile_workbook).get(BY_ITEM)
    kinds = ["housework, home maintenance", "care", "shopping, driving", "paperwork", "teaching, coaching", "other"]
    assert by_item(kinds) is None and by_item([*kinds, "driving, care"]) is not None


ROTA = [["Shift", "Hall", "Mon", "Tue", "Wed"], ["Early", "North", "Ann", "Bo", "Ann"], ["Late", "North", "Bo", "-", "Cy"], ["Night", "South", "-", "-", "-"], ["Early", "South", "Cy", "Cy", "Bo"],
        ["Late", "South", "Di", None, "Ann"]]


def _laid_out(rows, peers, tab="Rota"):
    """{way: [(a tab laid out so, its rows, what it lays out: the tab, the table's place in it, the place its cells' own columns begin)]} of a sheet whose sheet
    columns ``peers`` were read as peers."""
    from engine.sheet.arranged import arranged
    book = workbook_from_json({"name": "B", "tabs": [{"name": tab, "rows": rows}]})
    held = arranged(compile_workbook(book), book, compile_workbook, {(tab, 0): frozenset(peers)})
    return {way: [(laid.name, [list(row) for row in laid.rows], (of[laid.name].tab, of[laid.name].index, of[laid.name].own)) for laid in payload.tabs] for way, (payload, _model, of) in held.items()}


def test_columns_of_one_sort_are_laid_out_by_their_cells():
    """"On which days does Ann work?" of a rota with a column a day had no program: a column's heading is no value one can
    list, count or keep, and the cells of several columns are no column ("in which cities did she win?" of a table with a
    column a city was answered with one city's winners: WikiTableQuestions csv/204-csv/766.csv, 2026-12-25). Laid out by
    cell, each cell that says something stands on a line beside its line's other cells and what its column is headed. A
    dash says nothing, and a line of nothing but dashes stands once with neither, so that who is on no day is not lost.
    What stands over all the headings names the heading and the cell; two levels of them are two columns; years are years.
    Contrastive: with no column read as a peer, or with one, the sheet is laid out so by nothing."""
    from engine.sheet.arranged import BY_CELL
    [(name, rows, of)] = _laid_out(ROTA, (3, 4, 5))[BY_CELL]
    assert (name, of) == ("Rota by cell", ("Rota", 0, 3)), "the headings and the cells stand from the third column on"
    assert rows == [["Shift", "Hall", "Column heading", "Cell"], ["Early", "North", "Mon", "Ann"], ["Early", "North", "Tue", "Bo"], ["Early", "North", "Wed", "Ann"],
                    ["Late", "North", "Mon", "Bo"], ["Late", "North", "Wed", "Cy"], ["Night", "South", "", ""], ["Early", "South", "Mon", "Cy"], ["Early", "South", "Tue", "Cy"], ["Early", "South", "Wed", "Bo"],
                    ["Late", "South", "Mon", "Di"], ["Late", "South", "Wed", "Ann"]], rows
    register = [["Name", "Date", None, None], [None, "3 Mar", "4 Mar", "5 Mar"], ["Ann", "P", "A", "P"], ["Bo", "P", "P", "L"], ["Cy", "A", "P", "P"]]
    [(_name, rows, _of)] = _laid_out(register, (2, 3, 4))[BY_CELL]
    assert rows[:3] == [["Name", "Date: heading", "Date: cell"], ["Ann", "3 Mar", "P"], ["Ann", "4 Mar", "A"]], rows[:3]
    halves = [["Name", "Day 1", None, "Day 2", None], [None, "Morning", "Evening", "Morning", "Evening"], ["Ann", "In", "Out", "In", "In"], ["Bo", "Out", "In", "In", "Out"], ["Cy", "In", "In", "Out", "In"]]
    [(_name, rows, of)] = _laid_out(halves, (2, 3, 4, 5))[BY_CELL]
    assert of[2] == 2 and rows[:3] == [["Name", "Column heading 1", "Column heading 2", "Cell"], ["Ann", "Day 1", "Morning", "In"], ["Ann", "Day 1", "Evening", "Out"]], rows[:3]
    cups = [["Race", 2001, 2002, 2003], ["Elm Cup", "Ann Lee", "Bo Day", "Ann Lee"], ["Oak Cup", "Bo Day", "Cy Fox", "Di Orr"], ["Fir Cup", "Di Orr", "Ann Lee", "Cy Fox"]]
    assert _laid_out(cups, (2, 3, 4))[BY_CELL][0][1][:2] == [["Race", "Year", "Cell"], ["Elm Cup", "2001", "Ann Lee"]]
    assert BY_CELL not in _laid_out(ROTA, ()) and BY_CELL not in _laid_out(ROTA, (3,))


def test_the_peers_of_a_table_are_words_and_no_column_of_figures():
    """What the cells alone show before the loading asks which columns are peers (engine/sheet/peers.py): words or marks,
    in two columns or more. No figures whose words only say there is none, and no labels printed again beside a block of
    their own; marks that agree by chance are no such labels. Of those read as peers, the words and the figures are laid out
    apart ("Home" and "Away" beside the two legs' scores), unless one kind of cell stands in both ("A", "1R" and "QF")."""
    from engine.sheet.peers import peer_candidates, peer_groups
    of = lambda rows: _tab(rows).tables[0]     # noqa: E731
    named = lambda columns: [column.name for column in columns]     # noqa: E731
    assert named(peer_candidates(of([["Site", "Lead", "Zinc", "Note", "Crew"], ["a", 12, "ND", "dry", "Ann"], ["b", 40, 3, "wet", "Bo"], ["c", "ND", 9, "dry", "Ann"], ["d", 7, 11, "wet", "Cy"]]))) == ["Site", "Note", "Crew"]
    assert named(peer_candidates(of([["Site", "Lead"], ["a", 12], ["b", 40], ["c", 9]]))) == [], "one column of words has no peer"
    months = ["Jan", "Feb", "Mar", "Apr", "May"]
    table = of([["Month", "Sold", "Month", "Lost"], *([month, 10 * at + 7, month, at + 1] for at, month in enumerate(months))])
    assert len(peer_candidates(table)) < 2, named(peer_candidates(table))
    marks = of([["Name", "Mon", "Tue"], ["Ann", "P", "P"], ["Bo", "A", "A"], ["Cy", "P", "P"], ["Di", "L", "L"]])
    assert named(peer_candidates(marks)) == ["Name", "Mon", "Tue"]
    ties = of([["Tie", "Home", "Away", "1st leg", "2nd leg"], ["A", "Elm", "Oak", "2-1", "0-0"], ["B", "Fir", "Ash", "1-3", "2-2"], ["C", "Yew", "Bay", "0-1", "4-1"]])
    assert [named(group) for group in peer_groups(ties, {2, 3, 4, 5})] == [["Home", "Away"], ["1st leg", "2nd leg"]]
    runs = of([["Player", "2001", "2002", "2003"], ["Ann", "A", "1R", "QF"], ["Bo", "2R", "A", "1R"], ["Cy", "QF", "2R", "A"]])
    assert [named(group) for group in peer_groups(runs, {2, 3, 4})] == [["2001", "2002", "2003"]] and peer_groups(runs, {2}) == []


def test_the_items_of_cells_of_one_sort_are_laid_out_together():
    """A duty rota writes two people in a cell, and "how many slots does Ann have" asks of all the days: the items of
    Monday's column stood in a tab of its own beside Tuesday's (made-up sheets, 2026-12-25). The items are now those of the
    sheet laid out by its cells, each beside its day. Contrastive: read as no peers, each column's lists are its own."""
    from engine.sheet.arranged import BY_ITEM
    duty = [["Time", "Mon", "Tue"], ["9:00", "Ann, Bo", "Cy"], ["12:00", "Cy, Ann", "Bo, Cy"], ["15:00", "Bo", "Ann, Cy"], ["18:00", "Ann", "Bo"]]
    [(name, rows, of)] = _laid_out(duty, (2, 3))[BY_ITEM]
    assert name == "Rota by cell by item of Cell" and of == ("Rota", 0, 2)
    assert rows[:5] == [["Time", "Column heading", "Cell"], ["9:00", "Mon", "Ann"], ["9:00", "Mon", "Bo"], ["9:00", "Tue", "Cy"], ["12:00", "Mon", "Cy"]] and len(rows) == 13, rows
    crews = [["Day", "Crew", "Guests"], ["Mon", "Cy, Di", "Bo, Cy"], ["Tue", "Ann", "Di"], ["Wed", "Di, Bo", "Cy, Ann"], ["Thu", "Bo, Di", "Ann, Cy"]]
    assert [(name, of) for name, _rows, of in _laid_out(crews, ())[BY_ITEM]] == [("Rota by item of Crew", ("Rota", 0, 0)), ("Rota by item of Guests", ("Rota", 0, 0))]


def test_columns_of_one_sort_are_laid_out_by_column_together():
    """A register of eight days had three of them laid out as lines, those whose marks differ enough to be read as peers,
    and "how many days was he absent" was 1 of the three for 2, likely correct (made-up register, 2026-12-25). The columns
    of one sort are lines together or not at all, and none of them names the lines. Contrastive: with none read as peers
    the layout is what it was."""
    from engine.sheet.arranged import BY_COLUMN
    names_, marks = ["Ann", "Bo", "Cy", "Di", "Ed", "Flo", "Gus", "Hal"], ["PPPPALPP", "PPLPPPPP", "PPAPPAPP", "ASPPPPPA", "PPPPPPPP", "PPLPPPSP", "PPPPPPPP", "PSSPPPPA"]
    register = [["Name", "Team", *(f"{3 + day} Mar" for day in range(8))], *([name, "Day" if at % 2 else "Night", *held] for at, (name, held) in enumerate(zip(names_, marks)))]
    own = _laid_out(register, ())[BY_COLUMN][0][1]
    [(_name, rows, _of)] = _laid_out(register, range(3, 11))[BY_COLUMN]
    assert [row[0] for row in rows[-8:]] == [f"{3 + day} Mar" for day in range(8)] and [row[-1] for row in rows[-8:]] == list("PSSPPPPA"), rows
    assert len(own) < len(rows), own


HOUSED = [["Answer", "Married", None, "Single", None], [None, "No kids", "Kids", "No kids", "Kids"], ["Rent", 212, 145, 388, 97], ["Own", 431, 520, 160, 71], ["Other", 57, 34, 86, 23]]
CROPS = [["Crop", 2021, None, 2022, None], [None, "Sown", "Cut", "Sown", "Cut"], ["Oats", 41, 37, 44, 29], ["Rye", 63, 52, 58, 55], ["Peas", 18, 9, 22, 16]]


def test_each_level_of_a_header_stands_beside_the_name_of_its_column():
    """A survey's columns stand under "Married" and "Single", each over "No kids" and "Kids". Laid out with its columns as
    lines such a sheet had a line a group, both of its columns beside each other on it: "in how many of the eight groups
    are more than half married" was 1 for 6, and nothing kept the men's lines from the women's (the generated sweep,
    2026-12-26). Each column of figures is a line, and beside its name each level its header varies on has a column of its
    own, "Year" where the level is years. What every column says alike is said in the names, once, and no column is lost
    by it. Contrastive: columns that one level tells apart are named by it as before, a year among them, and have no
    column of levels. Negative: a column no second level stands over is blank there, and two columns of one name are two
    lines."""
    from engine.sheet.arranged import BY_COLUMN

    def turned(rows):
        [(_name, laid, _of)] = _laid_out(rows, ())[BY_COLUMN]
        return laid
    assert turned(HOUSED) == [["", "Heading 1", "Heading 2", "Rent", "Own", "Other"], ["Married No kids", "Married", "No kids", 212, 431, 57], ["Married Kids", "Married", "Kids", 145, 520, 34],
                              ["Single No kids", "Single", "No kids", 388, 160, 86], ["Single Kids", "Single", "Kids", 97, 71, 23]], turned(HOUSED)
    assert [(line["Heading 1"], line["Heading 2"], line["Rent"]) for line in _laid(HOUSED, BY_COLUMN)] == [("Married", "No kids", 212), ("Married", "Kids", 145), ("Single", "No kids", 388), ("Single", "Kids", 97)]
    # years over the others and under them: the headings are numbered without the years'
    assert turned(CROPS)[:3] == [["", "Year", "Heading 1", "Oats", "Rye", "Peas"], ["2021 Sown", "2021", "Sown", 41, 63, 18], ["2021 Cut", "2021", "Cut", 37, 52, 9]], turned(CROPS)
    under = [["Crop", "Sown", None, "Cut", None], [None, 2021, 2022, 2021, 2022], ["Oats", 41, 44, 37, 29], ["Rye", 63, 58, 52, 55]]
    assert turned(under)[:3] == [["", "Heading 1", "Year", "Oats", "Rye"], ["Sown 2021", "Sown", "2021", 41, 63], ["Sown 2022", "Sown", "2022", 44, 58]], turned(under)
    three = [["Answer", "Town", None, None, None, "Farm", None, None, None], [None, "Married", None, "Single", None, "Married", None, "Single", None], [None, *["Young", "Old"] * 4],
             ["Rent", 212, 145, 388, 97, 61, 48, 133, 29], ["Own", 431, 520, 160, 71, 308, 417, 92, 55]]
    assert turned(three)[0] == ["", "Heading 1", "Heading 2", "Heading 3", "Rent", "Own"] and turned(three)[6] == ["Farm Married Old", "Farm", "Married", "Old", 48, 417] and len(turned(three)) == 9, turned(three)
    # a level every column says alike, over the others, between them and under them
    for alike, header, names_ in (("over", [["Answer", "Survey of 2024", None, None, None], [None, "Men", None, "Women", None], [None, "Young", "Old", "Young", "Old"]], "Survey of 2024 {} {}"),
                                  ("between", [["Answer", "Men", None, "Women", None], [None, *["share"] * 4], [None, "Young", "Old", "Young", "Old"]], "{} share {}"),
                                  ("under", [["Answer", "Men", None, "Women", None], [None, "Young", "Old", "Young", "Old"], [None, *["%"] * 4]], "{} {} %")):
        laid = turned([*header, ["Rent", 21, 14, 38, 9], ["Own", 43, 52, 16, 71]])
        assert laid == [["", "Heading 1", "Heading 2", "Rent", "Own"], *([names_.format(one, other), one, other, *held] for (one, other), held in
                                                                         zip((("Men", "Young"), ("Men", "Old"), ("Women", "Young"), ("Women", "Old")), ([21, 43], [14, 52], [38, 16], [9, 71])))], (alike, laid)
    # contrastive: one level, alone, over a word they all say and under one, and years
    for why, header, first in (("alone", [["Answer", "Men", "Women", "Boys"]], ["", "Men", "Women", "Boys"]), ("over a word", [["Answer", "Men", "Women", "Boys"], [None, *["share"] * 3]], ["", "Men", "Women", "Boys"]),
                               ("under a word", [["Answer", "Share of", None, None], [None, "Men", "Women", "Boys"]], ["", "Share of Men", "Share of Women", "Share of Boys"]),
                               ("years", [["Answer", 2016, 2017, 2018]], ["Year", "2016", "2017", "2018"]), ("years over a word", [["Answer", 2016, 2017, 2018], [None, *["share"] * 3]], ["Year", "2016", "2017", "2018"])):
        laid = turned([*header, ["Rent", 21, 14, 38], ["Own", 43, 52, 16]])
        assert laid[0] == [first[0], "Rent", "Own"] and [line[0] for line in laid[1:]] == first[1:] and laid[2][1:] == [14, 52], (why, laid)
    # negative: a column that stands under one level alone, and two columns of one name
    alone = [["Answer", "Married", "Married", "Single", "Single", "Widowed"], [None, "No kids", "Kids", "No kids", "Kids", None], ["Rent", 212, 145, 388, 97, 44], ["Own", 431, 520, 160, 71, 139]]
    assert turned(alone)[-1] == ["Widowed", "Widowed", "", 44, 139] and turned(alone)[1:-1] == [line[:-1] for line in turned(HOUSED)[1:]], turned(alone)
    twice = [["Answer", "Men", "Men", "Women", "Women"], [None, "Young", "Young", "Young", "Old"], ["Rent", 21, 14, 38, 9], ["Own", 43, 52, 16, 71]]
    assert [line[0] for line in turned(twice)[1:]] == ["Men Young", "Men Young", "Women Young", "Women Old"] and [line[-1] for line in turned(twice)[1:]] == [43, 52, 16, 71], turned(twice)


def test_equal_groups_of_columns_are_a_line_each():
    """Of a survey that prints "Share", "Low" and "High" for each of three crews, "whose lowest and highest answer lie
    furthest apart" takes a line a crew that holds all three, and by column each of the nine is a line of its own. Where
    every group holds the same several columns the sheet is laid out by group too, a way of its own beside the one by
    column (one took the other's place until 2026-12-26): each group a line, each of its columns under each line's name,
    "Year" over groups that are years. Contrastive: columns under one level, or one column under each, are no groups, and
    the sheet by column is all there is. Negative: so it is where the groups hold different columns or a different number
    of them, where a group holds two of one name, and where the lines' names over the groups' columns make a sheet wider
    than any laid out."""
    from engine.sheet.arranged import ARRANGED_COLUMNS, BY_COLUMN, BY_GROUP
    crews = [["Answer", "Day crew", None, None, "Night crew", None, None, "Office", None, None], [None, *["Share", "Low", "High"] * 3], ["Trust", 54, 50, 58, 41, 35, 46, 66, 61, 70], ["Safety", 71, 67, 75, 63, 60, 66, 88, 84, 93]]
    [(name, laid, of)] = _laid_out(crews, ())[BY_GROUP]
    assert (name, of) == ("Rota by group", ("Rota", 0, 0)) and laid == [
        ["", "Trust: Share", "Trust: Low", "Trust: High", "Safety: Share", "Safety: Low", "Safety: High"], ["Day crew", 54, 50, 58, 71, 67, 75], ["Night crew", 41, 35, 46, 63, 60, 66], ["Office", 66, 61, 70, 88, 84, 93]], laid
    assert len(_laid_out(crews, ())[BY_COLUMN][0][1]) == 10, "by column each of the nine is a line still"
    assert [line["Trust: High"] - line["Trust: Low"] for line in _laid(crews, BY_GROUP)] == [8, 11, 9]
    [(_name, laid, _of)] = _laid_out(CROPS, ())[BY_GROUP]
    assert laid == [["Year", "Oats: Sown", "Oats: Cut", "Rye: Sown", "Rye: Cut", "Peas: Sown", "Peas: Cut"], ["2021", 41, 37, 63, 52, 18, 9], ["2022", 44, 29, 58, 55, 22, 16]], laid

    def wide(lines):
        return [*HOUSED[:2], *([f"Item {chr(65 + at // 26)}{chr(65 + at % 26)}", 100 + 7 * at, 300 + 11 * at, 900 + 13 * at, 40 + 17 * at] for at in range(lines))]
    for why, rows in (("one level", [["Answer", "Men", "Women", "Boys"], ["Rent", 21, 14, 38], ["Own", 43, 52, 16]]), ("one column under each", [["Answer", "Men", "Women"], [None, "Young", "Old"], ["Rent", 21, 14], ["Own", 43, 52]]),
                      ("a column more", [["Answer", "Married", None, None, "Single", None], [None, "No kids", "Kids", "Pets", "No kids", "Kids"], ["Rent", 212, 145, 360, 388, 97], ["Own", 431, 520, 960, 160, 71]]),
                      ("another column", [["Answer", "Married", None, "Single", None], [None, "No kids", "Kids", "No kids", "Pets"], ["Rent", 212, 145, 388, 97], ["Own", 431, 520, 160, 71]]),
                      ("two of one name", [["Answer", "Men", "Men", "Men", "Women", "Women", "Women"], [None, *["Young", "Young", "Old"] * 2], ["Rent", 21, 14, 33, 38, 9, 26], ["Own", 43, 52, 61, 16, 71, 19]]),
                      ("too wide", wide(ARRANGED_COLUMNS // 2))):
        assert BY_COLUMN in _laid_out(rows, ()) and BY_GROUP not in _laid_out(rows, ()), (why, sorted(_laid_out(rows, ())))
    assert len(_laid_out(wide(ARRANGED_COLUMNS // 2 - 1), ())[BY_GROUP][0][1][0]) == ARRANGED_COLUMNS - 1


def test_the_figures_of_one_cell_in_several_units_are_no_peers():
    """"45 kW (60 hp) @ 6000 rpm" holds three figures, not three members of one group; set beside each other as peers
    they were ranked and added. Contrastive: three figures in no unit, a score of three sets, are peers as before."""
    rows = [["Car", "Power"], ["a", "45 kW (60 hp) @ 6000 rpm"], ["b", "50 kW (67 hp) @ 6100 rpm"], ["c", "61 kW (82 hp) @ 5900 rpm"], ["d", "70 kW (94 hp) @ 6400 rpm"]]
    table = _tab(rows).tables[0]
    assert [column.name for column in table.columns if column.col < 0] == ["Power kW", "Power hp", "Power rpm"] and not table.axes
    rows = [["Pair", "Sets"], ["a", "25 21 25"], ["b", "20 25 15"], ["c", "25 18 11"], ["d", "19 25 12"]]
    assert [axis.kind for axis in _tab(rows).tables[0].axes] == [AXIS_GROUP]


def test_a_letters_part_holds_the_whole_name_before_the_figures():
    """"How many of these are in Port Ann?" had only "Port" to ask for: the letters part held a cell's first word. It
    holds the words before the first figure where the lines share them. Contrastive: "Lost to Reds 3–2" shares its first
    word alone, and stays that; negative: names no two lines share give no part."""
    def letters(cells: list) -> list | None:
        table = _tab([["Key", "Place"]] + [[f"k{'abcdefghij'[at]}", cell] for at, cell in enumerate(cells)]).tables[0]
        part = next((column for column in table.columns if column.name == "Place #"), None)
        return part and [line.cells[part.position].value for line in table.lines]
    names = ["Port Ann", "Elm", "Port Ann", "Elm", "Mary-le-Bow", "Mary-le-Bow"]
    assert letters([f"{name}\n45°2{at}′19″N 73°3{at}′40″W" for at, name in enumerate(names)]) == names
    assert letters(["Lost to Reds 113–112", "Won v Jays 114–111", "Lost to Bees 113–110", "Won v Owls 115–104"]) == ["Lost", "Won", "Lost", "Won"]
    assert letters(["Elm 45°25′N", "Oak 44°12′N", "Fir 45°27′N", "Ash 44°10′N"]) is None


def test_a_season_is_no_total_of_the_season_before_it():
    """Starts numbered in the pitcher's cell: "Moore", then "Moore (2)" a season later. Read as a pivot's totals (the label
    of the line above and words each such line has), 1991 "added up" 1990 within a whole number's rounding, and five starts
    were printed totals no question counted (WikiTableQuestions csv/203-csv/281.csv, once its marked seasons read as
    numbers, 2026-12-25). One line's own figure has no rounding of a sum in it. Contrastive: totals holding the very figure
    of the one line over each are still printed."""
    rows = [["Season", "Pitcher", "Result"], [1990, "Moore", "W"], [1991, "Moore (2)", "L"], [1992, "Reed", "W"], [1993, "Reed (2)", "W"], [1994, "Lane", "L"], [1995, "Lane (2)", "W"],
            [1996, "Poole", "L"], [1997, "Poole (2)", "L"]]
    table = _tab(rows).tables[0]
    assert len(table.lines) == 8 and not table.printed, [(line.row, line.signals) for line in table.printed]
    rows = [["Code", "Name", "Stays", "Days"], ["795", "Birth", 1990, 4022], ["795 Total", None, 1990, 4022], ["291", "Failure", 1441, 2876], ["291 Total", None, 1441, 2876], ["853", "Infection", 1335, 3171],
            ["853 Total", None, 1335, 3171], ["470", "Joint", 1120, 2099], ["470 Total", None, 1120, 2099]]
    table = _tab(rows).tables[0]
    assert [line.label for line in table.printed] == ["795 Total", "291 Total", "853 Total", "470 Total"], [line.label for line in table.printed]


def test_a_column_of_one_unit_reads_as_numbers():
    """"1,370 tons", "20 knots" (WikiTableQuestions: "which name has the largest displacement?" could not rank a text
    column): a column whose cells nearly all state a number with one unit reads as numbers of it, each cell showing what
    the sheet wrote. The unit in a word's forms is one unit, called as most cells write it: "5 goals", "2 goals" and "1 goal"
    were a column of text (made-up scorers, 2026-12-26). Different words after numbers (addresses) or several units stay
    text, "3 goals" beside "2 cards" among them."""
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
    for cells, unit, figures in ((("5 goals", "1 goal", "2 goals", "1 goal", "4 goals"), "goals", [5, 1, 2, 1, 4]), (("1 Tag", "3 Tage", "1 Tag"), "tag", [1, 3, 1]), (("3 goals", "2 cards", "1 goal", "1 card", "4 goals"), "", None),
                                 (("3 days", "1 hour", "2 days"), "", None)):
        table = _tab([["Name", "Tally"], *([name, cell] for name, cell in zip("abcde", cells))]).tables[0]
        assert (table.columns[1].kind, table.columns[1].unit) == ((V_TEXT, "") if figures is None else (V_NUMBER, unit)), (cells, table.columns[1])
        assert [line.cells[1].value for line in table.lines] == (list(cells) if figures is None else figures), (cells, table.lines)


def test_small_figures_under_a_header_that_states_percents_are_percents_as_written() -> None:
    """A fund's fee of 0.5 under "Fee (%)" is half a percent, and "what percent does Birch charge" was answered 50%: with
    no figure over 1 the column was taken for one of fractions (a made-up list of funds, 2026-12-26). A header that states
    percents says that a whole is 100, whatever the size of its figures: the reply gives 0.5, and "above 0.4%" is held at
    0.4. Contrastive: the same figures under a header that states none are fractions, and so are those the sheet formats
    as percents, under "(%)" too, where 0.2 is shown as "20%". Negative: a column of counts holds no shares, and neither a
    reply nor a stated share takes it for one."""
    from engine.answer_presentation import readable_value
    from engine.program.catalog import Catalog
    from engine.program.decoder import Decoder
    from engine.program.index import index_of
    from engine.program.language import Col, Compare, Equals, Show
    from engine.program.names import A_PERCENT, COUNT, coordinate
    from engine.program.output import reply_unit
    from engine.program.scoring import Reading

    def read(header, figures, said, shown="General"):
        """(What a whole is in the column, the reply to the percent Birch has, the bounds "above ``said`` percent" is held at)."""
        rows = [["Fund", header], *([fund, figure] for fund, figure in zip(("Alder", "Birch", "Cedar", "Dell"), figures))]
        catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Funds", "rows": rows, "columnFormats": [{"f": "General"}, {"f": shown}]}]})))
        table = catalog.tables[0]
        unit = reply_unit(Show(table.id, (Col(table.id, 1),), (Equals(Col(table.id, 0), "birch"),)), catalog, A_PERCENT)
        asked = {coordinate("form", "agg"): 3.0, coordinate("aggregate", COUNT): 3.0, coordinate("comparison", ">"): 4.0, coordinate("filter", "t0.1"): 3.0, coordinate("stated_share", said): 6.0,
                 **{coordinate("number", number): 6.0 for number in (said, f"{float(said) / 100:g}")}}
        listed = Decoder(catalog).enumerate(Reading(asked), k=50, late=True)[0]
        return index_of(table).share_scale(1), readable_value({"unit": unit}, figures[1]), {condition.number for program in listed for condition in getattr(program, "where", ()) if isinstance(condition, Compare)}
    fees, taxes, counts = (0.25, 0.5, 0.1, 0.75), (0.08, 0.2, 0.05, 0.19), (12, 140, 3, 8)
    for header, figures, said, shown, right in (("Fee (%)", fees, "0.4", "General", (100, "0.5", {0.4})), ("Fee", fees, "40", "General", (1, "50%", {0.4})), ("Tax", taxes, "10", "0%", (1, "20%", {0.1})),
                                                ("Tax (%)", taxes, "10", "0%", (1, "20%", {0.1})), ("Units", counts, "10", "General", (None, "140", set()))):
        assert read(header, figures, said, shown) == right, (header, figures, said, shown, read(header, figures, said, shown))


def test_a_line_whose_figures_are_read_out_of_texts_is_named_by_its_name():
    """The lines of a list that writes its weights as "1,370 tons" were called "Ann 1,370 tons" and its last one "All ships
    3,725 tons": a line goes by its texts, and the weights were texts until the whole column was read (a made-up list,
    2026-12-26). Once they are numbers the line goes by its name alone, in whichever way they were read: in their unit,
    with decimals after a comma, or behind a currency's letters the loading reads; and a group's name written once stays
    with the line that writes it. Contrastive: what is read as no number stays in the name, a remark, "not weighed" among
    the weights, a room and an amount behind letters that nothing has read. Negative: numbers, dashes and a year beside
    them are in no name, and a day is, as they were."""
    def named(rows, **more):
        (table,) = _tab(rows, **more).tables
        return [line.label for line in table.lines], [line.label for line in table.printed]
    ships = [["Name", "Weight"], ["Ann", "1,370 tons"], ["Bo", "2,000 tons"], ["Cy", "310 tons"], ["Di", "45 tons"]]
    assert named([*ships, ["All ships", "3,725 tons"]]) == (["Ann", "Bo", "Cy", "Di"], ["All ships"]), named([*ships, ["All ships", "3,725 tons"]])
    (bills,) = _read_by([["Posten", "Preis"], ["Brot", "2,50"], ["Fisch", "11,25"], ["Milch", "7,40"], ["Obst", "3,35"], ["Summe", "24,50"]], {2: ","}).tables
    assert ([line.label for line in bills.lines], [line.label for line in bills.printed]) == (["Brot", "Fisch", "Milch", "Obst"], ["Summe"]), (bills.lines, bills.printed)
    yards = [["Yard", *ships[0]], *([yard, *ship] for yard, ship in zip(("North", None, None, "South"), ships[1:])), [None, "Ed", "77 tons"], [None, "Flo", "90 tons"]]
    assert named(yards) == (["North Ann", "Bo", "Cy", "South Di", "Ed", "Flo"], []), named(yards)
    assert named([*ships, ["Ed", "not weighed"]])[0] == ["Ann", "Bo", "Cy", "Di", "Ed not weighed"], named([*ships, ["Ed", "not weighed"]])
    remarks = [[*row, remark] for row, remark in zip(ships, ("Remark", "late", "on time", "late", "lost"))]
    assert named(remarks)[0] == ["Ann late", "Bo on time", "Cy late", "Di lost"], named(remarks)
    paid = [["Item", "Paid"], ["Desk", "Rs. 1,23,456"], ["Lamp", "Rs. 45,000"], ["Sofa", "Rs. 7,500"], ["Rug", "Rs. 9,12,000"]]
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": paid}]})
    assert [line.label for line in compile_workbook(book).tabs[0].tables[0].lines] == ["Desk", "Lamp", "Sofa", "Rug"], "amounts, as the cells say"
    paid = [["Item", "Paid"], ["Desk", "kr 40"], ["Lamp", "kr 25"], ["Sofa", "kr 310"], ["Rug", "kr 18"]]
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": paid}]})
    for suffixes, labels in (({"Sheet1": {2: {"kr": 0}}}, ["Desk", "Lamp", "Sofa", "Rug"]), ({}, [f"{item} {amount}" for item, amount in paid[1:]])):
        assert [line.label for line in compile_workbook(book, suffixes=suffixes).tabs[0].tables[0].lines] == labels, (suffixes, [line.label for line in compile_workbook(book, suffixes=suffixes).tabs[0].tables[0].lines])
    assert named([["Name", "Room"], ["Ann", "Room 12"], ["Bo", "Room 14"], ["Cy", "Room 3"], ["Di", "Room 21"]])[0] == ["Ann Room 12", "Bo Room 14", "Cy Room 3", "Di Room 21"]
    assert named([["Year", "Leeds", "York", "Bath"], [2001, 34, 19, 27], [2002, 41, 22, 25], [2003, "–", "–", "–"], [2004, 39, "—", 31], [2005, 44, 28, 36]]) == ([""] * 5, [])
    assert named([["Name", "Joined"], ["Ann", "2019-03-04"], ["Bo", "2020-11-16"], ["Cy", "2018-07-02"], ["Di", "2021-01-11"]])[0] == ["Ann 2019-03-04", "Bo 2020-11-16", "Cy 2018-07-02", "Di 2021-01-11"]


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


def test_a_line_of_marks_beside_its_number_is_a_line_of_the_list_where_the_loading_says_so():
    """"How many lanes are there?" was 7 for 8, very likely correct, and "which lane is empty" none: "4 | - | -", a lane
    with no swimmer, was left out as the blank line a program prints between two counties, "9 | . | . | ." (the review of
    2026-12-28). Which of the two it is only the header says ("Lane", "Line"), so the lines left out are told with the
    column that numbers them, for the loading to ask, and stay where it holds them lines of the list, on the last line of
    the list too. Contrastive: a line that writes anything beside its marks was never left out. Negative: a list with no
    such line tells of none."""
    from engine.sheet.compiler import blank_lines
    def lanes(*lines):
        return [["Lane", "Swimmer", "Time"], *([float(at), *line] for at, line in enumerate(lines, 1))]
    def told(rows, **known):
        """(the numbers of the table's records, [(the numbering column, the numbers of the lines left out)])."""
        tab = compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Heat", "rows": rows}]}), **known).tabs[0]
        return [line.cells[0].value for line in tab.tables[0].lines], [(marked[0][1].name, [cell.value for _line, _column, cell in marked]) for _table, marked in blank_lines(tab)]
    ann, bob, cy, none = ("Ann", 61.2), ("Bob", 63.4), ("Cy", 60.8), ("-", "-")
    heat = lanes(ann, bob, cy, none, ("Dee", 65.1), ("--", "–"), ("Eve", 62.0), none)
    assert told(heat) == ([1, 2, 3, 5, 7], [("Lane", [4, 6, 8])]), told(heat)
    assert told(heat, kept={"Heat": {(5, 1), (7, 1), (9, 1)}}) == ([1, 2, 3, 4, 5, 6, 7, 8], []), told(heat, kept={"Heat": {(5, 1), (7, 1), (9, 1)}})
    # contrastive, negative
    for beside in (("-", 64.0), ("n/a", "n/a"), ("free", "-")):
        assert told(lanes(ann, bob, cy, beside, ("Dee", 65.1))) == ([1, 2, 3, 4, 5], []), told(lanes(ann, bob, cy, beside, ("Dee", 65.1)))
    assert told(lanes(ann, bob, cy)) == ([1, 2, 3], []), told(lanes(ann, bob, cy))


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


def test_the_total_that_closes_the_last_block_names_its_own_lines():
    """"Fruit", 500 under the apples and the pears, below "Vegetables" under its two, was read as the total of them all, and "what
    do the Fruit items cost in all" had no lines to add up (a made-up list, 2026-12-26): the last printed line under every
    record was the table's total whatever it added. Where its figures add up a block of its own and another printed line's
    another block, it is a subtotal, and the lines it adds up stand under its name. So is one whose own formula reads its
    block, =SUM of the two lines over it, however little its figures say: with a formula it was the total of them all
    again (2026-12-26). Contrastive: a line under them that adds up both blocks is the total and names no line, also where
    the last block has no total of its own, and by its formula too, over the lines or over their totals. Negative: the
    last line of a list of one block is the list's total, whether its figures or its formula say so, and blocks whose
    totals share one name have no name to stand under."""
    vegetables, fruit = [["Leeks", 120], ["Peas", 95], ["Vegetables", 215]], [["Apples", 260], ["Pears", 240]]
    def read(*lines, formulas=(), **told):
        """(the name each line stands under, the printed lines and what each is). formulas: {line of the sheet: its second cell's formula}."""
        (table,) = compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": [["Item", "Cost"], *lines], "formulas": [[row - 1, 1, text] for row, text in dict(formulas).items()]}]}), **told).tabs[0].tables
        return {line.label: line.section for line in table.lines}, [(line.label, line.role) for line in table.printed]
    of_vegetables, of_fruit = dict.fromkeys(("Leeks", "Peas"), ("Vegetables",)), dict.fromkeys(("Apples", "Pears"), ("Fruit",))
    own = [("Vegetables", names.SUBTOTAL), ("Fruit", names.SUBTOTAL)]
    assert read(*vegetables, *fruit, ["Fruit", 500]) == ({**of_vegetables, **of_fruit}, own), read(*vegetables, *fruit, ["Fruit", 500])
    assert read(*vegetables, *fruit, ["Fruit", 500], ["Everything", 715]) == ({**of_vegetables, **of_fruit}, [*own, ("Everything", names.TOTAL)]), read(*vegetables, *fruit, ["Fruit", 500], ["Everything", 715])
    known = {"summed": {"Sheet1": {(4, 1): (2, 3)}}}
    assert read(*vegetables, *fruit, ["Everything", 715], **known) == ({**of_vegetables, **dict.fromkeys(("Apples", "Pears"), ())}, [own[0], ("Everything", names.TOTAL)]), read(*vegetables, *fruit, ["Everything", 715], **known)
    assert read(["Plums", 310], *fruit, ["Fruit", 810]) == (dict.fromkeys(("Plums", "Apples", "Pears"), ()), [("Fruit", names.TOTAL)]), read(["Plums", 310], *fruit, ["Fruit", 810])
    alike = read(*vegetables[:2], ["Sum", 215], *fruit, ["Sum", 500])
    assert alike == (dict.fromkeys(("Leeks", "Peas", "Apples", "Pears"), ()), [("Sum", names.SUBTOTAL)] * 2), alike
    # small sums, which say nothing by themselves: what each line's own formula reads is its block
    few, more = [["Leeks", 3], ["Peas", 4], ["Vegetables", 7]], [["Apples", 6], ["Pears", 2]]
    first, last, everything, none = {4: "=SUM(B2:B3)"}, {7: "=SUM(B5:B6)"}, ("Everything", names.TOTAL), dict.fromkeys(("Apples", "Pears"), ())
    by_formula = read(*few, *more, ["Fruit", 8], formulas={**first, **last})
    assert by_formula == ({**of_vegetables, **of_fruit}, own), by_formula
    assert read(*few, *more, ["Fruit", 8], formulas=last, **known) == by_formula, "one block known by its formula, the other by the loading's word"
    for whole in ("=B4+B7", "=SUM(B2:B3,B5:B6)"):
        closed = read(*few, *more, ["Fruit", 8], ["Everything", 15], formulas={**first, **last, 8: whole})
        assert closed == ({**of_vegetables, **of_fruit}, [*own, everything]), (whole, closed)
    for whole in ("=B4+B5+B6", "=SUM(B2:B3,B5:B6)"):
        closed = read(*few, *more, ["Everything", 15], formulas={**first, 7: whole})
        assert closed == ({**of_vegetables, **none}, [own[0], everything]), (whole, closed)
    assert read(*more, ["Fruit", 8], formulas={4: "=SUM(B2:B3)"}) == (none, [("Fruit", names.TOTAL)]), read(*more, ["Fruit", 8], formulas={4: "=SUM(B2:B3)"})


def test_of_two_blocks_that_add_up_the_same_a_total_is_of_the_one_on_its_sheets_side():
    """"Team A", 11 under Ann's 7 and Bob's 4 and over Cy's 5 and Dee's 6, was given to be asked of with the lines under it, Cy and
    Dee, for they come to 11 as well and were tried first (made-up lists, 2026-12-26). A line is the total of the lines on
    the side where most of the table's other such lines have theirs: "Team B" stands under its two, and "All" under
    everyone. Printed over their lines the same teams are read the other way about. The same of the totals the loading set
    apart. Contrastive: where no other line tells the side it is of the lines over it. Negative: a line whose sum stands on
    one side alone is of those lines, whatever the others say."""
    from engine.sheet.tied import tied_lines

    def adds(*lines, **told):
        (table,) = compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": [["Name", "Size"], *map(list, lines)]}]}), **{key: {"Sheet1": held} for key, held in told.items()}).tabs[0].tables
        return {tied.line.label: [line.label for line in tied.added] for tied in tied_lines(table)}
    ann, bob, cy, dee, team_a, team_b, everyone = ("Ann", 7.0), ("Bob", 4.0), ("Cy", 5.0), ("Dee", 6.0), ("Team A", 11.0), ("Team B", 11.0), ("All", 22.0)
    teams = {"Team A": ["Ann", "Bob"], "Team B": ["Cy", "Dee"]}
    under, over = (ann, bob, team_a, cy, dee, team_b, everyone), (everyone, team_a, ann, bob, team_b, cy, dee)
    assert adds(*under) == teams and adds(*over) == teams, (adds(*under), adds(*over))
    whole = {**teams, "All": ["Ann", "Bob", "Cy", "Dee"]}
    assert adds(*under, summed={(4, 1): (2, 3), (7, 1): (5, 6), (8, 1): (2, 6)}) == whole, adds(*under, summed={(4, 1): (2, 3), (7, 1): (5, 6), (8, 1): (2, 6)})
    assert adds(*over, summed={(3, 1): (4, 5), (6, 1): (7, 8), (2, 1): (4, 8)}) == whole, adds(*over, summed={(3, 1): (4, 5), (6, 1): (7, 8), (2, 1): (4, 8)})
    # contrastive: nothing else to tell the side by; negative: Staff adds up nothing over it, though the others stand under theirs
    assert adds(ann, bob, team_a, cy, dee) == {"Team A": ["Ann", "Bob"]}, adds(ann, bob, team_a, cy, dee)
    mixed = adds(ann, bob, team_a, cy, dee, team_b, ("Staff", 13.0), ("Ed", 5.0), ("Flo", 8.0))
    assert mixed == {**teams, "Staff": ["Ed", "Flo"]}, mixed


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


def test_a_lone_number_over_a_text_indented_under_it_is_a_band():
    """A survey's spending groups, each alone over the same sources (HiTab dev's cannabis table, the generated sweep,
    2026-12-25): "$1 to $50" and "$51 to $250" were bands and the first, "$0", a record, since it reads as an amount;
    "what percentage in each spending group" named its line by the heading over all the groups. The line under it begins
    with a text indented under it, so it is a band as its siblings are; with no indent read, by the texts that begin the
    lines under it (_a_number_over_texts). Negative: a lone number over a number set further right is a column's own
    figures, no level."""
    sources = [["the user", 32, 25], ["friends", 69, 58]]
    rows = [["source", "before", "after"], ["$0"], *sources, ["$1 to $50"], *sources, ["$51 to $250"], *sources]
    indented = [[at, 3] for at, row in enumerate(rows) if at and len(row) == 3]
    table = _tab_heads(rows, {1}, rowIndents=indented).tables[0]
    assert [(line.section, line.label) for line in table.lines] == [((group,), source) for group in ("$0", "$1 to $50", "$51 to $250") for source in ("the user", "friends")]
    assert [text for _row, text in table.bands] == ["$0", "$1 to $50", "$51 to $250"]
    assert [text for _row, text in _tab_heads(rows, {1}).tables[0].bands] == ["$0", "$1 to $50", "$51 to $250"], "with no indent read"
    figures = [["Rank", "Points", "Games"], [100], [9, 40, 3], [8, 35, 3], [7, 30, 3]]
    numbers = _tab_heads(figures, {1}, rowIndents=[[2, 4], [3, 4], [4, 4]]).tables[0]
    assert not numbers.bands and len(numbers.lines) == 4, "a number flush right over shorter ones is no heading"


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
    # "Total Purchases" is the sum of the two lines right over it whatever "Total Foreign" is of the countries
    def printed(table):
        return [line.label for line in table.tables[0].printed]
    assert printed(_tab(sheet([shown[0] + 120, shown[1] + 400], shown_all))) == ["Total Purchases"], "no cell withheld: 120 short is no tie"
    assert printed(_tab(sheet([round(shown[0] * 1.1), round(shown[1] * 1.1)]))) == ["Total Purchases"], "ten percent more than the shown figures is no total"
    assert printed(_tab(sheet([shown[0] - 120, shown[1] - 400]))) == ["Total Purchases"], "withheld cells hold what the total lacks, never less"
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


def test_the_first_of_a_tables_headings_is_no_header_line():
    """A table sets "both sexes", "men" and "women" each alone over the same years (HiTab train, 2026-12-25), and an
    international one "United States: | US", "Canada: | CA" over theirs. The first of them stands right under the header
    and was read as its last line: it named the label column, and the figures of both sexes stood under no heading
    beside the men's and the women's. A header's last line that stands over its lines as other lines of the table, with
    other words, stand over theirs is the first of the headings. A stub's own name on its line is still a header line:
    the lines under it are not indented under it, or no line like it stands over any."""
    years = [1976, 1989, 2014]

    def block(name, at):
        return [[name], *[[year, round(at + i * 1.3, 1), round(at / 9 + i, 1)] for i, year in enumerate(years)]]
    rows = [["", "employment rate", "unemployment rate"], ["", "percent", "percent"], *block("both sexes", 60.1), *block("men", 70.2), *block("women", 48.3)]
    table = _tab(rows, rowIndents=[[at, 3] for at, row in enumerate(rows) if row[0] in years]).tables[0]
    assert table.header_rows == (1, 2) and table.columns[1].name == "employment rate percent", (table.header_rows, [column.name for column in table.columns])
    assert [line.section for line in table.lines] == [(name,) for name in ("both sexes", "men", "women") for _ in years], [line.section for line in table.lines]

    def kept(rows, heads, **more):
        grid = Grid(tab_from_json({"name": "S", "rows": rows, **more}))
        return sorted(line_roles._first_of_the_headings({r: [] for r in heads}, grid, line_facts(grid)))
    # a label and its code over the years, as the other countries stand over theirs
    coded = [["Country", "FIPS code", "Unemployed", ""], ["", "", "Number", "Percent"], ["United States:", "US"], ["1980", "", 7637, 7.1], ["1990", "", 7047, 5.6],
             ["Canada:", "CA"], ["1980", "", 865, 7.5], ["1990", "", 1164, 8.1]]
    under = [[3, 2], [4, 2], [6, 2], [7, 2]]
    assert kept(coded, (1, 2, 3), rowIndents=under) == [1, 2]
    # near neighbour: the stub's name over a line of its own place, the regions after it over their states
    stub = [["", "2019", "2020"], ["Region"], ["United States", 100, 110], ["Northeast"], ["Maine", 20, 21], ["Vermont", 30, 35], ["South"], ["Texas", 25, 28], ["Florida", 25, 26]]
    assert kept(stub, (1, 2), rowIndents=[[4, 2], [5, 2], [7, 2], [8, 2]]) == [1, 2]
    # negative: the stub's name over lines indented under it, and no other line stands so over any
    assert kept([["", "2019", "2020"], ["Region"], ["Maine", 20, 21], ["Vermont", 30, 35], ["Texas", 25, 28]], (1, 2), rowIndents=[[2, 2], [3, 2], [4, 2]]) == [1, 2]


def test_dots_before_a_label_that_begins_with_a_digit_say_its_level():
    """The Statistical Abstract indents its labels with dots, two a level ("Age:" over "..Under 15 years", "..15 to 24
    years"). A label that begins with a digit kept its dots and no level: "Under 15 years" stood under "Male" and "15 to
    24 years" beside it; 114 of the 681 open tables that write dots have both kinds (2026-12-25). Two dots or more are no
    figure's; the one dot of ".5" is."""
    from engine.program.semantics import cell_text
    rows = [["Characteristic", "Persons"], ["Male", 90], ["..Under 15 years old", 20], ["..15 to 24 years old", 40], ["..25 years old and over", 30],
            ["Female", 80], ["..Under 15 years old", 10], ["..15 to 24 years old", 30], ["..25 years old and over", 40]]
    table = _tab(rows).tables[0]
    lines = sorted([*table.lines, *table.printed], key=lambda line: line.row)
    ages = ["Under 15 years old", "15 to 24 years old", "25 years old and over"]
    assert [cell_text(line.cells[0]) for line in lines] == ["Male", *ages, "Female", *ages], [cell_text(line.cells[0]) for line in lines]
    assert [line.section for line in lines if line.row not in (2, 6)] == [("Male",)] * 3 + [("Female",)] * 3, [line.section for line in lines]
    # near neighbour: a figure's own dot, and labels that begin with one dot, are read as they are written
    doses = _tab([["Dose", "Note", "Patients"], [".5", "low", 4], [".25", "lower", 6], [".75 to 1", "high", 5], [".1", "least", 7]]).tables[0]
    assert [line.cells[0].value for line in doses.lines] == [0.5, 0.25, ".75 to 1", 0.1] and all(line.section == () for line in doses.lines), [line.cells[0].value for line in doses.lines]


def test_two_dots_before_a_label_say_its_level_wherever_they_stand():
    """The Statistical Abstract's timber table (2026-12-25): "..Softwoods" and "..Hardwoods" under each source, four
    labels among the notes' twenty-two, kept their dots and stood under no source, and "Total | 14,990" was a line like
    them; so in 130 of the 674 published tables that write dots, where these are few. Two dots or four begin no name;
    three do."""
    from engine.program.semantics import cell_text

    def read(rows):
        table = _tab(rows).tables[0]
        return {line.row: (cell_text(line.cells[0]), line.section, line.role) for line in [*table.lines, *table.printed]}
    notes = [["Note: rounded."], ["Source: a survey of mills."], ["For more, see the report."], ["Released in May."], ["Units: thousand cords."]]
    wood = [["Source", "Total", "Sawlogs", "Pulpwood"], ["Growing stock", 13002, 6781, 4105], ["..Softwoods", 8897, 5030, 2741], ["..Hardwoods", 4105, 1751, 1364],
            ["Other sources", 1988, 397, 850], ["Imports", 730, 210, 95], ["Stumps", 415, 38, 61], ["Limbs", 377, 12, 40], ["Bark", 291, 7, 33], ["Dust", 118, 3, 9], ["Residue", 95, 2, 4]]
    lines = read(wood + notes)
    assert lines[3][:2] == ("Softwoods", ("Growing stock",)) and lines[4][:2] == ("Hardwoods", ("Growing stock",)) and lines[2][2] == "subtotal", lines
    assert lines[5][:2] == ("Other sources", ()) and lines[6][:2] == ("Imports", ()), lines
    # one such label is enough, and four dots stand a step further in
    retail = [["Kind of store", "Sales", "Online"], ["Furniture", 77569, 90], ["Food", 417433, 27], ["Fuel", 191887, 4], ["Clothing", 149433, 12], ["Other", 134113, 4031],
              ["..By mail or phone", 80366, 4010], ["....By phone", 20133, 0]]
    lines = read(retail)
    assert lines[7][:2] == ("By mail or phone", ("Other",)) and lines[8][:2] == ("By phone", ("Other", "By mail or phone")), lines
    # a rate lies among its parts', and amounts may overlap, where a line comes back to its place after them; a heading
    # has no figures to ask
    research = [["Industry", "2008", "2009"], ["Food", 0.4, 0.5], ["Chemicals", 5.2, 5.9], ["Computers", 10.3, 9.0], ["..Semiconductors", 8.3, 7.9], ["..Instruments", 15.2, 12.0],
                ["Machinery", 3.5, 3.9], ["Games:"], ["..College", 6.1, 6.6], ["Paper", 1.2, 1.4], ["Metals", 0.4, 0.5], ["Plastics", 1.9, 2.0]]
    lines = read(research)
    assert lines[5][:2] == ("Semiconductors", ("Computers",)) and lines[7][1] == () and lines[9][:2] == ("College", ("Games:",)), lines
    rivers = [["Waterway", "2008", "2009"], ["Great Lakes", 148, 167], ["Gulf", 103, 115], ["Mississippi River system", 528, 659], ["..Main stem", 384, 475], ["..Ohio River system", 204, 260], ["Columbia River", 42, 51],
              ["Snake River", 4, 5], ["Hudson", 17, 19], ["Delaware", 24, 26], ["Willamette", 6, 7], ["Sacramento", 9, 8]]
    lines = read(rivers)
    assert lines[5][:2] == ("Main stem", ("Mississippi River system",)) and lines[7][1] == (), lines
    # near neighbours: no part of the line over it is a total set in under the lines it adds, a line beside a first one
    # the printer left without dots, or the end of the list ("Puerto Rico" after the last of the states); the dots go
    corn = [["Item", "2008", "2009"], ["Acreage", 86, 80], ["Beginning stocks", 1304, 1624], ["Production", 13038, 12092], ["Imports", 15, 14], ["..Total supply", 14357, 13731], ["Exports", 2437, 1858],
            ["Ending stocks", 967, 1624], ["Yield", 160, 154], ["Price", 4, 3], ["Loans", 71, 64], ["Payments", 2, 2]]
    assert read(corn)[6][:2] == ("Total supply", ()), read(corn)
    incomes = [["Income", "Rate", "Theft"], ["Owned", 116, 81], ["Rented", 167, 120], ["Urban", 169, 117], ["Suburban", 121, 88], ["Rural", 114, 74], ["North", 98, 69], ["South", 130, 90],
               ["Under $7,500", 204, 128], ["..$7,500 to $14,999", 167, 109], ["..$15,000 or more", 143, 105]]
    lines = read(incomes)
    assert [lines[r][:2] for r in (10, 11)] == [("$7,500 to $14,999", ()), ("$15,000 or more", ())], lines
    states = [["State", "Permits", "Value", "Coastal", "Border"], ["Texas", 881, 9120, 12, 9], ["Utah", 104, 1310, 0, 0], ["Vermont", 21, 260, 0, 1], ["Virginia", 310, 4400, 7, 0], ["Washington", 333, 5100, 9, 2],
              ["Wisconsin", 164, 2010, 0, 0], ["Wyoming", 19, 230, 0, 0], ["..Guam", 6, 71, 0, 0], ["..Puerto Rico", 72, 640, 0, 0]]
    lines = read(states)
    assert [lines[r][:2] for r in (9, 10)] == [("Guam", ()), ("Puerto Rico", ())], lines
    # near neighbours: the three dots of a title, the ellipsis's one character, a path's two dots
    albums = [["Title", "Year", "Sales"], ["Kill 'Em All", 1983, 412], ["Load", 1996, 875], ["...And Justice for All", 1988, 650], ["\u2026Baby One More Time", 1999, 1300], ["Reload", 1997, 480]]
    lines = read(albums)
    assert [lines[r][0] for r in (4, 5)] == ["...And Justice for All", "\u2026Baby One More Time"] and all(line[1] == () for line in lines.values()), lines
    lines = read([["File", "Lines", "Size"], ["notes.txt", 41, 1830], ["../reports/may.csv", 212, 9400], ["../reports/june.csv", 230, 9900], ["..\\old.csv", 12, 310]])
    assert [lines[r][0] for r in (3, 4, 5)] == ["../reports/may.csv", "../reports/june.csv", "..\\old.csv"] and all(line[1] == () for line in lines.values()), lines
    # negative: one dot begins a name
    lines = read([["Tool", "Teams", "Tickets"], ["Java", 14, 310], [".NET", 9, 122], [".htaccess", 2, 17], ["Python", 21, 455]])
    assert [lines[r][:2] for r in (3, 4)] == [(".NET", ()), (".htaccess", ())], lines


def test_a_heading_ends_where_the_lines_come_back_to_its_indent():
    """The Statistical Abstract's vehicles in crashes (2026-12-25): "Light trucks:" over its four kinds, then "Large
    truck" and "Bus" at the heading's own indent, kinds of vehicle beside it. Every line down to the next heading was
    read under it, in 166 of 2,658 open tables: "how many kinds of light truck" counted buses. A heading the line under
    it is indented under ends where a line comes back to its place."""
    rows = [["Vehicle", "Crashes", "Deaths"], ["Passenger cars", 5200, 18], ["Light trucks:"], ["Pickup", 1380, 8], ["Van", 620, 2], ["Large truck", 290, 3], ["Bus", 57, 1],
            ["Motorcycles:"], ["Touring", 33, 4], ["Sport", 21, 5]]
    indents = [[3, 2], [4, 2], [8, 2], [9, 2]]

    def sections(rows, indents, **more):
        table = _tab_heads(rows, {1}, rowIndents=indents, **more).tables[0]
        return {(line.row, line.label): line.section for line in [*table.lines, *table.printed]}
    read = sections(rows, indents)
    assert read[(4, "Pickup")] == read[(5, "Van")] == ("Light trucks:",) and read[(6, "Large truck")] == read[(7, "Bus")] == (), read
    assert read[(9, "Touring")] == ("Motorcycles:",), read
    # near neighbour: a label found so under several headings belongs to each, with the lines before it
    court = [["Offence", "Cases", "Days"], ["Violent"], ["Homicide", 5, 40], ["Assault", 60, 21], ["Total", 72, 30], ["Property"], ["Theft", 90, 11], ["Fraud", 30, 13], ["Total", 131, 12]]
    read = sections(court, [[2, 2], [3, 2], [6, 2], [7, 2]])
    assert read[(5, "Total")] == ("Violent",) and read[(9, "Total")] == ("Property",), read
    # a printed total over its own lines closes no heading whose name it says: it is the first line under it
    oecd = [["Region", "2015", "2020"], ["OECD"], ["OECD Americas", 121, 124], ["United States", 97, 100], ["Mexico", 24, 24], ["OECD Europe", 79, 80], ["Other"], ["Africa", 22, 24], ["Asia", 47, 49]]
    read = sections(oecd, [[2, 2], [3, 4], [4, 4], [5, 2], [7, 2], [8, 2]])
    assert read[(4, "United States")] == ("OECD", "OECD Americas") and read[(6, "OECD Europe")] == ("OECD",), read
    # nor does a line come back to its place before the total that says its name, set far right of both
    costs = [["Expense", "Q1", "Q2", "Q3", "Q4"], ["Staff costs"], ["Wages", 110, 125, 131, 140], ["Training", 22, 25, 27, 29], ["Hiring", 0, 0, 0, 0], ["Notices", 7, 9, 12, 8],
             ["Total staff costs", 139, 159, 170, 177], ["Rent", 31, 32, 35, 36], ["Power", 8, 7, 6, 9]]
    read = sections(costs, [[2, 4], [3, 4], [5, 4], [6, 9]])
    assert all(read[key][:1] == ("Staff costs",) for key in read if key[0] <= 7) and read[(8, "Rent")] == (), read
    # a total of lines beside the heading is none of its block
    airmen = [["Licence", "2023", "2024"], ["Airplane"], ["Private", 174155, 172012], ["Commercial", 118314, 109727], ["Rotorcraft", 13630, 13429], ["Mechanic", 3484, 3378], ["Repairer", 413, 400],
              ["Dispatcher", 274, 265], ["Ground staff", 4171, 4043], ["Cabin crew", 3206, 2464]]
    read = sections(airmen, [[2, 2], [3, 2]])
    assert read[(4, "Commercial")] == ("Airplane",) and read[(5, "Rotorcraft")] == read[(9, "Ground staff")] == () and read[(7, "Repairer")] == ("Ground staff",), read
    # negative: with no indent under it a heading says nothing of its end, and stands over every line to the next one
    read = sections(rows, [], rowStyles=[[2, 1, 1, 0, 0], [7, 1, 1, 0, 0]])
    assert read[(4, "Pickup")] == read[(7, "Bus")] == ("Light trucks:",), read


def test_a_heading_closes_the_headings_set_further_in_right_above_it():
    """A sheet of credit terms (18 of 1,500 office workbooks, 2026-12-25): "Counterparty" and "Guarantor", left blank,
    under "Eligible parties", then "Collateral threshold" level with that one, over its own lines. The heading read each
    heading right above it as one it stands under, whatever the indent: "Rated A" stood under all four."""
    rows = [["Term", "Party A", "Party B"], ["Eligible parties"], ["Counterparty"], ["Guarantor"], ["Collateral threshold"], ["Rated A", 50, 40], ["Rated B", 10, 5]]

    def sections(rows, indents):
        table = _tab_heads(rows, {1}, rowIndents=indents, rowStyles=[[r, 1, 1, 0, 0] for r, row in enumerate(rows) if r and len(row) == 1]).tables[0]
        return {line.label: line.section for line in [*table.lines, *table.printed]}
    read = sections(rows, [[2, 2], [3, 2], [5, 2], [6, 2]])
    assert read["Rated A"] == read["Rated B"] == ("Collateral threshold",), read
    # near neighbour: a heading right under another of its level, or indented under it, stands under it still
    read = sections([["Term", "Party A", "Party B"], ["Eligible parties"], ["Collateral threshold"], ["By rating"], ["Rated A", 50, 40], ["Rated B", 10, 5]], [[3, 2], [4, 4], [5, 4]])
    assert read["Rated A"] == ("Eligible parties", "Collateral threshold", "By rating"), read
    # negative: with no indent at all, the headings right above a line are all over it
    read = sections(rows, [])
    assert read["Rated B"] == ("Eligible parties", "Counterparty", "Guarantor", "Collateral threshold"), read


def test_a_block_under_the_tables_own_header_again_stands_under_no_other_blocks_words():
    """A tractor's tests by engine speed (sb_56953, 2026-12-25): the header is printed over each block, "Engine HS" in it,
    then "Engine LS", then "Engine HS" again. The last block stood under "Engine LS" and was averaged with its lines; so
    did every week of a calendar after the one whose weekdays stand beside a cell of another list."""
    def sections(*blocks, **more):
        rows, heads = [], set()
        for header, lines in blocks:
            heads |= {len(rows) + at for at in range(1, len(header) + 1)}
            rows += [*header, *lines]
        return {line.cells[0].value: line.section for table in _tab_heads(rows, heads, **more).tables for line in table.lines}
    first, second, third = [["a1", 700, 468.1], ["a2", 800, 409.6]], [["b1", 1200, 482.3], ["b2", 1300, 445.2]], [["c1", 1300, 464.9], ["c2", 1400, 431.7]]
    high, low, middle = ([["Test", f"Engine {speed}", "Torque"]] for speed in ("HS", "LS", "MS"))
    got = sections((high, first), (low, second), (high, third))
    assert got == {"a1": (), "a2": (), "b1": ("Engine LS",), "b2": ("Engine LS",), "c1": (), "c2": ()}, got
    # the same with the words on a line of their own, printed again as over the first block
    names = ["Test", "Speed", "Torque"]
    high_over, low_over = ([[f"Engine {speed}"], names] for speed in ("HS", "LS"))
    got = sections((high_over, first), (low_over, second), (high_over, third))
    assert got["b2"] == ("Engine LS",) and got["a1"] == got["c1"] == got["c2"] == ("Engine HS",), got
    # near neighbours: a header printed again as it was, at the top of a page, ends no heading, and the names alone printed
    # again under a block's title do not end that title
    got = sections((high, [["Diesel engines"], *first]), (high, third), rowIndents=[[2, 2], [3, 2], [5, 2], [6, 2]])
    assert got["a1"] == got["c2"] == ("Diesel engines",), got
    got = sections((high_over, first), (low_over, second), ([names], third))
    assert got["a1"] == ("Engine HS",) and got["b1"] == got["c1"] == got["c2"] == ("Engine LS",), got
    # negative: a block whose header says other words again stands under those
    got = sections((high, first), (low, second), (middle, third))
    assert got["b2"] == ("Engine LS",) and got["c1"] == ("Engine MS",), got


def test_where_the_first_line_and_the_last_add_the_others_up_the_last_is_the_total():
    """A trading desk's daily result (10 of 1,500 office workbooks, 2026-12-25): one line of figures, lines of zeros
    under it, and their total. Each end adds up the others, and the first was read as the total: "Hedges" was left out
    of the lines and "Result" counted with them."""
    rows = [["Book", "Gas", "Power"], ["Trading:"], ["Hedges", 10, 12], ["Transport", 0, 0], ["Storage", 0, 0], ["Reserve", 0, 0], ["Fees", 0, 0], ["Result", 10, 12], ["Leasing:"], ["Rent", 4, 3], ["Repairs", 2, 7]]
    indents = [[r, 2] for r in (2, 3, 4, 5, 6, 7, 9, 10)]

    def printed(rows):
        table = _tab_heads(rows, {1}, rowIndents=indents).tables[0]
        return [line.label for line in table.printed], len(table.lines)
    assert printed(rows) == (["Result"], 7), printed(rows)
    # near neighbour: a total printed first, over lines that add up to it alone, is the first
    first = [rows[0], rows[1], ["Result", 13, 14], ["Transport", 1, 2], ["Storage", 5, 4], ["Reserve", 4, 7], ["Fees", 2, 0], ["Hedges", 1, 1], *rows[8:]]
    assert printed(first) == (["Result"], 7), printed(first)
    # negative: lines that add up to neither end have no total
    none = [rows[0], rows[1], ["Hedges", 100, 120], ["Transport", 10, 0], ["Storage", 0, 30], ["Reserve", 0, 0], ["Fees", 20, 0], ["Result", 45, 210], *rows[8:]]
    assert printed(none) == ([], 8), printed(none)


def test_labels_stepped_over_the_leading_columns_are_one_column():
    """Illinois' tax collections by month (gv_il_dor, 2026-12-25; 48 layouts of 1,500 office workbooks): a heading in
    column A, its lines' labels in column B, the lines under one of those in column C. Three label columns, each blank
    on the others' lines, and a line back in column B stood under the heading of column B whose lines are in column C.
    A label's column is its indent: one column of labels, each line under the ones it is set in from."""
    rows = [["Collections", "", "", "July", "August"], ["By tax:"], ["", "Sales", "", 2209, 2101], ["", "Fuel", "", 254, 261], ["Deposits:"], ["", "Treasury", "", 60, 48], ["", "Comptroller:"],
            ["", "", "Current month", "614", "588"], ["", "", "Prior month", 530, 614], ["", "Transit", "", 17, 11], ["Receipts", "", "", 2463, 2310], ["Refunds", "", "", 41, 60]]
    model = _tab_heads(rows, {1})
    table = model.tables[0]
    read = {line.cells[0].raw: line.section for line in [*table.lines, *table.printed]}
    assert [column.name for column in table.columns] == ["Collections", "July", "August"], [column.name for column in table.columns]
    assert read == {"Sales": ("By tax:",), "Fuel": ("By tax:",), "Treasury": ("Deposits:",), "Current month": ("Deposits:", "Comptroller:"), "Prior month": ("Deposits:", "Comptroller:"),
                    "Transit": ("Deposits:",), "Receipts": (), "Refunds": ()}, read
    stands = {line.cells[0].raw: (line.cells[0].row, line.cells[0].col) for line in table.lines}
    assert stands["Sales"] == (3, 2) and stands["Prior month"] == (9, 3) and stands["Refunds"] == (12, 1), stands      # each label where the sheet has it
    # a line of figures is over the lines set in from it as a heading is, its name merged over the label columns
    rows = [["Item", "", "2023", "2024", "2025"], ["", "", "est.", "est.", "plan"], ["Sales taxes", "", 150, 163, 170], ["", "Retail", 100, 109, 113], ["", "Use", 50, 54, 57],
            ["Property taxes", "", 80, 84, 90], ["", "State", 47, 50, 52], ["", "Local", 33, 34, 38]]
    table = _tab_heads(rows, {1, 2}, merges=[{"s": {"r": 0, "c": 0}, "e": {"r": 1, "c": 1}}]).tables[0]
    read = {line.cells[0].raw: line.section for line in [*table.lines, *table.printed]}
    assert [column.name for column in table.columns] == ["Item", "2023 est.", "2024 est.", "2025 plan"], [column.name for column in table.columns]
    assert read["Use"] == ("Sales taxes",) and read["Local"] == ("Property taxes",) and read["Property taxes"] == () and [line.row for line in table.printed] == [3, 6], read
    # near neighbours: totals set right of the lines over them are no lines of the last of those; two columns the header
    # names, or a column written beside the other's labels, stay two
    rows = [["", "", "Q1", "Q2"], ["Full time", "", 61, 64], ["Part time", "", 12, 11], ["", "On the books", 70, 77], ["Contractors", "", 8, 9], ["", "All workers", 79, 84], ["Vacancies", "", 3, 2]]
    table = _tab_heads(rows, {1}).tables[0]
    assert [column.kind for column in table.columns] == [V_TEXT, V_NUMBER, V_NUMBER] and all(line.section == () for line in table.lines), [(line.label, line.section) for line in table.lines]
    rows = [["Region", "State", "Sales"], ["East", "", 100], ["", "New York", 61], ["", "Maine", 37], ["West", "", 200], ["", "Texas", 120], ["", "Ohio", 83]]
    assert [column.name for column in _tab_heads(rows, {1}).tables[0].columns] == ["Region", "State", "Sales"]
    rows = [["", "", "Sales"], ["East", "New York", 61], ["", "Maine", 37], ["West", "Texas", 120], ["", "Ohio", 83], ["North", "", 14], ["South", "", 15]]
    assert [column.kind for column in _tab_heads(rows, {1}).tables[0].columns] == [V_TEXT, V_TEXT, V_NUMBER]
    # where the first column holds headings alone the labels stand in one column as they are, and the headings are no lines
    rows = [["", "", "Jan", "Feb"], ["Canada"], ["", "Gas", 139, 120], ["", "Power", 31, 45], ["Mexico"], ["", "Oil", 12, 15]]
    table = _tab_heads(rows, {1}).tables[0]
    assert [(line.row, line.section) for line in table.lines] == [(3, ("Canada",)), (4, ("Canada",)), (6, ("Mexico",))] and next(column for column in table.columns if column.role != "spacer").letter == "B", table.lines
    # negative: a first column the header names is a column, its name filled down
    rows = [["Region", "", "Jan", "Feb"], ["Canada"], ["", "Gas", 139, 120], ["", "Power", 31, 45], ["Mexico"], ["", "Oil", 12, 15]]
    table = _tab_heads(rows, {1}).tables[0]
    assert [line.cells[0].raw for line in table.lines] == ["Canada"] * 3 + ["Mexico"] * 2 and table.columns[0].name == "Region", table.lines


def test_a_header_printed_again_is_a_header_wherever_one_of_them_is():
    """A sheet prints its header over each of its blocks, and the line model read only the last as one (2026-12-25): the
    others were records, and the blocks under them had columns called "A", "B", "C". The words are the header's own, in
    its columns, so each is a header, and the lone label over it names its block, in a table of words alone too."""
    names = ["Event", "Unit", "Expected impact", "Action", "Status"]
    events = [["Rate cases"], names, ["Tariff filing", "Pipelines", "Higher rates in the north", "Comment", "Open"], ["Hearing", "Retail", "Delay to summer", "Attend", "Set"], [],
              ["Rule makings"], names, ["Storage rule", "Pipelines", "More reporting", "Comment", "Open"], ["Metering", "Retail", "New meters by spring", "None", "Closed"], [],
              ["Court cases"], names, ["Appeal", "Trading", "Refund possible", "Brief", "Filed"]]
    model = _tab(events)
    assert [line.row for line in model.lines if line.role == HEADER] == [2, 7, 12] and len(model.tables) == 1, [(line.row, line.role) for line in model.lines]
    table = model.tables[0]
    assert [column.name for column in table.columns] == names
    assert [(line.row, line.section) for line in table.lines] == [(3, ("Rate cases",)), (4, ("Rate cases",)), (8, ("Rule makings",)), (9, ("Rule makings",)), (13, ("Court cases",))]
    # one word of it may differ, and a block may hold no line
    names = ["Line No", "Account", "Kind", "Reference", "Other"]
    ledger = [names, [2, "BTY1", "Inv", 9814], [], [], names, [], [], ["Line No", "Subaccount", "Kind", "Reference", "Other"], [1, "ATY1", "CR", 9814], [], [], names]
    assert {r: role for r, role in _roles(_tab(ledger)).items() if role != "blank"} == {1: HEADER, 2: "record", 5: HEADER, 8: HEADER, 9: "record", 12: HEADER}
    # near neighbour: a line the model calls a header says words many records say in those columns, so they are values
    homes = [["Alder House", "Jersey", "City", "NJ", 129, "Oil"], ["Birch House", "Jersey", "City", "NJ", 131, "Oil"], ["Cedar House", "Jersey", "City", "NJ", 88, "Gas"], ["Dogwood House", "Jersey", "Heights", "NJ", 45, "Oil"]]

    def again(rows, heads):
        found, grid = {r: ["line_model"] for r in heads}, Grid(tab_from_json({"name": "S", "rows": rows}))
        line_roles._printed_again(found, grid, line_facts(grid), {})
        return sorted(found)
    assert again(homes, [2]) == [2] and again(events, [12]) == [2, 7, 12]
    # nor do two records alike in all but their name begin a block, whether apart or one right under the other
    apart = [["Alder House", "Jersey", "City", "NJ", 129, "Oil"], ["Birch House", "Troy", "Hills", "NY", 131, "Gas"], ["Cedar House", "Lodi", "Park", "PA", 88, "Coal"], ["Dogwood House", "Jersey", "City", "NJ", 45, "Oil"]]
    assert again(apart, [1]) == [1] and again([apart[0], apart[3], apart[1]], [1]) == [1]
    # negative: two words in common are two tables that both hold a name and a date; the same mark three times is one word
    lists = [["Name", "Date", "Price"], ["Alder", 44392, 12], [], ["Name", "Date", "Height"], ["Birch", 44393, 31]]
    marks = [["Alder", "NA", "NA", "NA"], ["Birch", "NA", "NA", "NA"], ["Cedar", 4, 5, 6]]
    assert again(lists, [1]) == [1] and again(marks, [1]) == [1]


def test_a_total_set_in_alone_says_nothing_of_its_headings_end():
    """The border patrol's apprehensions (2026-12-25): "Border", then "..Total" set in over "Southwest", "Coastal" and
    "Northern" at the heading's own place: the printer sets a total in, and the three are the borders."""
    rows = [["Characteristic", "2009", "2010"], ["Border"], ["Total", 556041, 463382], ["Southwest", 540865, 447731], ["Coastal", 8370, 8220], ["Northern", 6806, 7431],
            ["Gender"], ["Total", 556041, 463382], ["Male", 463040, 387190], ["Female", 93001, 76192]]

    def sections(rows, indents):
        table = _tab_heads(rows, {1}, rowIndents=indents).tables[0]
        return {(line.row, line.label): line.section[:1] for line in [*table.lines, *table.printed]}
    read = sections(rows, [[2, 2], [7, 2]])
    assert all(read[key] == ("Border",) for key in [(4, "Southwest"), (5, "Coastal"), (6, "Northern")]) and read[(9, "Male")] == ("Gender",), read
    # near neighbour: a line set in beside the total says it, and the lines come back to the heading's place are beside it
    trucks = [["Vehicle", "Crashes", "Deaths"], ["Light trucks:"], ["Total", 2000, 104], ["Pickup", 1380, 81], ["Van", 620, 23], ["Large truck", 290, 13], ["Bus", 57, 1], ["Motorcycles:"], ["Touring", 33, 4], ["Sport", 21, 5]]
    read = sections(trucks, [[2, 2], [3, 2], [4, 2], [8, 2], [9, 2]])
    assert read[(5, "Van")] == ("Light trucks:",) and read[(6, "Large truck")] == read[(7, "Bus")] == (), read
    # negative: no line is set in at all
    read = sections(rows, [])
    assert read[(4, "Southwest")] == ("Border",), read


def test_a_line_stands_under_all_that_the_line_over_it_stands_under():
    """The Census Bureau's construction spending (the generated sweep, 2026-12-25): "Total private" adds "Residential"
    and "Nonresidential", set level with it, and the kinds of nonresidential building are indented under theirs.
    "Office" stood under "Nonresidential" alone, the private one and the public one alike, so "private office
    construction" found the two. A line stands under what the line over it stands under, by its indent or by the total
    that adds it."""
    rows = [["Type", "Jun", "Jul", "Aug", "Sep"], ["Total private", 1610, 1655, 1700, 1810], ["Residential", 850, 875, 900, 950], ["Nonresidential", 760, 780, 800, 860],
            ["Office", 280, 290, 300, 330], ["Hotel", 190, 200, 200, 210], ["Factory", 270, 271, 280, 300],
            ["Total public", 470, 486, 500, 529], ["Residential", 9, 11, 10, 11], ["Nonresidential", 461, 475, 490, 518], ["Office", 81, 85, 90, 97], ["School", 240, 245, 250, 261], ["Road", 120, 125, 130, 140]]
    indents = [[r, 2] for r in (4, 5, 6, 10, 11, 12)]

    def sections(rows, indents):
        table = _tab_heads(rows, {1}, rowIndents=indents).tables[0]
        return {(line.row, line.label): line.section for line in [*table.lines, *table.printed]}
    read = sections(rows, indents)
    assert read[(4, "Nonresidential")] == ("Total private",) and read[(5, "Office")] == ("Total private", "Nonresidential"), read
    assert read[(10, "Nonresidential")] == ("Total public",) and read[(11, "Office")] == ("Total public", "Nonresidential"), read
    # a total set right of the lines it adds is no part of the last of them, and a line with no label is over none
    foot = [["Expense", "Q1", "Q2", "Q3", "Q4"], ["Rent", 31, 32, 35, 36], ["Wages", 110, 125, 131, 140], ["Benefits", 22, 25, 27, 29], ["Supplies", 7, 9, 12, 8], ["Total costs", 170, 191, 205, 213]]
    read = sections(foot, [[3, 2], [5, 6]])
    assert read[(4, "Benefits")] == ("Wages",) and read[(6, "Total costs")] == (), read
    places = [["Place", "2019", "2020"], ["Residents", 910, 925], ["Visitors", 60, 71], ["", 5, 6], ["Canada", 21, 29], ["Mexico", 30, 31]]
    read = sections(places, [[4, 2], [5, 2]])
    assert read[(5, "Canada")] == read[(6, "Mexico")] == ("Visitors",), read
    # near neighbour: one total adds "United States" and the islands typed a step right of it, so none is part of the other
    trade = [["Partner", "Exports", "Imports"], ["North America", 640, 757], ["Canada", 280, 315], ["United States", 330, 410], ["Aruba", 10, 11], ["Bahamas", 20, 21]]
    read = sections(trade, [[2, 2], [3, 2], [4, 4], [5, 4]])
    assert set(read.values()) == {(), ("North America",)}, read
    # nor of a line that total adds within a subtotal: the blunt instrument is counted beside the firearms, not among them
    weapons = [["Weapon", "2001", "2002", "2003"], ["Killed on duty", 142, 156, 152], ["Firearms", 61, 71, 65], ["Handgun", 46, 48, 44], ["Rifle", 11, 17, 15], ["Type not reported", 4, 6, 6],
               ["Blunt instrument", 9, 13, 11], ["Vehicle", 72, 72, 76], ["Killed by accident", 76, 75, 81]]
    read = sections(weapons, [[2, 2], [3, 4], [4, 4], [6, 2], [7, 2]])
    assert read[(7, "Blunt instrument")] == read[(8, "Vehicle")] == ("Killed on duty",) and read[(6, "Type not reported")] == ("Killed on duty", "Firearms"), read
    # but a line that may be some of the subtotal's last line, printed under it with no figure of the sum, is of that line
    born = [["Region", "2008", "2009"], ["Latin America", 20150, 20455], ["Caribbean", 3411, 3465], ["Central America", 14195, 14393], ["Mexico", 11410, 11478], ["Belize", 47, 51], ["Other", 2738, 2864],
            ["El Salvador", 1078, 1149], ["South America", 2544, 2597], ["Asia", 10352, 10652]]
    read = sections(born, [[2, 2], [3, 2], [4, 4], [5, 4], [6, 4], [7, 6], [8, 2]])
    assert read[(8, "El Salvador")] == ("Latin America", "Central America", "Other") and read[(9, "South America")] == ("Latin America",), read
    # negative: lines no total adds stand under the line they are indented under, and under nothing else
    loose = [["Item", "Rate", "Change"], ["Food", 3.1, 0.2], ["Bread", 2.0, 0.4], ["Milk", 4.5, 0.1], ["Rent", 5.2, 0.3], ["Flat", 5.9, 0.6]]
    read = sections(loose, [[2, 2], [3, 2], [5, 2]])
    assert read[(3, "Bread")] == ("Food",) and read[(6, "Flat")] == ("Rent",) and read[(5, "Rent")] == (), read


def test_a_label_printed_on_two_lines_is_one_label():
    """The Census Bureau's retail sales (the generated sweep, 2026-12-25) print a long label on two lines, the figures on
    the second: "444 | Building material & garden eq. &" over "supplies dealers | 45914". The first was a heading over
    every kind of business to the next one, the second a line of half a name with no code, and four of the thirteen
    kinds of business were lost. The two are one line, which holds the code; the code keeps its own address."""
    rows = [["NAICS", "Kind of business", "Oct", "Sep"], [441, "Motor vehicle & parts dealers", 136152, 137375], [443, "Electronics stores", 7537, 7519],
            [444, "Building material & garden eq. &"], ["", "supplies dealers", 45914, 43898], [445, "Food & beverage stores", 86408, 83208],
            [448, "Clothing & clothing accessories"], ["", "stores", 25724, 23723], [452, "General merchandise stores", 83489, 77139], [454, "Nonstore retailers", 134622, 126105],
            [722, "Food services & drinking places", 103511, 95236]]
    table = _tab(rows, rowIndents=[[4, 2], [7, 2]]).tables[0]
    lines = {line.row: line for line in table.lines}
    assert not table.bands and sorted(lines) == [2, 3, 5, 6, 8, 9, 10, 11] and all(line.section == () for line in table.lines), (table.bands, sorted(lines))
    assert lines[5].cells[1].value == "Building material & garden eq. & supplies dealers" and lines[5].cells[0].value == 444, lines[5].cells
    assert lines[5].cells[0].address == "A4" and lines[5].cells[2].address == "C5", [cell.address for cell in lines[5].cells.values()]
    assert lines[8].cells[1].value == "Clothing & clothing accessories stores", lines[8].cells

    def labels(*body):
        rows = [["Occupation", "Men", "Women"], ["Management", 41, 52], ["Sales", 19, 19], ["Law", 4, 5], *body, ["Armed forces", 8, 2], ["Farming", 3, 1], ["Teaching", 5, 9]]
        return [str(next(iter(cells.values())).value) for _, cells in sorted(Grid(tab_from_json({"name": "S", "rows": rows})).rows.items())][4:-3]
    # a comma, an open bracket, a hyphen, or a bracket the second line begins with; three lines are one label too
    assert labels(["Professional, administrative,"], ["Technical", 7, 9]) == ["Professional, administrative, Technical"]
    assert labels(["Repair (except cars and"], ["Trucks)", 7, 9]) == ["Repair (except cars and Trucks)"]
    assert labels(["Production and material-"], ["moving", 7, 9]) == ["Production and material-moving"]
    assert labels(["Machinery repair"], ["(except cars)", 7, 9]) == ["Machinery repair (except cars)"]
    assert labels(["..Natural resources,"], ["construction, and"], ["maintenance", 7, 9]) == ["Natural resources, construction, and maintenance"]
    # near neighbours: a heading over its lines, over a name written small, over a line with no figures, over the marked
    # items of a list; a heading of one word, a form's field, and a grade that ends in a minus
    assert labels(["Of these"], ["nurses", 7, 9], ["cooks", 4, 2]) == ["Of these", "nurses", "cooks"]
    assert labels(["Repair and"], ["cleaning", 7, 9]) == ["Repair and cleaning"] and labels(["Drywall"], ["sheetrock", 7, 9]) == ["Drywall", "sheetrock"]
    assert labels(["Three years to build"], ["est cost:", 7, 9]) == ["Three years to build", "est cost:"]
    assert labels(["Payment"], ["(1) Lump sum or", 7, 9], ["(2) Annuity", 4, 2]) == ["Payment", "(1) Lump sum or", "(2) Annuity"]
    assert labels(["B+ and BB-"], ["Below B-", 7, 9]) == ["B+ and BB-", "Below B-"]
    assert labels(["Phones"], ["iPhone repair", 7, 9]) == ["Phones", "iPhone repair"]
    assert labels(["Percent without work for--"], ["Fewer than 5 weeks", 7, 9]) == ["Percent without work for--", "Fewer than 5 weeks"]
    assert labels(["Service, all"], ["of them"], ["Cleaning", 7, 9]) == ["Service, all", "of them", "Cleaning"]
    # negative: where the labels are written small, a small letter says nothing
    small = [["fruit", "2019", "2020"], ["citrus"], ["oranges", 5, 6], ["berries"], ["currants", 7, 8], ["melons", 3, 4], ["dates", 1, 2]]
    assert len(Grid(tab_from_json({"name": "S", "rows": small})).rows) == 7


def test_a_bracket_a_name_goes_on_after_begins_a_label_of_its_own():
    """A cash flow's "(Increase) decrease in receivables | -90" under "Changes in working capital" alone on its line was the
    rest of that heading, as any label that begins with a bracket was (a made-up statement, 2026-12-25). A bracket the
    name goes on after ("(Increase) decrease ...", "(old) Mill Lane") begins a line of its own. Contrastive: a label that is
    nothing but a bracket ("(excluding food)"), one that closes the bracket left open over it, and a word in small letters
    where the labels begin with capitals still go on in the line above. Negative: a script without capitals writes no
    word small, so its label joins none, in a column of its own script or among labels that begin with capitals."""
    def labels(*body, head=("Occupation", "Men", "Women"), others=("Management", "Sales", "Law", "Armed forces", "Farming", "Teaching")):
        beside = [[name, 40 + at, 9 * at + 2] for at, name in enumerate(others)]
        rows = [list(head), *beside[:3], *body, *beside[3:]]
        return [str(next(iter(cells.values())).value) for _, cells in sorted(Grid(tab_from_json({"name": "S", "rows": rows})).rows.items())][4:-3]
    for over, under in (("Changes in working capital", "(Increase) decrease in receivables"), ("Lanes", "(old) Mill Lane"), ("東京 本社", "大阪 支店"), ("All of Asia", "大阪 支店"), ("Offices of the region", "بيروت")):
        assert labels([over], [under, 7, 9]) == [over, under], labels([over], [under, 7, 9])
    for over, under in (("All goods", "(excluding food)"), ("All goods (clothes and", "Shoes)"), ("Wholesale and retail", "trade")):
        assert labels([over], [under, 7, 9]) == [f"{over} {under}"], labels([over], [under, 7, 9])
    for head, others, over, under in ((("職業", "男", "女"), ("管理 職", "営業 職", "法務 職", "警備 員", "農業 従事者", "教育 職"), "東京 本社", "大阪 支店"),
                                      (("المدينة", "رجال", "نساء"), ("مدينة جديدة", "مدينة كبيرة", "مدينة صغيرة", "مدينة قديمة", "مدينة سوداء", "مدينة بيضاء"), "كل البلاد", "بيروت")):
        assert labels([over], [under, 7, 9], head=head, others=others) == [over, under], labels([over], [under, 7, 9], head=head, others=others)
    table = _tab([["Cash flow", "2023", "2022"], ["Net income", 500, 410], ["Changes in working capital"], ["(Increase) decrease in receivables", -90, 40], ["Increase (decrease) in payables", 35, -20],
                  ["Depreciation", 120, 110], ["Interest paid", 14, 9]]).tables[0]
    named = {line.label: line.cells[1].value for line in table.lines if 1 in line.cells}
    assert named == {"Net income": 500, "(Increase) decrease in receivables": -90, "Increase (decrease) in payables": 35, "Depreciation": 120, "Interest paid": 14}, named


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
    "Group 2" ties the counts of every line above it; read as knots, its own weight among them, it adds only the five
    lines over it, which stand under it, and the block of counts is no block any line is summed in. Kept unread, every
    line above "Group 2" stood under it. Negative: a column of plain numbers is retyped by nothing."""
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
    assert read == [(r, SUBTOTAL if r == 17 else names.RECORD, *((("Group 2",), 1) if 12 <= r <= 16 else ((), 0))) for r in range(2, 24)], read
    assert [table.printed[0].cells[position].value for position in (0, 1, 2)] == ["Group 2", 23984.0, 14.0], "the total's own weight is a figure too"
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


def test_a_label_alone_over_figures_heads_them_where_the_loading_says_so():
    """"What did the investing activities come to?" of a cash flow uploaded as plain text had no figure to give:
    "Operating activities" and "Investing activities", each alone on its line over its figures, were two lines of the list
    with nothing beside their names, for no style, gap or total sets them apart there (a made-up statement, 2026-12-25).
    Such labels are found, for the loading to ask of, and in the tab compiled again with the lines it reads as headings what
    follows each stands under it: the investing lines add up to -270, and "Marketing", "Office" and "Travel", 飲み物 and
    お菓子 and a heading over a heading head theirs. Contrastive: a line not read as one stays a line of the list, "Mia
    Roe" without a score and "prices include VAT" among prices. Negative: a label that a style, a gap or a total sets apart
    already, one over a line without figures, the last one and a sheet without any leave nothing to ask, and a tab no
    heading is read of is not compiled again."""
    from engine.tables import table_grid
    cash = table_grid("Cash", "Cash flow,2023\nOperating activities,\nNet income,500\nDepreciation,120\nChange in receivables,-90\nInvesting activities,\nPurchase of equipment,-400\nSale of land,130")["rows"]
    costs = [["Item", "Cost"], ["Marketing"], ["Posters", 120], ["Radio", 340], ["Flyers", 75], ["Office"], ["Paper", 60], ["Pens", 25], ["Travel"], ["Trains", 410], ["Hotels", 520]]
    shop = [["品名", "値段"], ["飲み物"], ["お茶", 150], ["コーヒー", 380], ["ジュース", 210], ["お菓子"], ["せんべい", 260], ["ようかん", 540]]
    nested = [["Item", "Cost"], ["Spending"], ["Marketing"], ["Posters", 120], ["Radio", 340], ["Income"], ["Sales"], ["Shop", 900], ["Web", 415]]
    def model(headings=None, before=None, **tabs):
        return compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": name, **(held if isinstance(held, dict) else {"rows": held})} for name, held in tabs.items()]}), before=before, headings=headings or {})
    def alone(rows, **more):
        return [next(iter(line.cells.values())).value for line in lone_labels(model(S={"rows": rows, **more}).tabs[0])]
    for rows, sections in ((cash, {"Operating activities": 530, "Investing activities": -270}), (costs, {"Marketing": 535, "Office": 85, "Travel": 930}), (shop, {"飲み物": 740, "お菓子": 800}),
                           (nested, {"Spending / Marketing": 460, "Income / Sales": 1315})):
        plain = model(S=rows)
        labels = lone_labels(plain.tabs[0])
        assert [next(iter(line.cells.values())).value for line in labels] == " / ".join(sections).split(" / "), (rows[0], [line.row for line in labels])
        assert not any(line.section for line in plain.tabs[0].tables[0].lines) and len(plain.tabs[0].tables[0].lines) == len(rows) - 1, "each a line of the list"
        read = model({"S": {(line.row, next(iter(line.cells))) for line in labels}}, S=rows).tabs[0]
        added: dict[str, float] = {}
        for line in read.tables[0].lines:
            added[" / ".join(line.section)] = added.get(" / ".join(line.section), 0) + line.cells[1].value
        assert added == sections and not read.tables[0].printed, added
        heads = [(line.role, line.signals) for line in read.lines if line.row in {label.row for label in labels}]
        assert heads == [(BAND, (S_ALONE_STATED,))] * len(labels), heads
    scores, prices = [["Name", "Score"], ["Ann Lee", 71], ["Bo Day", 64], ["Mia Roe"], ["Cy Fox", 83], ["Di Orr", 58], ["Eve Ash", 90]], [["Item", "Price"], ["Pen", 2.5], ["prices include VAT"], ["Ink", 8.0], ["Cap", 4.75], ["Pad", 3.2]]
    for rows, label in ((scores, "Mia Roe"), (prices, "prices include VAT")):
        table = model({"Other": {(4, 1)}}, S=rows).tabs[0].tables[0]
        assert alone(rows) == [label] and _cells(table, rows[0][0])[0] == [row[0] for row in rows[1:]] and not any(line.section for line in table.lines), label
    styled = [[at, 1, 1, 0, 0] for at, row in enumerate(costs) if at and len(row) == 1]
    gapped = [row for at, row in enumerate(costs) for row in ([[], row] if at and len(row) == 1 else [row])]
    statement = [["Cash flow", "2023", "2022"], ["Operating activities"], ["Net income", 5210, 4870], ["Depreciation", 1240, 1195], ["Change in receivables", -935, 410], ["Net cash from operations", 5515, 6475],
                 ["Investing activities"], ["Purchase of equipment", -4180, -2960], ["Sale of land", 1365, 0], ["Net cash used in investing", -2815, -2960]]
    assert alone(costs) == ["Marketing", "Office", "Travel"] and alone(costs, rowStyles=styled) == alone(gapped) == alone(statement) == [], (alone(costs, rowStyles=styled), alone(gapped), alone(statement))
    for rows in ([["Name", "Team", "Score"], ["Ann", "red", 5], ["Bo"], ["Cy", "blue"], ["Di", "red", 9], ["Ed", "blue", 4]], [*scores[:3], *scores[4:], ["Zed Low"]], [row for row in costs if len(row) > 1]):
        assert alone(rows) == [], (rows, alone(rows))
    first = model(Costs=costs, Scores=scores)
    again = model({"Costs": {(2, 1), (6, 1), (9, 1)}}, first, Costs=costs, Scores=scores)
    assert again.tabs[1] is first.tabs[1] and [line.section for line in again.tabs[0].tables[0].lines][:3] == [("Marketing",)] * 3, "the tab read again alone"


def test_a_heading_is_told_by_its_cell_through_the_blocks_of_a_list():
    """A list of bills laid out twice side by side has "Home" and "Travel" alone on their lines in the first block, each
    over its bills. Read as headings, told by the numbers of their lines, they made headings of what stands on the same
    lines in the second block too: the gym and the gifts stood under "Bus 85", the phone under "Rent 708", and headings of
    the second block headed nothing (made-up lists, 2026-12-26). A heading is told by its cell, and heads what follows it
    through the blocks, one after another, up to the next, though a bill of another block or a second heading shares its
    line. Contrastive: of two labels on one line only the one told heads its lines, "Mia Roe", not told, is a line with
    nothing beside its name, and a heading of the costs is none of the staff listed on the same lines beside them.
    Negative: with nothing told, or the place of an empty cell, every label is a line."""
    def read(rows, *headings):
        """(The places of the labels the loading asks of, the list's lines under each heading once ``headings`` are told as such)."""
        book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})
        first = compile_workbook(book)
        (table,) = compile_workbook(book, before=first, headings={"Sheet1": frozenset(headings)}).tabs[0].tables
        held: dict[str, list[str]] = {}
        for line in table.lines:
            held.setdefault(" / ".join(line.section), []).append(line.label)
        return [(cell.row, cell.col) for line in lone_labels(first.tabs[0]) for cell in line.cells.values()], held
    def twice(left, right):
        return [["Bill", "Amount", None] * 2, *([*a, None, *b, None] for a, b in zip(left, right))]
    home, away = [["Home", None], ["Power", 240.0], ["Water", 95.0]], [["Travel", None], ["Fuel", 1050.0], ["Trains", 60.0]]
    more = [["Bus", 85.0], ["Gym", 145.0], ["Gifts", 33.0], ["Rent", 708.0], ["Phone", 61.0], ["Books", 47.0]]
    names = [name for name, _amount in more]
    assert read(twice([*home, *away], more), (2, 1), (5, 1)) == ([(2, 1), (5, 1)], {"Home": ["Power", "Water"], "Travel": ["Fuel", "Trains", *names]}), read(twice([*home, *away], more), (2, 1), (5, 1))
    assert read(twice(more, [*home, *away]), (2, 4), (5, 4)) == ([(2, 4), (5, 4)], {"": names, "Home": ["Power", "Water"], "Travel": ["Fuel", "Trains"]}), read(twice(more, [*home, *away]), (2, 4), (5, 4))
    level = twice([*home, *more[:2]], [*away, *more[2:4]])
    lines = {"Home": ["Power", "Water", "Bus", "Gym"], "Travel": ["Fuel", "Trains", "Gifts", "Rent"]}
    assert read(level, (2, 1), (2, 4)) == ([(2, 1), (2, 4)], lines), read(level, (2, 1), (2, 4))
    assert read(level, (2, 4))[1] == {"": ["Home", *lines["Home"]], "Travel": lines["Travel"]}, read(level, (2, 4))
    assert read(level, (2, 1))[1] == {"Home": [*lines["Home"], "Travel", *lines["Travel"]]}, read(level, (2, 1))
    unscored = twice([*home, *away], [*more[:2], ["Mia Roe", None], *more[3:]])
    assert read(unscored, (2, 1), (5, 1)) == ([(2, 1), (5, 1), (4, 4)], {"Home": ["Power", "Water"], "Travel": ["Fuel", "Trains", "Bus", "Gym", "Mia Roe", "Rent", "Phone", "Books"]}), read(unscored, (2, 1), (5, 1))
    for told in ((), ((2, 3),)):
        assert read(level, *told)[1] == {"": ["Home", *lines["Home"], "Travel", *lines["Travel"]]}, (told, read(level, *told))
    costs = [["Item", "Cost"], ["Marketing", None], ["Posters", 120.0], ["Radio", 340.0], ["Office", None], ["Paper", 60.0], ["Pens", 25.0], ["Ink", 14.0], ["Stamps", 9.0], ["Tape", 7.0], ["Glue", 4.0]]
    staff = [["Name", "Joined"], ["Ann Low", "2019-03-04"], ["Bo Ray", "2020-11-16"], ["Cy Fox", "2018-07-02"], ["Dee Pike", "2021-01-11"], *[[None, None]] * 6]
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": [[*cost, None, *person] for cost, person in zip(costs, staff)]}]})
    tables = compile_workbook(book, headings={"Sheet1": frozenset({(2, 1), (5, 1)})}).tabs[0].tables
    assert [[(line.row, line.section) for line in table.lines] for table in tables] == [[(3, ("Marketing",)), (4, ("Marketing",)), *((row, ("Office",)) for row in range(6, 12))], [(row, ()) for row in range(2, 6)]], [[(line.row, line.section) for line in table.lines] for table in tables]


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


def _beside(*lists, gap=1):
    """Lists of rows set side by side on one tab, blank columns between them."""
    widths = [max(map(len, held)) for held in lists]
    rows = [[cell for held, width in zip(lists, widths) for cell in [*(held[r] if r < len(held) else []), *[""] * (width + gap)][:width + gap]] for r in range(max(map(len, lists)))]
    return [row[:-gap] for row in rows]


def _names(table):
    return [column.name for column in table.columns]


def test_a_list_that_goes_on_under_the_list_beside_it_is_its_own_table():
    """A forum sheet lists the companies wanted beside a short count of each. Read as one table, the companies under
    the count's last line were notes and stood in no table: thirteen of seventeen, and of 3,707 words beside 1,102
    others, 2,605 (2026-12-25)."""
    counts = [["Company", "Orders"], ["Acme", 5], ["Birch", 10], ["Cedar", 5], ["Dune", 25]]
    wanted = ["Acme", "Acme", "Birch", "Acme", "Cedar", "Birch", "Acme", "Elm", "Elm", "Acme", "Cedar"]
    rows = _beside(counts, [["Wanted"], *[[name] for name in wanted]])
    model = _tab(rows)
    left, right = model.tables
    assert _names(left) == ["Company", "Orders"] and [line.row for line in left.lines] == [2, 3, 4, 5]
    assert [(column.name, column.letter) for column in right.columns] == [("Wanted", "D")] and right.header_rows == (1,)
    assert [line.cells[0].raw for line in right.lines] == wanted and right.lines[-1].cells[0].address == "D12" and not model.notes
    # as an importer that found no header line sends it, each column named by its letter over the sheet's own header
    left, right = _tab([["Column A", "Column B", "", "Column D"], *rows]).tables
    assert _names(left) == ["Company", "Orders"] and _names(right) == ["Wanted"] and len(right.lines) == len(wanted)
    assert [column.sent for column in (*left.columns, *right.columns)] == ["Column A", "Column B", "Column D"]
    # two lists of words alone: neither shows a header by itself, the line that heads the tab heads both
    left, right = _tab(_beside([["Winner"], ["Ann"], ["Bob"], ["Cal"]], [["Runner-up"], *[[name] for name in ("Dee", "Eve", "Fay", "Gus", "Hal", "Ida", "Jon")]])).tables
    assert (_names(left), len(left.lines)) == (["Winner"], 3) and (_names(right), len(right.lines)) == (["Runner-up"], 7)
    # the names' first line stands beside a header of two lines: it is the header, and the name under it the first record
    years = [["Shop", "2024", "2025"], ["", "Sales", "Sales"], ["Harbour", 120, 130], ["Station", 80, 95], ["Market", 60, 40]]
    left, right = _tab(_beside(years, [["Crew"], *[[name] for name in ("Dee", "Eve", "Fay", "Gus", "Hal", "Ida", "Jon")]])).tables
    assert left.header_rows == (1, 2) and _names(right) == ["Crew"] and [line.cells[0].raw for line in right.lines][:2] == ["Dee", "Eve"]
    # contrastive: columns that go on together are one table's, whatever blank columns stand between them
    whole = _beside([["Job", "Hours"], *[[f"J{n}", 3 + n] for n in range(1, 13)]], [["Crew"], *[[name] for name in ("Ann", "Bob", "Cal") * 4]])
    assert [_names(table) for table in _tab(whole).tables] == [["Job", "Hours", "Crew"]]
    # negative: remarks under a table's right column are no records of a list, and a label written once over the lines
    # it heads does not end where it stands
    remarks = ["Waiting for the signed copy to come back before the work is booked", "The second visit was agreed on the phone with the site office",
               "Paid by the insurer, not by the customer, see the letter of March"]
    model = _tab([*whole, *[["", "", "", remark] for remark in remarks]])
    assert len(model.tables) == 1 and [line.row for line in model.tables[0].lines] == list(range(2, 14))
    zones = _beside([["Zone"], ["North"], [], [], [], ["South"]], [["Site", "Sales"], *[[f"S{n}", 10 * n] for n in range(1, 12)]])
    assert [_names(table) for table in _tab(zones).tables] == [["Zone", "Site", "Sales"]]


def _lettered(rows, first=1):
    """The rows as the web app's importer sends a sheet whose header line it did not find: a line of the columns' letters
    over them, the first the sheet's ``first`` column."""
    width = max(map(len, rows))
    held = [any(len(row) > c and row[c] != "" for row in rows) for c in range(width)]
    return [[f"Column {column_letter(first + c)}" if held[c] else "" for c in range(width)], *rows]


def _as_the_sheet(model, down=0):
    """What a tab compiles to but for its columns' letters, its lines counted from the line ``down``."""
    return ([([name.removeprefix("Column ") for name in _names(table)], [r - down for r in table.header_rows], [text for _at, text in table.context.titles], table.context.unit,
              [(line.row - down, line.section, [cell.raw for _, cell in sorted(line.cells.items())]) for line in (*table.lines, *table.printed)]) for table in model.tables],
            [(note.label, note.row - down) for note in model.notes])


def test_an_importers_letters_over_a_sheets_own_header_are_no_line_of_the_sheet():
    """The web app's importer writes "Column A | Column B" over a sheet whose header line it did not find, and that line
    was taken for the header: the sheet's own ("Country | INR | USD", under a line of totals) was a record among them,
    its title and its unit a table of their own, and a tax department's tabs named no month (30 of the generated sweep's
    275 tabs as sent, 2026-12-25)."""
    shops = [["Shop", "Town", "2024", "2025"], ["Harbour", "Leith", 120, 130], ["Station", "Perth", 80, 95], ["Market", "Crail", 60, 40], ["Quay", "Oban", 75, 88]]
    titled = [["Takings by shop"], ["(in thousands of dollars)"], [""], *shops]
    summed = [["", "TOTAL", 335, ""], ["Shop", "Town", "Sales", "Costs"], *shops[1:]]     # a line of figures over the header
    stacked = [*shops, [""], ["Van", "Driver", "Miles", ""], ["Red", "Ann", 900, ""], ["Blue", "Bob", 700, ""], ["Grey", "Cal", 650, ""]]
    broken = [["State", "Sales", "State", "Sales"], ["Ardale", 12, "Dunmere", 15], ["Bexford", 25, "Eastlin", 60], ["Corwen", 90, "Farrow", 35]]
    paged = [*shops, shops[0], ["Mill", "Ayr", 33, 41], ["Forge", "Wick", 51, 57], ["Pier", "Tain", 70, 62]]     # its header printed again
    beside = _beside([["No", "Customer", "Amount"], *[[n, f"Person {n % 5}", 40 + 7 * n] for n in range(1, 16)]], [[], [], ["Drawn"], [3], [9], [14]])
    for rows in (shops, titled, summed, stacked, broken, paged, beside):
        assert _as_the_sheet(_tab(_lettered(rows)), 1) == _as_the_sheet(_tab(rows)), rows[0]
    assert [len(_tab(rows).tables) for rows in (shops, titled, summed, stacked, broken, paged, beside)] == [1, 1, 2, 2, 1, 1, 2]
    # the line itself is kept as a spacer is, whichever of the tab's compiles reads it, and names nothing
    tab, roles = tab_from_json({"name": "S", "rows": _lettered(titled), "units": {"Column D": "USD"}}), {}
    model, again = compile_tab(tab, roles=roles), compile_tab(tab, roles=roles)
    assert (model.lines[0].role, model.lines[0].signals) == (names.BLANK, (names.S_RULE_LINE,)) and 1 not in roles[0] and repr(model) == repr(again)
    table, = model.tables
    assert table.context.titles[0] == ("A2", "Takings by shop") and [(c.name, c.sent) for c in table.columns][2:] == [("2024", "Column C"), ("2025", "Column D")]
    assert [c.unit for c in table.columns][3] == "USD", "a unit the conversation states for a column goes by the name it was sent under"
    # the letters are the sheet's, whose cells may begin at a later column; a column no line names is called by its own
    marked = [[*row, mark] for row, mark in zip(shops, ("", "x", "", "x", "x"))]
    table, = _tab(_lettered(marked, first=4)).tables
    assert _names(table) == ["Shop", "Town", "2024", "2025", "Column H"] and [c.sent for c in table.columns] == [f"Column {letter}" for letter in "DEFGH"]
    # contrastive: a sheet that shows no header of its own is headed by the letters, every line of it a record
    table, = _tab(_lettered(shops[1:])).tables
    assert _names(table) == ["Column A", "Column B", "Column C", "Column D"] and table.header_rows == (1,) and len(table.lines) == 4
    # a line that names a block of the sheet, and stands over each of its blocks with other words, heads none of the rest
    heats = [line for n, day in enumerate(("Mon", "Tue", "Wed"), 1) for line in
             (["NAME", f"HEAT {n}", f"Open {n}00", day], *[[f"{who} {n}", 10 * n + at, 20 * n + at, ""] for at, who in enumerate(("Ann", "Bob", "Cal", "Dee"))])]
    held = _tab_heads(_lettered(heats), {2})
    assert _names(held.tables[0]) == ["Column A", "Column B", "Column C", "Column D"], "the first block's line is no header of the sheet"
    # a header under most of the records is that of a small table at the foot, not of the page
    page = [*[[f"Line {n}", 100 + n, 3 * n, 7 * n] for n in range(1, 13)], *shops]
    assert _as_the_sheet(_tab_heads(_lettered(page), {1, 14})) != _as_the_sheet(_tab_heads(page, {13}), -1)
    assert _tab_heads(_lettered(page), {1, 14}).tables[0].header_rows == (1,)
    # negative: a header a person wrote, one name of it like an importer's, or letters out of step with the columns
    for head in (["Column A", "Town", "2024", "2025"], ["Column A", "Column B", "Column D", "Column C"]):
        table, = _tab([head, *shops[1:]]).tables
        assert _names(table) == head and table.header_rows == (1,) and not any(c.sent for c in table.columns)


def test_a_list_that_ends_above_the_list_beside_it_is_its_own_by_what_it_holds():
    """Beside a long table stand a box of totals, a second ledger, the people on duty, a table of rates. A table's own
    right columns may end first as well, where the last lines have no figure yet, so the lines alone do not say
    (2026-12-25: a forum sheet's staff, its jobs and their numbers side by side were one table of eight columns)."""
    people = ["Ann", "Bob", "Cal", "Dee", "Eve"]
    orders = [["No", "Customer", "Amount"], *[[n, people[n % 5], 40 + 7 * n] for n in range(1, 16)]]

    def lists(*held, **more):
        return [(_names(table), len(table.lines)) for table in _tab(_beside(orders, *held), **more).tables]
    whole = (["No", "Customer", "Amount"], 15)
    # it begins beside a record, its own header there: a box of totals, or one column of days under a word
    box = [[], [], [], ["Lines", "Status"], [3, "Open"], [9, "Paid"], [3, "Late"]]
    assert lists(box) == [whole, (["Lines", "Status"], 3)]
    assert lists(box, autofilter={"s": {"r": 0, "c": 0}, "e": {"r": 15, "c": 2}}) == [whole, (["Lines", "Status"], 3)], "the filter's range is the left list's"
    closed = [[], [], ["Closed on"], [45001], [45002], [45009]]
    assert lists(closed, columnFormats=[{}, {}, {}, {}, {"f": "yyyy-mm-dd"}]) == [whole, (["Closed on"], 3)]
    # it is named as the left list is: a second list numbered from 1
    assert lists([["No", "Received"], *[[n, 5 * n] for n in range(1, 7)]]) == [whole, (["No", "Received"], 6)]
    # it holds, no two alike, what a column of the left list holds on other lines
    staff = [["Badge", "Name"], *[[8000 + 37 * n % 101, f"Person {n}"] for n in range(1, 16)]]
    duty = [["On duty"], *[[staff[n][0]] for n in (9, 4, 12, 7)]]
    assert [(_names(table), len(table.lines)) for table in _tab(_beside(staff, duty)).tables] == [(["Badge", "Name"], 15), (["On duty"], 4)]
    # it names its own lines
    rates = [["Job", "Rate"], ["weld", 31], ["paint", 27], ["wire", 40], ["haul", 22]]
    assert lists(rates) == [whole, (["Job", "Rate"], 4)]
    # contrastive: the table's own columns end first where its last orders are not paid, not shipped or not remarked on yet
    assert lists([["Paid", "Days"], *[[50 + n, n] for n in range(9)]]) == [([*whole[0], "Paid", "Days"], 15)]
    dated = [["Ordered", "Customer"], *[[45000 + n, people[n % 5]] for n in range(15)]]
    shipped = [["Shipped", "Carrier"], *[[45002 + n, "post"] for n in range(9)]]
    table, = _tab(_beside(dated, shipped), columnFormats=[{"f": "yyyy-mm-dd"}, {}, {}, {"f": "yyyy-mm-dd"}, {}]).tables
    assert _names(table) == ["Ordered", "Customer", "Shipped", "Carrier"] and len(table.lines) == 15, "a day shipped is another order's day placed"
    remarks = [["Remark", "By"], *[[f"Call {n}: the customer asks for the delivery to wait until the hall is painted", "Ann"] for n in range(9)]]
    assert lists(remarks) == [([*whole[0], "Remark", "By"], 15)]
    assert lists([[], [], *[[n % 2] for n in range(6)]]) == [([*whole[0], "E"], 15)], "a column the header leaves unnamed begins where its first figure is"
    words = [[], [], *[[word] for word in ("late", "late", "paid", "late", "sent")]]
    assert lists(words) == [([*whole[0], "E"], 15)], "nor is a word beside a record a list's header"
    contacts = [["Contact", "Phone"], *[[f"Person {n}", 5550100 + n] for n in range(13)]]
    assert lists(contacts) == [([*whole[0], "Contact", "Phone"], 15)], "two lines without a contact show no habit"
    billed = [["Billed"], *[[40 + 7 * n] for n in range(1, 10)]]
    assert lists(billed) == [([*whole[0], "Billed"], 15)], "a figure equal to its own line's is that line's"
    boxes = [["No", "Boxes"], *[[n, 1 + n * n % 7] for n in range(1, 16)]]
    table, = _tab(_beside(boxes, [["Tier"], [2], [5], [3], [1]])).tables
    assert _names(table) == ["No", "Boxes", "Tier"], "a figure many lines hold names none of them"


def test_a_list_beside_a_table_is_told_by_the_records_that_go_on_under_it():
    """What stands under the shorter one must be the longer one's records, not another table, its notes or its totals."""
    people = ["Ann", "Bob", "Cal", "Dee", "Eve"]
    orders = [["No", "Customer", "Amount"], *[[n, people[n % 5], 40 + 7 * n] for n in range(1, 10)]]
    contacts = [["Contact", "Phone"], *[[f"Person {n}", 5550100 + n] for n in range(1, 10)]]
    both = ["No", "Customer", "Amount", "Contact", "Phone"]
    # a blank line between two groups of records parts no list
    grouped = [["No", "Customer", "Amount"], *orders[1:5], [], *orders[5:10], [], *orders[1:5]]
    assert [_names(table) for table in _tab(_beside(grouped, contacts[:5])).tables] == [both[:3], both[3:]]
    # contrastive: the contacts end with their table, and what stands under it is another table's
    stock = [["Shelf", "Part", "Stock"], *[[100 + n, f"P{n}", 3 * n] for n in range(1, 9)]]
    first = _tab(_beside([*orders, [], [], [], *stock], contacts)).tables[0]
    assert _names(first) == both and len(first.lines) == 9
    # the net, the tax and the sum printed under the amounts
    sums = [["", "", 675], ["", "", 135], ["", "", 810]]
    assert [_names(table) for table in _tab(_beside([*orders, *sums], contacts)).tables] == [both]
    # its notes, some of them short
    zones = [["Zone"], *[[f"Zone {n}"] for n in range(1, 10)]]
    notes = [["Zones 1 to 4 were redrawn in the spring and are not those of last year"], ["Draft"], ["The contacts are on leave in the last week of each quarter, see the plan"],
             ["See plan"], ["Zone 9 has no office of its own and is served from the harbour"], ["By Ann"], ["Send changes to the front desk before the end of the month, please"]]
    assert [_names(table) for table in _tab(_beside([*zones, *notes], contacts)).tables] == [["Zone", "Contact", "Phone"]]


def test_lists_of_one_schema_side_by_side_are_one_family():
    """Money in beside money out under one header, twelve lines and five: each is a table, and together they are the
    ledger, as blocks that end together are."""
    def ledger(first, count):
        return [["No", "Item", "Amount"], *[[n + 1, f"{first} {n % 3}", 5 * n + 1] for n in range(count)]]
    book = compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": "Cash", "rows": _beside(ledger("in", 12), ledger("out", 5))}]}))
    assert [(table.block, len(table.lines)) for table in book.tabs[0].tables] == [(1, 12), (2, 5)]
    assert [(family.basis, len(family.table.lines)) for family in book.families] == [("repeated_blocks", 17)]


def test_a_list_cut_from_its_tab_reads_as_the_tab_alone_does():
    """Each list's lines are read as if it stood alone, the tab's title over all of them, and kept so across the
    compiles of one loading."""
    from engine.sheet import compiler
    left = [["Region", "Sales"], *[[f"R{n}", 10 * n] for n in range(1, 13)], ["Mean", 65]]
    right = [[], [], ["Status", "Orders"], ["Open", 3], ["Paid", 9], ["Late", 4], ["Mean", 5.33]]
    rows = [["Orders of May"], [], *_beside(left, right)]
    model = _tab(rows, name="May", formulas=[[15, 1, "=AVERAGE(B4:B15)"], [8, 4, "=AVERAGE(E6:E8)"]])
    one, other = model.tables
    alone = _tab([row[:2] for row in rows], name="May", formulas=[[15, 1, "=AVERAGE(B4:B15)"]])
    assert [(line.row, line.role) for line in one.lines] == [(line.row, line.role) for line in alone.tables[0].lines] == [(r, names.RECORD) for r in range(4, 16)]
    assert [line.row for line in one.printed] == [16] and [line.row for line in other.printed] == [9] and [line.row for line in other.lines] == [6, 7, 8]
    assert one.context.titles == other.context.titles == (("A1", "Orders of May"),)
    roles: dict = {}
    tab = tab_from_json({"name": "May", "rows": rows})
    first = compile_tab(tab, roles=roles)
    assert sorted(roles) == [0, 1] and min(roles[1]) == 5
    held, compiler.read_roles = compiler.read_roles, None
    try:
        again = compile_tab(tab, roles=roles)
    finally:
        compiler.read_roles = held
    assert [[line.row for line in table.lines] for table in again.tables] == [[line.row for line in table.lines] for table in first.tables]


def test_a_first_record_with_its_figures_missing_is_no_second_header_line():
    """A census's flows open with the one from Alabama to Alabama, "N/A" twice, and it was read as the header's second
    line ("Estimate N/A"), out of every count and list (2026-12-25)."""
    places = ["Alabama", "Alaska", "Arizona", "Arkansas"]
    flows = [["From", "To", "Estimate", "MOE"], *[[a, b, "N/A", "N/A"] if a == b else [a, b, 100 + 7 * len(a) + len(b), 9 + len(a)] for b in places for a in places]]
    table = _tab_heads(flows, {1, 2}).tables[0]
    assert table.header_rows == (1, 2), "the rule under test is the reading of the header lines, not of the table"

    def heads(rows):
        grid = Grid(tab_from_json({"name": "Sheet1", "rows": rows}))
        facts = line_facts(grid)
        return sorted(line_roles._records_under_the_header({1: [names.S_MODEL], 2: [names.S_MODEL]}, grid, facts, line_roles._printed_signals(facts)))
    assert heads(flows) == [1] and _tab(flows).tables[0].header_rows == (1,) and len(_tab(flows).tables[0].lines) == 16
    # contrastive: a units line says its words over the columns and nowhere else, and a header printed again repeats its names with them
    units = [["From", "To", "Estimate", "MOE"], ["(state)", "(state)", "(persons)", "(persons)"], *[row for row in flows[2:] if row[2] != "N/A"]]
    assert heads(units) == [1, 2]
    assert heads([*units, *units]) == [1, 2]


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


def _days_of(texts, **more):
    """The days a tab's column of these texts reads as, beside a column of names and one of numbers."""
    table = _tab([["Order", "Placed", "Total"], *([f"o{i}", text, 10.0 + i] for i, text in enumerate(texts))], **more).tables[0]
    return [line.cells[1].period and (line.cells[1].period.start, line.cells[1].period.end) for line in sorted((*table.lines, *table.printed), key=lambda line: line.row)]


def test_a_columns_days_in_digits_are_read_in_the_one_order_its_cells_show():
    """Each cell was read alone, month first unless its first number was above 12: of one German column "24.03.2022" was 24
    March and "12.05.2022" 5 December, and a count of the spring's orders said 14 for 12, marked very likely correct. A
    column where one cell can only be day first, and none only month first, writes them all so. 46 questions over nine
    sheets of British, Indian, Brazilian, German and American dates: 23 right before (21 wrong with no warning), 46 after
    (2026-12-25)."""
    def single(texts):
        return [held and held[0] for held in _days_of(texts)]
    march, may = "2022-03-24", "2022-05-12"
    for shows, quiet in (("24.03.2022", "12.05.2022"), ("24/03/2022", "12/05/2022"), ("24-03-2022", "12-05-2022"), ("24.3.22", "12.5.22"),
                         ("24/03/2022 14:30", "12/05/2022 09:10:05")):
        assert single([quiet, shows, quiet]) == [may, march, may], (shows, quiet)
    assert single(["12/5/2022", "3/24/2022"]) == ["2022-12-05", march], "a column that shows the month first is read as before"
    assert single(["12/05/2022", "08/09/2022"]) == ["2022-12-05", "2022-08-09"], "nothing shown: the month first, as before"
    assert single(["12/05/2022", "24/03/2022", "3/24/2022"]) == ["2022-12-05", march, march], "both kinds shown: each alone"
    assert single(["2022-05-12", "24/03/2022", "12/05/2022"]) == [may, march, may]
    # the ends of a range too: read month first, "10/05/2022 - 16/05/2022" ends before it starts and named no period
    assert _days_of(["03/05/2022 - 09/05/2022", "10/05/2022 - 16/05/2022"]) == [("2022-05-03", "2022-05-09"), ("2022-05-10", "2022-05-16")]
    # a day with no year holds no ISO day, and its month and day all the same
    table = _tab([["Order", "Placed", "Total"], ["a", "24/3", 1.0], ["b", "5/4", 2.0], ["c", "7/12", 3.0]]).tables[0]
    assert [(line.cells[1].period.month, line.cells[1].period.day) for line in table.lines] == [(3, 24), (4, 5), (12, 7)]
    # tabs named by day are one column of the family they make
    def day(name, base):
        return {"name": name, "rows": [["Deal", "Vol"]] + [[f"d{i}", base + i] for i in range(12)]}

    def named(*names):
        family = compile_workbook(workbook_from_json({"name": "w", "tabs": [day(name, 100 * (i + 1)) for i, name in enumerate(names)]})).families[0].table
        return sorted({line.cells[0].period.start for line in family.lines})
    assert named("01.02.2022", "12.02.2022", "24.02.2022") == ["2022-02-01", "2022-02-12", "2022-02-24"]
    assert named("2-1-2022", "2-12-2022", "2-24-2022") == ["2022-02-01", "2022-02-12", "2022-02-24"]
    # what is no day in digits says nothing: a fraction, a version, a score, a year first, a number alone
    assert [day_figures(text) for text in ("24/03/2022 12:00:00 AM", "24.03.2022, 14:30", "3/4", "2022-05-12", "10.5", "3-1", "12", "", "24")] == [
        ((24, 3),), ((24, 3),), ((3, 4),), (), (), (), (), (), ()]
    assert (days_first([(24, 3), (5, 4)]), days_first([(3, 24), (5, 4)]), days_first([(5, 4)]), days_first([(24, 3), (3, 24)]), days_first([])) == (True, False, None, None, None)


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


def _laid(rows, way):
    """One tab's table laid out ``way`` and compiled again: its columns' names, and each line's cells as written, by name."""
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})
    held = arranged(compile_workbook(book), book, compile_workbook).get(way)
    if held is None:
        return None
    (table,) = held[1].tabs[0].tables
    return [{column.name: line.cells[column.position].raw for column in table.columns if column.position in line.cells and line.cells[column.position].raw is not None} for line in table.lines]


def test_what_a_few_entities_changed_still_says_something_of_the_entity():
    """8 of the 131 insurers of a sheet with a line an insurer and year moved their "Domicile State" in ten years, and laid
    out with a line an insurer the sheet held no home state: "of the insurers based in Washington state, which one gained
    the most members between 2015 and 2024" was answered with an insurer named after Washington (the generated sweep,
    2026-12-25). Words that hold one value for 9 in 10 of the entities stand beside each by the latest of them, by period
    and by change. Negative: words that change with most entities (the year's auditor) say nothing of the entity and
    stay out, and so does a figure that changed for one alone, which is a figure of its periods."""
    firms = [f"Firm {name}" for name in "ABCDEFGHIJ"]
    state = {firm: "WA" if at % 3 == 0 else "OR" for at, firm in enumerate(firms)}
    lines = [[firm, "ID" if firm == "Firm B" and year == 2015 else state[firm], f"Auditor {(at + year) % 4}", year, 7.0 if firm == "Firm C" and year == 2016 else 5.0, 100.0 * at + (year - 2015) * (at + 1)]
             for year in (2015, 2016, 2017) for at, firm in enumerate(firms)]
    rows = [["Company", "Home State", "Auditor", "Year", "Offices", "Members"], *lines]
    by_period = _laid(rows, BY_PERIOD)
    assert len(by_period) == 10 and set(by_period[0]) == {"Company", "Home State", *(f"{name} {year}" for name in ("Offices", "Members") for year in (2015, 2016, 2017))}, by_period[0]
    assert {line["Company"]: line["Home State"] for line in by_period} == state     # Firm B's as of 2017
    by_change = _laid(rows, BY_CHANGE)
    assert len(by_change) == 20 and {line["Company"]: line["Home State"] for line in by_change} == state
    assert "Auditor" not in {name for line in by_change for name in line} and [line["Members: change from the year before"] for line in by_change if line["Company"] == "Firm C"] == [3.0, 3.0]
    # two of ten moved: no longer one home state each
    moved = [[*line[:1], "ID" if line[0] in ("Firm B", "Firm E") and line[3] == 2015 else line[1], *line[2:]] for line in rows[1:]]
    assert "Home State" not in _laid([rows[0], *moved], BY_PERIOD)[0] and "Home State" not in _laid([rows[0], *moved], BY_CHANGE)[0]
    # one run of periods is of no entity among others: what every line says is no word of its own
    alone = [[line[3], state["Firm C"], line[5]] for line in lines if line[0] == "Firm C"]
    assert set(_laid([["Year", "Home State", "Members"], *alone], BY_CHANGE)[0]) == {"Year", "Members: change from the year before", "Members: percent change from the year before"}
    # where one entity's last year leaves the words out, the latest written stand
    blank = [[*line[:1], None if line[0] == "Firm D" and line[3] == 2017 else state[line[0]], *line[2:]] for line in rows[1:]]
    assert {line["Company"]: line.get("Home State") for line in _laid([rows[0], *blank], BY_PERIOD)} == state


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


def test_a_numbered_line_of_marks_is_a_record_where_its_number_is_all_that_names_it():
    """"How many weeks are listed?" was answered 3 for 4: "2 | - | -" between weeks 1 and 3 holds nothing but marks beside
    its number, as a line a program prints between two counties does ("3 | . | . | ."), and was left out as that one is
    (made-up sheets, 2026-12-25). Where the running number alone names a list's lines, such a line is a week nothing is
    known of, whichever mark or dash it holds. Contrastive: in a list named by its texts or its days a line without one is
    no record. Negative: a remark on a line here and there names no list, and a line with a figure beside its marks is a
    record whatever names the others."""
    def rows(table_rows):
        tables = _tab(table_rows).tables
        assert len(tables) == 1 and not tables[0].printed, [table.header_rows for table in tables]
        return [line.cells[0].value for line in tables[0].lines]
    for mark in ("-", "–", "—", ".", "..", "?"):
        assert rows([["Week", "Planned", "Done"], [1, 5, 4], [2, mark, mark], [3, 6, 6], [4, 7, 5]]) == [1, 2, 3, 4], mark
    counties = [["No", "County", "Votes", "Share"], [1, "Elm", 512, 44], [2, "Oak", 731, 39], [3, "-", "-", "-"], [4, "Fir", 268, 71], [5, "Ash", 905, 52]]
    for mark in ("-", ".", ".."):
        assert rows([[mark if cell == "-" else cell for cell in row] for row in counties]) == [1, 2, 4, 5], mark
    for why, held, kept in (("two such weeks", [["Week", "Planned", "Done"], [1, 5, 4], [2, "-", "-"], [3, "-", "-"], [4, 7, 5], [5, 9, 8]], [1, 2, 3, 4, 5]),
                            ("named by days", [["No", "Day", "Votes"], [1, "2024-03-05", 512], [2, "2024-03-06", 731], [3, "-", "-"], [4, "2024-03-08", 268]], [1, 2, 4]),
                            ("a remark here and there", [["No", "Remark", "Votes"], [1, "late", 512], [2, "", 731], [3, "-", "-"], [4, "", 268], [5, "", 317]], [1, 2, 3, 4, 5]),
                            ("a county whose name is missing", [[17 if cell == "-" and at == 2 else cell for at, cell in enumerate(row)] for row in counties], [1, 2, 3, 4, 5])):
        assert rows(held) == kept, (why, rows(held))


def test_a_typeset_dash_alone_in_a_cell_is_no_value():
    """A list of towns that writes "—" where a figure is missing, in three lines of five, held no column of numbers to add
    up: only the typewriter's "-" was a mark for no value (a made-up list, 2026-12-26). A dash of any length and the mark
    "…", one to three times, say the same, in a column of names too. Contrastive: a dash inside a name ("Jean–Luc",
    "Ann—Bo") and in a score ("3–2") is part of what the cell says. Negative: a rule of four dashes, two marks that differ
    and a dot in the middle of the line are texts, and make a column of them one of texts, as they did."""
    dashes = ("\N{HYPHEN}", "\N{NON-BREAKING HYPHEN}", "\N{FIGURE DASH}", "–", "—", "\N{HORIZONTAL BAR}", "\N{MINUS SIGN}")
    def farms(mark):
        return _tab([["Town", "Farms", "Acres"], ["Ash", 210, 5100], ["Birch", mark, 90], ["Cedar", mark, 2100], ["Dogwood", mark, 3300], ["Elm", 95, 100]]).tables[0]
    for mark in ("-", *dashes, "––", "———", "…", "……"):
        table = farms(mark)
        assert [column.kind for column in table.columns] == [V_TEXT, V_NUMBER, V_NUMBER], (mark, [column.kind for column in table.columns])
        assert [(line.cells[1].kind, line.cells[1].value) for line in table.lines] == [(V_NUMBER, 210.0), *[(names.V_MARKER, mark)] * 3, (V_NUMBER, 95.0)], (mark, [line.cells[1].kind for line in table.lines])
    winners = _tab([["Cup", "Winner"], ["a", "Jean–Luc"], ["b", "—"], ["c", "Ann—Bo"], ["d", "Di… and Eve"], ["e", "3–2"]]).tables[0]
    assert [(line.cells[1].kind, line.cells[1].value) for line in winners.lines] == [(V_TEXT, "Jean–Luc"), (names.V_MARKER, "—"), (V_TEXT, "Ann—Bo"), (V_TEXT, "Di… and Eve"), (V_TEXT, "3–2")], [line.cells[1].kind for line in winners.lines]
    for text in ("————", "—–", "…-", "·"):
        table = farms(text)
        assert table.columns[1].kind == V_TEXT and {line.cells[1].kind for line in table.lines[1:4]} == {V_TEXT}, (text, table.columns[1].kind)


def test_a_year_of_dashes_is_a_line_of_its_list():
    """"How many years are listed?" was answered 4 for 5: "2020 | - | -", the year a cup was not held, was left out as the
    line a program prints between two counties is ("3 | . | . | ."), since years go up by one as those lines' numbers do
    (made-up sheets, 2026-12-26). A number says a line's place only where the first line has 1. From any other on it
    numbers a thing, a year, a room or a ticket, and its line is a record nothing more is known of, whichever dash it
    holds, two such lines and the list's last one too. Contrastive: the same list with its lines counted 1 to 5 beside the
    winners' names holds a spacer there. Negative: a rule of dashes drawn across is no year in either."""
    def cup(first, *without, mark="-"):
        lines = [[first + at, *((mark, mark) if at in without else pair)] for at, pair in enumerate((("Elm", 3), ("Ash", 4), ("Oak", 2), ("Fir", 5), ("Elm", 1)))]
        return [["Year", "Winner", "Goals"], *lines]

    def listed(rows):
        tables = _tab(rows).tables
        assert len(tables) == 1 and not tables[0].printed and tables[0].header_rows == (1,), (rows, [table.header_rows for table in tables])
        return [line.cells[0].value for line in tables[0].lines]
    for first, without, mark in ((2019, (1,), "-"), (2019, (1,), "—"), (2019, (1, 2), "–"), (2019, (4,), "-"), (101, (1,), "-"), (5, (3,), "..."), (0, (1,), "-")):
        assert listed(cup(first, *without, mark=mark)) == [first + at for at in range(5)], (first, without, mark, listed(cup(first, *without, mark=mark)))
    for mark in ("-", "—", "."):
        assert listed(cup(1, 1, mark=mark)) == [1, 3, 4, 5], (mark, listed(cup(1, 1, mark=mark)))
    for first in (1, 2019):
        header, *lines = cup(first)
        assert listed([header, lines[0], ["-----", "------", "-----"], *lines[1:]]) == [first + at for at in range(5)], first
    leeds = _tab([["Year", "Leeds", "York", "Bath"], [2001, 34, 19, 27], [2002, 41, 22, 25], [2003, "–", "–", "–"], [2004, 39, "—", 31], [2005, 44, 28, 36]]).tables[0]
    assert [line.cells[0].value for line in leeds.lines] == [2001, 2002, 2003, 2004, 2005] and [column.kind for column in leeds.columns] == [V_NUMBER] * 4, [column.kind for column in leeds.columns]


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


def _cells_under(table, name):
    """A column's cells, line by line, as the sheet's words; none where the table has no such column."""
    at = next((column.position for column in table.columns if column.name == name), None)
    return None if at is None else [line.cells[at].value if at in line.cells else None for line in (*table.lines, *table.printed)]


def test_a_sign_that_a_note_explains_is_its_lines_note():
    """The country column of a printed table holds "Belgium \\3" over "\\3 2004 data.", and "Which countries' numbers are
    really from 2004?" named all 29 countries: the sign was no part of any column (sa_12s1345, the generated sweep,
    2026-12-25). A sign counts only where a note opens with that very one."""
    names_in = ["Arvenia", "Belmark", "Corvia", "Dunmoor", "Estland"]
    for sign, note in (("\\3", "\\3 2004 data."), (" [6]", "[6] 2004 data."), (" (1)", "(1) 2004 data."), (" 3/", "3/ 2004 data."), ("*", "* 2004 data."), ("†", "† 2004 data."),
                       ("²", "² 2004 data."), (" a", "a Estimated."), ("5", "5 State figure.")):
        rows = [["Country", "Rate"], *[[f"{name}{sign}" if name in ("Belmark", "Estland") else name, 10.5 + at] for at, name in enumerate(names_in)], [], [note], ["All rates are for a hundred thousand people."]]
        table = _tab(rows).tables[0]
        words = note.split(" ", 1)[1]
        assert [c.name for c in table.columns] == ["Country", "Rate", "Country note"], (sign, [c.name for c in table.columns])
        assert _cells_under(table, "Country note") == [None, words, None, None, words], sign
        assert [line.cells[2].address for line in table.lines if 2 in line.cells] == ["A3", "A6"], "a note traces to the cell that carries its sign"
        # no note opens with it: the sign is the name's own
        assert [c.name for c in _tab([*rows[:-2], ["Source: the ministry of health"]]).tables[0].columns] == ["Country", "Rate"], sign
    # two signs on one name, and two notes in one cell
    table = _tab([["Site", "Visits"], ["Ash (1) (2)", 4], ["Bay (2)", 5], ["Cove", 6], ["Dell", 7], [], ["(1) Closed in March. (2) Opened in June."]]).tables[0]
    assert _cells_under(table, "Site note") == ["Closed in March. Opened in June.", "Opened in June.", None, None]


def test_the_figures_of_a_name_are_no_sign():
    """A digit a word ends in is a sign only where every such cell of its column has its note and no two cells differ in it
    alone: "Store1" and "Store2" are two stores, whatever the notes under the table are numbered."""
    notes = [[], ["1 Open on weekends."], ["2 Moved in May."]]
    for names_in in (["Store1", "Store2", "Store3", "Annex"], ["Table 1", "Table 2", "Form 1065", "Annex"], ["Ann Lee (18)", "Bo Day (1)", "Cy Fox (22)", "Di Kay"]):
        table = _tab([["Name", "Count"], *[[name, 10 + at] for at, name in enumerate(names_in)], *notes]).tables[0]
        assert [c.name for c in table.columns if c.name.endswith("note")] == [], names_in
    # one note on every line tells no line from another
    table = _tab([["Name", "Count"], *[[f"{name}*", 10 + at] for at, name in enumerate(("Ash", "Bay", "Cove"))], [], ["* Estimated."]]).tables[0]
    assert [c.name for c in table.columns] == ["Name", "Count"]


def test_a_figure_under_a_notes_sign_is_that_figure():
    """"13.1 e" over "e Estimated." was text: half a column of river heights was no number, and "which station had the
    highest" was read of the other half (a made-up sheet, 2026-12-25). Two figures may differ in their letters alone."""
    rows = [["Station", "2024", "2025"], ["Mill Creek", 12.5, "13.1 e"], ["Stone Brook", "8.4 e", 8.9], ["Pine River", 22.0, 21.7], ["Otter Creek", "6.3 p", "6.1p"], ["Long Fork", "15.2 e", "13.1 p"]]
    table = _tab([*rows, [], ["e Estimated."], ["p = provisional"]]).tables[0]
    assert [c.kind for c in table.columns[1:3]] == [V_NUMBER, V_NUMBER]
    assert _cells_under(table, "2024") == [12.5, 8.4, 22.0, 6.3, 15.2] and _cells_under(table, "2025") == [13.1, 8.9, 21.7, 6.1, 13.1]
    assert _cells_under(table, "2025 note") == ["Estimated.", None, None, "provisional", "provisional"]
    assert table.lines[0].cells[2].raw == "13.1 e", "the cell still shows what the sheet wrote"
    # no note says what the letters are: they stay as they were
    assert _cells_under(_tab(rows).tables[0], "2024")[1] == "8.4 e"


def test_what_titles_and_notes_say_is_kept_with_what_carries_their_signs():
    model = _tab([["Wood by region, November 2025"], ["[Numbers in thousands. Excludes the islands]"], ["Region", "Growing stock (2)", "Price [1]"], ["East (1)", 4, 5.5], ["West", 6, 7.5], ["North (1)", 8, 9.5], [],
                  ["(1) Only trees 5.0 inches across"], ["or larger, measured 4 1/2 feet up."], ["(2) Live trees."], ["[1] In dollars."], ["Release date: 9/30/2011"]])
    said = {one.text: (one.role, one.sign, one.cell.address, one.of) for one in model.said}
    assert said["Only trees 5.0 inches across or larger, measured 4 1/2 feet up."] == (NOTE, "1", "A8", ("East (1)", "North (1)")), "a sentence broken over two rows is one"
    assert said["Live trees."][3] == ("Growing stock (2)",) and said["In dollars."][1:] == ("1", "A11", ("Price [1]",)), "a header carries a sign too, and [1] is not (1)"
    assert said["Wood by region, November 2025"][0] == TITLE and "Release date: 9/30/2011" in said
    told = [one.text for one in statements(model.said)]
    assert "Numbers in thousands." in told and "Excludes the islands" in told, "each sentence by itself, without the bracket around them all"
    assert [one.text for one in statements(_tab([["Name", "Count"], ["a", 1], ["b", 2], [], ["Draft"], ["7"], ["Z Less than half a unit."]]).said)] == ["Z Less than half a unit."], "a word or a figure alone states nothing; a letter stands before what it means"


def test_the_things_a_note_states_are_its_dates_figures_and_words_after_a_label():
    for text, pieces in (("The payment reflects enrollments accepted through September 4, 2026.", ["September 4, 2026", "2026"]),
                         ("Includes only trees 5.0-inches in diameter or larger at 4 1/2 feet above the ground.", ["5.0", "5.0-inches", "4 1/2"]),
                         ("Release date: November 2023", ["November 2023", "2023"]), ("ODK - WORK AT THE DOCKS", ["WORK AT THE DOCKS"]), ("Datos al 31 de diciembre de 2023", ["31 de diciembre de 2023", "2023"]),
                         ("The levy raised $14 million in 2012 and 14.96% more later.", ["$14", "$14 million", "2012", "14.96%"]), ("Rates cover 1990 to 2009.", ["1990 to 2009", "1990", "2009"]),
                         ("P = present, V = vacation", ["present", "vacation"]), ("NO2 is measured under FY26-003.", []), ("Closed on Sundays.", [])):
        assert pieces_of(text) == pieces, (text, pieces_of(text))


SURVEY = [["Person", "Region", "Safe", "Likes it"], *[[f"R{at}", region, safe, likes] for at, (region, safe, likes) in enumerate(
    (("North", 1, 2), ("South", 4, 1), ("North", 2, 2), ("East", 5, 3), ("South", 1, 1), ("East", 3, 5), ("North", 1, 4)))]]


def test_a_column_of_codes_has_the_words_its_legend_spells_out():
    """"1 = strongly agree" stands under a survey, and "which region has the most people who strongly agree it is safe"
    counted the lines of 5, those who strongly disagree, at likely correct (a made-up survey, 2026-12-25)."""
    legend = [["1 = strongly agree"], ["2 = agree"], ["3 = neutral"], ["4 = disagree"], ["5 = strongly disagree"]]
    table = _tab([*SURVEY, [], *legend]).tables[0]
    assert [c.name for c in table.columns] == ["Person", "Region", "Safe", "Likes it", "Safe in words", "Likes it in words"]
    assert _cells_under(table, "Safe in words") == ["strongly agree", "disagree", "agree", "strongly disagree", "strongly agree", "neutral", "strongly agree"]
    assert [c.kind for c in table.columns[2:4]] == [V_NUMBER, V_NUMBER], "the codes stay the numbers they are"
    # a column of one line's legend, and each of two legends for the column it names
    members = [["ID", "Gender", "Plan", "Age"], ["a", 1, 2, 34], ["b", 2, 3, 51], ["c", 2, 1, 28], ["d", 1, 3, 45]]
    table = _tab([*members, [], ["Gender: 1 = male, 2 = female"], ["Plan: 1 = basic, 2 = plus, 3 = family"]]).tables[0]
    assert _cells_under(table, "Gender in words") == ["male", "female", "female", "male"] and _cells_under(table, "Plan in words") == ["plus", "family", "basic", "family"]
    assert _cells_under(_tab([*members, [], ["Male = 1, Female = 2"]]).tables[0], "Gender in words") == ["Male", "Female", "Female", "Male"], "the words before their code"
    assert [c.name for c in _tab([*members, [], ["1 = male, 2 = female"], ["1 = basic, 2 = plus, 3 = family"]]).tables[0].columns] == members[0], "a code spelled out two ways is spelled out neither way"
    # the label of a total line is no value of the column
    table = _tab([["Code", "Region", "Count"], ["M", "North", 5.0], ["F", "North", 7.0], ["M", "South", 3.0], ["F", "South", 9.0], ["Total", "", 24.0], [], ["M = male"], ["F = female"]]).tables[0]
    assert [line.role for line in table.printed] == [TOTAL] and _cells_under(table, "Code in words") == ["male", "female", "male", "female", None]


def test_a_count_is_no_code_for_being_one_of_the_legends_numbers():
    legend = [[], ["1 = strongly agree"], ["2 = agree"], ["3 = neutral"]]
    names_of = lambda rows: [c.name for c in _tab([*rows, *legend]).tables[0].columns]
    assert names_of([["Person", "Children"], ["a", 1], ["b", 2], ["c", 0], ["d", 3]]) == ["Person", "Children"], "0 is none of the legend's"
    assert names_of([["Person", "Score"], ["a", 1.5], ["b", 2], ["c", 3], ["d", 1]]) == ["Person", "Score"]
    # notes numbered as footnotes are spell out no code
    assert [c.name for c in _tab([["Person", "Children"], ["a", 1], ["b", 2], ["c", 1], [], ["1 Includes adopted children."], ["2 As of June."]]).tables[0].columns] == ["Person", "Children"]
    # nor do the footnotes of headings, however they are written: the same lines spell out codes where nothing carries their signs
    counts = [["a", 1, 2], ["b", 2, 1], ["c", 1, 1], [], ["1: Includes adopted children."], ["2: As of June."]]
    assert [c.name for c in _tab([["Person", "Children (1)", "Pets (2)"], *counts]).tables[0].columns] == ["Person", "Children (1)", "Pets (2)"]
    assert "Children in words" in [c.name for c in _tab([["Person", "Children", "Pets"], *counts]).tables[0].columns]
    # a month's roster: more columns of codes than their words would help
    days = [f"D{at}" for at in range(1, 15)]
    rows = [["Name", *days], *[[name, *["P" if (at + k) % 3 else "V" for at in range(14)]] for k, name in enumerate(("Ash", "Bay", "Cove", "Dell"))], [], ["P = present, V = vacation"]]
    assert [c.name for c in _tab(rows).tables[0].columns] == ["Name", *days]


def test_the_lines_that_close_a_table_of_words_after_a_gap_are_its_notes():
    """A roster of codes holds no figure, and the legend under it, "P = present, V = vacation", was one more person: 7 on a
    roster of 6 (a made-up sheet, 2026-12-25). A table with figures ends where they do."""
    people = [["Name", "Mon", "Tue", "Wed"], ["Ash", "P", "V", "P"], ["Bay", "P", "P", "P"], ["Cove", "V", "P", "P"], ["Dell", "P", "P", "V"]]
    model = _tab([*people, [], ["P = present, V = vacation"], ["Ask the front desk for changes."]])
    assert [line.row for line in model.tables[0].lines] == [2, 3, 4, 5] and _roles(model)[7] == NOTE and _roles(model)[8] == NOTE
    assert _cells_under(model.tables[0], "Tue in words") == ["vacation", "present", "present", "present"]
    # directly under the last line it may be a person of whom nothing else is known
    assert [line.row for line in _tab([*people, ["Elm"]]).tables[0].lines] == [2, 3, 4, 5, 6]
    # a list of one or two columns holds lines of one cell of its own
    rows = [["Name", "Team"], ["Ash", "Red"], ["Bay", "Blue"], ["Cove", "Red"], [], ["Dell"]]
    assert 6 in [line.row for table in _tab(rows).tables for line in table.lines]


def _table(rows, *, typed=None, times=None, formats=None):
    """The one table of a one-tab workbook; ``typed`` and ``times`` (by sheet column, counted from 1) as its loading read them."""
    tab = {"name": "Sheet1", "rows": rows, **({"columnFormats": [{"f": form} for form in formats]} if formats else {})}
    model = compile_workbook(workbook_from_json({"name": "book", "tabs": [tab]}), typed, times={"Sheet1": times} if times else None)
    (table,) = model.tabs[0].tables
    return table


def _cells(table, name, lines=None):
    """What a column's cells hold, line by line (None: an empty cell), and the column."""
    column = next(column for column in table.columns if column.name == name)
    return [line.cells[column.position].value if column.position in line.cells else None for line in (table.lines if lines is None else lines)], column


SHIFTS = [["Date", "In", "Out", "Hours"], ["2/16/2023", "4:12", "8:02", "3:50"], ["2/20/2023", "4:15", "8:10", "3:55"], ["2/21/2023", "4:07", "8:20", "4:13"], ["3/1/2023", "4:10", "8:31", "4:21"]]


def _set_apart(rows, groups=None):
    """({a record's label: what it stands under}, {a total's label: what it stands under}) of a one-tab workbook's one table, by row."""
    model = compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]}), groups={"Sheet1": groups} if groups else None)
    (table,) = model.tabs[0].tables
    return tuple([(line.label, line.section) for line in lines] for lines in (table.lines, table.printed))


def test_a_december_among_months_is_a_month_and_among_seasons_a_season():
    """"2011-12" is the month after "2011-11" and the season after "2010-11": a series of months read its December as a line
    with a key of another kind, a total left out of every sum (2026-12-25). The other cells of its column say which."""
    sales = [["Month", "Sales"], *([f"2011-{at:02d}", 5.0 + at] for at in range(9, 13)), ["2012-01", 6.0], ["2012-02", 4.0]]
    held, column = _cells(_table(sales), "Month")
    assert held == ["2011-09", "2011-10", "2011-11", "2011-12", "2012-01", "2012-02"]
    assert [line.cells[0].period.start for line in _table(sales).lines] == ["2011-09-01", "2011-10-01", "2011-11-01", "2011-12-01", "2012-01-01", "2012-02-01"]
    seasons = _table([["Season", "Goals"], ["2009-10", 5.0], ["2010-11", 7.0], ["2011-12", 9.0], ["2012-13", 11.0]])
    assert [line.cells[0].period for line in seasons.lines] == [None] * 4


def test_a_month_of_the_calendars_last_year_is_a_month_and_one_of_no_year_a_text():
    """"9999-12" stands in a column of months for no end, and beside "2020-12", which may be a season too, no question over its
    sheet was answered: its loading made a month of it and found none, for the calendar was read to the year 9998 (made-up
    sheets, 2026-12-29). A month of the last year is one, and one of the year 0, which the calendar lacks, stays the text it is.
    So with a day counted from 1904: past the calendar's last day it is no date, where it ended the loading in an error."""
    from engine.sheet.values import serial_to_date
    plans = [["Plan", "Review", "Seats"], ["Basic", "2021-03", 40.0], ["Team", "2022-07", 25.0], ["Forever", "9999-12", 10.0], ["Trial", "2020-12", 60.0], ["Partner", "2022-11", 15.0], ["Old", "0001-01", 5.0]]
    spans = lambda rows: [line.cells[1].period and (line.cells[1].period.start, line.cells[1].period.end) for line in _table(rows).lines]     # noqa: E731
    assert spans(plans) == [("2021-03-01", "2021-03-31"), ("2022-07-01", "2022-07-31"), ("9999-12-01", "9999-12-31"), ("2020-12-01", "2020-12-31"), ("2022-11-01", "2022-11-30"), ("0001-01-01", "0001-01-31")]
    assert spans([*plans[:3], ["Never", "0000-01", 10.0], *plans[4:6]]) == [("2021-03-01", "2021-03-31"), ("2022-07-01", "2022-07-31"), None, ("2020-12-01", "2020-12-31"), ("2022-11-01", "2022-11-30")]
    assert [str(serial_to_date(serial, epoch)) for serial, epoch in ((2958465, False), (2958466, False), (2957003, True), (2957004, True), (45000, False), (43538, True), (-1, True))] == [
        "9999-12-31", "None", "9999-12-31", "None", "2023-03-15", "2023-03-15", "None"]


def test_a_total_over_its_one_part_is_a_total_where_others_have_two():
    """"Alaska" over its one kind of mine, "Surface", is that kind's total as "Alabama" is over two, and was a record beside
    it, its tons twice in every sum: a line no arithmetic of its own tells from its neighbour. The parts are the labels
    that stand under two totals or more. Contrastive: the same line over a label that is no such part, or over figures
    that are not its own, is a record of the list."""
    mines = [["Mine", "Mines", "Tons"], ["Alabama", 12, 7349.5], ["Underground", 8, 4210.2], ["Surface", 4, 3139.3], ["Alaska", 1, 1177.4], ["Surface", 1, 1177.4],
             ["Colorado", 9, 9012.6], ["Underground", 6, 8011.4], ["Surface", 3, 1001.2]]
    records, printed = _set_apart(mines)
    assert printed == [("Alabama", ()), ("Alaska", ()), ("Colorado", ())]
    assert records == [("Underground", ("Alabama",)), ("Surface", ("Alabama",)), ("Surface", ("Alaska",)), ("Underground", ("Colorado",)), ("Surface", ("Colorado",))]
    for at, other in ((5, ["Placer", 1, 1177.4]), (5, ["Surface", 1, 1064.8])):
        records, printed = _set_apart([other if row == at else line for row, line in enumerate(mines)])
        assert ("Alaska", ()) in records and [label for label, _section in printed] == ["Alabama", "Colorado"], (records, printed)


def test_a_county_over_its_two_parts_names_them_and_the_towns_of_one():
    """A year's lines hold a county, its unincorporated and its incorporated part, and the towns of that ("Adams County",
    a list of building permits): the names the loading reads as standing for others each name the lines they add up, the
    towns both, a part the county alone. Contrastive: read of none, only what the arithmetic ties is set apart."""
    rows = [["Year", "Place", "Permits", "Units"]]
    for year, towns in ((2020, ((3, 5), (4, 7), (6, 11))), (2021, ((2, 4), (5, 9), (7, 12))), (2022, ((8, 13), (9, 17), (1, 2)))):
        permits, units = (sum(town[at] for town in towns) for at in (0, 1))
        rows += [[year, "Adams County", permits + 10, units + 21], [year, "Unincorporated Adams County", 10, 21], [year, "Incorporated Adams County", permits, units],
                 *([year, name, *town] for name, town in zip(("Hull", "York", "Bern"), towns))]
    records, printed = _set_apart(rows, {2: {f"{part}Adams County": 0.95 for part in ("", "Unincorporated ", "Incorporated ")}})
    assert records == [(name, ("Adams County", "Incorporated Adams County")) for _year in range(3) for name in ("Hull", "York", "Bern")]
    assert printed == [("Adams County", ()), ("Unincorporated Adams County", ("Adams County",)), ("Incorporated Adams County", ("Adams County",))] * 3
    assert len(_set_apart(rows)[0]) > 9


def test_a_total_whose_code_says_its_name_again_is_beside_the_lines_of_every_code():
    """"COLORADO STATE" stands under county code 0, a code no other line has, so by its year and its code it is alone: the
    code says the state again. Its lines stand beside those of its year, whether or not their births add up to its own.
    Contrastive: a name the loading does not read so stays a record."""
    rows = [["Year", "Code", "Name", "Births"]]
    for year, births in ((2019, (31, 22, 17)), (2020, (33, 25, 14)), (2021, (36, 21, 19))):
        rows += [[year, 0, "COLORADO STATE", sum(births) + 6], *([year, code, name, held] for (code, name), held in zip(((1, "HULL"), (5, "HULL"), (5, "YORK")), births))]     # one town's name under two codes
    records, printed = _set_apart(rows, {3: {"COLORADO STATE": 0.95}})
    assert [label for label, _section in records] == ["HULL", "HULL", "YORK"] * 3 and [label for label, _section in printed] == ["COLORADO STATE"] * 3
    assert len(_set_apart(rows)[0]) == 12 and not _set_apart(rows)[1]


def test_a_line_at_the_end_that_adds_up_every_record_of_one_kind_is_a_total():
    """"Unincorporated State Total" closes a list whose kinds stand mixed, so it adds up no run of lines, and was a record of
    its own: every place of one kind adds up to it. Contrastive: with one figure off by one it is a record."""
    rows = [["Place", "Kind", "Permits", "Units"], ["Hull", "town", 132, 2415], ["Moor", "rural", 87, 1263], ["York", "town", 241, 3172], ["Fell", "rural", 64, 954], ["Bern", "town", 118, 2093],
            ["Glen", "rural", 73, 1187], ["Cove", "town", 209, 2871], ["Dale", "rural", 52, 846]]
    total = ["Outside any town", None, 87 + 64 + 73 + 52, 1263 + 954 + 1187 + 846]
    records, printed = _set_apart([*rows, total])
    assert [label for label, _section in printed] == ["Outside any town"] and len(records) == 8, (records, printed)
    records, printed = _set_apart([*rows, [*total[:3], total[3] + 40]])
    assert not printed and len(records) == 9, (records, printed)


def test_a_time_on_the_day_a_program_counts_from_is_that_time():
    """A sheet's program keeps a time as a part of a day, so an importer writes 4:08 as "1899-12-31T04:08:00.000" and the
    whole workbook as 0.1722 under a time format. Read as dates, a timesheet's clock-ins and its hours were one day of
    1899 on every line: "how many shifts came in under 4 hours" was answered 74 for 10 (the generated sweep, 2026-12-25)."""
    day = "1899-12-31T{}:00.000"
    imported = _table([["Date", "In", "Hours"], ["2023-02-16", day.format("16:12"), day.format("03:50")], ["2023-02-20", day.format("16:15"), day.format("03:55")],
                       ["2023-02-21", day.format("16:07"), "1899-12-31"], ["2023-03-01", day.format("16:10"), "1900-01-01T06:15:00.000"]])
    assert _cells(imported, "In")[0] == ["16:12", "16:15", "16:07", "16:10"] and _cells(imported, "Hours")[0] == ["3:50", "3:55", "0:00", "30:15"], "a day alone is no time, a day later 24 hours more"
    assert _cells(imported, "Date")[1].kind == DATE and _cells(imported, "Date")[0][0] == "2023-02-16", "the days themselves stay days"
    whole = _table([["Date", "In", "Hours"], [44973, 0.675, 0.159722222222222], [44977, 0.677083333333333, 0.163194444444444], [44978, 0.671527777777778, 1.26041666666667], [44986, 0.673611111111111, 0]],
                   formats=("m/d/yyyy", "h:mm", "[h]:mm"))
    assert _cells(whole, "In")[0] == ["16:12", "16:15", "16:07", "16:10"] and _cells(whole, "Hours")[0] == ["3:50", "3:55", "30:15", "0:00"]
    assert _cells(whole, "Hours")[1].times == names.IN_HOURS, "a format that counts hours past a day says a length"
    # a 1904 workbook counts from another day; a column where one time has seconds writes them in every one
    later = _table([["Run", "Took"], ["a", "1904-01-01T01:02:03.000"], ["b", "1904-01-01T01:02:00.000"], ["c", "1904-01-02T00:30:00.000"]])
    assert _cells(later, "Took")[0] == ["1:02:03", "1:02:00", "24:30:00"]
    # what is no time: days of those years a sheet of history writes, and a day and its time
    history = _table([["Event", "Day"], ["a", "1899-12-31"], ["b", "1901-05-02"], ["c", "1899-11-03"]])
    assert _cells(history, "Day")[0] == ["1899-12-31", "1901-05-02", "1899-11-03"] and _cells(history, "Day")[1].kind == DATE
    moments = _table([["Call", "At"], ["a", "2023-02-16T04:12:00.000"], ["b", "2023-02-17T05:12:00.000"], ["c", "2023-02-18T00:00:00.000"]])
    assert _cells(moments, "At")[1].kind == DATE


def test_what_a_columns_times_say_is_its_clocks_mark_its_format_or_the_loadings_reading():
    """"4:08" is an hour of the day, hours worked or a race's minutes: twelve-hour marks say the first, "[h]:mm" the second,
    and of any other the workbook's loading reads it (closed.times_said); until it does, nothing is said."""
    unsaid = _table(SHIFTS)
    assert [column.times for column in unsaid.columns] == ["", "", "", ""] and [column.kind for column in unsaid.columns] == [DATE, "text", "text", "text"]
    said = _table(SHIFTS, times={2: TimesRead(names.OF_DAY), 3: TimesRead(names.OF_DAY, since=2), 4: TimesRead(names.IN_HOURS)})
    assert [column.times for column in said.columns] == ["", names.OF_DAY, names.OF_DAY, names.IN_HOURS], "and no column of lengths beside the one the sheet has"
    marked = _table([["Client", "At"], ["a", "9:00 AM"], ["b", "1:30 PM"], ["c", "11:15 AM"]])
    assert _cells(marked, "At")[1].times == names.OF_DAY
    # a score or a ratio is no time, and neither is a column two of whose cells look like one
    assert _table([["Game", "Score"], ["a", "3-2"], ["b", "4-1"], ["c", "2-2"]]).columns[1].times == ""
    assert _table([["Item", "Code"], ["a", "4:08"], ["b", "7:10"], ["c", "x"], ["d", "y"], ["e", "z"]], times={2: TimesRead(names.OF_DAY)}).columns[1].times == ""


def test_a_time_with_a_word_or_a_sign_behind_it_is_that_time_where_its_column_shows_it():
    """"1:20:34 PB" among a walker's times was no time, and "how many times did they finish in under an hour and 25 minutes"
    lost the fastest (WikiTableQuestions csv/203-csv/734.csv, 2026-12-25). A word behind a time may be the half of the day
    in some language, so it is read past only where the sheet shows it is not."""
    from engine.sheet.compiler import times_in
    from engine.sheet.values import clock_seconds, column_times, duration_seconds, twelve_hours
    walks = _table([["Year", "Time"], ["1999", "1:25:23"], ["2001", "1:22:10"], ["2002", "1:21:21"], ["2003", "1:20:34 PB"], ["2004", "1:24:42 (WR)"], ["2005", "1:28:01†"], ["2006", "DQ"]])
    held = times_in(walks.columns[1], walks.lines)
    assert [held.get(line.row) for line in walks.lines] == [5123.0, 4930.0, 4881.0, 4834.0, 5082.0, 5281.0, None]
    assert _cells(walks, "Time")[0][3:6] == ["1:20:34 PB", "1:24:42 (WR)", "1:28:01†"], "the word says something of its line, and is still shown"
    # by the twelve-hour clock the half of the day is told, whatever follows it; past 13:00 a word is no half of it
    zoned = _table([["Game", "Start"], ["a", "7:00 pm EDT"], ["b", "12:30 p.m. EDT"], ["c", "8 pm EST"], ["d", "Bye"]])
    assert _cells(zoned, "Start")[1].times == names.OF_DAY and times_in(zoned.columns[1], zoned.lines) == {2: 68400.0, 3: 45000.0, 4: 72000.0}
    assert (twelve_hours("7:00 pm EDT"), twelve_hours("7:00 pm"), twelve_hours("7:00"), twelve_hours("7:00 h")) == ("7:00 pm", "7:00 pm", None, None)
    assert column_times(["20:00 h", "9:30 h", "19:15 h"], clock_seconds) == [72000.0, 34200.0, 69300.0]
    # what may tell the half of the day, an agenda's items, the clock's own "p", a second time, a time that is a part of a name
    for unread in (["8:15 SA", "3:15 CH", "9:00 SA", "4:30 CH"], ["9:00 Break", "14:00 Talk", "15:00 Lunch", "16:00 End"], ["8:15a", "3:15p", "9:00 P"], ["17:24.4 17:17.3", "17:22.6 17:16.2"], ["7:15 to Leeds", "8:15 to York"]):
        assert column_times(unread, clock_seconds) == [None] * len(unread) == column_times(unread, duration_seconds), unread
    # and the start and end of a shift may have one
    both = {2: TimesRead(names.OF_DAY), 3: TimesRead(names.OF_DAY, since=2)}
    rota = _table([["Clerk", "In", "Out"], ["Ann", "9:00", "17:00*"], ["Bo", "8:30", "12:30"], ["Cy", "10:15 (late)", "18:15"]], times=both)
    assert _cells(rota, "Out − In")[0] == ["8:00", "4:00", "8:00"]


def test_seconds_alone_are_times_beside_minutes_and_seconds():
    """A runner's times "57.73", "59.90" and "1:01.20" were figures with one stray text: the slowest was 59.90, and "how
    many relay runs were under 3 minutes 5 seconds" had nothing to count (WikiTableQuestions csv/204-csv/622.csv,
    2026-12-25). Where the longer times write a part of a second, the figures under sixty are seconds."""
    from engine.sheet.compiler import times_in
    runs = _table([["Skier", "Run 1"], ["Ann", "57.73"], ["Bo", "1:01.20"], ["Cy", "59.90"], ["Di", 58.5], ["Ed", "1:00.02"]])
    texts, column = _cells(runs, "Run 1")
    assert texts == ["57.73", "1:01.20", "59.90", "58.5", "1:00.02"] and column.kind == "text"
    assert [round(times_in(column, runs.lines)[line.row], 2) for line in runs.lines] == [57.73, 61.2, 59.9, 58.5, 60.02]
    # a time's figure is the time: no column of figures beside it ("Run 1 #1", WikiTableQuestions csv/204-csv/439.csv), as an amount with words behind it has
    sled = _table([["Crew", "Run 1", "Fee"], ["Ann", "57.39", "12 paid"], ["Bo", "57.26 TR", "15 due"], ["Cy", "58.17", "11 paid"], ["Di", "1:00.09", "14 due"], ["Ed", "59.57", "19 paid"]])
    assert [column.name for column in sled.columns if column.name.startswith("Run")] == ["Run 1"] and any(column.col < 0 for column in sled.columns), [column.name for column in sled.columns]
    # minutes beside minutes and seconds, a figure of sixty or more, whole figures, and a column with no such time stay figures
    for kept in ([44.0, "40:39", 41.5, "36:41", 12.0], [57.73, "1:01.20", 71.5, 58.5, 59.9], [44.0, "1:01.2", 41.0, 42.0, 12.0], [57.73, 59.9, 58.5, 57.1, 58.2], [57.73, "1:01.20", "DNF", "DNF", "DNS"]):
        cells = [line.cells[1].kind for line in _table([["Name", "Value"], *([f"n{at}", value] for at, value in enumerate(kept))]).lines]
        assert cells == [V_TEXT if isinstance(value, str) else V_NUMBER for value in kept], kept


def test_a_long_list_of_times_is_read_line_by_line():
    """The rule for a total line of times added up all the lines over each line: 30,000 calls took minutes to compile where
    they had taken 13 seconds (a made-up call log, 2026-12-25). Each line's times are looked at once."""
    from engine.sheet.compiler import _times_added_up

    class Counted(dict):
        looked = 0

        def __contains__(self, key):
            type(self).looked += 1
            return super().__contains__(key)

        def __getitem__(self, key):
            type(self).looked += 1
            return super().__getitem__(key)
    calls = _table([["Agent", "Length"], *([f"Agent {at % 7}", f"{at % 9}:{at * 7 % 60:02d}"] for at in range(400))])
    column = next(column for column in calls.columns if column.name == "Length")
    lines = [line for line in calls.lines if column.position in line.cells]
    held = Counted((line.row, 60.0 * (at % 9 + 1)) for at, line in enumerate(lines))
    assert len(lines) == 400 and _times_added_up(calls.columns, lines, {column.position: held}) == set()
    assert Counted.looked <= 3 * len(lines), Counted.looked
    lines[-1].cells = {column.position: lines[-1].cells[column.position]}
    held[lines[-1].row] = sum(seconds for row, seconds in held.items() if row != lines[-1].row)
    assert _times_added_up(calls.columns, lines, {column.position: held}) == {lines[-1].row}, "the line that adds them up is still found"


def test_the_time_between_a_start_and_an_end_is_a_column_of_lengths():
    """"How long was the longest shift" of a rota that writes starts and ends asks for a figure no cell holds. An end
    before its start is the next day's, "22:00" to "6:00" eight hours; where the clock counts twelve hours, so is "9:00"
    to "5:00" (made-up rotas, 2026-12-25)."""
    both = {2: TimesRead(names.OF_DAY), 3: TimesRead(names.OF_DAY, since=2)}
    night = _table([["Nurse", "Start", "End"], ["Ann", "8:00", "16:30"], ["Bo", "22:00", "6:00"], ["Cy", "14:15", "22:15"]], times=both)
    lengths, column = _cells(night, "End − Start")
    assert lengths == ["8:30", "8:00", "8:00"] and (column.times, column.col) == (names.IN_HOURS, -1)
    assert _cells(_table([["Clerk", "In", "Out"], ["Ann", "9:00", "5:00"], ["Bo", "8:30", "12:30"], ["Cy", "10:15", "6:15"]], times=both), "Out − In")[0] == ["8:00", "4:00", "8:00"]
    # none where the sheet writes the length itself, as a time or as hours, nor where no end is said to follow a start
    assert "Out − In" not in [column.name for column in _table(SHIFTS, times={**both, 4: TimesRead(names.IN_HOURS)}).columns]
    hours = [["Clerk", "In", "Out", "Hours"], ["Ann", "9:00", "17:00", 8.0], ["Bo", "8:30", "12:45", 4.25], ["Cy", "10:15", "18:15", 8.0]]
    assert "Out − In" not in [column.name for column in _table(hours, times=both).columns]
    assert len(_table([["Clerk", "In", "Out"], ["Ann", "9:00", "17:00"], ["Bo", "8:30", "12:30"], ["Cy", "10:15", "18:15"]], times={2: TimesRead(names.OF_DAY), 3: TimesRead(names.OF_DAY)}).columns) == 3


def test_the_time_between_two_moments_of_a_line_is_a_column_of_lengths():
    """"Which job took the longest" over starts and ends that write their day ("2024-02-10 09:15") was counted in days, all 0
    but the one that ran past midnight (made-up jobs, 2026-12-26). Two columns of moments have the length between them as a
    column of its own, as two of times of day have: over midnight, over a leap day's month end and over two days and more,
    to the second where a cell writes one, whichever way the sheet writes its days.
    Contrastive: an end that writes its day is no other day's, so one typed before its start gives its line no length, where
    "22:00" to "6:00" ends the next day; nor does a cell of a day alone. Negative: no such column without the loading's
    word that one is the other's start, of fewer than three such lines, of a column of days alone, of midnights or mostly of
    them, or where the sheet writes those lengths itself, as times or as hours (a column of other times is none of them)."""
    from engine.sheet.values import stamp_seconds
    since, head, name = {3: TimesRead(since=2)}, ["Job", "Started", "Ended"], "Ended − Started"
    jobs = [head, ["j1", "2024-02-10 09:15", "2024-02-10 17:40"], ["j2", "2024-02-10 08:30", "2024-02-10 08:05"], ["j3", "2024-02-10 18:05", "2024-02-11 02:00"], ["j4", "2024-02-29 22:30", "2024-03-01 01:45"],
            ["j5", "2024-02-12", "2024-02-12 10:00"], ["j6", "2024-02-13 07:00", ""], ["j7", "2024-02-14 09:00", "2024-02-16 10:45"]]
    lengths, column = _cells(_table(jobs, times=since), name)
    assert lengths == ["8:25", None, "7:55", "3:15", None, None, "49:45"] and (column.times, column.col, column.of) == (names.IN_HOURS, -1, (2, 1)), (lengths, column)
    written = {"American": ("2/10/2024 9:15 AM", "2/10/2024 5:40 PM", "2/10/2024 11:30 PM", "2/11/2024 12:05 AM", "2/29/2024 12:00 PM", "3/1/2024 1:45 PM"),
               "German": ("10.02.2024 09:15", "10.02.2024 17:40", "10.02.2024 23:30", "11.02.2024 00:05", "29.02.2024 12:00", "01.03.2024 13:45"),
               "serial days": (45332.385416666664, 45332.73611111111, 45332.979166666664, 45333.00347222222, 45351.5, 45352.572916666664)}
    for way, cells in written.items():
        table = _table([head, *([f"j{at}", *cells[2 * at:2 * at + 2]] for at in range(3))], times=since, formats=["General", *["yyyy-mm-dd hh:mm"] * 2] if way == "serial days" else None)
        assert _cells(table, name)[0] == ["8:25", "0:35", "25:45"], (way, _cells(table, name)[0])
    seconds = [head, ["j1", "2024-02-10 09:15:30", "2024-02-10 17:40:00"], ["j2", "2024-02-10 08:30:00", "2024-02-10 08:30:09"], ["j3", "2024-02-10 18:05:00", "2024-02-11 02:00:00"]]
    assert _cells(_table(seconds, times=since), name)[0] == ["8:24:30", "0:00:09", "7:55:00"]
    legs = [["Job", "Asked", "Started", "Ended"], *([f"j{at}", asked, *row[1:]] for at, (asked, row) in enumerate(zip(("2024-02-09 16:00", "2024-02-10 17:35", "2024-02-29 22:25"), (jobs[1], jobs[3], jobs[4]))))]
    legs = _table(legs, times={3: TimesRead(since=2), 4: TimesRead(since=3)})
    assert _cells(legs, "Started − Asked")[0] == ["17:15", "0:30", "0:05"] and _cells(legs, name)[0] == ["8:25", "7:55", "3:15"], "each end after its own start"
    # none: where nothing says so, of too few or too little, and where the sheet has them
    cut = lambda places, end="": [[f"{cell[:10]}{end}" if line and at in places and cell else cell for at, cell in enumerate(row)] for line, row in enumerate(jobs)]     # noqa: E731
    whole = [jobs[at] for at in (1, 3, 4, 7)]
    dayed = [["a", "2024-03-02", "2024-03-02 09:00"], ["b", "2024-03-03", "2024-03-03 09:00"], ["c", "2024-03-04", "2024-03-04 09:00"], ["d", "2024-03-05", "2024-03-05 09:00"]]
    took = lambda head_, cells: [[*head, head_], *([*row, cell] for row, cell in zip(whole, cells))]     # noqa: E731
    for title, rows, times, held in (("nothing said", jobs, None, False), ("two lines", [head, *whole[:2], jobs[6]], since, False), ("days alone", cut((1, 2)), since, False), ("starts by the day", cut((1,)), since, False), ("midnights", cut((1, 2), " 00:00"), since, False),
                                     ("half its days alone", [head, *whole[:3], *dayed[:3]], since, True), ("most of its days alone", [head, *whole[:3], *dayed], since, False),
                                     ("as times", took("Took", ("8:25", "7:55", "3:15", "49:45")), {**since, 4: TimesRead(names.IN_HOURS)}, False), ("as hours", took("Hours", (8.42, 7.92, 3.25, 49.75)), since, False),
                                     ("other times", took("Break", ("0:25", "0:55", "0:15", "1:45")), {**since, 4: TimesRead(names.IN_HOURS)}, True)):
        assert (name in [column.name for column in _table(rows, times=times).columns]) is held, title
    # the time a day's cell writes after it, in seconds after midnight; none of a day alone, or with a word after the time
    for raw, read in {"2024-02-10 09:15": 33300, "2024-02-10T17:23:11": 62591, "2024-02-10T17:23:11.250Z": 62591, "1/7/2023 5:59 PM": 64740, "1/7/2023 12:05 am": 300, "2024-02-10 17:23 +02:00": 62580, 45332.385416666664: 33300, 45332.99999999: 86399,
                      "2024-02-10": None, 45332: None, "2024-02-10 24:00": None, "2024-02-10 9:75": None, "2024-02-10 17:23 late": None, None: None, True: None}.items():
        assert stamp_seconds(raw) == read, (raw, stamp_seconds(raw))


def test_a_line_whose_times_are_those_over_it_added_up_is_a_total():
    """Times are texts to the lines' own arithmetic, so "Total | | | 26:40" under a week's hours was one more shift: it
    doubled every total and was the longest shift of all (made-up timesheets, 2026-12-25)."""
    said = {2: TimesRead(names.IN_HOURS)}
    week = [["Day", "Hours", "Note"], ["Mon", "8:05", "a"], ["Tue", "7:55", "b"], ["Wed", "9:25", "c"]]
    summed = _table([*week, ["Total", "25:25"]], times=said)
    assert [line.label for line in summed.lines] == ["Mon 8:05 a", "Tue 7:55 b", "Wed 9:25 c"] and [line.label for line in summed.printed] == ["Total"]
    # one more shift, longer than any, is a record: 25:24 is not what the lines over it come to
    assert len(_table([*week, ["Thu", "25:24", "d"]], times=said).lines) == 4


def test_a_date_with_a_mark_on_it_is_that_date():
    """"11/09/2013*" is a day a note speaks of. One such cell left its column's day a text, and a season's games that a note
    marks were all of December's: "how many games in December 2013" was answered 0 for 6 (2026-12-25)."""
    games = _table([["Date", "Opponent"], ["11/02/2013", "Leeds"], ["11/09/2013*", "York"], ["12/07/2013*", "Hull"], ["12/14/2013", "Bath"]])
    column = games.columns[0]
    assert column.kind == DATE and [line.cells[0].period.start for line in games.lines] == ["2013-11-02", "2013-11-09", "2013-12-07", "2013-12-14"]
    assert games.lines[1].cells[0].raw == "11/09/2013*", "the mark is still shown"
    # one dated remark in a column of others is no column of dates, and a year with a mark is a figure
    notes = _table([["Item", "Remark"], ["a", "late"], ["b", "5/2/2014*"], ["c", "lost"], ["d", "ok"]])
    assert notes.columns[1].kind == "text" and notes.lines[1].cells[1].kind == V_TEXT


def test_a_columns_days_stand_in_the_order_its_cells_show():
    """A list of May's orders held 16 May beside 5 April: each of "16/05/2026" and "04/05/2026" was read by itself, month
    first wherever it could be, so "how many were placed in May" missed the month's first twelve days with no warning (13
    of the 29 such columns of WikiTableQuestions' tables are day first, 2026-12-25)."""
    def days(*columns, typed=None):
        table = _table([[f"Day {at}" for at in range(len(columns))] + ["Order"], *([*line, f"order {at}"] for at, line in enumerate(zip(*columns)))], typed=typed)
        return [[line.cells[at].period.start for line in table.lines] for at in range(len(columns))]
    assert days(["16/05/2026", "04/05/2026", "11/06/2026"]) == [["2026-05-16", "2026-05-04", "2026-06-11"]]
    assert days(["4.5.26 08:41", "16.5.26 9:05", "11.6.26 17:30"]) == [["2026-05-04", "2026-05-16", "2026-06-11"]], "whatever time follows the day"
    marked = _table([["Day", "Order"], ["16/05/2026", "a"], ["04/05/2026*", "b"], ["11/06/2026", "c"]]).lines[1].cells[0]
    assert marked.period.start == "2026-05-04" and marked.value == marked.raw == "04/05/2026*", "a mark is no part of the day, and stays shown"
    # a column that shows no order takes the one its table's other days show; one cell typed the other way turns no column
    assert days(["01/02/2026", "02/02/2026", "03/02/2026"], ["13/02/2026", "05/03/2026", "28/02/2026"]) == [["2026-02-01", "2026-02-02", "2026-02-03"], ["2026-02-13", "2026-03-05", "2026-02-28"]]
    assert days(["16/05/2026", "04/05/2026", "05/25/2026", "28/05/2026"]) == [["2026-05-16", "2026-05-04", "2026-05-25", "2026-05-28"]]
    # contrastive: a column that puts the month first stays; two columns that show two orders are each read in their own and tell a third none
    assert days(["05/16/2026", "05/04/2026", "06/11/2026"]) == [["2026-05-16", "2026-05-04", "2026-06-11"]]
    assert days(["16/05/2026", "04/05/2026"], ["05/16/2026", "05/04/2026"], ["04/05/2026", "05/05/2026"]) == [["2026-05-16", "2026-05-04"], ["2026-05-16", "2026-05-04"], ["2026-04-05", "2026-05-05"]]
    # negative: with nothing to show it a day is month first, and what the loading read of a cell stands
    assert days(["04/05/2026", "05/05/2026", "06/05/2026"]) == [["2026-04-05", "2026-05-05", "2026-06-05"]]
    assert days(["04/05/2026", "05/05/2026", "06/05/2026"], typed={"04/05/2026": "2026-05-04", "06/05/2026": "2026-05-06"}) == [["2026-05-04", "2026-05-05", "2026-05-06"]]
    assert days(["2026-05-04", "2026-05-16", "2026-06-11"]) == [["2026-05-04", "2026-05-16", "2026-06-11"]]


def test_a_lines_own_name_follows_a_day_read_again():
    """"05/03/2024 | bo" of a sheet that writes the day first stood on 5 March and was still called "2024-05-03 bo", the
    name it had been given while its day was read month first, so a reading that names the line by its label named
    another day's (2026-12-25). A line is called by its cells as they are read in the end. Contrastive: a sheet that writes
    the month first, or shows no order, keeps the names it had. Negative: a total keeps its own word, a line under a day
    filled down is called by its own cells alone, and a day with a mark or without a year by what the sheet wrote."""
    def called(rows, names_, **more):
        table = _table(rows, **more)
        labels = [line.label for line in (*table.lines, *table.printed)]
        assert labels == names_, (rows, labels)
    head = ["Day", "Buyer", "Paid", "Due"]
    called([head, ["05/03/2024", "bo", 1207, 315], ["16/03/2024", "ann", 3415, 270], ["04/04/2024", "cy", 752, 991], ["Total", "", 5374, 1576]], ["2024-03-05 bo", "2024-03-16 ann", "2024-04-04 cy", "Total"])
    called([["Seen", "Guest"], ["05/03/2024 09:15", "bo"], ["16/03/2024 18:00", "ann"], ["04/04/2024 07:30", "cy"]], ["2024-03-05 bo", "2024-03-16 ann", "2024-04-04 cy"])
    # the order one column shows is the other's too, and both its days are in the name
    called([["Ordered", "Sent", "Buyer"], ["01/02/2026", "13/02/2026", "bo"], ["02/02/2026", "05/03/2026", "ann"]], ["2026-02-01 2026-02-13 bo", "2026-02-02 2026-03-05 ann"])
    called([head[:3], ["05/03/2024", "bo", 12.5], ["05/16/2024", "ann", 8.0], ["04/04/2024", "cy", 31.0]], ["2024-05-03 bo", "2024-05-16 ann", "2024-04-04 cy"])
    called([head[:3], ["05/03/2024", "bo", 12.5], ["06/03/2024", "ann", 8.0], ["04/04/2024", "cy", 31.0]], ["2024-05-03 bo", "2024-06-03 ann", "2024-04-04 cy"])
    called([head[:3], ["05/03/2024", "bo", 12.5], ["", "ann", 8.0], ["", "di", 3.0], ["16/03/2024", "cy", 31.0], ["", "ed", 4.0], ["", "eve", 7.0]], ["2024-03-05 bo", "ann", "di", "2024-03-16 cy", "ed", "eve"])
    called([head[:3], ["16/05/2026", "bo", 1.0], ["04/05/2026*", "ann", 2.0], ["11/06/2026", "cy", 4.0]], ["2026-05-16 bo", "04/05/2026* ann", "2026-06-11 cy"])
    called([["Date", "Race"], ["February 21", "Elm"], ["May 9", "Oak"]], ["February 21 Elm", "May 9 Oak"], typed={"February 21": "--02-21", "May 9": "--05-09"})


def test_a_stamp_by_the_twelve_hour_clock_is_a_day():
    """"01/07/2023 05:59:00 PM", as open data and a spreadsheet of the United States export a stamp, was a text while
    "01/07/2023 17:59" was a day, and the loading reads texts only: a counter's 122,675 hours had no days (2026-12-25)."""
    for text in ("01/07/2023 05:59:00 PM", "1/7/2023 5:59 pm", "1/7/2023, 5:59:07 p.m.", "1/7/2023 17:59", "1/7/2023, 17:59", "1/7/23 17:59:07.250"):
        assert parse_period(text).start == "2023-01-07", text
    log = _table([["Received", "Calls"], ["1/7/2023 5:59 PM", 4.0], ["1/19/2023 8:05 AM", 2.0]])
    assert log.columns[0].kind == DATE and log.lines[0].cells[0].raw == "1/7/2023 5:59 PM"
    # contrastive: two short words beside the time leave the day read, whatever they say of the time; a sentence that opens with a day is none
    assert all(parse_period(text).start == "2023-01-07" for text in ("1/7/2023 5:59 Uhr", "1/7/2023 5:59 PM EST", "1/7/2023 5:59 PM, late"))
    assert all(parse_period(text) is None for text in ("1/7/2023 5:59 PM, late again that day", "1/7/2023 PM", "13/13/2023 5:59 PM"))


def test_each_reading_of_a_tables_cells_is_made():
    """A table with a marked date in one column and days of no year in another had the second left as texts: the reading of
    days without a year was made only where no cell had been read again before it (2026-12-25)."""
    both = _table([["Filed", "Race"], ["11/02/2013", "February 21"], ["11/09/2013*", "May 9"], ["12/14/2013", "August 16"]], typed={"February 21": "--02-21", "May 9": "--05-09", "August 16": "--08-16"})
    assert [line.cells[0].period.start for line in both.lines] == ["2013-11-02", "2013-11-09", "2013-12-14"] and both.columns[1].no_year


def _yearless(days, typed, beside=None):
    rows = [["Date", "Race"], *([day, f"race {at}"] for at, day in enumerate(days))]
    return _table(rows, typed=typed)


def test_days_written_without_a_year_stand_in_one_of_no_meaning():
    """"February 21" was a text, so a season's races had no months and no order: "how many races are run before July" was
    answered 1 for 8 and the busiest month was a tie of every day (the generated sweep, 2026-12-25). The loading reads
    which day each cell names (dates.typed_dates, "--02-21"); the year they stand in is none of the sheet's."""
    typed = {"February 21": "--02-21", "March 30†": "--03-30", "May 9": "--05-09", "August 16": "--08-16", "September 5": "--09-05", "January 3": "--01-03", "February 29": "--02-29"}
    days = lambda table: [line.cells[0].period.start for line in table.lines if line.cells[0].period is not None]     # noqa: E731
    season = _yearless(["February 21", "March 30†", "May 9", "August 16"], typed)
    assert season.columns[0].no_year and season.columns[0].kind == DATE and days(season) == ["2001-02-21", "2001-03-30", "2001-05-09", "2001-08-16"]
    assert [line.cells[0].raw for line in season.lines] == ["February 21", "March 30†", "May 9", "August 16"], "each shown as the sheet writes it"
    # a season that passes the new year once goes on in the next year, down the lines or up them
    turned = ["August 16", "September 5", "January 3", "February 21"]
    assert days(_yearless(turned, typed)) == ["2001-08-16", "2001-09-05", "2002-01-03", "2002-02-21"]
    assert days(_yearless(turned[::-1], typed)) == ["2002-02-21", "2002-01-03", "2001-09-05", "2001-08-16"]
    # lines in no order of the calendar stand in one year; one with a February 29 in a year that has it
    assert days(_yearless(["May 9", "February 21", "August 16", "January 3"], typed)) == ["2001-05-09", "2001-02-21", "2001-08-16", "2001-01-03"]
    assert days(_yearless(["February 21", "February 29", "May 9"], typed)) == ["2004-02-21", "2004-02-29", "2004-05-09"]
    # under a heading that names a year, the days are that year's, and nothing is unsaid
    headed = _table([["Date", "Race"], ["Season 2013", None], ["February 21", "a"], ["May 9", "b"], ["August 16", "c"]], typed=typed)
    assert not headed.columns[0].no_year and days(headed) == ["2013-02-21", "2013-05-09", "2013-08-16"]
    # no reading, no days: the column stays text
    assert _yearless(["February 21", "May 9", "August 16"], {}).columns[0].kind == "text"


def test_a_year_with_a_hyphen_after_it_is_a_span_with_no_end():
    """"2003-" under "1990–2001" is a term still open. Read as the number -2003, its holder had come "after 1945" in no
    list: 8 for 9 (WikiTableQuestions csv/201-csv/10.csv, 2026-12-25)."""
    terms = _table([["Name", "Office"], ["Ole", "1886–1901"], ["Pia", "1902–1919"], ["Kai", "1990–2001"], ["Eli", "2003-"]])
    assert _cells(terms, "Office")[0][-1] == "2003-" and _cells(terms, "Office #1")[0] == [1886.0, 1902.0, 1990.0, 2003.0]
    since = _table([["Name", "Since"], ["Ole", "1995-"], ["Pia", "2003-"], ["Kai", "2010-"]])
    assert _cells(since, "Since #1")[0] == [1995.0, 2003.0, 2010.0] and since.columns[1].kind == "text"
    # beside other numbers the hyphen is the sign some exports write after a figure below zero
    assert _cells(_table([["Account", "Balance"], ["a", "1250-"], ["b", "2010-"], ["c", "310"]]), "Balance")[0] == [-1250.0, -2010.0, 310.0]


def test_a_column_read_out_of_others_says_which_on_a_family_of_tabs_too():
    """The hp of "45 kW (60 hp)" stands in a column of its own that says it is read from Power (Column.of, 2026-12-25), and
    an answer shows it beside that cell, as no cell of the upload and no lookup. Tabs of one schema read together hold the
    tab's name first and may write their columns in another order, so the places move: a family that dropped them would
    show 60 hp as the upload's own cell, one that copied them as read from the engine's name. Every column the compiler
    reads out of others keeps them: a figure, a word or the opening letters of a cell, a person's first and last name as
    one, a note's words, a code's words and a month of its heading's year. Contrastive: a column the later tab alone has,
    its places that tab's own. Negative: the sheet's own columns and the tab's name are read from none."""
    months = {"January": "--01", "February": "--02", "March": "--03"}
    place = [["Town", "Place", "Stops"], *([f"t{at}", held, 3 ** at] for at, held in enumerate(("Leeds, UK", "Turin, IT", "York, UK", "Milan, IT", "Hull, UK", "Rome, IT")))]
    result = [["Round", "Result"], *([f"round {word}", held] for word, held in zip(("one", "two", "three", "four", "five", "six"), ("W 13-7", "L 28-3", "W 21-10", "L 14-7", "W 7-3", "L 17-0")))]

    def read_from(table):
        """{a column: the columns it says it is read from} of a table's derived ones; its own are read from none."""
        assert not any(column.of for column in table.columns if column.col >= 0), [(column.name, column.of) for column in table.columns]
        return {column.name: [table.columns[at].name for at in column.of] for column in table.columns if column.col < 0}

    for rows, more, right in (
            ([["Engine", "Power", "Weight"], ["a", "45 kW (60 hp)", 10], ["b", "60 kW (80 hp)", 30], ["c", "75 kW (100 hp)", 90], ["d", "90 kW (120 hp)", 270]], {}, {"Power hp": ["Power"]}),
            (place, {}, {"Place, #": ["Place"]}),
            (result, {}, {"Result #1": ["Result"], "Result #2": ["Result"], "Result #": ["Result"]}),
            ([["No", "First Name", "Last Name", "Pay"], ["p1", "Ann", "Lee", 5], ["p2", "Bo", "Day", 15], ["p3", "Ann", "Fox", 45], ["p4", "Cy", "Lee", 135]], {"people": {"North": [(2, 3)], "South": [(2, 3)]}},
             {"First Name and Last Name": ["First Name", "Last Name"]}),
            ([["Area", "Yield"], ["Elm (1)", 5], ["Oak", 15], ["Ash (1)", 45], ["Fir", 135], [], ["(1) Leased land."]], {}, {"Area note": ["Area"]}),
            ([["Member", "Plan"], ["Ann", 1], ["Bo", 2], ["Cy", 2], ["Di", 3], [], ["Plan: 1 = basic, 2 = plus, 3 = family"]], {}, {"Plan in words": ["Plan"]}),
            ([["Period", "Visits"], ["Year 2024"], ["January", 5], ["February", 15], ["March", 45], ["Year 2025"], ["January", 7], ["February", 21], ["March", 63]], {"typed": months}, {"Period #§": ["Period"]})):
        model = compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": tab, "rows": rows} for tab in ("North", "South")]}), **more)
        family, = model.families
        assert [read_from(tab.tables[0]) for tab in model.tabs] == [right, right], (rows[0], [read_from(tab.tables[0]) for tab in model.tabs])
        assert family.table.columns[0].role == TAB_NAME and read_from(family.table) == right, (rows[0], read_from(family.table))
    # contrastive: the later tab alone has notes, and writes its columns the other way round
    plain = [["Area", "Crop", "Yield"], ["Elm", "Rye", 5], ["Oak", "Oats", 15], ["Ash", "Rye", 45], ["Fir", "Oats", 135]]
    turned = [["Yield", "Crop", "Area"], [7, "Rye", "Yew (1)"], [21, "Oats", "Bay"], [63, "Rye", "Box (1)"], [189, "Oats", "Gum"], [], ["(1) Leased land."]]
    model = compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": "North", "rows": plain}, {"name": "South", "rows": turned}]}))
    north, south = (tab.tables[0] for tab in model.tabs)
    family = model.families[0].table
    assert read_from(north) == {} and read_from(south) == {"Area note": ["Area"]} == read_from(family), (read_from(south), read_from(family))
    assert south.columns[-1].of == (2,) and family.columns[-1].of == (1,) and [column.name for column in family.columns] == ["", "Area", "Crop", "Yield", "Area note"], family.columns[-1]
    note = family.columns[-1].position
    assert [(line.cells[1].value, line.cells[note].value) for line in family.lines if note in line.cells] == [("Yew (1)", "Leased land."), ("Box (1)", "Leased land.")]


def test_a_line_that_marks_no_value_where_the_table_has_figures_is_no_header():
    """A first record of dashes was read as the header's second line: "Ash | — | — | —" right under "Town | Farms |
    Acres | Cows" called the columns "Farms —" and "Acres —", and Ash stood in no answer; so did "2019 | - | -" under
    "Year | Winner | Goals" (a test's writer and the outside review, 2026-12-26). A header names its columns, and a mark
    of no value names none: a line is a record where it marks one over a column of figures and names no such column, or is
    a name and marks alone. Contrastive: a second header line that names the columns of figures, a stray mark or a
    footnote's sign among them, is a header, and so are the units under the names. Negative: a line the sheet itself
    freezes with its header, or filters by, is what the sheet says."""
    def shown(rows, **more):
        table = _tab(rows, **more).tables[0]
        return [column.name for column in table.columns], [next(iter(line.cells.values())).value for line in table.lines]
    towns = [["Birch", 340, 7200, 11], ["Cedar", 95, 2100, 40], ["Dogwood", 120, 3300, 25], ["Elm", 61, 1450, 8]]
    for mark in ("—", "-", "–", "?", "…"):
        assert shown([["Town", "Farms", "Acres", "Cows"], ["Ash", mark, mark, mark], *towns]) == (["Town", "Farms", "Acres", "Cows"], ["Ash", "Birch", "Cedar", "Dogwood", "Elm"]), mark
        assert shown([["Year", "Winner", "Goals"], [2019, mark, mark], [2020, "Ash", 4], [2021, "Oak", 2], [2022, "Fir", 5]]) == (["Year", "Winner", "Goals"], [2019, 2020, 2021, 2022]), mark
    # one figure written, the others marked; and two such lines
    assert shown([["Town", "Farms", "Acres", "Cows"], ["Ash", "-", 500, "-"], *towns])[1][0] == "Ash"
    assert shown([["Town", "Farms", "Acres", "Cows"], ["Ash", "-", "-", "-"], ["Beech", "-", "-", 3], *towns])[1][:3] == ["Ash", "Beech", "Birch"]
    # contrastive: a second line of names, with marks among them, over the same figures
    signed = [["Group", "Smith", "Jones", "Reed", "Union of", "Board of"], ["Initial", "***", "**", "*", "Carpenters", "Trade"], ["Homes", 14.2, 13.9, 14.4, 13.1, 14.0], ["Shops", 9.1, 9.4, 9.9, 8.7, 9.2], ["Farms", 11.0, 10.6, 11.9, 10.1, 11.3]]
    names, lines = shown(signed)
    assert lines == ["Homes", "Shops", "Farms"] and any("Carpenters" in name for name in names), (names, lines)
    units = [["Item", "Length", "Weight", "Note"], ["-", "cm", "kg", "-"], ["Rail", 40, 12, "steel"], ["Board", 20, 7, "oak"], ["Tube", 35, 4, "zinc"], ["Rod", 60, 9, "brass"]]
    names, lines = shown(units)
    assert lines == ["Rail", "Board", "Tube", "Rod"], (names, lines)
    # negative: what the sheet itself says is its header
    first = [["Town", "Farms", "Acres", "Cows"], ["Ash", "-", "-", "-"], *towns]
    assert shown(first, frozenRows=1)[1][0] == "Ash" and shown(first, frozenRows=2)[1][0] == "Birch"


def test_a_list_its_lines_part_into_blocks_holds_their_totals():
    """"Kim Shaw", 2,113, right over "Ann Low", 1,234, and "Bo Ray", 879, and "Lee Hart", 2,422, over two of her own, were
    lines of the list like any other, so that "what is the total" was twice the team's (made-up lists, 2026-12-26; the
    engine before it too): of one figure alone, a line that adds up two others says too little. Lines that between them
    part the whole list into blocks, each the sum of those under it or over it and none left over, say it together. The
    grand total at the list's top or foot is told with them. Contrastive: a list with one line left over, with small
    numbers, with one block alone, or of which most figures are no sums keeps every line. Negative: figures below zero
    part no list, and a line the workbook's loading keeps is kept."""
    from engine.sheet.names import RECORD

    def printed(rows, heads=("Rep", "Value"), **more):
        model = _tab([list(heads), *rows], **more)
        assert len(model.tables) == 1, [table.lines for table in model.tables]
        return [line.label for line in model.tables[0].printed], [line.label for line in model.tables[0].lines if line.role == RECORD]
    kim, lee, gus = [["Ann Low", 1234], ["Bo Ray", 879]], [["Cy Fox", 1457], ["Dee Pike", 965]], [["Ed Lane", 2018], ["Flo Moss", 733], ["Ida Poe", 412]]
    over = [["Kim Shaw", 2113], *kim, ["Lee Hart", 2422], *lee]
    under = [*kim, ["Kim Shaw", 2113], *lee, ["Lee Hart", 2422], *gus, ["Gus Wray", 3163]]
    people = ["Ann Low", "Bo Ray", "Cy Fox", "Dee Pike"]
    assert printed(over) == (["Kim Shaw", "Lee Hart"], people)
    assert printed(under) == (["Kim Shaw", "Lee Hart", "Gus Wray"], people + ["Ed Lane", "Flo Moss", "Ida Poe"])
    assert printed([["Gus Wray", 3163], *gus, *over]) == (["Gus Wray", "Kim Shaw", "Lee Hart"], ["Ed Lane", "Flo Moss", "Ida Poe"] + people)
    # the total of them all, first and last; a line of nothing within a block; and blank lines between the blocks
    assert printed([["Team", 4535], *over]) == (["Team", "Kim Shaw", "Lee Hart"], people) and printed([*over, ["Team", 4535]]) == (["Kim Shaw", "Lee Hart", "Team"], people)
    assert printed([*over[:3], ["Joy Orr", 0], *over[3:]])[0] == ["Kim Shaw", "Lee Hart"] and printed([*over[:3], [], *over[3:]])[0] == ["Kim Shaw", "Lee Hart"]
    # contrastive: something is left over, nothing much is said, or most of the figures are no sums
    assert printed([*over, ["Joy Orr", 640]]) == ([], ["Kim Shaw", "Ann Low", "Bo Ray", "Lee Hart", "Cy Fox", "Dee Pike", "Joy Orr"])
    assert printed([["Kim", 5], ["Ann", 3], ["Bo", 2], ["Lee", 7], ["Cy", 4], ["Dee", 3]])[0] == [] == printed(over[:3])[0]
    ages = [[name, age, seniority, value] for (name, value), age, seniority in zip(over, (51, 34, 29, 47, 38, 26), (12, 4, 3, 15, 6, 1))]
    assert printed(ages, heads=("Rep", "Age", "Years", "Value"))[0] == [], "one of its three figures is a sum"
    # negative: figures below zero, and a line told to be of the list
    assert printed([["Kim Shaw", -2113], ["Ann Low", -1234], ["Bo Ray", -879], ["Lee Hart", -2422], ["Cy Fox", -1457], ["Dee Pike", -965]])[0] == []
    book = workbook_from_json({"name": "b", "tabs": [{"name": "S", "rows": [["Rep", "Value"], *over]}]})
    table = compile_workbook(book, kept={"S": frozenset({(2, 1)})}).tabs[0].tables[0]
    assert "Kim Shaw" not in [line.label for line in table.printed]


def test_thousands_parted_as_india_or_switzerland_part_them_are_read():
    """A ledger kept in India writes "1,23,456" and "₹2,50,463", one kept in Switzerland "1'234'567": each such cell was
    text. The first shop's line was read into the header, "12,34,567" was a stray that every figure of its column left
    out, the total was one more shop, and the Swiss column was words (made-up sheets, 2026-12-26). The last three digits
    are one group, and India parts those before them by twos; an apostrophe, straight or typeset, parts by threes; and
    a total written so adds the others up. Contrastive: "1,234.5", "1,234,567.89" and "$45,000" are what they were.
    Negative: a comma that closes no group of three ("1,23", "1,23,45"), a first group of three before one of two, and
    two kinds of marks in one figure write no number."""
    for text, value in (("1,23,456", 123456), ("₹2,50,463", 250463), ("12,34,567.50", 1234567.5), ("1,00,00,000", 10_000_000), ("(1,23,456)", -123456), ("1'234'567", 1234567), ("1’234’567.50", 1234567.5), ("12'500", 12500),
                        ("1,234.5", 1234.5), ("1,234,567.89", 1234567.89), ("$45,000", 45000)):
        assert parse_number(text) is not None and parse_number(text).value == value, (text, parse_number(text))
    for text in ("1,23", "1,23,45", "123,45,678", "1,2,345", "1,23,4567", "1,234,56", "1'23", "12'34'567", "1,234'567", "1'234,567"):
        assert parse_number(text) is None, (text, parse_number(text))
    rows = [["Shop", "Sales", "Rent", "Umsatz"], ["Pune", "1,23,456", "₹2,50,463", "1'234'567"], ["Agra", "45,000", "₹75,000.50", "45’000"], ["Kochi", "12,34,567", "₹9,500", "950"], ["Surat", "7,500", "₹1,10,000", "12'500.50"],
            ["Total", "14,10,523", "₹4,44,963.50", "1'293'017.50"]]
    table = _tab(rows).tables[0]
    assert [column.kind for column in table.columns] == [V_TEXT, V_NUMBER, V_NUMBER, V_NUMBER] and not table.strays, (table.columns, table.strays)
    assert [_cells(table, name)[0] for name in rows[0][1:]] == [[123456.0, 45000.0, 1234567.0, 7500.0], [250463.0, 75000.5, 9500.0, 110000.0], [1234567.0, 45000.0, 950.0, 12500.5]], table.lines
    assert [line.label for line in table.printed] == ["Total"], "a total written as the others are"


def test_thousands_parted_by_a_space_of_any_width_are_read():
    """A French or a Swedish sheet sets its thousands apart by spaces, typed or typeset: no-break, narrow and thin ones,
    and a unit or decimals after a comma may stand behind them ("12 400 kr", "1 234,50 €"; made-up sheets, 2026-12-26). A
    column of them is one of numbers, each cell the number it writes, in its unit as the sheet wrote it. Contrastive: two
    figures a space apart that write no group of three ("18 52") are no number. Negative: one such cell among words is
    none either: "555 123" is a telephone's as often."""
    from engine.program.semantics import cell_text
    from engine.sheet.values import quantity_of
    for wide, space in (("typed", " "), ("no-break", "\N{NO-BREAK SPACE}"), ("narrow", "\N{NARROW NO-BREAK SPACE}"), ("thin", "\N{THIN SPACE}")):
        rows = [["Ville", "Habitants", "Loyer", "Budget"], *([name, *(cell.replace(" ", space) for cell in cells)] for name, *cells in (
            ("Alba", "18 520", "12 400 kr", "1 234,50 €"), ("Brea", "4 310", "9 750 kr", "12 345,00 €"), ("Cova", "950", "800 kr", "999,25 €"), ("Dora", "1 207 400", "1 050 kr", "45 000,75 €")))]
        table = _tab(rows).tables[0]
        assert [(column.kind, column.unit) for column in table.columns] == [(V_TEXT, ""), (V_NUMBER, ""), (V_NUMBER, "kr"), (V_NUMBER, "")], (wide, table.columns)
        assert [_cells(table, name)[0] for name in rows[0][1:]] == [[18520.0, 4310.0, 950.0, 1207400.0], [12400.0, 9750.0, 800.0, 1050.0], [1234.5, 12345.0, 999.25, 45000.75]], (wide, table.lines)
        assert [" ".join(cell_text(table.lines[3].cells[position]).split()) for position in (1, 2, 3)] == ["1207400", "1 050 kr", "45000.75"] and quantity_of(f"12{space}400 kr") == (12400.0, "kr"), (wide, table.lines[3])
    pairs = _tab([["Pair", "Points"], ["a", "18 52"], ["b", "43 10"], ["c", "95 7"], ["d", "12 74"]]).tables[0]
    assert pairs.columns[1].kind == V_TEXT and [line.cells[1].value for line in pairs.lines] == ["18 52", "43 10", "95 7", "12 74"], pairs.columns
    names_ = _tab([["Item", "Note"], ["a", "555 123"], ["b", "new"], ["c", "old"], ["d", "worn"], ["e", "lost"]]).tables[0]
    assert names_.columns[1].kind == V_TEXT and names_.lines[0].cells[1].value == "555 123", names_.columns


def _read_by(rows, marks=None, suffixes=None):
    """The one tab of a workbook as its loading reads it: ``marks`` {sheet column: what it was read to write before its
    decimals}, ``suffixes`` {sheet column: {letters: the power of ten they are, 0 for a unit}}."""
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})
    return compile_workbook(book, marks={"Sheet1": {column: (mark, 0.97) for column, mark in (marks or {}).items()}}, suffixes={"Sheet1": suffixes or {}}).tabs[0]


def test_decimals_after_a_comma_are_read_through_to_the_closing_total():
    """A price list written "2,50", "11,25", "7,40", "3,35" and closed by "Summe 24,50" held five prices and no total, its
    sum twice what it is, where the commas were read of a table's lines alone, once it was settled which of them are
    records (made-up, 2026-12-26). The column the loading reads so is read before its lines are, the total with the others.
    Of a list with one cell that can be nothing else, "582.415" beside "7,50", nothing is asked, and a unit after the
    figure stays one. Contrastive: the list written with points is the same table, with nothing to ask; figures that all
    read both ways ("1,234", "2,500") are thousands, as English writes them. Negative: unasked, or read as two figures a
    cell, the list has no total."""
    bills = [["Posten", "Preis"], ["Brot", "2,50"], ["Fisch", "11,25"], ["Milch", "7,40"], ["Obst", "3,35"], ["Summe", "24,50"]]
    for why, tab in (("commas", _read_by(bills, {2: ","})), ("points", _read_by([[cell.replace(",", ".") for cell in row] for row in bills]))):
        (table,) = tab.tables
        assert _cells(table, "Preis")[0] == [2.5, 11.25, 7.4, 3.35] and [(line.role, line.cells[1].value) for line in table.printed] == [(TOTAL, 24.5)] and not tab.open, (why, table.lines, table.printed)
    area = _read_by([["Ort", "Fläche", "Gewicht"], ["Alt", "582.415", "2,10 kg"], ["Berg", "7,50", "1.250,00 kg"], ["Celle", "12,25", "12,5 kg"], ["Dorf", "3,10", "3 kg"]])
    (table,) = area.tables
    assert _cells(table, "Fläche")[0] == [582415.0, 7.5, 12.25, 3.1] and _cells(table, "Gewicht")[0] == [2.1, 1250.0, 12.5, 3.0] and table.columns[2].unit == "kg" and not area.open, (table.columns, table.lines)
    both = _read_by([["Item", "Paid"], ["a", "1,234"], ["b", "2,500"], ["c", "9,750"], ["d", "3,125"]])
    assert _cells(both.tables[0], "Paid")[0] == [1234.0, 2500.0, 9750.0, 3125.0], both.tables[0].lines
    for why, marks in (("unasked", {}), ("two figures a cell", {2: "."})):
        tab = _read_by(bills, marks)
        assert not tab.tables[0].printed and _cells(tab.tables[0], "Preis")[0] == ["2,50", "11,25", "7,40", "3,35", "24,50"] and bool(tab.open) == (why == "unasked"), (why, tab.tables[0].lines, tab.open)


def test_an_amount_with_letters_before_it_is_a_number_where_the_loading_says_what_they_are():
    """An invoice list writes "Rs. 1,23,456" or "CHF 1'200.00": such a column was text, and nothing could add, rank or
    compare it (made-up sheets, 2026-12-26). The letters before a number are given beside it as those after one are; what
    they are the cells say where one of them writes an amount ("Rs. 1,23,456") or a currency's code, and else the
    loading's reading: a unit, or a power of ten, makes the column one of numbers, and a sheet laid out anew holds the
    number itself. A column that leaves the letters out of one cell in four ("90" among three of "CHF 850.00") is told by
    that reading too, the compiler taking a unit by itself where 4 in 5 state it. Contrastive: "Room 12", "Week 3" and "May 5" write a
    number behind letters too, and with nothing read of these the column is one of names. Negative: letters that touch a
    plain whole number are a code's ("C4101", "BU1032", "A-1200") and none are given; two currencies stand on no one
    scale, and a column mostly of words holds no amounts."""
    from engine.sheet.arranged import BY_COLUMN
    from engine.sheet.values import led_number, lettered_number, suffixed_number, unsettled_suffixes
    for text, read in (("USD 1,234.50", (1234.5, "USD", False)), ("Rs. 1,23,456", (123456.0, "Rs.", False)), ("Rs.500", (500.0, "Rs.", True)), ("kr 40", (40.0, "kr", True)), ("(CHF 1'200.00)", (-1200.0, "CHF", True)),
                       ("CHF1'200.00", (1200.0, "CHF", False)), ("-USD 5.50", (-5.5, "USD", True)), ("USD -5.50", (-5.5, "USD", False)), ("EUR 1 234.50", (1234.5, "EUR", False)), ("Room 12", (12.0, "Room", True)),
                       ("Week 3", (3.0, "Week", True)), ("May 5", (5.0, "May", True))):
        assert led_number(text) == read == lettered_number(text) and suffixed_number(text) is None, (text, led_number(text))
    for text in ("C4101", "BU1032", "A-1200", "A–1200", "FY24", "12 kr", "1,234.50", "Elm", "Rs.", "Net thirty 30", "USD 12,5", "(CHF 40"):
        assert led_number(text) is None, (text, led_number(text))
    assert led_number("USD 12,5", ",") == (12.5, "USD", False) and lettered_number("€110.5M") == suffixed_number("€110.5M") == (110.5, "M", True)

    def column(cells, says=None):
        book = workbook_from_json({"name": "book", "tabs": [{"name": "Tab", "rows": [["Item", "Fee", "Kept"], *([f"Item {chr(65 + at)}", cell, 7 * at + 3] for at, cell in enumerate(cells))]}]})
        model = compile_workbook(book, suffixes={"Tab": {2: says}} if says else None)
        table = model.tabs[0].tables[0]
        return table.columns[1].kind, table.columns[1].unit, _cells(table, "Fee")[0], arranged(model, book, compile_workbook)
    for cells, letters, power, unit, numbers in ((["Rs. 1,23,456", "Rs. 45,000", "Rs. 7,500", "Rs. 12,34,567"], "Rs.", 0, "Rs", [123456.0, 45000.0, 7500.0, 1234567.0]), (["CHF 1'200.00", "CHF 850.00", "CHF 12'400.50", "90"], "CHF", 0, "chf", [1200.0, 850.0, 12400.5, 90.0]),
                                                 (["K 1.5", "K 12", "K 0.8", "K 2"], "K", 3, "", [1500.0, 12000.0, 800.0, 2000.0])):
        settled = letters == "Rs."     # its thousands' marks say that these are amounts
        assert unsettled_suffixes(cells) == {letters: [cell for cell in cells if cell != "90"]} and column(cells)[0] == (V_NUMBER if settled else V_TEXT), (cells, unsettled_suffixes(cells), column(cells)[:3])
        kind, held, read, laid = column(cells, None if settled else {letters: power})
        assert (kind, held, read) == (V_NUMBER, unit, numbers), (cells, kind, held, read)
        assert laid[BY_COLUMN][0].tabs[0].rows[1] == ["Fee", *(cell if cell == "90" else number for cell, number in zip(cells, numbers))], laid[BY_COLUMN][0].tabs[0].rows
    for cells in (["Room 12", "Room 14", "Room 3", "Room 21"], ["Week 3", "Week 4", "Week 5", "Week 6"], ["May 5", "May 6", "May 7", "May 12"], ["C4101", "C4102", "C4103", "C4110"], ["BU1032", "BU1111", "BU2075", "BU1040"], ["A-1200", "A-1300", "A-1400", "A-1450"]):
        assert column(cells)[:3] == (V_TEXT, "", cells) and bool(unsettled_suffixes(cells)) == (" " in cells[0]), (cells, column(cells)[:3], unsettled_suffixes(cells))
    for cells, says in ((["USD 12.50", "EUR 9.00", "USD 8.75", "EUR 4.10"], {"USD": 0, "EUR": 0}), (["USD 12.50", "free", "USD 8.75", "sold", "lent"], {"USD": 0})):
        assert column(cells, says)[:3] == (V_TEXT, "", cells), (cells, column(cells, says)[:3])
    assert all(unsettled_suffixes([*(f"{number} tons" for number in ("1,370", "45", "310", "12")[:apart]), "90"]) for apart in (3, 4)), "one cell in four without them, one in five"


def test_an_amount_closed_as_rupees_and_shillings_are_is_the_number_it_writes():
    """India closes an amount of whole rupees with "/-", East Africa one of whole shillings with "/=": a rent roll of "Rs.
    1,25,000/-" was a column of text, and "What do the deposits come to?" gave its cells back (made-up sheets of number
    styles, 2026-12-29). Inside a text a figure grouped in pairs was read to its first comma: "Rs. 12,40,000 paid" held a
    12, and the season's prize money of "Rs. 3,62,000" a 3 (WikiTableQuestions, one of 357,083 cells). Contrastive: a
    column of codes, one with a letter where the number would stand, and one of two figures with a slash between them stay
    text. Negative: the marks alone are no number, and what is not grouped as India or the others group it is not one."""
    from engine.sheet.values import led_number, led_quantity, number_alone, quantity_of, unit_way, unsettled_suffixes
    for text, value in (("12,500/-", 12500.0), ("1,25,000/-", 125000.0), ("₹1,25,000/-", 125000.0), ("₹ 500/-", 500.0), ("12,500.50/-", 12500.5), ("12,500/=", 12500.0), ("800/–", 800.0), ("(12,500/-)", -12500.0), ("-12,500/-", -12500.0)):
        assert (read := parse_number(text)) is not None and read.value == value and number_alone(text) == (read, "1,234.5"), (text, read, number_alone(text))
    for text, unit, value in (("Rs. 1,25,000/-", "Rs", 125000.0), ("Rs 500/-", "Rs", 500.0), ("Rs.12,500/-", "Rs", 12500.0), ("KSh 12,500/=", "KSh", 12500.0), ("KSh 800/=", "KSh", 800.0), ("TSh. 1,250,000/=", "TSh", 1250000.0)):
        assert led_quantity(text) == (value, unit, True) and unit_way(text) == "1,234.5", (text, led_quantity(text), unit_way(text))
    assert led_number("Rs. 1,25,000/-") == (125000.0, "Rs.", False) and quantity_of("25,000/- per month") == (25000.0, "per month"), "the letters before one and the words after one stand beside it as beside any"
    assert unsettled_suffixes(["Rs. 850/-", "90", "Rs. 1,20,000/-", "Rs. 400/-"]) == {"Rs.": ["Rs. 850/-", "Rs. 1,20,000/-", "Rs. 400/-"]}, "a column that leaves them out of a cell is told by the loading's reading"
    for text in ("/-", "/=", "3/4", "12/-5", "12/5", "1,25,00/-", "12,34/-", "A/-", "12/", "12-/", "12,500/-/-"):
        assert parse_number(text) is None and led_quantity(text) is None and parse_number(text, ",") is None, (text, parse_number(text))
    for cells, unit, numbers in ((["Rs. 1,25,000/-", "Rs. 90,000/-", "Rs. 12,40,000/-", "Rs. 45,500/-"], "Rs", [125000.0, 90000.0, 1240000.0, 45500.0]), (["Rs 500/-", "Rs 750/-", "Rs 60/-", "Rs 1200/-"], "Rs", [500.0, 750.0, 60.0, 1200.0]),
                                 (["12,500/-", "8,000/-", "15,750/-", "900/-"], "", [12500.0, 8000.0, 15750.0, 900.0]), (["KSh 12,500/=", "KSh 800/=", "KSh 1,450/=", "KSh 90/="], "KSh", [12500.0, 800.0, 1450.0, 90.0]),
                                 (["KSh 800/=", "KSh 450/=", "KSh 90/="], "KSh", [800.0, 450.0, 90.0]), (["25,000/- per month", "18,500/- per month", "9,000/- per month"], "per month", [25000.0, 18500.0, 9000.0])):
        tab, column = _uploaded(cells)
        assert column.kind == V_NUMBER and _numbers(tab) == numbers and column.unit == unit and not tab.open, (cells, column.kind, column.unit, _numbers(tab), tab.open)
    for cells in (["120/80", "135/85", "118/76", "142/90"], ["A12/-", "B7/-", "C31/-", "D4/-"], ["K/-12", "K/-14", "K/-3", "K/-8"]):
        tab, column = _uploaded(cells)
        assert column.kind == V_TEXT and not any(_numbers(tab)), (cells, column.kind, _numbers(tab))
    figures = lambda text: tuple(value for value, _start, _end in figures_of(text))     # noqa: E731
    assert figures("Advance of Rs. 12,40,000 on 3 May") == (1240000.0, 3.0) and figures("10,00,000.50 due") == (1000000.5,) and figures("Paid 12,500/- in cash") == (12500.0,)
    assert figures("sizes 38,40,42") == (38.0,) and figures("1,250 of 1,234,567") == (1250.0, 1234567.0) and figures("1,2,3") == (1.0,), "no other grouping reads otherwise than it did"
    assert [text[start:end] for text in ("Rs. 12,40,000 paid",) for _value, start, end in figures_of(text)] == ["12,40,000"]


def test_a_magnitude_is_read_by_the_mark_its_column_writes_whichever_cell_stands_first():
    """"Wer ist mehr als 1,5 Mio. wert?" is asked of a sheet of "1,2 Mio." and "850 Tsd." (a test writer's finding,
    2026-12-26): read with a comma before their decimals, and their letters as the powers of ten the loading reads them to
    be, the cells are 1,200,000 and 850,000, in whichever order they stand. Contrastive: "2.5 Mio." writes its decimals
    after a point. Negative: the loading's reading of the letters alone, or of the mark alone, makes no numbers of them."""
    from engine.sheet.values import COMMA, POINT, column_mark
    worth, powers = [["Ann", "1,2 Mio."], ["Bo", "850 Tsd."], ["Cy", "2,75 Mio."], ["Di", "1,6 Mio."]], {2: {"Mio.": 6, "Tsd.": 3}}
    held = {"Ann": 1.2e6, "Bo": 8.5e5, "Cy": 2.75e6, "Di": 1.6e6}
    for order in (worth, worth[::-1], [worth[1], *worth[2:], worth[0]]):
        (table,) = _read_by([["Name", "Vermögen"], *order], {2: COMMA}, powers).tables
        assert _cells(table, "Vermögen")[0] == [held[name] for name, _cell in order] and [line.label for line in table.lines] == [name for name, _cell in order], (order, table.lines)
    assert _cells(_read_by([["Name", "Worth"], *([name, cell.replace(",", ".")] for name, cell in worth)], suffixes=powers).tables[0], "Worth")[0] == list(held.values())
    for marks, letters in (({}, powers), ({2: COMMA}, {})):
        assert _read_by([["Name", "Vermögen"], *worth], marks, letters).tables[0].columns[1].kind == V_TEXT, (marks, letters)
    sure, either = ["4,02", "3,9", "12,41"], ["1,234", "2,345", "3,456", "4,567"]
    assert {column_mark(texts) for texts in (sure + either, either + sure, [*sure[:1], *either, *sure[1:]])} == {COMMA} and column_mark(["1.2m", "2.5 Mio.", "850 Tsd."]) == POINT


def test_each_columns_marks_are_its_own_over_every_table_of_a_tab():
    """What its dots do was read once for a whole tab: beside prices "3,10" a weight of "0.875" was 875, the heaviest of its
    list, and a length "2.5" in the table beside it made a stock of "1.200" 1.2, the smallest (made-up lists, 2026-12-26).
    Each column is read by its own cells, and one that says neither, as "1.200", "900", "2.000", "5" and prices that could
    be two figures a cell do, is asked of at the loading, in one list or in tables side by side; in one column of the
    sheet, one table under the other, the two settle each other. Contrastive: a weight "1.250" beside "0.875" and a length "4.125" beside "2.5" keep their decimals among
    prices with commas, and nothing is asked of them. Negative: prices written "€2.50" show the point, and the stock is
    read by it with nothing asked; plain numbers show none, a workbook's own being sent with a point in any country."""
    from engine.tables import table_grid

    def read(rows, marks=None):
        """({a column of figures: its values}, the sheet columns left to ask of), over every table of the tab an upload's CSV gives."""
        sent = table_grid("Lager", "\n".join(",".join(f'"{cell or ""}"' for cell in row) for row in rows))
        tab = compile_workbook(workbook_from_json({"name": "book", "tabs": [sent]}), marks={"Lager": {column: (mark, 0.97) for column, mark in (marks or {}).items()}}).tabs[0]
        return {column.name: _cells(table, column.name)[0] for table in tab.tables for column in table.columns if column.kind == V_NUMBER}, sorted(tab.open)
    items = ("Schrauben", "Muttern", "Dübel", "Haken")
    def listed(name, header, cells):
        return [[name, header], *([item, cell] for item, cell in zip(items, cells))]
    def beside(*tables):
        return [[cell for at, table in enumerate(tables) for cell in ([None] * (at > 0) + table[line])] for line in range(5)]
    stock, prices, lengths = listed("Artikel", "Menge", ("1.200", "900", "2.000", "5")), listed("Ware", "Preis", ("2,50", "8,75", "6,20", "12,40")), listed("Teil", "Länge", ("4.125", "2.5", "3.25", "6.375"))
    held = {"Menge": [1200.0, 900.0, 2000.0, 5.0], "Preis": [2.5, 8.75, 6.2, 12.4], "Länge": [4.125, 2.5, 3.25, 6.375]}
    one = [["Teil", "Menge", "Länge", "Preis"], *([row[0], row[1], length[1], price[1]] for row, length, price in zip(stock[1:], lengths[1:], prices[1:]))]
    under = [*beside(stock, lengths), [None] * 5, [None] * 5, *([*row, None, None, None] for row in prices)]
    for rows, asked in ((one, [2, 4]), (beside(stock, lengths, prices), [2, 8]), (under, [])):
        assert read(rows)[1] == asked and read(rows, dict.fromkeys(asked, ",")) == (held, []), (rows, read(rows), read(rows, dict.fromkeys(asked, ",")))
    weights = [["Teil", "Gewicht", "Preis"], *([item, weight, price] for item, weight, (_name, price) in zip(items, ("1.250", "0.875", "2.340", "12.285"), prices[1:]))]
    assert read(weights)[1] == [3] and read(weights, {3: ","}) == ({"Gewicht": [1.25, 0.875, 2.34, 12.285], "Preis": held["Preis"]}, []), read(weights)
    for sign, asked in (("", [2]), ("€", [])):
        pointed = read(beside(stock, listed("Ware", "Preis", (f"{sign}2.50", f"{sign}8.75", f"{sign}6.20", f"{sign}12.40"))))
        assert pointed == ({"Menge": [1.2, 900.0, 2.0, 5.0], "Preis": held["Preis"]}, asked), (sign, pointed)


def test_a_list_set_under_another_has_a_header_of_its_own():
    """"Part | Length" over "Rail | 4", a blank line under a stock of "Item | Qty", was one more thing in stock, so that the
    total of either list held the other's figures (made-up sheets, 2026-12-26; the engine before it too): the line model
    reads a line under figures and over figures as the list's own where no style says more, and no client sends one. A
    line of names, each its own, right after a blank line, heads the lines right under it that fill its columns: where it
    writes a text over figures alone in a column of figures alone, or in one of the first columns of longer lines, or
    words over words alone where the lines over it hold figures. A list of words over another list is headed by its first
    line, and the other's header takes in none of it. Contrastive: the header printed again goes on with its list, and a
    line with a word in place of a figure is a record where the column writes such words elsewhere, or where the lines
    under it go on past its last column. An upper level of a header over a blank line, on some of its columns or merged
    down to the line under it, names them as before. Negative: one fact about the sheet or three over a table are no
    names of its columns ("Orr Ltd Rent"), nor is one text merged across all of them, their title ("2024 Item"), and a
    key to its signs under it heads nothing; titles over tables side by side, and lists with no blank line between them,
    are read as before."""
    def tables(*lists, gap=1):
        rows = [row for n, one in enumerate(lists) for row in ([[]] * gap if n else []) + one]
        return [([column.name for column in table.columns if column.col >= 0], [line.cells[0].value for line in table.lines if line.role == "record"]) for table in _tab(rows).tables]
    stock = [["Item", "Qty"], ["Bolts", 12], ["Nuts", 900], ["Pins", 20], ["Hooks", 5]]
    parts = [["Part", "Length"], ["Rail", 4], ["Board", 2], ["Tube", 3], ["Rod", 6]]
    clients = [["Client", "City", "Owed", "Since"], ["Orr Ltd", "Hull", 120.5, 2019], ["Fox plc", "York", 88, 2021], ["Ash Co", "Leeds", 45.25, 2020]]
    costs = [["Month", "Rent", "Food"], ["Jan", 900, 210], ["Feb", 900, 185], ["Mar", 900, 240]]
    people = [["Name", "Phone", "Email"], ["Ann", "555 0101", "ann@x.org"], ["Bo", "555 0102", "bo@x.org"], ["Cy", "555 0103", "cy@x.org"]]
    of = {id(one): (one[0], [row[0] for row in one[1:]]) for one in (stock, parts, clients, costs, people)}
    for lists in ((stock, parts), (stock, clients), (clients, stock), (costs, people), (people, costs), (stock, parts, costs)):
        for gap in (1, 2):
            read = tables(*lists, gap=gap)
            assert [names for _heads, names in read] == [of[id(one)][1] for one in lists], (gap, read)
            assert all(set(heads) >= set(of[id(one)][0]) for (heads, _names), one in zip(read, lists)), (gap, read)
    # each under a total of its own
    assert [names for _heads, names in tables([*stock, ["Total", 937]], [*parts, ["Total", 15]])] == [["Bolts", "Nuts", "Pins", "Hooks"], ["Rail", "Board", "Tube", "Rod"]]
    # contrastive: the list goes on under its header printed again, and under a record with a word for its figure
    more = [["Apr", 900, 201], ["May", 950, 222], ["Jun", 950, 198]]
    assert [names for _heads, names in tables(costs, [costs[0], *more])] == [["Jan", "Feb", "Mar", "Apr", "May", "Jun"]]
    for later in ([["Clips", "pending"], ["Rings", 14], ["Studs", "pending"]], [["Clips", "pending"], ["Rings", 14, "new"], ["Studs", 7, "new"]]):
        (one,) = tables(stock, later)
        assert one[1] == ["Bolts", "Nuts", "Pins", "Hooks", "Clips", "Rings", "Studs"], one
    levels = _tab([[None, None, "Paid"], [], ["Month", "Rent", "Food"], *costs[1:]]).tables
    assert len(levels) == 1 and [line.cells[0].value for line in levels[0].lines] == ["Jan", "Feb", "Mar"] and levels[0].columns[1].name == "Rent", [column.name for column in levels[0].columns]
    merged = _tab([["Month", "Paid"], [], [None, "Rent", "Food"], *costs[1:]], merges=[_merge(1, 1, 3, 1), _merge(1, 2, 1, 3)]).tables
    assert [column.name for column in merged[0].columns] == ["Month", "Paid Rent", "Paid Food"], [column.name for column in merged[0].columns]
    # negative: facts over a table, a key to its signs, titles over tables side by side, no blank line
    facts = [["Company", "Orr Ltd"], ["Office", "Hull"], ["Prepared by", "Ann Low"]]
    for many in (1, 2, 3):
        for gap in (1, 2):
            assert tables(facts[:many], costs, gap=gap) == [(costs[0], ["Jan", "Feb", "Mar"])], (many, gap, tables(facts[:many], costs, gap=gap))
    spent = [["Item", "Cost"], ["Rent", 900], ["Food", 215], ["Fun", 120]]
    for gap in (1, 2):
        (one,) = _tab([["2024"], *([[]] * gap), *spent], merges=[_merge(1, 1, 1, 2)]).tables
        assert [column.name for column in one.columns] == spent[0] and one.context.titles == (("A1", "2024"),), (gap, [column.name for column in one.columns], one.context.titles)
    (keyed,) = tables(costs, [["a", "estimated"], ["b", "provisional"], ["c", "revised"]])
    assert keyed[0] == costs[0] and keyed[1][:3] == ["Jan", "Feb", "Mar"], keyed
    titled = [["Table 1", None, None, "Table 1"], ["Costs of the shop", None, None, "Costs of the store"], ["as of 2025", None, None, "as of 2024"], [],
              *([*row, *row] for row in costs)]
    assert not any("Table 1" in name for name, *_ in [(column.name,) for table in _tab(titled).tables for column in table.columns])
    assert len(tables(stock, parts, gap=0)) == 1


def test_a_joining_word_is_looked_for_in_the_cells_that_hold_it():
    """Which word joins the last two parts of a column's cells ("Python, SQL and Excel") was asked by parting every cell
    anew for each word any of them writes: 2,000 reviews took 317 of the 446 seconds their sheet took to load (DataBench
    061_Disneyland, 2026-12-27). A word parts the cells it stands in alone, so twice the cells of new words are twice
    the work. Contrastive: the words that join the parts of a column of lists are found as before, one written in two
    languages' ways too. Negative: prose, whose words join nothing, is no list."""
    from unittest.mock import patch

    from engine.sheet import lists as path

    def parted(count):
        """How often a cell is parted for a column of ``count`` reviews of 30 words, one in three found in no other."""
        texts = [" ".join(f"w{at * 30 + place}" if place % 3 == 0 else f"often{(at * 7 + place) % 40}" for place in range(30)) for at in range(count)]
        told, real = [0], path._joined

        def counted(*a):
            told[0] += 1
            return real(*a)
        with patch.object(path, "_joined", counted):
            assert path.unsettled_mark(texts) is None
        return told[0]
    fewer, more = parted(100), parted(200)
    assert more <= 2.2 * fewer and more <= 200 * 30 * 3, (fewer, more)
    skills = ["Python, SQL and Excel", "Excel and Word", "Python & R", "SQL, Python, Tableau"]
    assert path.unsettled_mark(skills) == path.unsettled_mark(skills[::-1]) == ", and &", path.unsettled_mark(skills)


def test_a_long_list_is_weighed_for_totals_only_as_far_as_a_line_may_be_one():
    """Each line of a sheet was weighed against the sums of all the lines before it, down the sheet and up it, long after
    those sums had passed any figure it holds: 1.4 of the 7.3 seconds that compiling 4,000 made-up lines took (2026-12-27).
    The lines behind the last that comes near such a sum are not weighed. Contrastive: every total of a long list is found
    as before: at its foot, in its middle, under a heading line of its own, over its block, and one that a second total
    follows. Negative: a line the grid keeps is none, and what follows it is still read."""
    from unittest.mock import patch

    from engine.sheet import line_facts as path

    def read(rows, kept=()):
        """{line: its block} of the totals found, and how many lines were summed on the way."""
        grid = Grid(tab_from_json({"name": "S", "rows": rows}))
        grid.kept = frozenset(kept)
        told, real = [0], path._marks

        def counted(*a):
            told[0] += 1
            return real(*a)
        with patch.object(path, "_marks", counted):
            ties, spans, _small = path._read_blocks(grid)
        return {row: spans.get(row) for row in ties}, told[0]
    lines = [[f"Shop {at}", 100 + at * 37 % 91, 40 + at * 53 % 77] for at in range(900)]
    whole = lambda name, held: [name, *(sum(line[at] for line in held) for at in (1, 2))]     # noqa: E731
    plain, summed = read(lines)
    assert plain == {} and summed < 100, (plain, summed)
    # (a line of zeros comes near no sum, and the lines behind it none either)
    assert read([*lines, ["Shop 900", 0, 0]])[0] == {}
    foot = read([*lines, whole("All", lines)])
    assert foot[0] == {901: (1, 900)}, foot
    middle = read([*lines[:400], whole("East", lines[:400]), *lines[400:], whole("West", lines[400:]), whole("All", lines)])[0]
    assert middle == {401: (1, 400), 902: (402, 901), 903: None}, middle
    headed = read([["East"], *lines[:300], whole("All of them", lines[:300]), ["West"], *lines[300:640], ["North"], *lines[640:], whole("All of them", lines[640:])])[0]
    assert headed == {302: (2, 301), 905: (645, 904)}, headed
    over = read([whole("East", lines[:240]), *lines[:240], whole("West", lines[240:]), *lines[240:]])[0]
    assert over == {1: (2, 241), 242: (243, 902)}, over
    kept = read([*lines[:400], whole("East", lines[:400]), *lines[400:], whole("West", lines[400:])], kept=(401,))[0]
    assert kept == {902: (402, 901)}, kept


def test_the_lines_that_may_add_up_those_beside_them_are_the_same_side_by_side_as_one_by_one():
    """Which lines cannot be the total of those after them is read for all of a sheet's lines at once (line_facts._none_near);
    each alone took a tenth of a millisecond, 16 of the 72 seconds that compiling 42,656 reviews took (DataBench
    061_Disneyland, 2026-12-27). A line it sets aside after so many lines is one for which the reading line by line
    (_near_sums) finds no block among them; one it does not may be a total. Made-up lines: whole figures and decimals, below
    zero, blank, with and without totals over their blocks."""
    import random

    import numpy as np

    from engine.sheet import line_facts as path
    draw, apart, may = random.Random(27), 0, 0
    for _sheet in range(150):
        width = draw.randint(1, 4)
        rows = [[draw.choice([None, 0, *[draw.choice([draw.randint(1, 60), -draw.randint(1, 9), round(draw.random() * 40, 1)]) for _ in range(6)]]) for _column in range(width)]
                for _line in range(draw.randint(3, 40))]
        for _total in range(draw.randint(0, 3)):
            at, many = draw.randrange(len(rows)), draw.randint(2, 6)
            rows[at] = [round(sum(line[c] or 0 for line in rows[at + 1:at + 1 + many]), 1) for c in range(width)]
        grid = Grid(tab_from_json({"name": "S", "rows": rows}))
        read = path._figures_of(grid)
        filled = [r for r in grid.filled if read.of[r]]
        if not filled or not read.columns:
            continue
        figures, own, units, largest, fewest, room = path._side_by_side(grid, read, filled, (), ())
        for place, none in enumerate(path._none_near(figures, own, units, largest, fewest, room)):
            held = np.flatnonzero(own[place])
            if held.size and room[place] >= 2:
                found = path._near_sums(figures[place + 1:place + 1 + (none or room[place])][:, held], figures[place][held], units[place][held], fewest[place])
                assert none == 0 or not len(found), (rows, place, none, found)
                apart, may = apart + (none > 0), may + (len(found) > 0)
    assert apart > 500 and may > 50, (apart, may)


def test_a_cell_of_many_words_or_many_figures_is_no_one_figure():
    """Every reader of a cell's figures went over the whole of each long cell, several times a load: 23 of the 72 seconds
    of compiling 42,656 reviews (DataBench 061_Disneyland), and the pixels of 1,039 users' pictures, 500 figures to a cell
    (063_Influencers; 2026-12-27). A text of more letters or of more figures than one figure and its unit write before a
    bracket is none. Contrastive: what a cell says of its figure in a bracket behind it may be as long as it likes, and a
    figure of many groups is one. Negative: a cell of numbers apart by spaces alone lists nothing Python or JSON writes."""
    from engine.sheet.lists import list_items
    from engine.sheet.values import COMMA, led_quantity, lettered_number, marked_number, number_alone, parse_number, quantity_of
    prose = "1,200 m from the gate we found the queue for the second of the two rides that were open to us that day"
    pixels = "[ " + "  ".join(str(585 - at) for at in range(500)) + "]"
    for text in (prose, pixels):
        assert [read(text) for read in (marked_number, quantity_of, lettered_number, led_quantity)] == [None] * 4 and number_alone(text) == (None, None), text[:40]
    noted = "(as the four of them told the paper that asked for it the summer after{})"
    assert quantity_of(f"1.90 m {noted.format(', 12 years on, in 1968')}") == (1.9, "m") and marked_number(f"18th {noted.format('')}").value == 18
    assert marked_number("1 420 436 850 720 113 446 218*").value == 1420436850720113446218.0 and parse_number("1.234.567.890.123.456,5", COMMA).value == 1234567890123456.5
    assert parse_number("1.234.567.890.123,56", COMMA).value == 1234567890123.56 and lettered_number("€110.5M") == (110.5, "M", True)
    assert list_items(pixels) is None and list_items("[1.5 2.5]") is None and list_items("[1 +2]") is None
    assert list_items("[585, 583, -4.5]") == ("585", "583", "-4.5") and list_items("[ 7 ]") == ("7",) and list_items("['1 2', '3 4']") == ("1 2", "3 4")
    # A column of such cells has its first figures for places, as when each of the 500 was read.
    model = _tab([["User", "Edge"], *([f"u{at}", "[ " + "  ".join(str(at * 7 + k) for k in range(60)) + "]"] for at in range(1, 9))])
    parts = [column for column in model.tables[0].columns if column.of == (1,)]
    assert [[line.cells[column.position].value for line in model.tables[0].lines[:2]] for column in parts] == [[7.0, 14.0], [8.0, 15.0], [9.0, 16.0]], [(column.name, column.of) for column in model.tables[0].columns]


def test_a_column_of_names_is_searched_for_no_decimals_and_no_days():
    """Loading a sheet looked in every cell of every column of texts for the mark before its decimals, to read the letters
    beside its numbers, and in every one for a day whose two figures might stand the other way round: a tenth of the
    loading of 3,523 lines of 52 columns (DataBench 058_US, 2026-12-27). The mark is looked for where a column's first cells
    are numbers by one mark or the other, and a day where digits stand on both sides of its mark. Contrastive: a column
    whose first cells read by the comma alone, and one whose days show their order in one late cell, are read as before.
    Negative: numbers with no letters beside them ask nothing."""
    from unittest.mock import patch

    from engine.sheet import compiler, values
    from engine.sheet.names import V_DATE
    names = [f"gate {at} of the yard" for at in range(300)]
    amounts = [f"{at},{at % 10}5 Mio." for at in range(1, 40)]
    days = [*(f"{1 + at % 12}/{1 + at % 11}/2024" for at in range(40)), "25/3/2024"]
    looked, real = [], values.decimal_mark
    with patch.object(values, "decimal_mark", lambda text, *a: looked.append(text) or real(text, *a)):
        assert values.unsettled_suffixes(names) == {} and looked == []
        assert values.unsettled_suffixes(amounts) == {"Mio.": amounts} and looked == amounts
        assert values.unsettled_suffixes(["12", "3.5", "1,204"]) == {}
    asked, read = [], compiler.day_figures
    with patch.object(compiler, "day_figures", lambda text: asked.append(text) or read(text)):
        column = _tab([["Gate", "Opened"], *([name, day] for name, day in zip(names, days))]).tables[0].columns[1]
        lines = _tab([["Gate", "Opened"], *([name, day] for name, day in zip(names, days))]).tables[0].lines
    assert set(asked) == set(days) and column.kind == V_DATE, set(asked) - set(days)
    assert [line.cells[1].value for line in lines[:2]] == ["2024-01-01", "2024-02-02"] and lines[12].cells[1].value == "2024-02-01", "day first, as the last one shows: 1/2 is 1 February"


def test_a_column_is_let_go_once_too_few_of_its_cells_are_left_to_be_what_it_is_read_for():
    """Whether a column of texts holds amounts, marked numbers or marked dates was asked of each of its cells to the last,
    where four in five or half of them must (2026-12-27): 4,000 cells that name streets were read whole three times over. It
    is left at the cell that settles it, and a text that comes again is read once. Contrastive: a column with as many of the
    others as it may have is read to its end, wherever they stand. Negative: one more, and it is no column of amounts."""
    from unittest.mock import patch

    from engine.sheet import compiler as path

    def read(cells):
        """The unit the column's numbers are read in, and how many of its texts were asked for one."""
        told, real = [], path.quantity_of

        def counted(text, mark):
            told.append(text)
            return real(text, mark)
        with patch.object(path, "quantity_of", counted):
            column = _tab([["Item", "Load"], *([f"i{at}", cell] for at, cell in enumerate(cells))]).tables[0].columns[1]
        return column.kind, column.unit, sum(text in cells for text in told)
    named = [f"gate no {at} of the yard" for at in range(400)]
    kind, unit, asked = read(named)
    assert kind == V_TEXT and not unit and asked <= 200, (kind, unit, asked)      # 81 of the 400, each time the tab's lines are read
    amounts = [f"{at + 3} tons" for at in range(80)]
    for cells in ([*named[:20], *amounts], [*amounts, *named[:20]]):
        assert read(cells)[:2] == (V_NUMBER, "tons"), read(cells)
        assert read([*cells, "gate shut"])[0] == V_TEXT
    assert read(["12 tons", "7 tons"] * 100) == (V_NUMBER, "tons", 2)


def test_a_word_that_joins_long_cells_is_looked_for_by_what_stands_beside_it():
    """Whether a word stands between two things that other cells list was asked by joining all the words before it and all
    behind it, at every word of the cell: a column of long posts took minutes (a DataBench column of texts, 2026-12-27).
    The words a cell begins and ends in settle nearly all of them. Contrastive: the word that joins two such things is
    found in a long cell as in a short one, whatever case and letters they are written in; and of 3,000 made-up columns,
    names of one word to six among them, it is the one that trying every place gives."""
    import random
    import time
    from collections import Counter

    from engine.sheet.lists import _JOINED, _joint, _parts

    def joint(texts):
        return _joint([_parts(text, ",") for text in texts])
    crews = ["Ann Lee, Bo Day", "Cy Fox, Ann Lee", "Bo Day und Cy Fox", "Ann Lee und Bo Day", "Groß Weg, Bo Day", "GROSS WEG und Ann Lee"]
    assert joint(crews) == "und"
    long = " ".join(f"wort{at}" for at in range(400))
    assert joint([*crews, long, f"{long}, Cy Fox", f"{long} und {long} x"]) == "und"

    def every_place(texts):
        lasts = [pieces[-1] for text in texts if (pieces := _parts(text, ","))]
        things = {piece.casefold() for text in texts for piece in _parts(text, ",")}
        between, inside = Counter(), Counter(word for last in lasts for word in last.split()[1:-1])
        for words in map(str.split, lasts):
            for at in range(1, len(words) - 1):
                between[words[at]] += {" ".join(words[:at]).casefold(), " ".join(words[at + 1:]).casefold()} <= things
        return {word for word, held in between.items() if held > _JOINED * inside[word] and word.islower()}
    drawn, found = random.Random(7), 0
    for _ in range(3_000):
        names = [" ".join(drawn.choice("Ann Bo Cy Lee Day Fox Elm of the".split()) for _ in range(drawn.randint(1, 6))) for _ in range(6)]
        texts = [", ".join(drawn.choices(names, k=drawn.randint(0, 1))) + (", " if drawn.random() < 0.4 else "") + drawn.choice(names) + (f" und {drawn.choice(names)}" if drawn.random() < 0.5 else "") for _ in range(8)]
        if any(len(_parts(text, ",")) > 2 for text in texts):     # lists of three may show it by the word their last item opens with
            continue
        told, wanted = joint(texts), every_place(texts)
        assert told in wanted if wanted else told == "", (texts, told, wanted)
        found += bool(told)
    assert found > 200, found

    def seconds(count):
        posts = [", ".join((f"post {at}", " ".join(f"w{(at * 31 + k) % 997}" for k in range(count)))) for at in range(6)]
        begun = time.perf_counter()
        assert joint(posts) == ""
        return time.perf_counter() - begun
    assert min(seconds(16_000) for _ in range(3)) <= 40 * max(min(seconds(2_000) for _ in range(3)), 0.001)


def test_a_cells_parts_are_read_with_its_brackets_once():
    """A mark inside a bracket parts nothing ("Ann (Elm, Oak), Bo"), and the bracket was looked for from every mark to the
    text's end: a talk written out took a hundredth of a second for each mark a column was asked about, 4,005 of them two
    minutes (DataBench 037_Ted, 2026-12-27). The brackets are read once. The parts are those of the rule as it was written,
    on 40,000 made-up texts; and eight times the text takes no forty times the time."""
    import random
    import re
    import time

    from engine.sheet.lists import LIST_MARKS, _parts

    def by_rule(text, mark):
        between = r"(?:(?<!\d),|,(?!\d))" if mark == "," else re.escape(mark)
        return tuple(piece for part in re.split(rf"{between}(?![^()\[\]]*[)\]])", text) if (piece := " ".join(part.split())))
    assert _parts("Ann (Elm, Oak), Bo, 1,500 [a, b], c)", ",") == ("Ann (Elm, Oak)", "Bo", "1,500 [a, b], c)") and _parts("", ",") == () == _parts(" , ", ",")
    drawn = random.Random(3)
    for at in range(40_000):
        mark = LIST_MARKS[at % len(LIST_MARKS)]
        text = "".join(drawn.choice(("a", "1", " ", mark, mark, ",", "(", ")", "[", "]", "Bo")) for _ in range(drawn.randint(0, 14)))
        assert _parts(text, mark) == by_rule(text, mark), (text, mark)

    def seconds(count):
        text = ", ".join(f"word {at}" for at in range(count)) + " (so)"
        begun = time.perf_counter()
        assert len(_parts(text, ",")) == count
        return time.perf_counter() - begun
    assert min(seconds(32_000) for _ in range(3)) <= 40 * max(min(seconds(4_000) for _ in range(3)), 0.0005)


def test_a_list_in_quotes_is_read_as_python_reads_it():
    """A cell written as a list of names in single quotes ("['Wifi', 'Kitchen']") is read by its quotes, as nearly every such
    cell is written: 10,000 homes list 27 comforts each (DataBench 014_Airbnb, 2026-12-27). What it holds is what
    Python reads there. Negative: a quote, a break or a sign of escape inside a name, two names with no comma between them,
    a comma at the end, two lists in one cell, names in double quotes and what is no list are read as before."""
    import ast
    import random
    import warnings

    from engine.sheet.lists import list_items

    def by_python(text):
        try:
            value = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            return None
        plain = isinstance(value, list) and all(isinstance(item, (str, int, float)) and not isinstance(item, bool) for item in value)
        return tuple(" ".join(str(item).split()) for item in value) if plain else None
    written = ["['Wifi', 'Kitchen']", "[ 'a' ,'b' ]", "[]", "[ ]", "['']", "['a',]", "['a' 'b']", "['a'], ['b']", """['it\\'s', "Bo's"]""", '["a", "b"]', "['a\\nb']", "['a\nb']", "['a  b ']", "[1, 'a']", "[True]", "['a', [1]]", "['a'", "['é', '東京']"]
    assert [list_items(text) for text in written[:4]] == [("Wifi", "Kitchen"), ("a", "b"), (), ()]
    drawn = random.Random(5)
    written += ["[" + "".join(drawn.choice(("'", "'", ",", " ", "a", "\\", '"', "1", "]")) for _ in range(drawn.randint(0, 9))) + "]" for _ in range(20_000)]
    read = 0
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)      # Python says so of a sign of escape it does not know
        for text in written:
            assert list_items(text) == by_python(text), text
            read += list_items(text) is not None
    assert read > 100, read


def test_the_codes_of_several_columns_are_one_number_a_line():
    """Which lines of a list agree in the cells of several columns was found by comparing the columns side by side, a tenth of
    the time a long list took to compile (2026-12-27). Their codes are one number a line: equal, and in order, as the
    lines' codes are, below zero and beyond what one number holds too (each number's room is told by the columns')."""
    import numpy as np

    import engine.sheet.compiler as path
    drawn = np.random.default_rng(11)
    for at in range(400):
        lines, wide = int(drawn.integers(1, 40)), (3, 1_000, 2 ** 40)[at % 3]
        columns = [drawn.integers(-1, wide, size=lines) for _ in range(int(drawn.integers(1, 6)))]
        told = path._as_one(columns)
        _held, wanted = np.unique(np.stack(columns, axis=1), axis=0, return_inverse=True)
        assert np.array_equal(np.unique(told, return_inverse=True)[1].reshape(-1), wanted.reshape(-1)), (at, columns)
    assert path._as_one([np.array([], dtype=np.int64)]).tolist() == []


def test_a_number_no_float_holds_is_a_cell_like_any_other():
    """A whole number of 400 digits in one cell stopped the sheet from being read at all ("int too large to convert to float",
    2026-12-27). It is compiled, and the figures beside it are what they are."""
    table = _tab([["Item", "Code", "Units"], ["Elm", 10 ** 400, 3], ["Oak", 12, 4], ["Ash", 15, 9]]).tables[0]
    assert [line.cells[2].value for line in table.lines] == [3, 4, 9] and [column.name for column in table.columns if column.col >= 0] == ["Item", "Code", "Units"]


def test_a_tab_told_only_when_a_column_began_is_not_compiled_again():
    """"How long" over 507,504 cells of shifts had three tabs read twice, 6 of the loading's 20 seconds (the messy questions,
    2026-12-27): the loading said nothing of their times but which column the end's began in, and the lengths between the
    two are a column more, which nothing else of a table reads. Such a tab is its first model with that column, and the
    same model as one compiled with the times. Contrast: a column whose times are said to be hours is compiled again,
    since a line may be their sum, and so is a list that wraps, whose cells stand on other rows than its lines. Negative: a
    tab with nothing said of it is its first model as it stands, and one told twice has the column once."""
    head, since, name = ["Job", "Started", "Ended"], {3: TimesRead(since=2)}, "Ended − Started"
    jobs = [[f"j{at}", f"2024-02-{10 + at} 09:15", f"2024-02-{10 + at} {12 + at}:45"] for at in range(8)]
    book = lambda rows: workbook_from_json({"name": "book", "tabs": [{"name": "Jobs", "rows": rows}, {"name": "Costs", "rows": [["Job", "Cost"], ["j0", 5.0], ["j1", 7.5]]}]})     # noqa: E731
    lengths = lambda model: [line.cells[column.position].value for table in model.tabs[0].tables for column in table.columns if column.name == name for line in table.lines]     # noqa: E731

    def both(rows, times):
        first = compile_workbook(book(rows))
        tabs = list(first.tabs)
        again = compile_workbook(book(rows), before=first, times={"Jobs": times})
        assert again.tabs == compile_workbook(book(rows), times={"Jobs": times}).tabs and again.tabs[1] is tabs[1], rows[:2]
        return [new is old for new, old in zip(again.tabs, tabs)], lengths(again), again
    kept, took, model = both([head, *jobs], since)
    assert kept == [True, True] and took == [f"{3 + at}:30" for at in range(8)], (kept, took)
    twice = compile_workbook(book([head, *jobs]), before=model, times={"Jobs": since})
    assert lengths(twice) == took and [column.name for column in twice.tabs[0].tables[0].columns].count(name) == 1
    # what a column's times are may make a line their sum
    shifts = [["Day", "In", "Out", "Hours"], ["Mon", "9:00", "17:05", "8:05"], ["Tue", "9:00", "16:55", "7:55"], ["Wed", "9:00", "18:25", "9:25"], ["Total", None, None, "25:25"]]
    said = {2: TimesRead(names.OF_DAY), 3: TimesRead(names.OF_DAY, since=2), 4: TimesRead(names.IN_HOURS)}
    kept, _took, model = both(shifts, said)
    assert kept == [False, True] and [line.label.split()[0] for line in model.tabs[0].tables[0].lines] == ["Mon", "Tue", "Wed"]
    # a list that wraps into columns beside it: every line of it has its length
    kept, took, model = both([[*head, *head], *([*one, *other] for one, other in zip(jobs[:4], jobs[4:]))], {**since, 6: TimesRead(since=5)})
    assert model.tabs[0].tables[0].wrapped and kept == [False, True] and len(took) == 8, (kept, took)


def test_a_price_lists_line_is_asked_of_where_it_costs_what_two_lighter_ones_do():
    """A postage list by weight, eight lines whose three prices rise with the weight: 3 kg costs in every zone what 1 kg
    and 2 kg cost together, so its line left the list as their total, on figures that say more than CERTAIN, and "how many
    weights are listed" was answered 7 (made-up lists, 2026-12-27). Lines in one proportion in every column tie in all of
    them or in none: that is one tie, and the line is asked of, by its first figure where it holds figures alone. The same
    list with its weights as names is asked of by them. Contrastive: two shops' lines in no one proportion are their
    total's on every column. Negative: a total whose name is left out, blank where its parts begin, is not taken for one
    more line, and neither is a line of figures in no proportion to those over it."""
    from engine.sheet.tied import tied_lines
    def given(rows):
        (table,) = _tab(rows).tables
        return [([cell.value for cell in tied.names], [line.cells[0].value for line in tied.added]) for tied in tied_lines(table)], [line.row for line in table.printed]
    postage = [["Weight (kg)", "Zone 1", "Zone 2", "Zone 3"]] + [[weight, 4.5 * weight, 6.25 * weight, 9.75 * weight] for weight in range(1, 9)]
    assert given(postage) == ([([3.0], [1.0, 2.0])], [4]), given(postage)
    named = [["Parcel", "Zone 1", "Zone 2", "Zone 3"]] + [[f"size {size}", 14.5 * weight, 16.25 * weight, 19.75 * weight] for size, weight in zip("ABCDEFGH", range(1, 9))]
    asked, _printed = given(named)
    assert ["size C"] in [names for names, _added in asked] and all(added for _names, added in asked), asked
    shops = [["Shop", "Spring", "Summer", "Autumn"], ["Hull", 2310.9, 4002.1, 1811.3], ["York", 3641.3, 2105.3, 990.7], ["North", 5952.2, 6107.4, 2802.0], ["Bath", 812.5, 1990.1, 77.3], ["Wells", 1204.8, 713.6, 402.9]]
    assert given(shops) == ([], [4]), given(shops)
    funds = [["Source", "Fund", "July", "August"], [2421, 158, 2366.84, 2366.84], [2422, 384, 48.3, 48.3], [None, None, 2415.14, 2415.14]]
    assert given(funds) == ([], [4]), given(funds)
    amounts = [["Pieces", "Price", "Amount"], [2, 51.25, 102.5], [1, 33.4, 33.4], [3, 84.65, 135.9]]
    assert given(amounts)[0] == [], given(amounts)


def test_a_sheet_of_many_blocks_is_read_once_for_all_its_totals():
    """1,600 groups of eight lines, each under its name and over its total, 2026-12-27: each group's sums were read
    against each of the 1,600 totals, and each of 200 totals against all 16,000 lines added up again: 40 of 50 seconds
    of the loading. What is weighed grows with the lines, no faster; and what the running sums say of a line is what
    adding the list up for it says, on lists of whole numbers, cents, blanks and losses."""
    import random

    import engine.sheet.line_roles as roles
    from engine.sheet.tied import _added_up, _Running

    def weighed(blocks):
        rows = [["Item", "Pieces", "Paid"]]
        for block in range(blocks):
            lines = [[f"thing {block}-{at}", 3 + block + 7 * at, 10.25 + 3.5 * block + 1.75 * at * at] for at in range(4)]
            rows += [[f"Group {block}", None, None], *lines, [f"All {block}", sum(line[1] for line in lines), sum(line[2] for line in lines)]]
        counted, real = [0], roles.sums_to
        def count(*said):
            counted[0] += 1
            return real(*said)
        roles.sums_to = count
        try:
            (table,) = _tab(rows).tables
        finally:
            roles.sums_to = real
        assert len(table.printed) == blocks and len(table.lines) == 4 * blocks, (len(table.printed), len(table.lines))
        return counted[0]
    few, many = weighed(40), weighed(160)
    assert 0 < many <= 6 * few, (few, many)

    drawn = random.Random(11)
    for turn in range(300):
        kind = drawn.choice(("whole", "cents", "small", "either"))
        def figure():
            return {"whole": drawn.randint(0, 900), "cents": round(drawn.random() * 90, 2), "small": drawn.randint(0, 2), "either": drawn.randint(-40, 40)}[kind]
        rows = [["Name", "One", "Two"]] + [[f"n{at}", *[figure() if drawn.random() < 0.9 else None for _ in range(2)]] for at in range(drawn.randint(3, 30))]
        (table,), upto = _tab(rows).tables or (None,), drawn.randint(2, len(rows) - 1)
        if table is None:
            continue
        lines = list(table.lines)
        figures = {at: sum(line.cells[at].value for line in lines[:upto] if at in line.cells and line.cells[at].kind == V_NUMBER) for at in (1, 2)}
        figures = {at: value + drawn.choice((0, 0, 0, 1, 0.01)) for at, value in figures.items() if value}
        for alone in (False, True):
            assert _Running(lines).added_up(figures, alone) == _added_up(figures, lines, alone), (turn, rows, figures, alone)


def test_whole_numbers_with_a_mark_between_them_show_what_they_write_or_leave_it_open():
    """"How many plates does c have?" over "12,5", "7,3" and "20,11" was 20.11, and "Which rooms does Olga clean on Monday?" of
    "101,102" was 101102 (made-up sheets, 2026-12-28): the comma was read as the decimals' or the thousands' wherever it could
    be. A column's cells tell which of them it is, or leave it open. Contrastive: thousands of which one opens with fewer than
    three digits, repeats a group's size or falls ("12,500", "450,000", "871,157") and decimals that open with a zero ("4,02")
    are one number each; a slip among sixty votes ("17, 624") does not make them lists. Negative: whole numbers alone, addresses,
    figures with a unit, numbers under the zero, and two figures on two lines of a cell."""
    open_ones = {("12,5", "7,3", "20,11", "9,2"): (",", ","), ("12,50", "75,25", "8,99"): (",", ","), ("342,669", "516,892", "128,157"): (",", "."), ("101,102", "201", "103,104,105", "202"): (",", ".")}
    several = {("22,31,40", "4", "7,19"): (",", ""), ("1965,1966,1968", "1972,1975", "1964"): (",", ""), ("05, 06", "19, 20", "3", "4"): (",", ""), ("1; 2", "3; 4; 5", "6"): (";", ""),
               ("43, 38", "37, 39", "6, 7, 9"): (",", "")}
    for cells, told in {**open_ones, **several}.items():
        assert numbers_apart(cells) == told, (cells, numbers_apart(cells))
    votes = [f"{at},{at * 7 % 900 + 100}" for at in range(9, 69)]
    for cells in (("12,500", "9,800", "101,000"), ("342,669", "871,157", "516,092"), ("450,000", "132,500", "141,750"), ("4,02", "3,92", "3,70"), ("1,234,567", "2,345,678"), [*votes, "17, 624"],
                  ("3", "4", "5"), ("10 Main St, Elm", "3 Oak Rd, Day"), ("12,5 kg", "7,3 kg"), ("-3,1", "2,4", "1,1"), ("0\n3", "1\n1", "3\n0"), ("12,5", "7", "8", "9")):
        assert numbers_apart(cells) is None, (cells, numbers_apart(cells))
    assert split_items("101,102", ",") == ("101,102",) and split_items("101,102", ",", numbers=True) == ("101", "102") == split_items("101, 102", ",", numbers=True)


def test_a_column_of_numbers_is_read_as_the_loading_says_its_cells_write():
    """What the loading holds of a column of whole numbers with a mark between them (closed.column_records) is what its cells
    are: several numbers, each an item, the cell a text; one thing they tell together, a text of its own; one number, its
    decimals after the comma. Told nothing, the column is read as before. A list of numbers has no first and second figure of
    a cell to add up, a score has one for each side, and the family the tab stands in reads its column alike. It stays what
    it was read to be wherever its cells come to stand: in a compile told of something else, in one of two tables beside
    each other, in a list a page breaks into two blocks, and in the sheet laid out by the items of another column."""
    rooms = ["101,102", "201", "103,104,105", "202,203"]
    sheet = tab_from_json({"name": "Sheet1", "rows": [["Case", "Rooms"], *([f"c{at:02d}", cell] for at, cell in enumerate(rooms))]})
    told_nothing = compile_tab(sheet).tables[0]
    assert told_nothing.columns[1].kind == V_NUMBER and told_nothing.columns[1].items is None and told_nothing.lines[0].cells[1].value == 101102.0, told_nothing.columns[1]
    told = lambda sheet, mark: compile_workbook(WorkbookPayload("book", [sheet]), marks={sheet.name: {2: (mark, 0.9)}}).tabs[0]     # noqa: E731
    model = told(sheet, NUMBERS + ",")
    read = next(column for column in model.tables[0].columns if column.name == "Rooms")
    assert read.items == ListForm(",", numbers=True) and read.numbers == NUMBERS + "," and read.kind == V_TEXT, read
    assert [line.cells[read.position].raw for line in model.tables[0].lines] == rooms and [[item for item, _bracket in cell_items(text, read.items)] for text in rooms] == [["101", "102"], ["201"], ["103", "104", "105"], ["202", "203"]]
    assert [column.name for column in model.tables[0].columns if column.name.startswith("Rooms")] == ["Rooms"], "no first and second figure of a cell"
    sets = told(tab_from_json({"name": "Sheet1", "rows": [["Case", "Sets"], ["a", "6,4"], ["b", "7,5"], ["c", "6,2"]]}), NUMBERS).tables[0]
    assert [(column.name, [line.cells[column.position].value for line in sets.lines]) for column in sets.columns[2:]] == [("Sets #1", [6.0, 7.0, 6.0]), ("Sets #2", [4.0, 5.0, 2.0])]
    sets, cells = sets.columns[1], [line.cells[1].value for line in sets.lines]
    assert sets.kind == V_TEXT and sets.items is None and sets.numbers == NUMBERS and cells == ["6,4", "7,5", "6,2"], (sets, cells)
    # by the semicolon, the lone room a number of the sheet's own
    parted = told(tab_from_json({"name": "Sheet1", "rows": [["Case", "Rooms"], ["a", "12; 14"], ["b", 31], ["c", "21; 22; 23"], ["d", "32; 33"]]}), NUMBERS + ";").tables[0]
    assert parted.columns[1].kind == V_TEXT and [line.cells[1].value for line in parted.lines] == ["12; 14", "31", "21; 22; 23", "32; 33"], parted.columns[1]
    price = told(tab_from_json({"name": "Sheet1", "rows": [["Case", "Price"], ["a", "24,90"], ["b", "189,75"], ["c", "31,40"]]}), ",")
    held = price.tables[0]
    assert held.columns[1].kind == V_NUMBER and [line.cells[1].value for line in held.lines] == [24.9, 189.75, 31.4], [line.cells[1].value for line in held.lines]
    book = workbook_from_json({"name": "Rota", "tabs": [{"name": day, "rows": [["Cleaner", "Rooms"], *([f"{day} {at}", cell] for at, cell in enumerate(rooms))]} for day in ("Mon", "Tue")]})
    laid = compile_workbook(book, marks={"Mon": {2: (NUMBERS + ",", 0.9)}, "Tue": {2: (NUMBERS + ",", 0.9)}})
    assert [tab.tables[0].columns[1].items for tab in laid.tabs] == [ListForm(",", numbers=True)] * 2
    again = compile_workbook(book, before=laid, lists={"Tue": {1: ";"}})
    assert again.tabs[0] is laid.tabs[0] and again.tabs[1] is not laid.tabs[1] and [again.tabs[1].tables[0].columns[1].items, again.tabs[1].tables[0].columns[1].sure] == [ListForm(",", numbers=True), 0.9]
    # beside another table, and in a list the page breaks in two
    guests, floors = ["Ivo", "Ada", "Kim", "Lou"], ["301,302", "205", "110,111", "407,408"]
    lines = [[f"c{at}", room, "", guest, floor] for at, (room, guest, floor) in enumerate(zip(rooms, guests, floors))]
    of = lambda rows, marks: compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]}), marks={"Sheet1": {col: (NUMBERS + ",", 0.9) for col in marks}}).tabs[0].tables     # noqa: E731
    more = [["", "", "", "", f"{guest} L.", floor, 4 + at] for at, (guest, floor) in enumerate(zip(guests, floors))]
    two = of([["Cleaner", "Rooms", "Hours", "", "Guest", "Keys", "Nights"], *([*line[:2], 3 + at, "", *line[3:], 7 - at] for at, line in enumerate(lines)), *more], (2, 6))
    assert [[column.items for column in table.columns] for table in two] == [[None, ListForm(",", numbers=True), None]] * 2 and [len(table.lines) for table in two] == [4, 8], [table.columns for table in two]
    (whole,) = of([["Cleaner", "Rooms", "", "Cleaner", "Rooms"], *lines], (2,))
    assert len(whole.lines) == 8 and whole.columns[1].items == ListForm(",", numbers=True) and [line.cells[1].value for line in whole.lines] == [*rooms, *floors], whole
    # laid out by the items of another column, the place each case stands at is no number there either
    rows = [["Case", "Staff", "Place"], ["a", "Ann, Bo", "120,340"], ["b", "Bo, Cy", "215,480"], ["c", "Ann, Cy, Dee", "310,125"], ["d", "Dee, Eve", "505,770"]]
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})
    (by_item,) = arranged(compile_workbook(book, marks={"Sheet1": {3: (NUMBERS, 0.8)}}), book, compile_workbook)["by item"][1].tabs[0].tables
    place = next(column for column in by_item.columns if column.name == "Place")
    assert (place.kind, place.numbers, place.sure) == (V_TEXT, NUMBERS, 0.8) and [line.cells[place.position].value for line in by_item.lines][:3] == ["120,340", "120,340", "215,480"], place


def test_the_lines_of_a_sheet_laid_out_by_its_items_are_not_read_again():
    """A sheet laid out by its items or its pairs holds the table's titles, one line of headers and a line for each record,
    and says so of each (arranged.py known_roles): the compile reads no line of it for what it is, a third of its time over
    the 16,767 lines DataBench's 057_Spain has by item (2026-12-28), and holds what reading them gave, over titles, a note
    "Source: ...", dates, words alone and figures written in words' cells. Contrastive: a sheet laid out with its headings
    holds lines of other kinds and is read."""
    import engine.sheet.compiler as compiler
    from engine.sheet.arranged import BY_ITEM, BY_PAIR, WITH_HEADINGS, lines_known
    read, asked = compiler._roles_of, []
    crews = [["Case", "Crew", "Hours", "On"], ["Elm", "Ann, Bo", 40.0, "2024-01-05"], ["Oak", "Ann", 90.0, "2024-01-09"], ["Fir", "Cy", 170.0, "2024-02-11"], ["Ash", "Di, Ann", 55.0, "2024-02-12"], ["Yew", "Bo", 70.0, "2024-03-01"], ["Box", "Ann, Cy", 30.0, "2024-03-02"]]
    plain = [row[:2] for row in crews]
    codes = [["Case", "Crew", "Room"], *([case, crew, room] for (case, crew, *_rest), room in zip(crews[1:], ("7", "12a", "n/a", "9", "10", "3b")))]
    for rows in (crews, [["Duty in January"], ["Source: the office"], [None], *crews], plain, codes):
        book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})
        ways = arranged(compile_workbook(book), book, compile_workbook)
        compiler._roles_of = lambda *args: asked.append(args) or read(*args)
        try:
            for way in (BY_ITEM, BY_PAIR):
                payload, known, of = ways[way]
                assert not asked, (rows[0], way)
                assert known == compile_workbook(payload, **lines_known(of)) and asked, (rows[0], way)
                asked.clear()
        finally:
            compiler._roles_of = read
    teams = [["Name", "Points"], ["Reds"], ["Ann", 7.0], ["Bob", 4.0], ["Total", 11.0], ["Blues"], ["Cy", 9.0], ["Dee", 3.0], ["Total", 12.0]]
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": teams}]})
    ways = arranged(compile_workbook(book, headings={"Sheet1": {(2, 1), (6, 1)}}), book, compile_workbook)
    compiler._roles_of = lambda *args: asked.append(args) or read(*args)
    try:
        assert ways[WITH_HEADINGS][1].tabs[0].tables and asked
    finally:
        compiler._roles_of = read


def _priced(rows, codes, **more):
    """The first table of a sheet compiled with what the marks of its amounts were read to stand for, and of tabs where ``rows`` is a dict."""
    tabs = rows if isinstance(rows, dict) else {"Sheet1": rows}
    return compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": name, "rows": held} for name, held in tabs.items()]}), money=codes, **more)


def _said(table, name):
    """What each line of a table holds in the column of that name, None where it holds nothing."""
    column = next(column for column in table.columns if column.name == name)
    return [line.cells[column.position].value if column.position in line.cells else None for line in table.lines]


QUOTES = [["Supplier", "Region", "Quote"], ["Adda", "North", "£840.00"], ["Bryn", "South", "€910.00"], ["Cato", "North", "£765.00"], ["Dina", "South", "€1,120.00"], ["Evo", "North", "£990.00"]]
CODES = {"£": "GBP", "€": "EUR", "$": "USD", "US$": "USD"}


def test_the_mark_a_text_writes_a_currency_by():
    """A sign with the letters that say whose it is, or an ISO 4217 code in capitals; and of a column's cells read together what each says alone."""
    from engine.sheet.values import money_marks, money_written
    written = {"£840.00": "£", "1.234,56 €": "€", "US$ 5": "US$", "US $5": "US$", "GBP 300": "GBP", "300 GBP": "GBP", "$300 CAD": "CAD", "(€350)": "€", "-$20": "$", "€ 1 234": "€",
               "": "", "315.50": "", "12 kg": "", "98*": "", "118 (accounting says 11800)": "", "THE 300": "", "gbp 300": "", "45¢": ""}
    assert {text: money_written(text) for text in written} == written
    cells = [*written, "£1", "£2,000", "€3.50", "CHF 1'200", "£840.00\nper day"]
    assert money_marks(cells) == [money_written(cell) for cell in cells], "cells read together say what each says alone"
    assert money_marks([]) == []


def test_the_currency_of_amounts_written_in_several_is_a_column_of_its_own():
    """Five quotes, three in pounds and two in euros, "add up to 4,625" as bare numbers, and the lowest was the pound quote of 765
    (made-up sheets, 2026-12-29). Where the cells of one column write several currencies, the currency of each line stands in a
    column beside the sheet's (engine/sheet/currencies.py), by what each mark was read to stand for. Contrasts: a sheet that
    writes one, or whose marks all stand for one, a sheet with a column of codes of its own, and one compiled before any mark
    was read, has no such column."""
    from engine.sheet.currencies import UNSAID, written_in_several
    from engine.sheet.names import LABEL, V_TEXT
    table = _priced(QUOTES, CODES).tabs[0].tables[0]
    added = table.columns[-1]
    assert (added.name, added.col, added.role, added.kind, added.of, added.currencies, added.filled, added.distinct) == ("Currency", -1, LABEL, V_TEXT, (2,), True, 5, 2), added
    assert _said(table, "Currency") == ["GBP", "EUR", "GBP", "EUR", "GBP"] and _said(table, "Quote") == [840.0, 910.0, 765.0, 1120.0, 990.0]
    cell = table.lines[1].cells[added.position]
    assert (cell.row, cell.col) == (3, 3), "a line's currency is read off its amount's cell"
    plain = _priced(QUOTES, None).tabs[0].tables[0]
    assert [column.name for column in plain.columns] == QUOTES[0] and {mark: len(lines) for mark, lines in written_in_several(plain, 2)[2].items()} == {"£": 2, "€": 2}

    # none where one currency is written, or all marks stand for one, or the sheet has a column of codes
    swap = lambda **told: [QUOTES[0], *[[name, region, told.get(name, quote)] for name, region, quote in QUOTES[1:]]]     # noqa: E731
    for rows, why in ((swap(Bryn="£910.00", Dina="£1,120.00"), "one currency"), (swap(Bryn="910.00", Dina="1120"), "plain numbers beside one mark"),
                      ([QUOTES[0], *[[name, region, quote.replace("£", "$").replace("€", "US$")] for name, region, quote in QUOTES[1:]]], "two marks of one currency"),
                      ([[*QUOTES[0], "Money"], *[[*line, "gbp" if "£" in line[2] else "eur"] for line in QUOTES[1:]]], "a column of codes of its own")):
        assert not any(column.currencies for column in _priced(rows, CODES).tabs[0].tables[0].columns), why

    # a plain cell beside two marks is in the currency its header states, else in none that is said; a mark no code was read for stands as written
    assert _said(_priced(swap(Cato="765.00"), CODES).tabs[0].tables[0], "Currency") == ["GBP", "EUR", UNSAID, "EUR", "GBP"]
    headed = [["Supplier", "Region", "Quote ($)"], *[[name, region, quote.replace("£", "")] for name, region, quote in QUOTES[1:]]]
    stated = _priced(headed, CODES).tabs[0].tables[0]
    assert _said(stated, "Currency") == ["USD", "EUR", "USD", "EUR", "USD"] and not next(column for column in stated.columns if column.name == "Quote ($)").unit, "the dollars its header names are some lines' only"
    assert _said(_priced(QUOTES, {"£": "GBP"}).tabs[0].tables[0], "Currency") == ["GBP", "€", "GBP", "€", "GBP"]

    # amounts that say the same on every line share one column; those that do not have each their own, by their names
    fees = [[*QUOTES[0], "Deposit", "Bond"], *[[*line, line[2][0] + "50", ("$90", "$80", "€70", "€60", "€50")[at]] for at, line in enumerate(QUOTES[1:])]]
    table = _priced(fees, CODES).tabs[0].tables[0]
    assert [(column.name, column.of) for column in table.columns if column.currencies] == [("Currency", (2, 3)), ("Bond currency", (4,))]
    assert _said(table, "Bond currency") == ["USD", "USD", "EUR", "EUR", "EUR"]
    named = _priced([["Supplier", "Currency", "Quote"], *[[name, region, quote] for name, region, quote in QUOTES[1:]]], CODES).tabs[0].tables[0]
    assert [column.name for column in named.columns if column.currencies] == ["Quote currency"], "a header of the sheet's own keeps its name"


def test_a_currency_the_number_format_shows_is_read_as_one_the_cell_writes():
    """A cell of 840 shown as "£840.00" by its number format alone says the currency the text "£840.00" says (model.Cell.wrote,
    2026-12-29): a column whose formats show two is of several currencies. Contrasts: a format of one down the column, one
    beside plain formats, two units that are no currency, and none; and the figures are the numbers in every case."""
    figures = [float(quote[1:].replace(",", "")) for _name, _region, quote in QUOTES[1:]]
    plain = [QUOTES[0], *[[name, region, figure] for (name, region, _quote), figure in zip(QUOTES[1:], figures)]]

    def read(rows, *beside):
        return compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows, "besideNumbers": list(beside)}]}), money=CODES).tabs[0].tables[0]
    pounds, euros = [2, "£", "", [[1, 1], [3, 1], [5, 1]]], [2, "€", "", [[2, 1], [4, 1]]]
    table = read(plain, pounds, euros)
    assert _said(table, "Currency") == ["GBP", "EUR", "GBP", "EUR", "GBP"] and _said(table, "Quote") == figures
    one_written = [plain[0], plain[1], ["Bryn", "South", "€910.00"], *plain[3:]]
    assert _said(read(one_written, [2, "£", "", [[1, 5]]]), "Currency") == ["GBP", "EUR", "GBP", "GBP", "GBP"], "a cell's own text goes before a format"
    for beside, why in (([[2, "£", "", [[1, 5]]]], "one currency"), ([pounds], "one beside plain numbers"), ([[2, "", " kg", [[1, 2]]], [2, "", " lb", [[3, 3]]]], "units of weight"),
                        ([[2, "£", "", [[9, 4]]], [2, "€", "", [[12, 1]]]], "lines the sheet does not hold"), ([], "none")):
        table = read(plain, *beside)
        assert not any(column.currencies for column in table.columns) and _said(table, "Quote") == figures, why


def test_tabs_alike_in_two_currencies_say_which_each_is_in():
    """A tab in pounds beside one alike in euros are read as one table too: its lines each have their currency, and each tab's own
    amounts, all in one, state it as their unit. Compiling again with what was read, over the compile before it, merges the
    tabs as that one did."""
    leeds, vienna = [["Item", "Cost"], ["Desk", "£280.00"], ["Chair", "£95.00"], ["Lamp", "£48.00"]], [["Item", "Cost"], ["Desk", "€310.00"], ["Chair", "€822.00"], ["Lamp", "€120.00"]]
    before = _priced({"Leeds": leeds, "Vienna": vienna}, None)
    for model in (_priced({"Leeds": leeds, "Vienna": vienna}, CODES), _priced({"Leeds": leeds, "Vienna": vienna}, CODES, before=before)):
        family, = model.families
        assert _said(family.table, "Currency") == ["GBP"] * 3 + ["EUR"] * 3, family.table.columns
        assert [[(column.name, column.unit) for column in tab.tables[0].columns] for tab in model.tabs] == [[("Item", ""), ("Cost", "GBP")], [("Item", ""), ("Cost", "EUR")]]
    alike, = _priced({"Leeds": leeds, "York": leeds}, CODES).families
    assert not any(column.currencies for column in alike.table.columns), "both tabs in pounds"


def test_a_sheet_in_several_currencies_is_laid_out_no_other_way():
    """Laid out by its columns or its groups, its amounts would be added up again, each with no line that says its currency."""
    from engine.sheet.arranged import tables_shown
    assert [len(tables_shown(_priced(rows, CODES))) for rows in (QUOTES, [[cell.replace("€", "£") for cell in line] for line in QUOTES])] == [0, 1]


TESTS = [
    test_a_lines_one_amount_written_in_one_of_several_columns_is_a_column_too, test_a_lines_one_amount_is_a_column_of_the_tabs_it_stands_on_and_of_the_table_that_merges_them,
    test_of_two_blocks_that_add_up_the_same_a_total_is_of_the_one_on_its_sheets_side,
    test_a_small_total_of_a_list_in_blocks_side_by_side_is_told_of_its_own_blocks_lines,
    test_a_total_the_sheet_prints_stays_one_where_it_is_laid_out_with_its_headings, test_a_line_set_apart_is_a_total_where_its_sheet_is_laid_out_with_its_lines_across, test_a_total_printed_over_its_lines_stands_for_those_and_not_for_the_block_before,
    test_a_total_written_as_its_lines_are_is_read_and_asked_of_as_they_are,
    test_a_list_set_under_another_has_a_header_of_its_own,
    test_a_list_its_lines_part_into_blocks_holds_their_totals,
    test_a_magnitude_is_read_by_the_mark_its_column_writes_whichever_cell_stands_first,
    test_a_line_that_marks_no_value_where_the_table_has_figures_is_no_header,
    test_a_column_read_out_of_others_says_which_on_a_family_of_tabs_too,
    test_a_sign_that_a_note_explains_is_its_lines_note, test_the_figures_of_a_name_are_no_sign, test_a_figure_under_a_notes_sign_is_that_figure, test_what_titles_and_notes_say_is_kept_with_what_carries_their_signs,
    test_the_things_a_note_states_are_its_dates_figures_and_words_after_a_label, test_a_column_of_codes_has_the_words_its_legend_spells_out, test_a_count_is_no_code_for_being_one_of_the_legends_numbers, test_the_lines_that_close_a_table_of_words_after_a_gap_are_its_notes,
    test_a_columns_days_in_digits_are_read_in_the_one_order_its_cells_show,
    test_a_texts_share_of_digits_is_counted_without_a_pass_over_each_mark, test_a_persons_name_in_two_columns_is_read_as_one_name_too,
    test_a_columns_numbers_are_read_however_its_country_writes_them, test_what_is_no_number_stays_as_the_sheet_writes_it,
    test_a_column_that_leaves_open_what_it_writes_is_read_as_the_workbooks_others_are, test_a_mark_the_loading_asked_for_reads_its_column_again_and_stays_with_it,
    test_number_parser, test_a_minus_that_touches_a_figure_is_its_sign_where_nothing_touches_it_on_the_left, test_period_parser, test_a_day_in_digits_is_read_whatever_words_stand_beside_its_time, test_format_kinds, test_formula_shapes, test_clean_table_comes_out_unchanged, test_title_lines_give_context, test_multi_row_header_joins_with_merges, test_a_label_carried_right_stops_where_the_group_above_it_ends,
    test_total_lines_are_printed_and_never_records, test_a_named_line_is_no_total_by_a_small_lucky_sum, test_total_word_inside_a_name_stays_a_record, test_total_word_in_prose_is_no_mark,
    test_a_line_set_apart_by_a_sum_or_two_is_given_with_the_lines_it_adds_up, test_a_line_that_adds_up_every_other_in_two_columns_is_their_total_whatever_it_is_called, test_a_line_the_loading_keeps_in_its_list_is_a_record_whatever_it_adds_up_to, test_a_total_under_a_line_kept_in_its_list_adds_up_its_own_lines, test_a_small_sum_that_its_kind_sets_apart_is_a_total_the_loading_may_keep, test_a_line_that_adds_up_the_few_beside_it_is_one_of_the_list_until_the_loading_says_it_stands_for_them, test_a_sheet_laid_out_anew_is_told_which_of_its_lines_are_records,
    test_a_total_printed_over_its_block_is_printed, test_totals_over_their_blocks_above_a_total_at_the_foot_are_printed, test_a_total_over_its_block_is_read_by_the_lines_under_it, test_a_lone_label_over_repeated_labels_is_a_panels_name, test_a_lone_figure_over_repeated_labels_is_a_panels_name, test_labels_over_the_middle_of_their_groups_name_the_whole_group, test_a_total_over_subtotals_and_loose_lines_is_printed, test_published_whole_numbers_tie_within_their_rounding,
    test_a_figure_behind_a_bracket_or_under_a_name_is_a_column, test_columns_of_one_sort_are_laid_out_by_their_cells, test_the_peers_of_a_table_are_words_and_no_column_of_figures, test_the_items_of_cells_of_one_sort_are_laid_out_together,
    test_columns_of_one_sort_are_laid_out_by_column_together, test_each_level_of_a_header_stands_beside_the_name_of_its_column, test_equal_groups_of_columns_are_a_line_each,
    test_a_key_left_of_repeated_names_goes_with_every_block, test_all_names_alike_are_a_peer_run_not_blocks, test_a_label_spanning_the_key_beside_a_figure_is_printed, test_a_column_beyond_the_named_blocks_stays_in_a_table,
    test_the_line_model_artifact_is_small_pinned_and_retrains_the_same, test_training_labels_hold_row_numbers_and_hashes_only, test_a_units_line_repeating_over_new_names_opens_a_table, test_a_total_word_naming_a_column_can_be_a_header,
    test_a_closing_total_ends_its_table_when_records_resume, test_closing_totals_split_where_they_split_before_their_sums_were_bounded, test_a_tie_to_the_cent_holds_through_the_running_sums,
    test_a_column_read_in_its_unit_reads_the_blocks_again,
    test_the_columns_under_a_line_read_the_same_as_the_line_moves_down, test_a_total_of_plain_records_closes_its_table_over_a_summary_below_it, test_a_line_that_numbers_the_columns_names_none_of_them, test_titles_with_one_cell_a_block_part_side_by_side_blocks, test_titles_over_blocks_that_share_the_line_labels_are_a_header_level, test_each_side_by_side_list_has_its_own_bands, test_a_lone_label_between_a_total_and_figures_is_a_band, test_a_lone_label_where_a_band_stands_is_its_sibling, test_a_label_alone_over_figures_heads_them_where_the_loading_says_so, test_a_heading_is_told_by_its_cell_through_the_blocks_of_a_list, test_a_code_line_under_the_first_band_continues_the_header, test_a_lone_label_inside_the_header_is_the_first_band, test_a_block_beside_a_line_or_two_across_a_gutter_is_its_own_table, test_a_list_that_goes_on_under_the_list_beside_it_is_its_own_table, test_an_importers_letters_over_a_sheets_own_header_are_no_line_of_the_sheet, test_a_list_that_ends_above_the_list_beside_it_is_its_own_by_what_it_holds, test_a_list_beside_a_table_is_told_by_the_records_that_go_on_under_it, test_lists_of_one_schema_side_by_side_are_one_family, test_a_list_cut_from_its_tab_reads_as_the_tab_alone_does, test_a_first_record_with_its_figures_missing_is_no_second_header_line, test_a_total_over_two_lines_ties_its_sums_beside_its_means, test_axes_cross_spacers_and_totals_and_reach_flag_columns, test_a_later_line_styled_as_the_header_is_a_header, test_rule_lines_are_spacers_and_never_names, test_a_line_of_marks_beside_its_number_is_a_line_of_the_list_where_the_loading_says_so, test_a_label_columns_leader_dots_are_the_pages, test_a_lone_label_the_next_line_is_indented_under_is_a_band, test_one_long_tie_is_a_total_among_figures_that_do_not_add, test_a_published_total_need_not_be_the_exact_sum, test_a_published_total_over_withheld_cells_is_a_total, test_a_total_printed_at_both_ends_of_its_block, test_a_column_adding_up_the_columns_beside_it_is_a_row_total, test_a_subtotal_names_the_lines_it_adds_up, test_the_total_that_closes_the_last_block_names_its_own_lines, test_a_subtotal_under_a_band_heads_its_lines_one_level_down, test_a_label_indented_under_another_stands_under_it, test_a_total_over_a_total_and_loose_lines_names_them, test_a_total_under_blocks_their_totals_head_is_a_total, test_lines_indented_under_a_line_they_do_not_add_up_to_leave_it_a_record, test_of_which_lines_after_a_totals_breakdown_stand_under_nothing, test_numbers_set_flush_right_with_spaces_are_no_levels, test_a_line_printed_over_its_breakdown_and_its_parts_is_read_at_each_level, test_a_band_indented_under_a_band_stands_under_it, test_no_header_inside_the_filter_range, test_a_data_line_joined_to_a_repeated_header_stays_data, test_a_lone_data_line_called_a_header_stays_in_its_table, test_a_lone_number_over_a_text_indented_under_it_is_a_band,
    test_a_spacer_column_does_not_part_labels_from_their_figures, test_statistic_lines_under_a_date_key_are_printed, test_a_repeated_block_that_differs_opens_a_section, test_a_repeat_after_a_band_keeps_the_bands_section,
    test_bands_under_a_titled_block_stand_under_its_title, test_the_lone_title_over_a_header_is_the_first_band, test_text_records_after_a_dated_title_stay_records, test_a_last_record_with_a_long_name_and_no_figure_stays_a_record, test_a_solid_block_ending_early_does_not_fill_down, test_a_sparse_comment_right_of_a_full_key_does_not_fill_down,
    test_continuation_lines_take_no_label, test_a_family_says_how_much_its_members_repeat_each_other, test_a_date_from_the_clock_is_no_as_of, test_an_unchanged_sheet_keeps_its_hash_and_its_model,
    test_an_axis_holds_one_grain_and_no_totals, test_a_group_axis_needs_one_format, test_a_tall_merge_over_a_number_is_one_figure, test_a_name_keeps_what_the_sheet_wrote, test_published_decimals_tie_within_their_rounding, test_a_lone_label_over_a_breakdown_of_the_whole_heads_it, test_a_total_under_a_header_of_years_is_printed, test_a_header_of_codes_written_with_a_leading_zero_is_added_into_no_total, test_digits_a_number_does_not_give_back_are_kept_as_written, test_a_years_summary_line_adds_some_figures_and_averages_the_others, test_a_total_whose_figures_copy_other_cells_ties_its_blocks, test_running_balance_is_not_a_total, test_a_groups_subtotal_is_printed_wherever_it_stands, test_a_groups_subtotal_within_its_rounding_is_weighed_after_the_screen, test_a_groups_subtotal_tying_by_the_cent_is_weighed_after_the_screen, test_a_total_printed_at_both_ends_of_a_later_block_is_its_twin, test_a_foot_total_under_a_block_printed_at_both_ends_adds_its_lines_once, test_the_line_models_digit_reading_is_each_texts_own, test_a_block_total_at_the_edge_of_each_rule_is_weighed_after_the_reach, test_a_leader_is_found_over_a_texts_tail_as_over_the_whole_text, test_a_long_tables_total_over_the_lines_of_its_other_keys_is_printed, test_a_value_read_as_standing_for_its_columns_others_is_printed_where_no_sum_shows_it, test_a_tab_compiled_again_for_its_groups_reads_its_lines_once, test_a_long_tables_totals_name_the_lines_they_add, test_bands_give_sections,
    test_sparse_label_column_fills_down_and_traces_to_its_source, test_stacked_tables_split, test_repeated_header_continues_its_table, test_side_by_side_blocks_split, test_spacer_columns_do_not_split_one_table,
    test_repeated_blocks_merge_into_one_family, test_a_list_broken_into_blocks_side_by_side_is_one_table, test_a_broken_list_goes_on_in_its_own_order, test_blocks_side_by_side_that_are_no_one_list_stay_tables, test_two_lists_side_by_side_are_one_only_where_their_figures_are_of_one_unit, test_months_across_are_an_axis, test_sequence_and_group_axes, test_stray_cells_are_set_apart_by_kind, test_a_number_with_a_bracketed_aside_reads_as_its_number, test_a_column_of_one_unit_reads_as_numbers, test_hidden_lines_and_columns_are_kept_and_flagged, test_halves_of_a_table_are_one_family_whatever_column_has_no_header, test_a_number_is_read_under_any_currency_mark, test_a_number_with_marks_set_on_it_is_read_in_a_column_of_numbers, test_a_cells_figures_are_columns_named_by_the_words_beside_them, test_a_figure_a_bracket_sets_beside_a_name_is_a_column, test_a_figures_word_is_its_own, test_a_columns_cells_show_that_they_list_things_and_by_which_mark, test_cells_that_each_hold_as_many_parts_may_write_one_thing_by_them, test_the_word_before_the_last_item_is_no_part_of_it, test_an_item_to_a_line_of_a_cell_reads_set_apart, test_a_column_the_loading_reads_as_lists_is_one, test_the_words_a_name_ends_in_are_a_column_where_lines_share_them, test_a_mark_tells_some_of_a_columns_cells_from_the_others, test_a_table_of_lists_is_laid_out_by_its_items, test_the_figures_of_one_cell_in_several_units_are_no_peers, test_a_letters_part_holds_the_whole_name_before_the_figures, test_what_a_few_entities_changed_still_says_something_of_the_entity, test_a_season_is_no_total_of_the_season_before_it, test_a_column_of_places_written_as_ordinals_reads_as_numbers, test_a_column_says_how_it_sets_its_thousands_and_decimals_apart, test_the_layout_of_changes_counts_no_years_between_whole_days, test_a_fraction_written_as_one_sign_is_part_of_its_number, test_a_column_of_magnitudes_reads_each_number_in_full,
    test_an_item_whose_own_name_holds_the_joining_word_stays_whole,
    test_lists_typed_with_several_signs_are_asked_of_by_all_of_them,
    test_a_bare_figure_among_percents_is_a_percent,
    test_label_value_notes, test_tab_family_merges_with_the_tab_name_as_a_column, test_direct_markers_name_the_header, test_style_alone_never_moves_the_first_header, test_a_line_of_withheld_values_is_no_header, test_a_first_record_shaped_like_the_next_is_no_second_header_line, test_a_lone_year_after_a_gap_opens_a_section, test_a_month_under_its_headings_year_is_that_years_month, test_a_column_of_dates_written_in_digits_is_dates,
    test_a_label_and_value_the_records_hold_in_their_column_is_no_note, test_a_header_set_apart_from_its_units_line_by_blank_lines_is_one_header, test_a_value_spanning_columns_is_a_record_not_a_header, test_short_last_lines_under_their_records_are_records, test_a_chart_tab_and_empty_tabs_do_not_crash,
    test_origin_shifts_addresses, test_compile_is_deterministic, test_every_fact_traces_to_a_cell, test_header_decision_is_a_sum_over_named_features, test_xlsx_reader_builds_the_wire_payload,
    test_a_doubled_mark_is_no_value, test_a_numbered_line_of_marks_is_a_record_where_its_number_is_all_that_names_it, test_a_typeset_dash_alone_in_a_cell_is_no_value, test_a_year_of_dashes_is_a_line_of_its_list, test_a_line_that_repeats_one_word_across_the_figures_is_a_record,
    test_header_lines_one_merged_cell_joins_are_one_header, test_figures_add_left_to_right_under_every_interpreter,
    test_a_december_among_months_is_a_month_and_among_seasons_a_season, test_a_month_of_the_calendars_last_year_is_a_month_and_one_of_no_year_a_text, test_a_total_over_its_one_part_is_a_total_where_others_have_two,
    test_a_county_over_its_two_parts_names_them_and_the_towns_of_one, test_a_total_whose_code_says_its_name_again_is_beside_the_lines_of_every_code,
    test_a_line_at_the_end_that_adds_up_every_record_of_one_kind_is_a_total, test_a_time_on_the_day_a_program_counts_from_is_that_time, test_what_a_columns_times_say_is_its_clocks_mark_its_format_or_the_loadings_reading, test_the_time_between_two_moments_of_a_line_is_a_column_of_lengths, test_the_time_between_a_start_and_an_end_is_a_column_of_lengths, test_a_line_whose_times_are_those_over_it_added_up_is_a_total,
    test_a_time_with_a_word_or_a_sign_behind_it_is_that_time_where_its_column_shows_it, test_seconds_alone_are_times_beside_minutes_and_seconds, test_a_long_list_of_times_is_read_line_by_line,
    test_a_date_with_a_mark_on_it_is_that_date, test_a_columns_days_stand_in_the_order_its_cells_show, test_a_lines_own_name_follows_a_day_read_again, test_a_stamp_by_the_twelve_hour_clock_is_a_day, test_each_reading_of_a_tables_cells_is_made, test_days_written_without_a_year_stand_in_one_of_no_meaning, test_a_year_with_a_hyphen_after_it_is_a_span_with_no_end,
    test_the_first_of_a_tables_headings_is_no_header_line, test_dots_before_a_label_that_begins_with_a_digit_say_its_level, test_two_dots_before_a_label_say_its_level_wherever_they_stand, test_a_heading_ends_where_the_lines_come_back_to_its_indent, test_a_total_set_in_alone_says_nothing_of_its_headings_end, test_a_header_printed_again_is_a_header_wherever_one_of_them_is, test_a_heading_closes_the_headings_set_further_in_right_above_it, test_where_the_first_line_and_the_last_add_the_others_up_the_last_is_the_total, test_a_block_under_the_tables_own_header_again_stands_under_no_other_blocks_words, test_a_total_under_its_lines_is_read_by_the_lines_right_over_it, test_labels_stepped_over_the_leading_columns_are_one_column, test_a_line_stands_under_all_that_the_line_over_it_stands_under, test_a_label_printed_on_two_lines_is_one_label, test_a_bracket_a_name_goes_on_after_begins_a_label_of_its_own,
    test_thousands_parted_as_india_or_switzerland_part_them_are_read,
    test_thousands_parted_by_a_space_of_any_width_are_read,
    test_decimals_after_a_comma_are_read_through_to_the_closing_total,
    test_an_amount_with_letters_before_it_is_a_number_where_the_loading_says_what_they_are,
    test_each_columns_marks_are_its_own_over_every_table_of_a_tab,
    test_digits_written_in_groups_hold_no_figures_of_their_own,
    test_small_figures_under_a_header_that_states_percents_are_percents_as_written,
    test_a_line_whose_figures_are_read_out_of_texts_is_named_by_its_name,
    test_a_joining_word_is_looked_for_in_the_cells_that_hold_it,
    test_a_long_list_is_weighed_for_totals_only_as_far_as_a_line_may_be_one, test_the_lines_that_may_add_up_those_beside_them_are_the_same_side_by_side_as_one_by_one, test_a_cell_of_many_words_or_many_figures_is_no_one_figure, test_a_column_is_let_go_once_too_few_of_its_cells_are_left_to_be_what_it_is_read_for, test_a_word_that_joins_long_cells_is_looked_for_by_what_stands_beside_it,
    test_a_column_of_names_is_searched_for_no_decimals_and_no_days, test_a_cells_parts_are_read_with_its_brackets_once, test_a_list_in_quotes_is_read_as_python_reads_it, test_the_codes_of_several_columns_are_one_number_a_line, test_a_number_no_float_holds_is_a_cell_like_any_other,
    test_a_tab_told_only_when_a_column_began_is_not_compiled_again,
    test_a_price_lists_line_is_asked_of_where_it_costs_what_two_lighter_ones_do,
    test_a_sheet_of_many_blocks_is_read_once_for_all_its_totals,
    test_whole_numbers_with_a_mark_between_them_show_what_they_write_or_leave_it_open,
    test_a_column_of_numbers_is_read_as_the_loading_says_its_cells_write,
    test_the_lines_of_a_sheet_laid_out_by_its_items_are_not_read_again,
    test_the_mark_a_text_writes_a_currency_by,
    test_the_currency_of_amounts_written_in_several_is_a_column_of_its_own,
    test_a_currency_the_number_format_shows_is_read_as_one_the_cell_writes,
    test_an_amount_closed_as_rupees_and_shillings_are_is_the_number_it_writes,
    test_tabs_alike_in_two_currencies_say_which_each_is_in,
    test_a_sheet_in_several_currencies_is_laid_out_no_other_way,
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
