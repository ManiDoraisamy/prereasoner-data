"""Hermetic tests of the request-contract helpers the engine keeps (engine/query_contract.py: unreadable cells and
operands, the Coverage certificate) and of the request's answer that carries the planner's records into a reply
(engine/knowledge_query.py KnowledgeQuery.serve: the unreadable-measure refusal, the calculations' clarification and
the empty aggregate's mark)."""
from engine.sql_schema import SchemaGraph


def test_a_note_or_formula_error_keeps_a_column_text():
    """The planner's schema types a column from its cells alone (engine/tables.py TableQuery.schema): a formula error
    among the amounts keeps the column text, and the cell is kept as written."""
    from engine.tables import TableQuery
    planner = TableQuery()
    schema, _, _ = planner.schema([{"name": "orders", "columns": ["amount", "units"],
                                   "rows": [[10, 2], ["#DIV/0!", 3]]}], [])
    assert schema[0]['affinity'] == 'TEXT'
    assert schema[0]['values'] == [10, '#DIV/0!']
    assert schema[1]['affinity'] == 'INTEGER'


def test_final_results_keep_more_than_fifty_rows():
    """A served listing keeps every row its program returned: the choice reads a preview, the answer is whole."""
    from engine.program.catalog import Catalog
    from engine.program.language import Col, Show
    from engine.program.lowering import to_query
    from engine.sheet import compile_workbook, workbook_from_json
    from engine.sql_ast import render_query
    from engine.sql_candidate import ScoredQuery
    from engine.sql_rank import PoolSelection
    table = {'name': 'orders', 'columns': ['Amount'], 'rows': [[i] for i in range(1000)]}
    catalog = Catalog.from_model(compile_workbook(workbook_from_json(
        {'name': '', 'tabs': [{'name': 'orders', 'rows': [['Amount'], *table['rows']]}]})))
    program = Show('t0', (Col('t0', 0),), listing=True)
    query = to_query(program, catalog)
    rows = tuple((i,) for i in range(1000))
    from engine.tables import TableQuery
    planner = TableQuery()
    planner.select_query = lambda question, tables: PoolSelection(
        (ScoredQuery(query, render_query(query), 0.9, ('the different Amount on "orders"',)),), (0,), 0, 0.9,
        programs=(program,), rows=(rows,), catalog=catalog)
    result = planner.serve([table], 'show Amount')
    assert result['valid'] and result['result']['rows'] == table['rows'], result['result']['rows'][:3]


def test_rate_magnitude_cannot_invent_its_unit():
    from engine.calculations.specifications import _rate_scale
    table = {'name': 'orders', 'columns': ['rate', 'rate_pct', 'rate_fraction'], 'rows': [[0.8, 0.8, 0.8]]}
    graph = SchemaGraph.from_tables([table], [])
    refs = {c.ref.name: c.ref for c in graph.columns}
    assert _rate_scale(graph, refs['rate']) is None
    assert _rate_scale(graph, refs['rate_pct']) == (100.0, 'percent')
    assert _rate_scale(graph, refs['rate_fraction']) == (1.0, 'fraction')


def test_long_headers_that_differ_at_the_end_stay_two_fields():
    """A Forms grid's items exceed PostgreSQL's 63 bytes and differ only at the end. Cut to their
    start, they became one repeated field, and every question about either was asked "Which repeated
    field should be used" (review, 2026-10-04). Headers that differ only at the end stay two fields."""
    from engine.column_names import canonical_columns
    grid = 'How satisfied are you with the following aspects of our service? '
    names = canonical_columns(['Name', grid + '[Speed]', grid + '[Support]', grid + '[Support]'])
    assert all(len(name.encode('utf-8')) <= 63 for name in names)
    assert '[Speed]' in names[1] and '[Support]' in names[2], names


def _answered(response, tables, question):
    """KnowledgeQuery.serve over the own-data path's ``response`` (engine/tables.py TableQuery.serve stood in)."""
    from unittest.mock import patch
    from engine.knowledge_query import KnowledgeQuery
    from engine.tables import TableQuery
    owner = object.__new__(KnowledgeQuery)
    with patch.object(owner, "ingest", return_value=(tables, [])), \
            patch.object(owner, "schema", return_value=([], {}, {})), \
            patch.object(KnowledgeQuery, "_measure_refusal", return_value=None), \
            patch.object(TableQuery, "serve", return_value=dict(response)):
        return owner.serve(tables, question)


def test_the_requests_answer_carries_the_planners_proof_and_selection():
    """KnowledgeQuery.serve carries the planner's coverage certificate and selection record into the reply as the
    planner made them, and cannot manufacture a certificate the planner did not give."""
    from engine.query_contract import Coverage
    tables = [{'name': 'responses', 'columns': ['submitted', 'budget'],
               'rows': [['2026-08-11', 18000], ['2026-08-15', 4000]]}]
    question = 'What is the total budget from August 11 to August 15, 2026?'
    sql = "SELECT SUM(budget) FROM responses WHERE submitted >= '2026-08-11' AND submitted < '2026-08-16'"
    proof = Coverage(True).record()
    assert proof['complete']
    for carried in (proof, {'complete': False, 'violations': ['missing date']}):
        response = {'sql': sql, 'result': {'columns': ['total'], 'rows': [[22000]]}, 'coverage': carried,
                    'selection': {'selected': 0}}
        actual = _answered(response, tables, question)
        assert actual['coverage'] == carried and actual['selection'] == response['selection'], actual
        assert actual['result'] == response['result'] and actual['sql'] == sql
    assert 'coverage' not in _answered({'sql': sql}, tables, question), 'an absent proof cannot be manufactured'


def test_an_error_passes_through():
    """Production, 2026-10-05: the planner served nothing for "keyword volume for home inspection checklist", and a
    wording gate read its error against no SQL and asked "Which interpretation should I use?" with nothing to choose.
    An error has no query to check: it reaches the reply as the planner gave it."""
    question = 'keyword volume for home inspection checklist'
    tables = [{'name': 'Checklist', 'columns': ['Keyword', 'Avg. monthly searches'],
               'rows': [['home inspection checklist', 5000]]}]
    served = _answered({'sql': None, 'result': None, 'error': 'planner: no executable AST candidate'}, tables, question)
    assert served['error'] == 'planner: no executable AST candidate' and not served.get('clarify'), served
    assert 'check' not in served, served


def test_the_requests_answer_carries_a_clarification():
    """The planner's clarification (since 2026-11-21 only the retry's word that the sheet cannot answer the question,
    engine/retry.py) reaches the reply through KnowledgeQuery.serve, which copies the planner's keys it knows, the
    reading's read-as line among them."""
    asked = {'sql': None, 'result': None, 'error': None, 'clarify': True, 'dropped': [],
             'read_as': 'the total Avg. monthly searches of the Keyword home inspection checklist',
             'reason': ("I read this as “the total Avg. monthly searches of the Keyword home inspection checklist”, "
                        "but I'm not confident that is what you asked. Ask again with the column names as your "
                        "sheet spells them.")}
    served = _answered(asked, [{'name': 'Checklist', 'columns': ['Keyword'], 'rows': []}],
                       'keyword volume for home inspection checklist')
    assert {key: served.get(key) for key in ('clarify', 'reason', 'read_as', 'error')} == {
        key: asked[key] for key in ('clarify', 'reason', 'read_as', 'error')}, served


def _aggregate(rows, functions=("SUM",), columns=("sum",)):
    """The own-data path's answer as KnowledgeQuery.serve receives it: the typed planner has published aggregate
    evidence in ``computation``."""
    return {"sql": "SELECT SUM(...)", "result": {"columns": list(columns), "rows": rows},
            "read_as": "the total budget of the rows in Africa",
            "check": {"state": "decided", "level": "very_likely_correct", "confidence": 0.93},
            "computation": {"verified": True, "source": "typed_ast", "branches": [
                {"outputs": [{"numeric": True, "aggregate_functions": list(functions)}]}]}}


def test_an_answer_that_holds_nothing_says_which_of_the_two_it_is():
    """Regression for an OBSERVED silent wrong answer (2026-09-08). SUM over an empty relation is one all-NULL row,
    which rendered as [['']] and was returned as if it were an answer: 'total budget in Africa' on a dataset with no
    African row. The own-data path tells the two apart where it reads its rows (engine/program/execute.py _displayed):
    of no line there is no row, of lines whose cells are blank there is a row of blanks; both are served with the mark
    the choice gave them, and the reply says which it is (engine/answer_presentation.py terminal_reply). "No rows in
    your data match this question" was said of the south team's bonuses, two lines that leave theirs blank (2026-12-26)."""
    from engine.answer_presentation import terminal_reply
    tables = [{"name": "leads", "columns": ["country", "budget"], "rows": [["France", 100]]}]
    for rows, reply in (([], "None: no row matches."), ([[None]], "Not recorded"), ([[""]], "Not recorded")):
        served = _answered(_aggregate(rows), tables, "total budget in Africa")
        assert not served.get("clarify") and served["result"]["rows"] == rows and served["check"]["level"] == "very_likely_correct", served
        assert terminal_reply({"status": "answered", "answer": served["result"], "check": served["check"], "read_as": served["read_as"]}) == reply


def test_real_aggregates_and_plain_selects_keep_their_mark():
    """A real total, a genuine zero COUNT, a plain SELECT, and a multi-row result are served with the mark the choice
    gave them."""
    tables = [{"name": "leads", "columns": ["country", "budget"], "rows": [["France", 100]]}]
    unchanged = {
        "a real total": (_aggregate([[113000]]), "total budget"),
        "a genuine zero count": (_aggregate([[0]], functions=("COUNT",), columns=("count",)), "how many leads in Africa"),
        "a multi-row aggregate": (_aggregate([[1], [2]]), "budget by country"),
        "a plain select of an empty cell": ({**_aggregate([[""]]), "computation": {"branches": [
            {"outputs": [{"aggregate_functions": []}]}]}}, "the remark for Bo"),
        "a payload with no computation": ({**_aggregate([[""]]), "computation": None}, "x"),
    }
    for label, (payload, question) in unchanged.items():
        served = _answered(payload, tables, question)
        assert served["check"] == payload["check"], f"{label} must keep its mark, got {served['check']}"


def test_a_sheets_title_is_no_column_for_the_unreadable_measure_refusal():
    """The refusal of a total over a column holding a cell that is no number names a column of the request's first
    line. On a sheet whose first line is its title, that "column" is the title and the cells under it are the
    sheet's labels: "which state had the highest monthly average number of total TANF recipient families" was
    refused naming the 59 states under "TANF: Total Number of Families" (fresh dev as served, 2026-11-28). The
    refusal stands only where the sheet compiler names a column so; a real column of text amounts is still one."""
    from engine.knowledge_query import KnowledgeQuery
    from engine.tables import normalize_tables

    titled = normalize_tables([{"name": "TFam", "columns": ["TANF: Total Number of Families", "", "", ""], "rows": [
        ["Fiscal Year 2023", "", "", ""], ["State", "Oct-22", "Nov-22", "Average FY 2023"], ["U.S. Totals", 300, 320, 310],
        ["Alabama", 100, 110, 105], ["Alaska", 90, 95, 92.5], ["Arizona", 110, 115, 112.5]]}])
    assert KnowledgeQuery._compiled(titled, "TANF: Total Number of Families") == []
    assert KnowledgeQuery._compiled(titled, "State") and KnowledgeQuery._compiled(titled, "average fy 2023")
    plain = normalize_tables([{"name": "orders", "columns": ["city", "amount"], "rows": [["Paris", "12 EUR"], ["Lyon", 5], ["Nice", 7]]}])
    assert KnowledgeQuery._compiled(plain, "amount"), "a text amount under its own header is still refused by name"
    # a sheet sent under its columns' letters: "the total of column D" names the column the sheet heads "Average FY 2023"
    lettered = normalize_tables([{"name": "TFam", "columns": [f"Column {letter}" for letter in "ABCD"], "rows": [
        ["TANF: Total Number of Families", "", "", ""], *titled[0]["rows"]]}])
    assert [column.kind for name in ("Column D", "average fy 2023", "Column A") for _table, column in KnowledgeQuery._compiled(lettered, name)] == ["number", "number", "text"]


def test_a_total_over_withheld_cells_is_answered_not_refused():
    """The never-read set's read (2026-12-10) asked 23 of 1,774 questions back with "the named measure is not numeric".
    US government sheets withhold values with cells that hold no digit ("(D)", "Suppressed"; fresh dev's 172 workbooks
    hold 37,047 in their columns of numbers). One makes the planner's column text, and the total was refused although
    the reader reads the sheet compiler's column of numbers, which sets such cells apart. Where no cell of a column of
    that name holds a figure, the refusal is not made. A figured cell, on the same tab or on another tab's column of
    the same name, still refuses."""
    from engine.knowledge_query import KnowledgeQuery
    from engine.tables import normalize_tables

    def sheet(california, name="establishments"):
        return {"name": name, "columns": ["State", "Establishments", "Employees"], "rows": [
            ["Alabama", "1,204", "35,120"], ["Alaska", "(D)", "4,410"], ["Arizona", "2,310", "61,045"],
            ["Arkansas", "877", "Suppressed"], ["California", california, "402,118"], ["Colorado", "2,005", "55,780"]]}

    def refusal(sheets, question):
        norm = normalize_tables(sheets)
        return KnowledgeQuery._measure_refusal(norm, question, SchemaGraph.from_tables(norm, ()))

    total, average = "What is the total establishments across all states?", "What is the average employees per state?"
    withheld = [sheet("12,450")]
    assert refusal(withheld, total) is None and refusal(withheld, average) is None
    # Contrast on the same sheet: a cell holding a figure is an amount the total would leave out.
    assert "11800" in refusal([sheet("118 (accounting says 11800)")], total)
    # Two tabs with a column of the name: the refusal reports the first one's cells, and the second's figure refuses.
    assert refusal([sheet("12,450"), sheet("118 (accounting says 11800)", "establishments 2025")], total)


def test_a_named_amount_with_a_cell_that_is_no_number_is_refused_naming_the_cell():
    """Planted-text test (2026-10-08): with one amount "118 (accounting says 11800)" the amount column is text. Every
    cell that is not a number counts, however many there are (the planted-text review, 2026-10-08: a threshold on their
    share once let a mostly malformed amount be replaced by another column), and the refusal names them
    (query_contract.unreadable_cells)."""
    from engine.query_contract import unreadable_cells
    assert unreadable_cells(["n/a", "pending", "12", ""]) == ["n/a", "pending"]
    assert unreadable_cells(["118", "95", None]) is None
    # Negative: a text column the question groups by is no operand (sql_rank.aggregate_operand).
    from engine.sql_rank import aggregate_operand
    assert aggregate_operand("total amount by status", ["status"], "SUM") is None
    assert aggregate_operand("the total order amount by status", ["amount", "status"], "SUM") == "amount"
    # A phrase ends with its sentence (Spider DEV 945, 2026-10-08): the next sentence's "first names" was read as the
    # average's operand, and the question was refused for the names not being numbers.
    asked = ("Which professionals have operated a treatment that costs less than the average? "
             "Give me their first names and last names.")
    assert aggregate_operand(asked, ["first_name", "last_name"], "AVG") is None


def test_a_named_amount_that_is_no_number_is_never_replaced_by_a_saved_reference_column():
    """The planted-text test in the browser (2026-10-09): beside the owner's saved reference `ordered`, whose
    `estimated amount` is numeric, a malformed amount made "which city has the highest total amount" rank the cities by
    the reference's estimated amounts. The amount the question names cannot be totaled (query_contract.unreadable_operand);
    nothing stands in for it."""
    from engine.query_contract import unreadable_operand
    from engine.tables import csv_table, table_from_rows

    def orders(amount_of_101):
        return csv_table("id,city,ordered,currency,amount\n"
                         f"101,London,Pipe,GBP,{amount_of_101}\n102,London,Cap,GBP,95\n103,Paris,Hat,EUR,180\n"
                         "104,Cleveland,Van,USD,3400\n105,Cleveland,Snacks,USD,35", "orders")

    ordered = table_from_rows("ordered", ["ordered", "category", "estimated amount"],
                              [["Pipe", "Accessory", 18.5], ["Cap", "Apparel", 29.99], ["Hat", "Apparel", 32],
                               ["Van", "Vehicle", 15000], ["Snacks", "Snack", 5.99]])
    bad = orders("118 (accounting says 11800)")
    graph = SchemaGraph.from_tables([bad, ordered], ())
    assert unreadable_operand("total amount by city", graph) == ("amount", ["118 (accounting says 11800)"], "SUM")
    assert unreadable_operand("which city has the highest total amount?", graph)[0] == "amount"
    assert unreadable_operand("the average amount", graph)[2] == "AVG"
    # Contrast: a clean amount, or a question naming the reference's column more fully, asks for no refusal.
    assert unreadable_operand("total amount by city", SchemaGraph.from_tables([orders("118"), ordered], ())) is None
    assert unreadable_operand("total estimated amount by city", graph) is None
    assert unreadable_operand("how many orders", graph) is None
    # A column with no number at all is no measure: the release's dataset gate (2026-10-09) refused "total transfers
    # signed in August" for the dates of `signed`, read as the operand after the participle; a Yes/No `paid` alike.
    transfers = csv_table("hospital,signed,paid,transfers\nMayo Clinic,2026-08-04,Yes,14\n"
                          "Toronto General,2026-08-06,No,8\nMount Sinai,2026-07-30,Yes,9", "transfers")
    sheet = SchemaGraph.from_tables([transfers], ())
    assert unreadable_operand("total transfers signed in August", sheet) is None
    assert unreadable_operand("total transfers paid", sheet) is None
    assert unreadable_operand("total amount", SchemaGraph.from_tables([orders("n/a")], ()))[1] == ["n/a"]


def test_a_negated_comparative_is_a_bound_and_not_an_exclusion():
    """Spider DEV 153 and 1028, 2026-10-10: "weighing no less than 3000 and no more than 4000" read "no" as an
    exclusion. A negated comparative is a bound, never an exclusion cue (closed_class.EXCLUSION_CUES); a negation
    that is no bound is still an exclusion."""
    from engine.closed_class import EXCLUSION_CUES
    assert not EXCLUSION_CUES.search("cars weighing no less than 3000 and no more than 4000")
    # Negative: a negation that is no bound is still an exclusion.
    for asked in ("people who do not play poker", "semesters with no students enrolled", "has no more pets"):
        assert EXCLUSION_CUES.search(asked), asked
    # Review of 2026-10-10: the exclusion cue kept its own list of comparatives, so "not older than 35" asked for an
    # exclusion while "not higher than 35" did not. Every comparative the parser reads is a bound.
    for word in ("higher", "greater", "older", "younger", "taller", "cheaper", "more", "fewer"):
        assert not EXCLUSION_CUES.search(f"people not {word} than 35"), word



def test_a_total_is_refused_only_for_the_cells_the_sheets_own_reading_leaves_out():
    """"What is the total fee?" was refused with "The Fee column has 2 values that aren't numbers ('(350)', '(1,125)')" in
    12 of 12 ways of writing an amount that the sheet compiler reads as one: the request's planner, whose cells the refusal
    judged by, knows a dollar sign, a percent sign and a comma between thousands (2026-12-29). A total of the compiled
    column leaves none of them out. What it does leave out is named, and that alone: a cell with a figure in it that is no
    number, on whichever tab a column of the name stands, and one whose formula failed, not one that says a value is withheld."""
    from engine.knowledge_query import KnowledgeQuery
    from engine.tables import normalize_tables

    def refusal(*sheets, question="What is the total fee?"):
        norm = normalize_tables([{"name": f"fees {at}", "columns": ["Client", "Fee"], "rows": [[f"Client {chr(65 + n)}", cell] for n, cell in enumerate(cells)]}
                                 for at, cells in enumerate(sheets)])
        return KnowledgeQuery._measure_refusal(norm, question, SchemaGraph.from_tables(norm, ()))

    ways = {"in brackets": ["1200", "(350)", "480", "(1,125)", "90"], "dollars in brackets": ["$1,200.00", "($350.00)", "$480.00", "$90.00"],
            "a minus before the sign": ["$1,200.00", "-$350.00", "$480.00", "$90.00"], "euros": ["€1,240.00", "315.50", "€980.00", "2210", "€145.75"],
            "pounds": ["£40.00", "£265.00", "0", "£118.00"], "whose dollars": ["US$ 500", "US$ 720", "300", "US$ 95"], "a mark": ["120", "98*", "143", "77", "210"],
            "spaced thousands": ["1 234", "15 600", "980", "75", "2 010"]}
    for way, cells in ways.items():
        assert refusal(cells) is None, way
        assert refusal(cells, question="What is the average fee?") is None, way
    note = "118 (accounting says 11800)"
    assert refusal(["1200", "(350)", note, "480", "90"]) == f"The Fee column has a value that isn't a number ({note!r}), so it can't be totaled."
    assert refusal(["1200", "(350)", "n/a", "480", "#N/A", "90"]) is None
    for code in ("#DIV/0!", "#REF!", "#VALUE!", "#NAME?"):     # tests/test_scale.py asks the first of a live engine: 10 for a total of 10 and an amount that failed
        assert refusal(["1200", "(350)", "n/a", "480", code, "90"]) == f"The Fee column has a value that isn't a number ({code!r}), so it can't be totaled."
    assert note in refusal(["1200", "(350)", "480", "90"], ["75", note, "60", "15"])
    # A column that is no column of numbers has no total: the planner's own cells are named.
    assert "unknown" in refusal(["12", "unknown", "late", "see Ann", "to be told"], question="What is the total fee?")


TESTS =[value for name, value in globals().copy().items() if name.startswith('test_') and callable(value)]

if __name__ == '__main__':
    # Exercise the sheet compiler offline. No key or label represents a group in these fixtures.
    from tests.test_answer import FakeTransport, _with_transport
    for test in TESTS:
        _with_transport(FakeTransport(lambda *_: {}), test)
        print('PASS', test.__name__)
