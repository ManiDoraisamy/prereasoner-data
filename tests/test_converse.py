"""Shared deterministic answer presentation and explicit reference generation contracts."""
from __future__ import annotations

import json
import sys
import types
from unittest.mock import patch

from engine import reference_generation as converse, llm


def _gen(chunks, columns, rows, instruction=None, emit=None):
    """Call generate_master with a FAKE Gemini stream that yields `chunks` (a str is sent as one chunk; a
    list is streamed piece by piece, letting a test split JSONL mid-line). Returns (out, captured) where
    captured has the user/system prompt the stream was asked for."""
    chunks = [chunks] if isinstance(chunks, str) else list(chunks)
    cap = {}

    def stream_text(*, system, prompt, max_output_tokens, timeout_seconds=60.0):
        cap["user"] = prompt; cap["system"] = system; cap["max_output_tokens"] = max_output_tokens
        return iter(chunks)

    with patch.object(llm, "stream_text", stream_text):
        return converse.generate_master("series", columns, rows, instruction=instruction, emit=emit), cap



def test_a_clarification_without_a_reason_names_the_words_it_could_not_read():
    """"keyword volume for home inspection checklist" was answered "I need one more detail before I can answer that.
    Which interpretation should I use?", with nothing to choose (2026-10-05). A clarification with no reason and no
    proposed question names the words the engine dropped."""
    from engine.answer_presentation import terminal_reply
    assert terminal_reply({'status': 'clarify', 'clarify': {'dropped': ['volume']}}) == (
        "I couldn't tell what “volume” means in your sheets. Ask again with the column's name as the sheet spells it.")
    assert terminal_reply({'status': 'clarify', 'clarify': {'dropped': ['volume', 'trend']}}).startswith(
        "I couldn't tell what “volume” and “trend” mean in your sheets.")
    # The engine's own reason and its proposal stay the reply.
    reason = "I couldn't tell which column “volume” means. Did you mean Avg. monthly searches?"
    assert terminal_reply({'status': 'clarify', 'clarify': {'reason': reason, 'dropped': ['volume']}}) == reason
    assert terminal_reply({'status': 'clarify', 'clarify': {'proposed': 'total amount', 'dropped': ['sales']}}) == (
        'I need one more detail before I can answer that. Try asking: “total amount”')

def test_the_sheets_are_told_one_line_a_table():
    """The reply to a question about the sheets themselves (engine/tables.py sheets_held): one table is a sentence,
    several are a list, one line each in the workbook's order; a table under a title is told with it, a sheet without a
    table says so, a wide table's columns are counted past the ones listed, and a link written in a header stays text."""
    from engine.answer_presentation import COLUMNS_LISTED, terminal_reply

    def reply(*sheets):
        return terminal_reply({'status': 'described', 'sheets': [
            {'sheet': name, 'tables': [{'title': title, 'rows': rows, 'columns': columns, 'lines': None} for title, rows, columns in tables]}
            for name, tables in sheets]})

    assert reply(('Orders (EU)', [(None, 1, ['Tier', 'Amount'])])) == (
        'Your sheet **Orders (EU)** has 1 row. Columns: Tier, Amount.')
    assert reply(('Report', [('Sales by region', 4, ['Region', 'Sales']), (None, 12, ['Month', 'Visits'])])) == (
        'Your sheet has these tables:\n\n- **Report** “Sales by region”: 4 rows. Columns: Region, Sales\n'
        '- **Report**: 12 rows. Columns: Month, Visits')
    assert reply(('Read me', []), ('Plan *draft*', [(None, 1500, ['[x](https://a.example)'])])) == (
        'I can see 2 sheets:\n\n- **Read me**: no table\n'
        '- Plan *draft*: 1,500 rows. Columns: [x] (https://a.example)')
    assert reply(('Read me', [])) == 'Your sheet **Read me** has no table.'

    def printing(rows, totals):
        return terminal_reply({'status': 'described', 'sheets': [
            {'sheet': 'Budget', 'tables': [{'title': None, 'rows': rows, 'totals': totals, 'columns': ['Line', '2025'], 'lines': None}]}]})

    assert printing(2, 1) == 'Your sheet **Budget** has 2 rows and a total row. Columns: Line, 2025.'      # Rent, Power and Total: three lines to a person
    assert printing(9, 3) == 'Your sheet **Budget** has 9 rows and 3 total rows. Columns: Line, 2025.'
    assert printing(1, 0) == 'Your sheet **Budget** has 1 row. Columns: Line, 2025.'

    def headerless(rows, *lines):
        return terminal_reply({'status': 'described', 'sheets': [
            {'sheet': 'To do', 'tables': [{'title': None, 'rows': rows, 'columns': None, 'lines': list(lines)}]}]})

    assert headerless(1, ['Task', 'Owner']) == 'Your sheet **To do** has one line, “Task, Owner”.'
    assert headerless(2, ['Task', 'Owner'], ['Write', 'Ann']) == 'Your sheet **To do** has two lines, “Task, Owner” and “Write, Ann”.'
    assert headerless(1200, ['1', '2'], ['3', '4']) == 'Your sheet **To do** has 1,200 lines, the first “1, 2”.'
    assert headerless(1, ['n' * 200]).endswith('has one line, “' + 'n' * 80 + '…”.')
    wide = reply(('Wide', [(None, 2, [f'c{at}' for at in range(COLUMNS_LISTED + 3)])]))
    assert wide.endswith(f'c{COLUMNS_LISTED - 1} and 3 more.'), wide


def test_a_sheet_that_cannot_answer_says_why_and_asks_nothing():
    """The owner's entry list (2026-12-22): "number of customers from US" on a sheet with no country was answered "The
    spreadsheet does not include a country column to identify which customers are from the US. Which interpretation
    should I use?", with no interpretation to choose. The retry's word that the sheet does not hold what the question
    asks (its check's answerable false, engine/tables.py retry_answer) is the whole reply, one sentence. So is every
    other reason the engine gives for no answer (the review of 2026-12-25), and one that only the person can settle, the
    currency a sheet names nowhere, asks for it (engine/calculations/registry.py)."""
    from engine.calculations.registry import calculation_clarify
    from engine.answer_presentation import terminal_reply
    reason = "The spreadsheet does not include a country column to identify which customers are from the US."
    check = {'state': 'retried', 'level': None, 'confidence': None, 'answerable': False, 'reason': reason}
    assert terminal_reply({'status': 'clarify', 'clarify': {'reason': reason, 'dropped': []}, 'check': check}) == reason
    assert terminal_reply({'status': 'clarify', 'clarify': {'reason': reason[:-1], 'dropped': []}, 'check': check}) == reason
    asked = {'state': 'warned', 'level': 'likely_wrong', 'confidence': 0.4, 'answerable': None}
    assert terminal_reply({'status': 'clarify', 'clarify': {'reason': reason}, 'check': asked}) == reason

    def told(**assessment):
        clarified = calculation_clarify('q', {}, [{'specification': 'currency', 'target': 'USD', 'status': 'unmet', 'realized': False, **assessment}])
        return terminal_reply({'status': 'clarify', 'clarify': {'reason': clarified['reason'], 'proposed': clarified['proposed']}})

    assert told() == "I couldn't confirm this amount in USD."
    assert told(source_currency={'state': 'absent', 'values': []}) == ("Your data doesn't say which currency the amounts are in, so I can't convert "
                                                                       'them into USD. Which currency are they in?')


def test_reply_presents_the_computed_answer_without_external_processing():
    from engine.answer_presentation import terminal_reply
    with patch.object(llm, 'generate_text', side_effect=AssertionError('Results must not reach Gemini')):
        assert terminal_reply({'status': 'answered', 'answer': {'columns': ['net_amount'], 'rows': [['876.50']]}}) == '876.50'
        assert terminal_reply({'status': 'answered', 'answer': {'rows': [[-120]]}}) == '-120'
        assert terminal_reply({'status': 'clarify', 'clarify': {'reason': 'Choose a measure'}}) == 'Choose a measure.'
        reason = 'GBP can mean converting every order into GBP or keeping only the orders recorded in GBP'
        assert terminal_reply({'status': 'clarify', 'clarify': {'reason': reason}}) == reason + '.'
        assert terminal_reply({'status': 'clarify', 'clarify': {'reason': reason + '.'}}) == reason + '.'
        assert terminal_reply({'status': 'clarify', 'clarify': {'reason': 'Which Amount column should I use?'}}) == 'Which Amount column should I use?'
        # A refusal naming cells that are not numbers asks nothing: it ended "Which interpretation should I use?"
        # with nothing to choose (the planted-text test in the browser, 2026-10-09).
        unreadable = "The amount column has a value that isn't a number ('118 (accounting says 11800)'), so it can't be totaled."
        assert terminal_reply({'status': 'clarify', 'clarify': {'reason': unreadable}}) == unreadable
        rows = [['Ava', 'Travel'], ['Cleo', None]]
        assert terminal_reply({'status': 'answered', 'answer': {'columns': ['customer', 'category'], 'rows': rows}}) == '- customer: Ava; category: Travel\n- customer: Cleo; category: Not recorded'
        # A long answer lists its first rows and how many there are: the Sheets sidebar has no workbook, and
        # "shown in the workbook" left a 160-row total with no number (2026-10-05). Wide rows list fewer.
        large = {'status': 'answered', 'answer': {'columns': ['customer', 'category'], 'rows': rows * 6}}
        listed = terminal_reply(large)
        assert listed.startswith('- customer: Ava; category: Travel\n- customer: Cleo; category: Not recorded\n')
        assert listed.count('- customer: ') == 10 and listed.endswith('\n\nThe first 10 of 12 rows.'), listed
        wide = {'status': 'answered', 'answer': {'columns': ['note'], 'rows': [['x' * 900]] * 3}}
        assert terminal_reply(wide).endswith('\n\nThe first 2 of 3 rows.')
        huge = {'status': 'answered', 'answer': {'columns': ['note'], 'rows': [['x' * 2100]] * 3}}
        assert terminal_reply(huge) == 'The answer has 3 rows, each too long to show here.'
        # The add-ons link a reply listed in part to all its rows by this sentence (lib/turn-renderer.js).
        import pathlib
        import re
        renderer = pathlib.Path(__file__).resolve().parents[1] / 'web' / 'public' / 'lib' / 'turn-renderer.js'
        pattern = re.search(r'var PARTIAL_ROWS = /(.+)/;', renderer.read_text(encoding='utf-8'))[1]
        many = {'status': 'answered', 'answer': {'columns': ['plan'], 'rows': [['a']] * 1160}}
        assert re.search(pattern, terminal_reply(many))[1] == '1,160'
        assert not re.search(pattern, terminal_reply({'status': 'answered', 'answer': {'columns': ['plan'], 'rows': rows}}))
        assert terminal_reply({'status': 'error', 'error': 'Invalid date'}) == 'Invalid date'
        assert 'again' in terminal_reply({'status': 'error', 'error': 'Engine is busy; retry shortly'})


def test_an_engine_failure_is_one_sentence_the_user_can_act_on():
    """A 500 reached chat users as the words "internal server error", a lost connection as the engine's
    internal address, and a clarification's proposal as "Try: total commission_percent Which
    interpretation should I use?" (2026-10-04)."""
    from engine import answer_presentation as presentation
    from engine.answer_presentation import terminal_reply
    failures = {
        'internal server error': {'status': 'error', 'error': 'internal server error', 'http_status': 500},
        'unreachable': {'status': 'error', 'unreachable': True,
                        'error': 'could not reach the Prereasoner engine at https://engine.internal: refused'},
        'gateway page': {'status': 'error', 'http_status': 502, 'error': 'engine returned non-JSON (HTTP 502): <html>'},
        'exception text': {'status': 'error', 'error': "KeyError: 'amount'"},
        'payload echo': {'status': 'error', 'error': 'no CSV (need {tables:[…], question})'},
    }
    for name, shaped in failures.items():
        reply = terminal_reply(shaped)
        assert reply == presentation.UNAVAILABLE_REPLY, (name, reply)
    assert terminal_reply({'status': 'error', 'error': 'sign in required', 'http_status': 401}) == presentation.SIGN_IN_REPLY
    # A question the search read no query from is the user's to reword, not a passing failure (2026-10-05).
    for error in ('planner: no valid AST candidate', 'planner: no executable AST candidate',
                  'planner: no single-query AST candidate'):
        assert terminal_reply({'status': 'error', 'error': error}) == presentation.UNREAD_REPLY, error
    assert terminal_reply({'status': 'error', 'error': 'request rate limit exceeded', 'http_status': 429}) == presentation.BUSY_REPLY
    assert terminal_reply({'status': 'error', 'error': 'conversation limit reached', 'http_status': 429}) \
        == presentation.CONVERSATION_LIMIT_REPLY
    assert terminal_reply({'status': 'error', 'error': 'conversation has too many analyses'}) \
        == presentation.FULL_CONVERSATION_REPLY
    # Text the engine wrote for the user still reaches them.
    assert terminal_reply({'status': 'error', 'error': 'The interpretation could not be verified. Please retry.'}) \
        == 'The interpretation could not be verified. Please retry.'
    # A proposed question is quoted as one the user can send, with no interpretation prompt after it.
    assert terminal_reply({'status': 'clarify', 'clarify': {
        'reason': 'I need one more detail before I can answer that.', 'proposed': 'total commission_percent'}}) \
        == 'I need one more detail before I can answer that. Try asking: “total commission_percent”'
    assert terminal_reply({'status': 'clarify', 'clarify': {'reason': 'Which amount', 'proposed': 'total amount'}}) \
        == 'Which amount. Try asking: “total amount”'


def test_a_blank_answer_or_a_link_in_a_cell_is_shown_as_data():
    """Serving writes a missing value as "", which answered a blank cell with an empty reply, and a
    cell holding "[x](https://…)" rendered as a live link in the chat (2026-10-04)."""
    from engine.answer_presentation import terminal_reply
    # A result that holds nothing is a question back, with how it was read when the route says: a flat "No matching rows
    # were found" or "No value was recorded" was false 34 times in 186 on real sheets (2026-11-01).
    unsure = ("I'm not confident I read this question right. Ask again with the column names as your sheet spells them.")
    for rows in ([], [['']], [['   ']], [[None]], [['', None], ['', '']]):
        assert terminal_reply({'status': 'answered', 'answer': {'columns': ['note'], 'rows': rows}}) == unsure
    read = terminal_reply({'status': 'answered', 'read_as': 'note where id is 5', 'answer': {'columns': ['note'], 'rows': []}})
    assert read.startswith('I read this as “note where id is 5”, but')
    rows = [['Ava', ''], ['Cleo', 'Travel']]
    assert terminal_reply({'status': 'answered', 'answer': {'columns': ['customer', 'category'], 'rows': rows}}) \
        == '- customer: Ava; category: Not recorded\n- customer: Cleo; category: Travel'
    link = '[Reset your password](https://example.com/login)'
    single = terminal_reply({'status': 'answered', 'answer': {'columns': ['note'], 'rows': [[link]]}})
    listed = terminal_reply({'status': 'answered', 'answer': {'columns': ['customer', 'note'],
                                                              'rows': [['Ava', link], ['Bo', 'ok']]}})
    for reply in (single, listed):
        assert '](' not in reply and 'Reset your password' in reply and 'https://example.com/login' in reply


def test_nobody_and_a_blank_cell_are_said_where_the_answer_carries_its_mark():
    """"Who earns more than 200k" is nobody, and "when is Pia's birthday" a blank cell; chosen so among the question's
    readings, each was still answered with a question back, "I'm not confident I read this question right" (2026-12-26).
    An own-data answer carries its mark's level, and at each of the four it is said as it is: no row is none, and rows
    whose every cell is blank are not recorded, what was left out said after it. Contrastive: a result that carries no
    mark, or one without a level, asks back as before, with how it was read. Negative: a row that holds anything, a zero
    among them, is told as data, its blank cell beside it."""
    from engine.answer_presentation import terminal_reply

    def reply(rows, check=None, columns=('note',), **more):
        return terminal_reply({'status': 'answered', 'answer': {'columns': list(columns), 'rows': rows}, 'check': check, **more})
    blanks = ([['']], [['   ']], [[None]], [['', None], ['', '']])
    for level in ('very_likely_correct', 'likely_correct', 'likely_wrong', 'very_likely_wrong'):
        check = {'state': 'answered', 'level': level, 'confidence': 0.6, 'reason': 'I read this as: names where salary is above 200000.'}
        assert reply([], check, read_as='names where salary is above 200000') == 'None: no row matches.', level
        assert [reply(rows, check, read_as='birthday where name is Pia') for rows in blanks] == ['Not recorded'] * 4, level
        assert reply([], check, unmatched={'rows': 2, 'of': 9}) == 'None: no row matches.\n\n2 of 9 source rows could not be matched and were excluded.'
        # negative: a row that holds something
        assert reply([['Ava', '']], check, ('customer', 'birthday')) == 'customer: Ava; birthday: Not recorded'
        assert reply([[0]], check) == '0' and reply([['', 0]], check, ('customer', 'orders')) == 'customer: Not recorded; orders: 0'
    for check in (None, {}, {'state': 'retried', 'level': None, 'reason': 'Retried.'}):
        for rows in ([], *blanks):
            assert reply(rows, check) == "I'm not confident I read this question right. Ask again with the column names as your sheet spells them.", (check, rows)
            assert reply(rows, check, read_as='names where salary is above 200000').startswith('I read this as “names where salary is above 200000”, but'), (check, rows)


def test_a_listed_answer_reads_as_a_one_number_answer_does():
    """"which country has the most deposits?" was answered "- country: Switzerland; sum: 1550" one
    line under Switzerland's total as "1,550", and the top US-dollar city as "total_usd: 3495"
    (Chrome gate, 2026-10-04). A computed column is written as a one-number answer is; a value taken
    from the data, a year or an ID, as it is."""
    from engine.answer_presentation import terminal_reply
    country = {'kind': 'reference', 'source': 'Wikidata', 'column': 'country'}
    total = {'kind': 'derived', 'source': 'Prereasoner', 'operation': 'SUM', 'measure': True}
    top = {'status': 'answered', 'answer': {'columns': ['country', 'sum'], 'rows': [['Switzerland', 1550]],
                                            'column_provenance': [country, total]}}
    assert terminal_reply(top) == 'country: Switzerland; sum: 1,550'
    usd = {'specification': 'currency', 'status': 'satisfied', 'realization': 'converted', 'target': 'USD'}
    city = {'status': 'answered', 'calculations': [usd],
            'answer': {'columns': ['city', 'total_usd'], 'rows': [['Cleveland', 3495]],
                       'column_provenance': [{'kind': 'input', 'source': 'upload'}, total]}}
    assert terminal_reply(city) == 'city: Cleveland; total USD: 3,495.00'
    # one line's converted amount, shown beside its name, is the engine's figure too: it was written "608.415294186114182622"
    # (2026-12-28). Contrast: an amount as the sheet holds it stands as it is written there.
    uploaded = {'kind': 'input', 'source': 'upload'}
    largest = {'status': 'answered', 'calculations': [{**usd, 'figure': False}],
               'answer': {'columns': ['Order', 'Total \u2192 USD', 'Year'], 'rows': [['S-2', '608.415294186114182622', 2026]],
                          'column_provenance': [uploaded, uploaded, uploaded]}}
    assert terminal_reply(largest) == 'Order: S-2; Total \u2192 USD: 608.42; Year: 2026'
    assert terminal_reply({**largest, 'calculations': []}) == 'Order: S-2; Total \u2192 USD: 608.415294186114182622; Year: 2026'
    year = {'kind': 'derived', 'source': 'Prereasoner', 'operation': 'DatePart'}
    count = {'kind': 'derived', 'source': 'Prereasoner', 'operation': 'COUNT', 'measure': True}
    average = {'kind': 'derived', 'source': 'Prereasoner', 'operation': 'AVG', 'measure': True}
    yearly = {'status': 'answered', 'answer': {
        'columns': ['order_year', 'count', 'avg'], 'rows': [[2026, 1200, '4.66666666666666666667'], [2025, 3, 2]],
        'column_provenance': [year, count, average]}}
    assert terminal_reply(yearly) == ('- order year: 2026; count: 1,200; avg: 4.67\n'
                                      '- order year: 2025; count: 3; avg: 2')
    products = {'status': 'answered', 'answer': {'columns': ['product_name'], 'rows': [['Delta'], ['Omega']],
                                                 'column_provenance': [{'kind': 'input', 'source': 'upload'}]}}
    assert terminal_reply(products) == '- Delta\n- Omega'
    # Without a record for every column, nothing is taken for a computed number.
    bare = {'status': 'answered', 'answer': {'columns': ['order_year', 'count'], 'rows': [[2026, 1200]]}}
    assert terminal_reply(bare) == 'order year: 2026; count: 1200'
    # A share of each row is written in percent as a one-number share is, where the engine says so (its ``unit``): the
    # average growth of each region was "0.0825" and "0.21" (2026-12-26). What names the row and a blank stay as they are,
    # and a list cut short to fit a reply is written so too; without the unit the same figures are numbers. Until the same
    # evening one unit was said of every column: the growth beside the total sales of each region was 0.0825 still. The unit
    # of several columns is a list, one a column; a list of another length is of no column, and writes nothing in percent.
    grown = {'status': 'answered', 'unit': [None, 'percent'], 'answer': {
        'columns': ['order_year', 'avg'], 'rows': [[2026, '0.0825'], [2025, '-0.21'], [2024, None], [2023, 1]], 'column_provenance': [year, average]}}
    assert terminal_reply(grown) == '- order year: 2026; avg: 8.25%\n- order year: 2025; avg: -21%\n- order year: 2024; avg: Not recorded\n- order year: 2023; avg: 100%'
    assert terminal_reply({**grown, 'unit': None}) == '- order year: 2026; avg: 0.0825\n- order year: 2025; avg: -0.21\n- order year: 2024; avg: Not recorded\n- order year: 2023; avg: 1'
    long = {**grown, 'answer': {'columns': ['city', 'avg'], 'rows': [[f'{at} ' + 'x' * 400, '0.0825'] for at in range(12)], 'column_provenance': [{'kind': 'input', 'source': 'upload'}, average]}}
    lines = terminal_reply(long).split('\n')
    assert lines[4:] == ['', 'The first 4 of 12 rows.'] and all(line.endswith('; avg: 8.25%') for line in lines[:4]), lines
    for wrong in (['percent'], ['percent', None, 'percent'], [], [None, None]):
        assert terminal_reply({**grown, 'unit': wrong}) == terminal_reply({**grown, 'unit': None}), (wrong, terminal_reply({**grown, 'unit': wrong}))
    beside = {'status': 'answered', 'unit': ['as written', 'percent', None], 'answer': {'columns': ['min', 'avg', 'sum'], 'rows': [[1987, '0.0825', 79500]], 'column_provenance': [average, average, total]}}
    assert terminal_reply(beside) == 'min: 1987; avg: 8.25%; sum: 79,500' and terminal_reply({**beside, 'unit': None}) == 'min: 1,987; avg: 0.0825; sum: 79,500'


def test_a_warned_answer_says_so_by_its_mark_not_its_reply():
    """A warned, erred or retried answer (the response's ``check``, engine/tables.py answer_check) says so by its mark,
    whose reason opens on a click beside a Retry (owner, 2026-11-21): the reply is the answer alone. The reasons say how
    it was read, how sure the choice was and what else it may mean."""
    from engine.answer_presentation import answered_reason, erred_reason, retried_reason, terminal_reply, warned_reason
    answer = {'columns': ['Plan', 'total Amount'], 'rows': [['price_a', 20]]}
    check = {'state': 'warned', 'reason': warned_reason('the total of Amount', 'the total of Amount on "NT"', 0.5, False)}
    assert terminal_reply({'status': 'answered', 'answer': answer, 'check': check}) == 'Plan: price_a; total Amount: 20'
    assert check['reason'] == 'I read this as “the total of Amount”, 50% sure; it may also mean “the total of Amount on "NT"”.'
    assert warned_reason('the total of Amount', 'the total of Amount [C]', 0.87, True).endswith(
        '“the total of Amount [C]” reads the same way and gives another answer; the question does not say which.')
    assert erred_reason('the total of Amount', 0.3) == (
        'This answer is very likely wrong. I read this as “the total of Amount”, 30% sure.')
    assert erred_reason(None, None) == 'This answer is very likely wrong. I could not read this question from the sheet.'
    assert retried_reason('Adds Amount.') == 'Retried: Gemini 4 Neon wrote this query. Adds Amount.'
    assert answered_reason('the total of Amount', 0.93) == 'I read this as “the total of Amount”, 93% sure.'


def test_a_malformed_converse_body_is_a_client_error_not_a_500():
    """`clarify: true`, `answer: "42"` and a row of 5 raised inside the renderer, and /api/converse
    answered 500 (review, 2026-10-04). A unit is a word or a list of one a column, some of them none, and no number."""
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import server

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(body):
        request = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_address[1]}/api/converse", data=json.dumps(body).encode(),
            method="POST", headers={"Authorization": "Bearer token", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        with patch.object(server, "_verify_principal", lambda _token, conversation=None: ("sub-1", "uid-1")):
            for body in ({"clarify": True}, {"answer": "42"}, {"answer": {"rows": [5]}},
                         {"answer": {"columns": "n", "rows": [[5]]}}, {"error": ["boom"]},
                         {"answer": {"rows": [[5]]}, "calculations": "currency"}, {"answer": None, "unit": 3},
                         {"answer": {"columns": ["region", "growth"], "rows": [["North", "0.0825"]]}, "unit": [None, 3]}, {"answer": None, "unit": [["percent"]]}, {"answer": None, "unit": {"growth": "percent"}}):
                status, reply = post(body)
                assert status == 400 and "wrong shape" in reply["error"], (body, status, reply)
            assert post({"answer": {"columns": ["n"], "rows": [[5000]]}}) == (200, {"reply": "5,000"})
            assert post({"answer": {"columns": ["region", "growth"], "rows": [["North", "0.0825"]]}, "unit": [None, "percent"]}) == (200, {"reply": "region: North; growth: 8.25%"})
            assert post({"clarify": {"reason": "Which Amount column should I use?"}}) \
                == (200, {"reply": "Which Amount column should I use?"})
    finally:
        httpd.shutdown()


def test_an_instruction_that_is_no_text_is_a_client_error_not_an_unavailable_model():
    """POST /api/master/generate with an ``instruction`` that is no text answered 503 "generate unavailable", as if Gemini
    had failed (production, 2026-12-26): the prompt's own strip raised an AttributeError before any model was asked."""
    import contextlib
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import server

    asked = []

    def stream_text(*, prompt, **_kw):
        asked.append(prompt)
        return iter([_jsonl(["city", "tax"], [["Paris", "20"]])])

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(**more):
        request = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_address[1]}/api/master/generate", method="POST",
            data=json.dumps({"name": "taxes", "columns": ["city", "tax"], "rows": [["Paris"]], **more}).encode(),
            headers={"Authorization": "Bearer token", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    filled = (200, {"columns": ["city", "tax"], "rows": [["Paris", "20"]]})
    try:
        with patch.object(server, "_verify_principal", lambda _token, conversation=None: ("sub-1", "uid-1")), \
                patch.object(server.llm, "available", lambda: True), patch.object(llm, "stream_text", stream_text), \
                patch.object(server.H, "_acquire_paid_budget", lambda *_: contextlib.nullcontext()):
            for wrong in (5, 1.5, True, ["add tax"], {"add": "tax"}):
                assert post(instruction=wrong) == (400, {"error": "instruction must be text"}), wrong
            assert not asked, "nothing is asked of the model"
            assert [post(), post(instruction=None), post(instruction=""), post(instruction="add tax")] == [filled] * 4
            assert [("add tax" in prompt) for prompt in asked] == [False, False, False, True]
    finally:
        httpd.shutdown()


def test_unavailable_gemini_reaches_reference_generation_as_llm_unavailable():
    from engine import config as cfg
    with patch.object(cfg, 'GOOGLE_CLOUD_PROJECT', None):
        try:
            converse.generate_master('series', ['series'], [['Doyle']])
        except llm.LLMUnavailable:
            pass
        else:
            raise AssertionError('Expected unavailable generation')


def _jsonl(cols, rows):
    return json.dumps({"columns": cols}) + "\n" + "".join(json.dumps({"row": r}) + "\n" for r in rows)


def test_preserves_existing_and_fills_empty():
    # Doyle.category is already "Detective Fiction"; the model tries to OVERWRITE it -> it must be PRESERVED.
    jl = _jsonl(["series", "category", "author"],
                [["Doyle", "OVERWRITE", "Arthur Conan Doyle"], ["Christie", "Mystery", "Agatha Christie"]])
    out, _ = _gen(jl, ["series", "category", "author"], [["Doyle", "Detective Fiction", ""], ["Christie", "", ""]])
    assert out["rows"][0] == ["Doyle", "Detective Fiction", "Arthur Conan Doyle"], out["rows"]
    assert out["rows"][1] == ["Christie", "Mystery", "Agatha Christie"], out["rows"]


def test_preserves_by_column_name_even_if_model_reorders():
    jl = _jsonl(["series", "author", "category"], [["Doyle", "someone else", "WRONG"]])   # reordered header
    out, _ = _gen(jl, ["series", "category", "author"], [["Doyle", "Detective Fiction", ""]])
    row = dict(zip(out["columns"], out["rows"][0]))
    assert row["category"] == "Detective Fiction", out          # preserved despite reorder + overwrite attempt
    assert row["author"] == "someone else", out                 # empty cell filled


def test_instruction_and_current_rows_reach_the_prompt():
    _, cap = _gen(_jsonl(["series"], [["Doyle"]]), ["series"], [["Doyle"]],
                  instruction="Fill only the empty cells.")
    assert "Fill only the empty cells." in cap["user"], cap["user"]
    assert "Current rows" in cap["user"], cap["user"]


def test_entity_only_adds_columns():
    out, _ = _gen(_jsonl(["series", "genre", "origin"], [["Doyle", "Detective", "UK"]]), ["series"], [["Doyle"]])
    assert out["columns"] == ["series", "genre", "origin"], out["columns"]
    assert out["rows"][0] == ["Doyle", "Detective", "UK"], out["rows"]


def test_ragged_row_normalized_to_width():
    jl = json.dumps({"columns": ["series", "a", "b"]}) + "\n" + json.dumps({"row": ["Doyle", "x"]}) + "\n"
    out, _ = _gen(jl, ["series"], [["Doyle"]])
    assert out["rows"][0] == ["Doyle", "x", ""], out["rows"]


def test_streaming_emits_header_then_rows_in_order():
    jl = _jsonl(["series", "genre"], [["Doyle", "Detective"], ["Christie", "Mystery"]])
    ev = []
    _gen(jl, ["series"], [["Doyle"], ["Christie"]], emit=lambda *a: ev.append(a))
    nodes = [n for n, *_ in ev]
    assert nodes[0] == "mcols", ev
    assert nodes[1] == "mrows/0000" and nodes[2] == "mrows/0001", ev      # zero-padded keys keep RTDB child order
    assert dict((n, v) for n, v in ev)["mrows/0000"] == ["Doyle", "Detective"], ev


def test_incremental_parse_survives_chunk_splits_midline():
    jl = _jsonl(["series", "genre"], [["Doyle", "Detective"], ["Christie", "Mystery"]])
    chunks = [jl[i:i + 5] for i in range(0, len(jl), 5)]        # arbitrary 5-char chunks, split across + inside lines
    out, _ = _gen(chunks, ["series"], [["Doyle"], ["Christie"]])
    assert out["columns"] == ["series", "genre"], out
    assert out["rows"] == [["Doyle", "Detective"], ["Christie", "Mystery"]], out


def test_fallback_when_model_returns_one_nested_json_blob():
    blob = json.dumps({"columns": ["series", "genre"], "rows": [["Doyle", "Detective"]]})   # ignored JSONL -> one blob
    out, _ = _gen(blob, ["series"], [["Doyle"]])
    assert out["rows"] == [["Doyle", "Detective"]], out


def test_fallback_handles_a_code_fence():
    blob = "```json\n" + json.dumps({"columns": ["series", "g"], "rows": [["Doyle", "x"]]}) + "\n```"
    out, _ = _gen(blob, ["series"], [["Doyle"]])
    assert out["rows"] == [["Doyle", "x"]], out


def test_no_entities_returns_empty_without_calling_the_model():
    out, cap = _gen("{}", ["series"], [["", ""]])              # blank entity -> nothing to do, no model call
    assert out["rows"] == [], out
    assert "user" not in cap, "the model was called for an empty entity list"


def test_trace_deletion_filters_by_conversation():
    import engine.trace as trace

    records = {
        "job-a": {"conversation_id": "c_" + "a" * 32},
        "job-b": {"conversation_id": "c_" + "b" * 32},
    }

    class _Ref:
        def __init__(self, job=None):
            self.job = job
            self.match = None
        def order_by_child(self, key):
            assert key == "conversation_id"
            return self
        def equal_to(self, value):
            self.match = value
            return self
        def get(self, shallow=False):
            if self.match is not None:
                return {key: value for key, value in records.items()
                        if value.get("conversation_id") == self.match}
            return {key: True for key in records} if shallow else dict(records)
        def child(self, job):
            return _Ref(job)
        def delete(self):
            if self.job is None:
                records.clear()
            else:
                records.pop(self.job, None)

    fake_admin = types.ModuleType("firebase_admin")
    fake_admin.db = types.SimpleNamespace(reference=lambda path: _Ref())
    previous_module = sys.modules.get("firebase_admin")
    previous_url = trace.RTDB_URL
    previous_ensure = trace.ensure_app
    try:
        sys.modules["firebase_admin"] = fake_admin
        trace.RTDB_URL = "https://example.invalid"
        trace.ensure_app = lambda: None
        assert trace.delete_traces("uid", "c_" + "a" * 32) == 1
        assert set(records) == {"job-b"}
    finally:
        trace.RTDB_URL = previous_url
        trace.ensure_app = previous_ensure
        if previous_module is None:
            sys.modules.pop("firebase_admin", None)
        else:
            sys.modules["firebase_admin"] = previous_module


TESTS = [
    test_a_clarification_without_a_reason_names_the_words_it_could_not_read,
    test_the_sheets_are_told_one_line_a_table,
    test_a_sheet_that_cannot_answer_says_why_and_asks_nothing,
    test_reply_presents_the_computed_answer_without_external_processing,
    test_an_engine_failure_is_one_sentence_the_user_can_act_on,
    test_a_blank_answer_or_a_link_in_a_cell_is_shown_as_data,
    test_nobody_and_a_blank_cell_are_said_where_the_answer_carries_its_mark,
    test_a_listed_answer_reads_as_a_one_number_answer_does,
    test_a_warned_answer_says_so_by_its_mark_not_its_reply,
    test_a_malformed_converse_body_is_a_client_error_not_a_500,
    test_an_instruction_that_is_no_text_is_a_client_error_not_an_unavailable_model,
    test_unavailable_gemini_reaches_reference_generation_as_llm_unavailable,
    test_preserves_existing_and_fills_empty,
    test_preserves_by_column_name_even_if_model_reorders,
    test_instruction_and_current_rows_reach_the_prompt,
    test_entity_only_adds_columns,
    test_ragged_row_normalized_to_width,
    test_streaming_emits_header_then_rows_in_order,
    test_incremental_parse_survives_chunk_splits_midline,
    test_fallback_when_model_returns_one_nested_json_blob,
    test_fallback_handles_a_code_fence,
    test_no_entities_returns_empty_without_calling_the_model,
    test_trace_deletion_filters_by_conversation,
]


def main():
    failed = []
    for t in TESTS:
        try:
            t(); print(f"  ok   {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed.append(t.__name__); print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\nConverse: {len(TESTS) - len(failed)} passed, {len(failed)} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
