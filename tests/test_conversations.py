"""Hermetic tests for conversation quotas, pagination, and deletion."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from engine import conversations


class _Connection:
    def __init__(self, cursor):
        self.cursor_value = cursor
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return self.cursor_value

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def test_a_sheet_uploaded_when_a_client_opened_is_no_chat_until_a_question_names_it():
    """A client uploads a sheet as soon as it has read it, before anyone asks (2026-10-30): the upload makes no line in
    the conversations list, and the first question, asked by the conversation's id, names the chat."""
    class Cursor:
        def __init__(self):
            self.statements, self.one, self.rows = [], (1,), []

        def execute(self, statement, params=None):
            self.statements.append((statement, params))

        def fetchone(self):
            return self.one

        def fetchall(self):
            return self.rows

    cursor = Cursor()
    connection = _Connection(cursor)
    cid = "c_" + "7" * 32
    with patch.object(conversations, "_pg", return_value=connection):
        assert conversations.resolve_conversation("user", cid, "total sales", []) == cid
    named = [params for statement, params in cursor.statements
             if statement.startswith('UPDATE "chat"."conversation" SET initial_prompt')]
    assert named == [("total sales", cid)]
    named_blank_only = next(statement for statement, _ in cursor.statements if "SET initial_prompt" in statement)
    assert "COALESCE(initial_prompt, '') = ''" in named_blank_only
    # A later question, or an upload with no question, names nothing.
    cursor.statements.clear()
    with patch.object(conversations, "_pg", return_value=connection):
        conversations.resolve_conversation("user", cid, "", [])
    assert not any("SET initial_prompt" in statement for statement, _ in cursor.statements)
    cursor.statements.clear()
    with patch.object(conversations, "_pg", return_value=connection):
        conversations.conversation_page("user", 10)
    assert "COALESCE(c.initial_prompt, '') <> ''" in cursor.statements[0][0]


def test_conversation_page_uses_a_stable_timestamp_and_id_cursor():
    stamp = datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc)

    class Cursor:
        rows = [("c_" + "c" * 32, "third", stamp),
                ("c_" + "b" * 32, "second", stamp),
                ("c_" + "a" * 32, "first", stamp)]

        def __init__(self):
            self.statement = ""
            self.params = ()

        def execute(self, statement, params=None):
            self.statement = str(statement)
            self.params = tuple(params or ())

        def fetchall(self):
            return self.rows

    cursor = Cursor()
    connection = _Connection(cursor)
    with patch.object(conversations, "_pg", return_value=connection):
        page = conversations.conversation_page("user", limit=2)
    assert [item["question"] for item in page["conversations"]] == ["third", "second"]
    assert page["next_cursor"] == f"{stamp.isoformat()}|c_{'b' * 32}"
    assert "ORDER BY c.created_at DESC, c.conversation_id DESC" in cursor.statement
    assert cursor.params == ("user", 3)
    assert connection.commits == 1 and connection.closed

    cursor = Cursor()
    cursor.rows = []
    connection = _Connection(cursor)
    with patch.object(conversations, "_pg", return_value=connection):
        conversations.conversation_page("user", limit=2, before=page["next_cursor"])
    assert "(c.created_at, c.conversation_id) < (%s, %s)" in cursor.statement
    assert cursor.params == ("user", stamp, "c_" + "b" * 32, 3)


def test_save_state_locks_and_replaces_only_the_previous_state_bytes():
    class Cursor:
        def __init__(self):
            self.statements = []
            self.one = None

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'SELECT analysis, retry, dataset_version FROM "chat"."conversation_turn"' in text:
                self.one = None                                  # no kept turn: the latest completed revision decides
            elif "SELECT c.source_bytes, c.state_bytes" in text:
                self.one = (100, 20, 1)
            elif "SELECT ar.dataset_version" in text:
                self.one = (1,)
            elif 'FROM "chat"."analysis_revision"' in text:
                self.one = (0,)

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    cid = "c_" + "d" * 32
    with patch.object(conversations, "_pg", return_value=connection), \
            patch.object(conversations.config, "max_conversation_storage_bytes", return_value=200):
        assert conversations.save_state("user", cid, {"ok": True}) == {"saved": cid, "stale": False}
    assert "pg_advisory_xact_lock" in cursor.statements[0][0]
    update = next(item for item in cursor.statements if item[0].startswith('UPDATE "chat"."conversation"'))
    assert json.loads(update[1][0]) == {"ok": True}
    assert update[1][1] == len(update[1][0].encode("utf-8"))
    assert connection.commits == 1 and connection.rollbacks == 0 and connection.closed


class _StaleStore:
    """The store as _answer_stale reads it: the conversation's dataset version and stored source hash, its kept turns
    in the order they settled (each its workbook descriptor and kept retry) and its workbook revisions ((analysis id,
    revision) -> (dataset version, status, order completed))."""

    def __init__(self, version, turns=(), revisions=None, state=None, source_hash="b" * 64):
        self.version, self.turns, self.revisions, self.state = version, list(turns), dict(revisions or {}), state
        self.source_hash = source_hash
        self.statements = []
        self.one = None
        self.rows = []

    def execute(self, statement, params=None):
        text = str(statement)
        self.statements.append((text, params))
        if "SELECT c.source_bytes, c.state_bytes" in text:
            self.one = (100, 20, self.version, None)
        elif "SELECT c.source_bytes, c.source_hash, c.dataset_version" in text:
            self.one = (20, self.source_hash, self.version)
        elif "SELECT c.initial_prompt" in text:
            self.one = ("total amount", [], self.state, self.source_hash, self.version)
        elif 'SELECT analysis, retry' in text and 'FROM "chat"."conversation_turn"' in text:
            assert "ORDER BY seq DESC LIMIT 1" in text, text
            held = [turn for turn in self.turns if _shown_by(text, params, turn)]
            last = held[-1] if held else None
            self.one = None if last is None else (
                (last["analysis"], last.get("retry"), last.get("dataset_version")) if "dataset_version" in text
                else (last["analysis"], last.get("retry")))
        elif "SELECT ar.dataset_version" in text and "ar.revision = %s" in text:
            _conversation, analysis_id, revision, status = params
            held = self.revisions.get((analysis_id, revision))
            self.one = (held[0],) if held and held[1] == status else None
        elif "SELECT ar.dataset_version" in text:
            assert "ORDER BY ar.completed_at DESC" in text and params[-1] == "complete", (text, params)
            done = [held for held in self.revisions.values() if held[1] == "complete"]
            self.one = (max(done, key=lambda held: held[2])[0],) if done else None
        elif 'FROM "chat"."analysis_revision"' in text or "SUM(" in text:
            self.one = (0,)
        elif "conversation_turn" in text:
            self.rows = []

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.rows


def _shown_by(text, params, turn) -> bool:
    """Whether a kept turn passes the last-answered query's condition as Postgres reads it: its status, or (where the
    query asks) its kept retry's check state (``retry #>> '{check,state}'``)."""
    if "status = %s" not in text:
        return True
    if "retry #>> '{check,state}' = %s" in text:
        return turn.get("status") == params[1] or ((turn.get("retry") or {}).get("check") or {}).get("state") == params[2]
    return turn.get("status") == params[-1]


_A, _B = "a_" + "1" * 32, "a_" + "2" * 32


def _turn(analysis, retry=None, status="answered", version=None):
    return {"analysis": analysis, "retry": retry, "status": status, "dataset_version": version}


def _revision(analysis_id, revision):
    return {"analysis_id": analysis_id, "revision": revision}


def _retried(analysis, answerable=True, version=None):
    check = {"state": "retried"} if answerable else {"state": "retried", "answerable": False}
    retry = {"reply": "180", "analysis": analysis, "check": check}
    return retry if version is None else {**retry, "dataset_version": version}


# (case, the conversation's dataset version, its kept turns, its revisions, whether the answer shown is stale)
_DONE = "complete"
_STALE_CASES = [
    ("the shown answer read the sheets the conversation stores", 1, [_turn(_revision(_A, 1))], {(_A, 1): (1, _DONE, 1)}, False),
    # another tab uploaded new sheets after the answer (release review, 2026-10-07)
    ("the sheets changed after the shown answer", 2, [_turn(_revision(_A, 1))], {(_A, 1): (1, _DONE, 1)}, True),
    ("no answer yet", 1, [], {}, False),
    # the latest completed revision is the earlier turn's retry, on the sheets before the edit: it does not decide
    ("a retry kept for an earlier turn, completed after the last turn's answer", 2,
     [_turn(_revision(_A, 1), _retried(_revision(_A, 2))), _turn(_revision(_B, 1))],
     {(_A, 1): (1, _DONE, 1), (_B, 1): (2, _DONE, 2), (_A, 2): (1, _DONE, 3)}, False),
    ("the last turn's kept retry read the stored sheets", 2, [_turn(_revision(_A, 1), _retried(_revision(_A, 2)))],
     {(_A, 1): (1, _DONE, 1), (_A, 2): (2, _DONE, 2)}, False),
    ("the last turn's kept retry read older sheets", 2, [_turn(_revision(_A, 1), _retried(_revision(_A, 2)))],
     {(_A, 1): (1, _DONE, 1), (_A, 2): (1, _DONE, 2)}, True),
    ("a retry that did not answer leaves the turn's own answer in view", 2,
     [_turn(_revision(_A, 1), {"reply": "", "check": {"state": "erred"}})], {(_A, 1): (1, _DONE, 1)}, True),
    # a retry that read the sheets and found they cannot answer carries the version it read
    ("a retry saying the sheet cannot answer, on the stored sheets", 2,
     [_turn(_revision(_A, 1), _retried(None, answerable=False, version=2))], {(_A, 1): (1, _DONE, 1)}, False),
    ("a retry saying the sheet cannot answer, on sheets changed since", 3,
     [_turn(_revision(_A, 1), _retried(None, answerable=False, version=2))], {(_A, 1): (1, _DONE, 1)}, True),
    ("a retry saying the sheet cannot answer, kept before retries carried a version: the turn's own answer decides", 2,
     [_turn(_revision(_A, 1), _retried(None, answerable=False))], {(_A, 1): (1, _DONE, 1)}, True),
    # an answer whose workbook was not saved (the account full: engine/server.py) still read a version of the sheets
    ("an answer whose workbook was not saved, on the stored sheets", 2, [_turn(None, version=2)], {}, False),
    ("an answer whose workbook was not saved, on sheets changed since", 3, [_turn(None, version=2)], {}, True),
    # a doubled delivery: the first run began before an edit and completed after the kept second run
    ("a doubled delivery's complete revision no turn names", 2, [_turn(_revision(_A, 2))],
     {(_A, 2): (2, _DONE, 1), (_A, 1): (1, _DONE, 2)}, False),
    # a turn that answered nothing leaves the answer before it in view: a refusal kept as a turn after another tab's
    # sync said "in sync" over an answer read on the older sheets (Chrome, 2026-12-17 20:50Z)
    ("the last turn failed after an edit", 2, [_turn(_revision(_A, 1)), _turn(None, status="failed")],
     {(_A, 1): (1, _DONE, 1)}, True),
    ("the last turn asked back after an edit", 2, [_turn(_revision(_A, 1)), _turn(None, status="clarified")],
     {(_A, 1): (1, _DONE, 1)}, True),
    ("the last turn a chat reply after an edit", 2, [_turn(_revision(_A, 1)), _turn(None, status="chat")],
     {(_A, 1): (1, _DONE, 1)}, True),
    ("the last turn failed, the answer before it current", 1, [_turn(_revision(_A, 1)), _turn(None, status="failed")],
     {(_A, 1): (1, _DONE, 1)}, False),
    # a failed first attempt whose kept retry answered is answered on every client (turn-renderer.js keptTurn), and
    # its retry's answer is the one shown: the store read the answer before it
    ("a failed first attempt whose retry answered on the stored sheets", 2,
     [_turn(_revision(_A, 1)), _turn(None, _retried(_revision(_B, 1)), status="failed")],
     {(_A, 1): (1, _DONE, 1), (_B, 1): (2, _DONE, 2)}, False),
    ("a failed first attempt whose retry answered on older sheets", 3,
     [_turn(_revision(_A, 1)), _turn(None, _retried(_revision(_B, 1)), status="failed")],
     {(_A, 1): (3, _DONE, 1), (_B, 1): (2, _DONE, 2)}, True),
    ("a failed first attempt whose retry did not answer leaves the answer before it in view", 2,
     [_turn(_revision(_A, 1)), _turn(None, {"reply": "", "check": {"state": "erred"}}, status="failed")],
     {(_A, 1): (2, _DONE, 1)}, False),
    ("the shown revision withdrawn by a refused delivery", 2, [_turn(_revision(_A, 2))],
     {(_A, 1): (1, _DONE, 1), (_A, 2): (1, "failed", 2)}, False),
    # the turn's dataset op moved the version before its run began (engine/server.py applies the ops first)
    ("a dataset op made in the last turn", 2, [_turn(_revision(_A, 1)), _turn(_revision(_A, 2))],
     {(_A, 1): (1, _DONE, 1), (_A, 2): (2, _DONE, 2)}, False),
    ("Recalculate: the last question asked again on the stored sheets", 3, [_turn(_revision(_A, 1)), _turn(_revision(_A, 2))],
     {(_A, 1): (1, _DONE, 1), (_A, 2): (3, _DONE, 2)}, False),
    ("a conversation from before the turn store, changed after its latest completed answer", 2, [], {(_A, 1): (1, _DONE, 1)}, True),
    ("a conversation from before the turn store, current", 1, [], {(_A, 1): (1, _DONE, 1)}, False),
]


def test_the_answer_shown_is_stale_by_the_store_never_by_a_hash_the_page_sends():
    """The page saved, with each snapshot, the hash of the source its answer read, from a record its tab kept across
    conversations: arriving home after another conversation and asking, the new conversation's snapshot carried the
    previous conversation's hash, and 75 of the gate account's 86 conversations offered "Answer is stale. Recalculate"
    on opening (the eleventh outside review, 2026-12-17). Whether an answer is stale is the store's own fact, for the
    answer the conversation shows (the last kept turn's, or its kept retry's where the retry answered): the version its
    revision read against the conversation's; no other revision decides (the Accuracy review, 2026-12-17). Opening,
    saving and syncing the same sheets each say it; a hash a page still sends is not stored, and a snapshot saved
    with one heals on its next open with no write."""
    cid = "c_" + "d" * 32
    leaked = {"sourceHash": "a" * 64, "turns": [{"q": "total amount"}]}
    limit = patch.object(conversations.config, "max_conversation_storage_bytes", return_value=10_000)
    sheets = [{"name": "orders", "data": "id,amount\n1,14\n"}]
    same = conversations.source_snapshot_hash(conversations._store_tables(sheets))
    for case, version, turns, revisions, stale in _STALE_CASES:
        store = _StaleStore(version, turns, revisions, state=dict(leaked))
        with patch.object(conversations, "_pg", return_value=_Connection(store)):
            opened = conversations.get_conversation("user", cid)
        assert opened["stale"] is stale and opened["dataset_version"] == version, (case, opened)
        assert not any(text.startswith("UPDATE \"chat\".\"conversation\" SET state") for text, _ in store.statements), case
        store = _StaleStore(version, turns, revisions)
        with patch.object(conversations, "_pg", return_value=_Connection(store)), limit:
            saved = conversations.save_state("user", cid, dict(leaked))
        assert saved == {"saved": cid, "stale": stale}, (case, saved)
        update = next(item for item in store.statements if item[0].startswith('UPDATE "chat"."conversation"'))
        assert json.loads(update[1][0]) == {"turns": [{"q": "total amount"}]}, (case, update[1][0])
        # a sync of the same sheets changes nothing and says the same
        store = _StaleStore(version, turns, revisions, source_hash=same)
        with patch.object(conversations, "_pg", return_value=_Connection(store)), limit:
            synced = conversations.sync_conversation_source("user", cid, sheets)
        assert synced["changed"] is False and synced["stale"] is stale and synced["dataset_version"] == version, (case, synced)


class _CatalogStore(_StaleStore):
    """The store as list_analyses reads it: the catalog's rows in its order (updated_at, then id) and the turns kept."""

    def __init__(self, analyses, turns=()):
        super().__init__(1, turns)
        self.analyses = list(analyses)

    def execute(self, statement, params=None):
        if 'SELECT a.analysis_id, a.slug, a.latest_question' in str(statement):
            self.statements.append((str(statement), params))
            self.rows = [(analysis_id, slug, slug, 1, False) for analysis_id, slug in self.analyses]
        elif 'SELECT 1 FROM "chat"."user_conversation"' in str(statement):
            self.one = (1,)
        else:
            super().execute(statement, params)


def test_the_catalog_names_the_analysis_the_last_answer_showed():
    """customer-orders #8, "how about Belgium?" after the total in France, revised the count of orders in 2 of 5 Chrome
    runs on 2026-12-18 and in 1 of 40 sends of its byte-equal request: the catalog named both analyses by their
    questions in its order, updated_at, which a sync of changed sheets sets on every analysis at once, so they tie and
    fall to their ids, and nothing told the model which one the last answer showed (the Accuracy review's ruling,
    option D). The catalog marks that analysis ``latest`` from the turns kept: the last turn that answered, its kept
    retry's workbook where the retry answered with one; a turn that answered nothing moves nothing."""
    cid = "c_" + "e" * 32
    count, total = ("a_" + "1" * 32, "count_of_orders"), ("a_" + "2" * 32, "total_amount")
    cases = [
        ("the last answer showed the analysis listed first", [count, total], [_turn(_revision(total[0], 1)),
                                                                               _turn(_revision(count[0], 1))],
         count[0]),
        ("the last answer showed the analysis listed last", [count, total], [_turn(_revision(count[0], 1)),
                                                                              _turn(_revision(total[0], 2))], total[0]),
        ("a later turn that failed moves nothing", [count, total],
         [_turn(_revision(total[0], 1)), _turn(None, status="failed")], total[0]),
        ("a later turn that asked back moves nothing", [count, total],
         [_turn(_revision(total[0], 1)), _turn(None, status="clarified")], total[0]),
        ("a later failed first attempt whose retry answered shows the retry's analysis", [count, total],
         [_turn(_revision(total[0], 1)), _turn(None, _retried(_revision(count[0], 1)), status="failed")], count[0]),
        ("a later failed first attempt whose retry did not answer moves nothing", [count, total],
         [_turn(_revision(total[0], 1)), _turn(None, {"reply": "", "check": {"state": "erred"}}, status="failed")], total[0]),
        ("a kept retry that answered with its own revision", [count, total],
         [_turn(_revision(total[0], 1), _retried(_revision(total[0], 2)))], total[0]),
        ("a kept retry saying the sheet cannot answer leaves its turn's analysis", [count, total],
         [_turn(_revision(count[0], 1), _retried(None, answerable=False, version=1))], count[0]),
        ("an answer whose workbook was not saved names none", [count, total],
         [_turn(_revision(total[0], 1)), _turn(None, version=1)], None),
        ("a conversation from before the turn store names none", [count, total], [], None),
    ]
    for case, analyses, turns, shown in cases:
        store = _CatalogStore(analyses, turns)
        with patch.object(conversations, "_pg", return_value=_Connection(store)):
            catalog = conversations.list_analyses("user", cid)
        assert [item["analysis_id"] for item in catalog] == [analysis_id for analysis_id, _ in analyses], case
        assert [item["analysis_id"] for item in catalog if item["latest"]] == ([shown] if shown else []), (case, catalog)
        assert all(item["latest"] is (item["analysis_id"] == shown) for item in catalog), (case, catalog)
    store = _CatalogStore([])
    with patch.object(conversations, "_pg", return_value=_Connection(store)):
        assert conversations.list_analyses("user", cid) == []


def test_a_real_edit_makes_the_answer_shown_stale_in_the_syncs_own_response():
    """A cell edited and synced: the sync's own response says the answer shown is stale, at once, with no reload
    (get_conversation was the only one to say it); an answer that already read newer sheets than the shown one's is
    not, and a conversation with no answer never is."""
    cid = "c_" + "6" * 32
    sheets = [{"name": "orders", "data": "id,amount\n1,15\n"}]
    limit = patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000)
    for case, turns, revisions, stale in [
        ("the shown answer read the sheets before the edit", [_turn(_revision(_A, 1))], {(_A, 1): (1, _DONE, 1)}, True),
        ("no answer yet", [], {}, False),
        ("the last turn composed, with no workbook", [_turn(None)], {}, False),
    ]:
        store = _StaleStore(1, turns, revisions, source_hash="0" * 64)
        with patch.object(conversations, "_pg", return_value=_Connection(store)), limit:
            synced = conversations.sync_conversation_source("user", cid, sheets)
        assert synced["changed"] is True and synced["dataset_version"] == 2 and synced["stale"] is stale, (case, synced)


def test_a_late_save_cannot_replace_the_same_pages_newer_turn():
    class Cursor:
        def __init__(self):
            self.statements = []
            self.one = None

        def execute(self, statement, params=None):
            self.statements.append(str(statement))
            if 'SELECT analysis, retry, dataset_version FROM "chat"."conversation_turn"' in str(statement):
                self.one = None                                  # no kept turn
            elif "SELECT c.source_bytes, c.state_bytes" in str(statement):
                assert "c.state->'saveOrder'" in statement
                self.one = (100, 20, "", {"writer": "page-a", "sequence": 2})
            else:
                self.one = (0,)

        def fetchone(self):
            return self.one

    cid = "c_" + "e" * 32
    for order, writes in (({"writer": "page-a", "sequence": 1}, False),
                          ({"writer": "page-a", "sequence": 3}, True),
                          ({"writer": "page-b", "sequence": 1}, True), (None, True)):
        cur = Cursor()
        conn = _Connection(cur)
        with patch.object(conversations, "_pg", return_value=conn), patch.object(
                conversations.config, "max_conversation_storage_bytes", return_value=10000):
            saved = conversations.save_state("user", cid, {"saveOrder": order, "turns": [{"q": "one"}]})
        assert saved == ({"saved": cid, "stale": False} if writes else {"saved": cid}) and conn.commits == 1
        assert "pg_advisory_xact_lock" in cur.statements[0]
        assert any(sql.startswith("UPDATE ") for sql in cur.statements) == writes, cur.statements


def test_save_state_rejects_an_oversized_snapshot_and_rolls_back():
    class Cursor:
        one = (0, 0)

        def execute(self, _statement, _params=None):
            pass

        def fetchone(self):
            return self.one

    connection = _Connection(Cursor())
    with patch.object(conversations, "_pg", return_value=connection), \
            patch.object(conversations, "MAX_STATE_BYTES", 8):
        try:
            conversations.save_state("user", "c_" + "e" * 32, {"value": "too large"})
            raise AssertionError("oversized state was accepted")
        except conversations.QuotaExceeded:
            pass
    assert connection.commits == 0 and connection.rollbacks == 1 and connection.closed


def test_a_stored_sheet_keeps_its_own_name_and_a_sidebars_chat_its_hash():
    """The store keeps the name on a sheet's tab ("Sales (US)" beside its identifier sales_us) where the sheet's import
    record does not already give it. A chat a sidebar began has that record, so the hash of its sheets, which says
    whether an answer there is stale and whether they must be sent again, is the one it had before names were kept.
    The conversation gives every table's name (get_conversation), older chats' too."""
    from engine.request_validation import validate_tables

    record = {"sourceSheet": "Sales (US)", "sourceRange": "A1:B2", "sourceRows": {"encoding": "ranges", "count": 1, "ranges": [[0, 2, 1]]},
              "columnBindings": [{"name": "id", "column": "A"}, {"name": "amount", "column": "B"}]}
    sheet = {"name": "Sales (US)", "data": "id,amount\n1,2", "import": record, "source": {"kind": "google-sheets-addon"}}
    kept = conversations._store_tables(validate_tables([sheet]))
    assert kept == conversations._store_tables([{**sheet, "name": "sales_us"}]) and "display_name" not in kept[0], kept
    totals = conversations._store_tables(validate_tables([sheet, {**sheet, "name": "Sales (US) summaries"}]))
    assert [table["name"] for table in totals] == ["sales_us", "sales_us_summaries"], totals
    assert not any("display_name" in table for table in totals), "the total rows the importer sets aside are named by their tab"

    typed = conversations._store_tables(validate_tables([{"name": "Orders 2026.csv", "data": "id\n1"}, {"name": "orders", "data": "id\n1"}]))
    assert [(table["name"], table.get("display_name")) for table in typed] == [("orders_2026", "Orders 2026.csv"), ("orders", None)], typed

    row = ("total?", [*kept, *typed], None, "a" * 64, 1)
    rules = [('SELECT c.initial_prompt', row, []), ('FROM "chat"."user_conversation" WHERE conversation_id', (1,), []),
             (_SOURCE_ROW, ("a" * 64, 1), [])]
    with patch.object(conversations, "_pg", return_value=_Connection(_Scripted(rules))):
        tables = conversations.get_conversation("user", _CID)["tables"]
    assert [table["display_name"] for table in tables] == ["Sales (US)", "Orders 2026.csv", "orders"], tables
    assert [table["name"] for table in tables] == ["sales_us", "orders_2026", "orders"]


def test_source_snapshot_hash_is_order_independent_but_value_sensitive():
    orders = {"name": "orders.csv", "data": "id,amount\n1,10\n"}
    tiers = {"name": "tier.csv", "data": "tier,discount\nGold,0.1\n"}
    assert conversations.source_snapshot_hash([orders, tiers]) == \
        conversations.source_snapshot_hash([tiers, orders])
    changed = {**tiers, "data": "tier,discount\nGold,0.2\n"}
    assert conversations.source_snapshot_hash([orders, tiers]) != \
        conversations.source_snapshot_hash([orders, changed])


def test_source_replacement_advances_dataset_version_and_marks_analyses_stale():
    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'SELECT 1 FROM "chat"."user_conversation"' in text:
                self.one = (1,)
            elif "SELECT source_bytes, source_hash" in text:
                self.one = (10, "0" * 64)
            elif "SUM(c.source_bytes" in text or 'SUM(ar.response_bytes)' in text:
                self.one = (0,)

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    sheets = [{"name": "orders", "data": "id,amount\n1,12\n"}]
    cid = "c_" + "4" * 32
    with patch.object(conversations, "_pg", return_value=connection), \
            patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
        assert conversations.resolve_conversation("user", cid, "total", sheets) == cid
    assert any(statement.startswith('UPDATE "chat"."analysis" SET stale')
               for statement, _ in cursor.statements)
    update = next((statement, params) for statement, params in cursor.statements
                  if statement.startswith('UPDATE "chat"."conversation" SET tables'))
    assert "dataset_version = dataset_version + %s" in update[0]
    assert update[1][3] == 1


def test_new_conversation_quota_counts_only_unexpired_conversations():
    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if text.startswith('SELECT count(*) FROM "chat"."user_conversation"'):
                self.one = (0,)
            elif 'SUM(c.source_bytes' in text or 'SUM(ar.response_bytes)' in text:
                self.one = (0,)

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    with patch.object(conversations, "_pg", return_value=connection):
        conversations.resolve_conversation("user", None, "total", [{"name": "orders", "data": "id,amount\n1,12\n"}])
    count = next(statement for statement, _ in cursor.statements
                 if statement.startswith('SELECT count(*) FROM "chat"."user_conversation"'))
    assert 'c.expires_at > now()' in count


def test_conversation_limit_error_tells_user_how_to_recover():
    class Cursor:
        def __init__(self):
            self.one = None

        def execute(self, statement, params=None):
            if str(statement).startswith('SELECT count(*) FROM "chat"."user_conversation"'):
                self.one = (1,)

        def fetchone(self):
            return self.one

    connection = _Connection(Cursor())
    with patch.object(conversations, "_pg", return_value=connection), \
            patch.object(conversations.config, "max_conversations_per_user", return_value=1):
        try:
            conversations.resolve_conversation("user", None, "total", [])
        except conversations.QuotaExceeded as exc:
            assert "delete a saved chat from Chats" in str(exc)
        else:
            raise AssertionError("conversation cap did not reject the new conversation")
    assert connection.rollbacks == 1 and connection.closed


def test_source_sync_keeps_the_answer_but_marks_changed_data_stale():
    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'SELECT analysis, retry, dataset_version FROM "chat"."conversation_turn"' in text:
                self.one = None                                  # no kept turn, and no completed revision below
            elif "SELECT c.source_bytes, c.source_hash, c.dataset_version" in text:
                self.one = (20, "0" * 64, 7)
            elif "SELECT ar.dataset_version" in text:
                self.one = None
            elif "SUM(c.source_bytes" in text or 'SUM(ar.response_bytes)' in text:
                self.one = (0,)

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    cid = "c_" + "5" * 32
    tables = [{"name": "orders", "data": "id,amount\n1,14\n",
               "source": {"kind": "google-sheets-addon"}}]
    with patch.object(conversations, "_pg", return_value=connection), \
            patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
        result = conversations.sync_conversation_source("user", cid, tables)
    assert result["changed"] is True and result["dataset_version"] == 8 and result["stale"] is False
    assert any(statement.startswith('UPDATE "chat"."analysis" SET stale')
               for statement, _ in cursor.statements)
    assert not any('state =' in statement for statement, _ in cursor.statements)
    assert connection.commits == 1 and connection.rollbacks == 0 and connection.closed


def test_a_sync_edited_from_sheets_the_store_no_longer_holds_stores_nothing():
    """The lost update the e97ce2b5 gate found (2026-12-18): tab B held an older copy, edited another cell and
    recalculated; its sync sent the whole copy and the store took it, putting back the cell tab A had synced, with no word
    to either tab. A sync now names the snapshot its sheets were edited from (``base``): one the store has moved from
    stores nothing and answers with the stored hash. Its own base, or the very sheets the store holds, are stored as
    before, and a client naming no base (the sidebar, the Excel pane, an API key's chat: the sheets are the source)
    stores as before."""
    cid = "c_" + "7" * 32
    sheets = [{"name": "orders", "data": "id,amount\n1,15\n"}]
    mine = conversations.source_snapshot_hash(conversations._store_tables(sheets))
    stored, older = "b" * 64, "a" * 64
    limit = patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000)

    def synced(store_hash, base):
        store = _StaleStore(1, source_hash=store_hash)
        connection = _Connection(store)
        with patch.object(conversations, "_pg", return_value=connection), limit:
            try:
                return conversations.sync_conversation_source("user", cid, sheets, base=base), store, connection
            except conversations.SourceChanged as exc:
                return exc, store, connection

    refused, store, connection = synced(stored, older)
    assert isinstance(refused, conversations.SourceChanged) and refused.source_hash == stored, refused
    assert not any(text.startswith("UPDATE") for text, _ in store.statements), store.statements
    assert connection.commits == 0 and connection.rollbacks == 1 and connection.closed
    for case, store_hash, base, changed in [
        ("edited from the stored sheets", stored, stored, True),
        ("the stored sheets are these", mine, older, False),
        ("no base named", stored, None, True),
    ]:
        result, store, connection = synced(store_hash, base)
        assert isinstance(result, dict) and result["changed"] is changed and result["source_hash"] == mine, (case, result)
        assert connection.commits == 1, case


def test_the_sync_endpoint_answers_409_with_the_stored_hash_when_the_base_moved():
    """POST /api/conversation/sync carries the store's refusal to the page as the question endpoints do (409 and the
    stored hash), and refuses a base that is not a snapshot hash or names no conversation (400)."""
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import server

    cid = "c_" + "8" * 32
    stored = "b" * 64
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    host, port = httpd.server_address[:2]

    def post(**body):
        request = urllib.request.Request(
            f"http://{host}:{port}/api/conversation/sync",
            data=json.dumps({"tables": [{"name": "orders", "data": "id,amount\n1,15\n"}], **body}).encode(),
            method="POST", headers={"Authorization": "Bearer sub-a", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    try:
        with (
            patch.object(server, "_verify_principal", lambda token: (token, token)),
            patch.object(server, "MODEL", None),
            patch.object(conversations, "_pg", lambda: _Connection(_StaleStore(1, source_hash=stored))),
            patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000),
        ):
            moved = post(id=cid, base_hash="a" * 64)
            kept = post(id=cid, base_hash=stored)
            bad = post(id=cid, base_hash="not a hash")
            lone = post(base_hash=stored)
    finally:
        httpd.shutdown()
    assert moved == (409, {"error": "the conversation's sheets changed; upload them again", "source_hash": stored}), moved
    assert kept[0] == 200 and kept[1]["changed"] is True, kept
    assert bad[0] == 400 and "base_hash" in bad[1]["error"], bad
    assert lone[0] == 400 and "base_hash" in lone[1]["error"], lone


def test_a_gzip_sheets_upload_is_stored_as_its_plain_twin_and_one_past_its_bounds_is_refused_before_the_store():
    """Section 25, K4 (2026-12-20): POST /api/conversation/sync takes the sheets gzip-compressed (the clients' syncBody)
    and stores what the plain body stores, and answers with the stored name of each sheet, in the order sent: the page
    looked for "Orders" in the store under that name, where it is "orders" (2026-12-24). A body that expands past MAX_SYNC_BYTES (413), a corrupt one (400), a
    workbook past its cells counted on its CSV (413) and gzip on another route (415) are refused before the store is
    reached."""
    import gzip
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    import engine.request_validation as request_validation
    from engine import server

    cid = "c_" + "8" * 32
    stored = "b" * 64
    reached = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    host, port = httpd.server_address[:2]

    def store():
        reached.append(1)
        return _Connection(_StaleStore(1, source_hash=stored))

    def post(path, body, packed):
        raw = json.dumps(body).encode()
        request = urllib.request.Request(
            f"http://{host}:{port}{path}", data=gzip.compress(raw) if packed else raw, method="POST",
            headers={"Authorization": "Bearer sub-a", "Content-Type": "application/json",
                     **({"Content-Encoding": "gzip"} if packed else {})})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    sheets = {"id": cid, "base_hash": stored, "tables": [{"name": "Sales (US)", "data": "id,amount\n1,15\n2,20\n"},
                                                       {"name": "Orders", "data": "id\n1\n"}]}
    try:
        with (
            patch.object(server, "_verify_principal", lambda token: (token, token)),
            patch.object(server, "MODEL", None),
            patch.object(conversations, "_pg", store),
            patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000),
        ):
            plain = post("/api/conversation/sync", sheets, False)
            packed = post("/api/conversation/sync", sheets, True)
            assert len(reached) == 2
            with patch.object(server, "MAX_SYNC_BYTES", 60):
                expanded = post("/api/conversation/sync", sheets, True)
            with patch.object(request_validation, "MAX_UPLOAD_CELLS", 3):
                cells = post("/api/conversation/sync", sheets, True)
            request = urllib.request.Request(
                f"http://{host}:{port}/api/conversation/sync", data=gzip.compress(b'{"a":1}')[:-3], method="POST",
                headers={"Authorization": "Bearer sub-a", "Content-Encoding": "gzip"})
            try:
                urllib.request.urlopen(request, timeout=20)
                corrupt = 200
            except urllib.error.HTTPError as error:
                corrupt = error.code
            other = post("/api/reason", {"question": "q", **sheets}, True)
            # Reject an unsigned compressed request before expanding its body.
            expanded_for = []
            real_read = server.read_json_object
            with patch.object(server, "read_json_object", lambda *a, **k: expanded_for.append(k.get("encoding")) or real_read(*a, **k)):
                request = urllib.request.Request(
                    f"http://{host}:{port}/api/conversation/sync", data=gzip.compress(json.dumps(sheets).encode()), method="POST",
                    headers={"Content-Type": "application/json", "Content-Encoding": "gzip"})
                try:
                    urllib.request.urlopen(request, timeout=20)
                    unsigned = 200
                except urllib.error.HTTPError as error:
                    unsigned = error.code
                signed = post("/api/conversation/sync", sheets, True)
    finally:
        httpd.shutdown()
    assert unsigned == 401 and expanded_for == ["gzip"], (unsigned, expanded_for)
    assert signed == plain, "a signed compressed body is read as before"
    assert plain == packed and plain[0] == 200 and plain[1]["changed"] is True, (plain, packed)
    assert plain[1]["names"] == ["sales_us", "orders"], plain
    assert expanded == (413, {"error": "payload too large"}), expanded
    assert cells == (413, {"error": "The uploaded workbook has too many cells; maximum is 3"}), cells
    assert corrupt == 400 and other == (415, {"error": "unsupported content encoding"}), (corrupt, other)
    assert len(reached) == 3, "nothing refused reached the store"


def test_an_unchanged_source_is_not_stored_again():
    """Every question rewrote the conversation's whole stored source, even when it was the same sheets
    (2026-10-02). The same snapshot now only extends the conversation's life."""
    sheets = [{"name": "orders", "data": "id,amount\n1,12\n"}]
    same = conversations.source_snapshot_hash(sheets)

    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append(text)
            if 'SELECT 1 FROM "chat"."user_conversation"' in text:
                self.one = (1,)
            elif "SELECT source_bytes, source_hash" in text:
                self.one = (10, same)

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    cid = "c_" + "6" * 32
    with patch.object(conversations, "_pg", return_value=connection):
        assert conversations.resolve_conversation("user", cid, "total", sheets) == cid
    assert not any(text.startswith('UPDATE "chat"."conversation" SET tables') for text in cursor.statements)
    assert any(text.startswith('UPDATE "chat"."conversation" SET last_active_at') for text in cursor.statements)
    assert connection.commits == 1 and connection.closed


def test_a_question_names_its_stored_sheets_by_hash():
    """A question carries no rows: it names the conversation and the source snapshot it was asked over.
    Another snapshot is a changed sheet, which the client uploads again; another user's conversation
    does not exist."""
    stored = [{"name": "orders", "data": "id,amount\n1,12\n"}]

    class Cursor:
        def __init__(self, row):
            self.row = row
            self.statements = []

        def execute(self, statement, params=None):
            self.statements.append(str(statement))

        def fetchone(self):
            return self.row

    cid = "c_" + "7" * 32
    for row, source_hash, expected in (((stored, "a" * 64), "a" * 64, stored),
                                       ((stored, "a" * 64), "b" * 64, conversations.SourceChanged),
                                       (None, "a" * 64, conversations.NotOwned)):
        connection = _Connection(Cursor(row))
        with patch.object(conversations, "_pg", return_value=connection):
            try:
                outcome = conversations.stored_source("user", cid, source_hash)
            except (conversations.SourceChanged, conversations.NotOwned) as exc:
                outcome = type(exc)
                if isinstance(exc, conversations.SourceChanged):
                    assert exc.source_hash == "a" * 64, "the stored hash goes back to the client"
        assert outcome == expected, (source_hash, outcome)
        assert connection.closed


def test_the_first_upload_starts_a_conversation():
    """The one upload of a client's sheets precedes its first question, so sync starts the conversation
    when there is none yet and returns its id and the snapshot's hash."""
    tables = [{"name": "orders", "data": "id,amount\n1,14\n", "source": {"kind": "upload"}}]
    calls = []

    def resolve(user_id, conversation_id, prompt, sheets):
        calls.append((user_id, conversation_id, prompt, sheets))
        return "c_" + "8" * 32

    with patch.object(conversations, "resolve_conversation", resolve):
        result = conversations.sync_conversation_source("user", "", tables, "total amount")
    assert result == {"conversation_id": "c_" + "8" * 32, "changed": True,
                      "source_hash": conversations.source_snapshot_hash(tables), "dataset_version": 1, "stale": False}
    assert calls == [("user", None, "total amount", tables)], "the first question names the conversation"


def test_an_api_keys_chat_is_one_conversation_named_by_its_key():
    """A router resends a chat whole on every turn and names no conversation of ours: its key does
    (keyed_conversation_id). The first upload starts the conversation under that id; a later turn's upload of the
    same sheets stores nothing again (changed false); a key names no conversation of a signed-in user's."""
    tables = [{"name": "sales", "data": "region,amount\nEast,10\n"}]
    keyed = conversations.keyed_conversation_id("api:openrouter", "chat:abc")
    minted = []

    def resolve(user_id, conversation_id, prompt, sheets, *, minted_id=None):
        minted.append((user_id, conversation_id, minted_id))
        return minted_id

    with patch.object(conversations, "_owned", return_value=False), patch.object(conversations, "resolve_conversation", resolve):
        first = conversations.sync_conversation_source("api:openrouter", "", tables, "total", key="chat:abc")
    assert first["conversation_id"] == keyed and first["changed"] and minted == [("api:openrouter", None, keyed)]

    class Cursor:
        def __init__(self):
            self.statements, self.one = [], None

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append(text)
            self.one = ((10, conversations.source_snapshot_hash(tables), 1) if "SELECT c.source_bytes, c.source_hash" in text
                        else None if 'SELECT analysis, retry, dataset_version FROM "chat"."conversation_turn"' in text or "SELECT ar.dataset_version" in text else (0,))

        def fetchone(self):
            return self.one

    cursor = Cursor()
    with patch.object(conversations, "_owned", return_value=True), \
            patch.object(conversations, "_pg", return_value=_Connection(cursor)):
        again = conversations.sync_conversation_source("api:openrouter", "", tables, "and West?", key="chat:abc")
    assert again == {"conversation_id": keyed, "changed": False, "source_hash": conversations.source_snapshot_hash(tables),
                     "dataset_version": 1, "stale": False}, again
    assert not any("analysis" in statement and "stale" in statement for statement in cursor.statements)
    try:
        conversations.sync_conversation_source("api:openrouter", keyed, tables, "", key="chat:abc")
    except ValueError:
        pass
    else:
        raise AssertionError("an id and a key are one name too many")


def test_an_api_keys_conversations_lapse_under_their_own_limits():
    """One API key serves a router's every user: its conversations lapse thirty days after their last turn (owner,
    2026-12-01), and count against the key's own limits, not one person's."""
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert (conversations._expiry("api:openrouter", now) - now).days == 30
    assert (conversations._expiry("google-sub", now) - now).days == 90

    class Cursor:
        def execute(self, statement, params=None):
            pass

        def fetchone(self):
            return (400 * 1024 * 1024,)

    conversations._check_storage(Cursor(), "api:openrouter", replacement=0)
    try:
        conversations._check_storage(Cursor(), "google-sub", replacement=0)
    except conversations.QuotaExceeded:
        pass
    else:
        raise AssertionError("a person's 1 GiB still binds a person")


def test_a_persons_conversations_hold_one_gib_by_default():
    """Owner, 2026-12-16 ("Raise it to 1 GiB"): about 30 large uploads filled the 256 MiB a person's conversations held,
    and a check of an 8.5 MB file on production was refused "conversation storage limit reached". With no
    MAX_CONVERSATION_STORAGE_BYTES set, a person holds 1 GiB: an account at 300 MiB saves its next large upload, one
    whose next upload would pass 1 GiB is refused. The deploy's variable says the same (infra/variables.tf), so a clone
    and the open-source deploy hold what production holds."""
    import os
    import re
    from pathlib import Path

    upload = 8_656_260                                   # CDC excess deaths as stored (2026-12-16)

    class Cursor:
        def __init__(self, held):
            self.sums = [held, 0, 0]                     # sources and snapshots, analyses, turns

        def execute(self, statement, params=None):
            pass

        def fetchone(self):
            return (self.sums.pop(0),)

    with patch.dict(os.environ):
        os.environ.pop("MAX_CONVERSATION_STORAGE_BYTES", None)
        assert conversations.config.max_conversation_storage_bytes() == 1024 ** 3
        conversations._check_storage(Cursor(300 * 1024 ** 2), "google-sub", replacement=upload)
        conversations._check_storage(Cursor(1024 ** 3 - upload), "google-sub", replacement=upload)
        try:
            conversations._check_storage(Cursor(1024 ** 3 - upload + 1), "google-sub", replacement=upload)
        except conversations.QuotaExceeded:
            pass
        else:
            raise AssertionError("an upload past a person's 1 GiB was kept")
    variables = (Path(__file__).resolve().parent.parent / "infra" / "variables.tf").read_text(encoding="utf-8")
    block = re.search(r'variable "max_conversation_storage_bytes" \{(.*?)\n\}', variables, re.S).group(1)
    assert re.search(r"default\s*=\s*1073741824\b", block), "the deploy's default is the engine's"


def test_admin_deletion_drops_one_conversation_schema_per_transaction():
    """2026-10-10: the web app's bulk delete dropped every schema of an account of about 790 conversations in one
    transaction, held a lock on each of their tables, and Postgres ran out of lock slots ("out of shared memory").
    The admin dashboard's user deletion and orphan sweep dropped schemas the same way; each now commits per schema."""
    from engine import admin

    owned = ["c_" + f"{index:032x}" for index in range(4)]

    class LockTableFull(Exception):
        pass

    class Connection(_Connection):
        def commit(self):
            super().commit()
            self.cursor_value.held = 0

    class Cursor:
        def __init__(self):
            self.held, self.dropped = 0, []

        def execute(self, statement, params=None):
            if str(statement).startswith("DROP SCHEMA"):
                self.held += 1
                if self.held > 1:
                    raise LockTableFull("one transaction holds the locks of two schemas")
                self.dropped.append(str(statement).split('"')[1])

        def fetchall(self):
            return [(cid,) for cid in owned]

    connection = Connection(Cursor())
    with patch.object(admin, "_pg", return_value=connection):
        result = admin.delete_user("user")
    assert result["dropped_schemas"] == owned and connection.cursor_value.dropped == owned
    assert connection.closed

    connection = Connection(Cursor())
    with patch.object(admin, "_pg", return_value=connection), \
            patch.object(admin, "list_orphans", return_value=[{"schema": cid} for cid in owned]):
        assert admin.delete_orphans() == {"dropped_schemas": owned, "count": 4}
    assert connection.cursor_value.dropped == owned and connection.closed


def test_deleting_a_conversation_removes_the_users_retry_records():
    cid = "c_" + "e" * 32

    class Cursor:
        def __init__(self):
            self.statements = []

        def execute(self, statement, params=None):
            self.statements.append((str(statement), params))

        def fetchone(self):
            return (10, 0)

    cursor = Cursor()
    connection = _Connection(cursor)
    with patch.object(conversations, "_pg", return_value=connection), \
            patch("engine.trace.delete_traces", return_value=0):
        assert conversations.delete_conversation("user", cid, rtdb_uid="firebase-user")["deleted"] == cid
    assert ('DELETE FROM chat.request_job WHERE subject_key=%s', ("user",)) in cursor.statements
    assert connection.commits == 1 and connection.closed


def test_append_dataset_ops_is_bounded_and_serialized():
    class Cursor:
        def __init__(self, existing):
            self.existing = existing
            self.updated = None
            self.statements = []

        def execute(self, statement, params=None):
            self.statements.append((str(statement), params))
            if "SELECT dataset_ops" in str(statement):
                self.updated = (self.existing,)
            elif "UPDATE \"chat\".\"conversation\"" in str(statement):
                self.updated = (params[0],)

        def fetchone(self):
            return self.updated

    cid = "c_" + "1" * 32
    cursor = Cursor([])
    connection = _Connection(cursor)
    with patch.object(conversations, "_pg", return_value=connection):
        assert conversations.append_dataset_ops(cid, [{"op": "clear_measure_metadata",
                                                        "table": "responses", "column": "budget"}])
    assert "FOR UPDATE" in cursor.statements[0][0]
    assert any(statement.startswith('UPDATE "chat"."analysis" SET stale')
               for statement, _ in cursor.statements)
    dataset_update = next(statement for statement, _ in cursor.statements
                          if statement.startswith('UPDATE "chat"."conversation"'))
    assert "dataset_version = dataset_version + 1" in dataset_update
    assert connection.commits == 1

    cursor = Cursor([{"op": "clear_measure_metadata", "table": "responses", "column": "budget"}]
                    * conversations.MAX_DATASET_OPS)
    connection = _Connection(cursor)
    with patch.object(conversations, "_pg", return_value=connection):
        try:
            conversations.append_dataset_ops(cid, [{"op": "clear_measure_metadata",
                                                    "table": "responses", "column": "budget"}])
            raise AssertionError("dataset operation log exceeded its bound")
        except conversations.DatasetOpsLimitError:
            pass
    assert connection.commits == 0 and connection.rollbacks == 1

    # Full-log validation runs after the row lock and before UPDATE; a rejection rolls the same
    # transaction back, so no unvalidated prefix can become durable.
    cursor = Cursor([{"op": "set_measure_metadata", "table": "responses", "column": "budget"}])
    connection = _Connection(cursor)
    seen = []

    def reject(combined):
        seen.append(combined)
        raise ValueError("bad log")

    with patch.object(conversations, "_pg", return_value=connection):
        try:
            conversations.append_dataset_ops(
                cid,
                [{"op": "clear_measure_metadata", "table": "responses", "column": "budget"}],
                validate=reject,
            )
            raise AssertionError("validation failure must abort the append")
        except ValueError as exc:
            assert str(exc) == "bad log"
    assert len(seen[0]) == 2
    assert not any("SET dataset_ops" in statement for statement, _ in cursor.statements)
    assert connection.commits == 0 and connection.rollbacks == 1

    # The byte cap is independent of the operation-count cap; a small number of oversized
    # records must not turn JSONB into an unbounded conversation payload.
    cursor = Cursor([])
    connection = _Connection(cursor)
    oversized = [{"op": "clear_measure_metadata", "table": "responses", "column": "budget",
                  "basis": {"source": "conversation", "text": "x" * conversations.MAX_DATASET_OP_BYTES}}]
    with patch.object(conversations, "_pg", return_value=connection):
        try:
            conversations.append_dataset_ops(cid, oversized)
            raise AssertionError("dataset operation bytes exceeded their bound")
        except conversations.DatasetOpsLimitError:
            pass
    assert connection.commits == 0 and connection.rollbacks == 1


def test_analysis_completion_marks_changed_sources_stale_and_advances_monotonically():
    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if "SELECT a.slug" in text:
                self.one = ("total_sales", "old", 1, False)
            elif "SELECT ar.status" in text:
                self.one = ("pending", 1, 2)
            elif "SUM(c.source_bytes" in text or 'SUM(ar.response_bytes)' in text:
                self.one = (0,)

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    descriptor = {"analysis_id": "a_" + "1" * 32, "slug": "total_sales",
                  "revision": 2, "action": "modify", "stale": False}
    response = {"result": {"columns": ["total"], "rows": [["12.30"]]},
                "analysis": descriptor,
                "dataset_semantics": [{"table": "orders", "column": "amount", "currency": "EUR"}],
                "reference": {"source": "ecb"}, "present": True}
    with patch.object(conversations, "_pg", return_value=connection), \
            patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
        snapshot = conversations.complete_analysis(
            "user", "c_" + "2" * 32, descriptor, "total sales", response,
        )
    assert snapshot["analysis"]["stale"] is True
    assert snapshot["dataset_semantics"][0]["currency"] == "EUR"
    assert snapshot["reference"] == {"source": "ecb"} and snapshot["present"] is True
    latest = next((statement, params) for statement, params in cursor.statements
                  if statement.startswith('UPDATE "chat"."analysis" SET latest_question'))
    assert "latest_revision < %s" in latest[0]
    assert latest[1][-1] == 2
    assert connection.commits == 1 and connection.rollbacks == 0 and connection.closed


def test_analysis_reservation_uses_the_effective_request_input_hash():
    class Cursor:
        def __init__(self):
            self.one = None
            self.rows = []
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'SELECT c.source_hash, c.dataset_version' in text:
                self.one = ("7" * 64, 3)
            elif 'SELECT COUNT(*) FROM "chat"."analysis"' in text:
                self.one = (0,)
            elif 'SELECT slug FROM "chat"."analysis"' in text:
                self.rows = []

        def fetchone(self):
            return self.one

        def fetchall(self):
            return self.rows

    cursor = Cursor()
    connection = _Connection(cursor)
    input_hash = "9" * 64
    with patch.object(conversations, "_pg", return_value=connection), \
            patch.object(conversations, "_new_analysis_id", return_value="a_" + "3" * 32):
        descriptor = conversations.begin_analysis(
            "user", "c_" + "2" * 32, {"action": "create", "slug": "total_sales"},
            "total sales", request_input_hash=input_hash, request_source_hash="7" * 64,
        )
    insert = next((statement, params) for statement, params in cursor.statements
                  if statement.startswith('INSERT INTO "chat"."analysis_revision"'))
    assert insert[1][-2:] == (input_hash, 3)
    assert any(statement.startswith('DELETE FROM "chat"."analysis" a')
               for statement, _ in cursor.statements)
    assert descriptor["revision"] == 1 and connection.commits == 1


def test_analysis_reservation_rejects_a_superseded_source_snapshot():
    class Cursor:
        def __init__(self):
            self.one = None

        def execute(self, statement, _params=None):
            if 'SELECT c.source_hash, c.dataset_version' in str(statement):
                self.one = ("1" * 64, 4)

        def fetchone(self):
            return self.one

    connection = _Connection(Cursor())
    with patch.object(conversations, "_pg", return_value=connection):
        try:
            conversations.begin_analysis(
                "user", "c_" + "2" * 32, {"action": "create", "slug": "total_sales"},
                "total sales", request_input_hash="8" * 64, request_source_hash="2" * 64,
            )
            raise AssertionError("an obsolete request reserved a current workbook revision")
        except conversations.AnalysisError as exc:
            assert "source tables changed" in str(exc)
    assert connection.commits == 0 and connection.rollbacks == 1 and connection.closed


def test_modify_reclaims_abandoned_pending_rows_without_reusing_failed_numbers():
    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'SELECT c.source_hash, c.dataset_version' in text:
                self.one = ("7" * 64, 3)
            elif "SELECT a.slug" in text:
                self.one = ("total_sales", "old total", 1, False)
            elif "SELECT COUNT(*)" in text and 'FROM "chat"."analysis_revision"' in text:
                self.one = (1, 3)  # revision 3 is a retained legacy failed row

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    with patch.object(conversations, "_pg", return_value=connection):
        descriptor = conversations.begin_analysis(
            "user", "c_" + "2" * 32,
            {"action": "modify", "slug": "total_sales", "analysis_id": "a_" + "1" * 32},
            "total sales in USD", request_input_hash="8" * 64, request_source_hash="7" * 64,
        )
    assert descriptor["revision"] == 4
    assert any('SET status = %s, completed_at = now()' in statement
               for statement, _ in cursor.statements)


def test_modify_says_whether_a_decomposition_built_the_revision_it_revises():
    """Release 61449995's Chrome gate (2026-12-06): a long follow-up revising a decomposed compound analysis was
    answered by one reading in its place. The reservation reads the model the revised revision was answered under, so
    the server can have that question decomposed again (engine/decomposition.py revises_decomposition); a create, and
    a modify of an analysis one reading answered, are not."""
    from engine.decomposition import DECOMPOSED_MODEL
    from engine.tables import PROGRAM_MODEL

    def reserve(spec, model):
        class Cursor:
            def __init__(self):
                self.one = None
                self.rows = []

            def execute(self, statement, params=None):
                text = str(statement)
                if 'SELECT c.source_hash, c.dataset_version' in text:
                    self.one = ("7" * 64, 3)
                elif "SELECT a.slug" in text:
                    self.one = ("top_pairs", "the top pairs", 22, False)
                elif "SELECT response->>%s" in text:
                    assert params == ("model", "a_" + "1" * 32, 22, "complete"), params
                    self.one = (model,) if model is not None else None
                elif "SELECT COUNT(*)" in text and 'FROM "chat"."analysis_revision"' in text:
                    self.one = (22, 22)
                elif 'SELECT COUNT(*) FROM "chat"."analysis"' in text:
                    self.one = (0,)
                elif 'SELECT slug FROM "chat"."analysis"' in text:
                    self.rows = []

            def fetchone(self):
                return self.one

            def fetchall(self):
                return self.rows

        with patch.object(conversations, "_pg", return_value=_Connection(Cursor())), \
                patch.object(conversations, "_new_analysis_id", return_value="a_" + "3" * 32):
            return conversations.begin_analysis(
                "user", "c_" + "2" * 32, spec, "use the top 3 products instead",
                request_input_hash="8" * 64, request_source_hash="7" * 64,
            )

    modify = {"action": "modify", "slug": "top_pairs", "analysis_id": "a_" + "1" * 32}
    assert reserve(modify, DECOMPOSED_MODEL)["decomposed"] is True
    assert reserve(modify, PROGRAM_MODEL)["decomposed"] is False
    assert reserve(modify, None)["decomposed"] is False
    assert reserve({"action": "create", "slug": "top_pairs"}, DECOMPOSED_MODEL)["decomposed"] is False


def test_modify_renames_the_analysis_in_place_without_its_dropped_filter():
    """Chrome gate, 2026-10-02: 25 of 60 follow-ups in older conversations showed a name holding an
    older filter ("orders in paris" over a Lyon answer). A modify may carry the stored name less some
    of its words; the analysis keeps its id and revision history. Any other name is refused, and a
    name another analysis of the conversation holds is left to it."""

    def reserve(requested, taken=False):
        class Cursor:
            def __init__(self):
                self.one = None
                self.statements = []

            def execute(self, statement, params=None):
                text = str(statement)
                self.statements.append((text, params))
                if 'SELECT c.source_hash, c.dataset_version' in text:
                    self.one = ("7" * 64, 3)
                elif "SELECT a.slug" in text:
                    self.one = ("orders_in_paris", "how many orders in Paris", 1, False)
                elif 'SELECT 1 FROM "chat"."analysis" WHERE conversation_id' in text:
                    self.one = (1,) if taken else None
                elif "SELECT COUNT(*)" in text and 'FROM "chat"."analysis_revision"' in text:
                    self.one = (1, 1)

            def fetchone(self):
                return self.one

        cursor = Cursor()
        with patch.object(conversations, "_pg", return_value=_Connection(cursor)):
            descriptor = conversations.begin_analysis(
                "user", "c_" + "2" * 32,
                {"action": "modify", "slug": requested, "analysis_id": "a_" + "1" * 32},
                "how many orders in Lyon", request_input_hash="8" * 64, request_source_hash="7" * 64,
            )
        renames = [params for statement, params in cursor.statements
                   if statement.startswith('UPDATE "chat"."analysis" SET slug')]
        return descriptor, renames

    descriptor, renames = reserve("orders")
    assert descriptor["slug"] == "orders" and descriptor["analysis_id"] == "a_" + "1" * 32
    assert descriptor["revision"] == 2 and renames == [("orders", "a_" + "1" * 32)]
    # Contrast: the stored name is sent unchanged, and a name another analysis holds stays that one's.
    assert reserve("orders_in_paris") == ({**descriptor, "slug": "orders_in_paris"}, [])
    assert reserve("orders", taken=True) == ({**descriptor, "slug": "orders_in_paris"}, [])
    # Negative: a name that is not the stored one's words is another analysis's, as before.
    for other in ("revenue", "paris_orders", "orders_in_paris_by_tier"):
        try:
            reserve(other)
        except conversations.AnalysisError as exc:
            assert "does not match analysis_id" in str(exc), exc
        else:
            raise AssertionError(f"renamed orders_in_paris to {other}")


def test_failed_modify_keeps_a_zero_payload_revision_tombstone():
    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if "SELECT a.slug" in text:
                self.one = ("total_sales", "old", 1, False)
            elif "SELECT latest_revision" in text:
                self.one = (1,)

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    descriptor = {"analysis_id": "a_" + "1" * 32, "slug": "total_sales",
                  "revision": 2, "action": "modify"}
    with patch.object(conversations, "_pg", return_value=connection):
        conversations.fail_analysis("user", "c_" + "2" * 32, descriptor)
    update = next((statement, params) for statement, params in cursor.statements
                  if statement.startswith('UPDATE "chat"."analysis_revision"'))
    assert update[1] == ("failed", descriptor["analysis_id"], 2, "pending")
    assert not any(statement.startswith('DELETE FROM "chat"."analysis_revision"')
                   for statement, _ in cursor.statements)


def test_decomposition_probe_cancels_its_empty_revision_without_a_gap():
    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if "SELECT a.slug" in text:
                self.one = ("promotion_gaps", "old", 1, False)
            elif "SELECT latest_revision" in text:
                self.one = (1,)

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    descriptor = {
        "analysis_id": "a_" + "1" * 32,
        "slug": "promotion_gaps",
        "revision": 2,
        "action": "modify",
    }
    with patch.object(conversations, "_pg", return_value=connection):
        conversations.cancel_analysis("user", "c_" + "2" * 32, descriptor)
    deleted = [
        params for statement, params in cursor.statements
        if statement.startswith('DELETE FROM "chat"."analysis_revision"')
    ]
    assert deleted == [(descriptor["analysis_id"], 2, "pending")]
    assert not any(
        'SET status = %s' in statement for statement, _ in cursor.statements
    )
    assert connection.commits == 1 and connection.rollbacks == 0 and connection.closed


def test_historical_revision_uses_its_own_input_hash_and_rejects_zero():
    class Cursor:
        def __init__(self):
            self.one = None

        def execute(self, statement, _params=None):
            text = str(statement)
            if "SELECT a.slug" in text:
                self.one = ("total_sales", "latest", 3, False)
            elif "SELECT ar.question" in text:
                self.one = ("old total", "create", {"result": {"rows": [[12]]}},
                            "a" * 64, 1, 2)

        def fetchone(self):
            return self.one

    connection = _Connection(Cursor())
    with patch.object(conversations, "_pg", return_value=connection):
        loaded = conversations.get_analysis_revision(
            "user", "c_" + "2" * 32, "a_" + "1" * 32, revision=1,
        )
    assert loaded["analysis"]["revision"] == 1
    assert loaded["analysis"]["stale"] is True, "staleness belongs to the selected revision"
    assert connection.closed

    try:
        conversations.get_analysis_revision(
            "user", "c_" + "2" * 32, "a_" + "1" * 32, revision=0,
        )
        raise AssertionError("revision zero silently selected the latest workbook")
    except conversations.AnalysisError:
        pass


def test_analysis_turn_matches_exact_sheet_revision_before_web_state():
    analysis_id = "a_" + "1" * 32
    conversation_id = "c_" + "2" * 32
    sheet_state = {"turns": [
        {"question": "old", "reply": "wrong", "analysis": {
            "analysis_id": analysis_id, "revision": 4}},
        {"question": "Count distinct orders", "reply": "There are 23.", "analysis": {
            "analysis_id": analysis_id, "revision": 5}},
    ]}

    class Cursor:
        def __init__(self):
            self.one = None
            self.rows = []

        def execute(self, statement, _params=None):
            text = str(statement)
            self.rows = []
            if 'FROM "chat"."analysis" a' in text:
                self.one = (1,)
            elif 'FROM "chat"."sheet_session" ss' in text:
                self.one = None
                self.rows = [(sheet_state,)]
            elif 'SELECT c.state' in text:
                self.one = ({"turns": [{"q": "stale web", "reply": "stale", "analysis": {
                    "analysis_id": analysis_id, "revision": 4}}]},)

        def fetchone(self):
            return self.one

        def fetchall(self):
            return self.rows

    connection = _Connection(Cursor())
    with patch.object(conversations, "_pg", return_value=connection):
        turn = conversations.get_analysis_turn(
            "user", conversation_id, analysis_id, revision=5,
        )
    assert turn == {"question": "Count distinct orders", "reply": "There are 23."}
    assert connection.closed


class _Scripted:
    """A cursor that answers each statement by the first rule whose fragment it contains: (fragment, one, rows)."""

    def __init__(self, rules):
        self.rules = rules
        self.statements = []
        self.one = None
        self.rows = []

    def execute(self, statement, params=None):
        text = " ".join(str(statement).split())
        self.statements.append((text, params))
        self.one, self.rows = None, []
        for fragment, one, rows in self.rules:
            if fragment in text:
                self.one, self.rows = one, rows
                return

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.rows

    def writes(self):
        return [(text, params) for text, params in self.statements if text.startswith(("INSERT", "UPDATE"))]


_CID = "c_" + "7" * 32
_KEY = "k" * 32
_ANALYSIS = {"analysis_id": "a_" + "8" * 32, "slug": "tier_totals", "revision": 2, "action": "create"}
_CHECK = {"state": "decided", "level": "very_likely_correct", "reason": "The reading is the stock one."}
_CALLS = [{"jobId": "j0", "question": "total by tier", "read_as": 'total of "amount" for each "tier" of "Orders"'}]


_KEPT_AT = datetime(2026, 12, 16, 22, 0, tzinfo=timezone.utc)       # when the kept retry's workbook revision was completed
_COMPLETED_AT = datetime(2026, 12, 16, 22, 30, tzinfo=timezone.utc)  # when a named workbook revision was completed


def _turn_rules(*, owner=True, complete=True, row=None, calls=None, count=(2, 2), version=2, kept_version=2, kept_completed=_KEPT_AT):
    """``row``: the kept turn, ``calls`` its engine calls. ``complete``: the named workbook revision is complete (at _COMPLETED_AT, or at the datetime given) or not.
    ``version``: the dataset version it was computed on, the conversation's being 2; ``kept_version`` and
    ``kept_completed``: the kept retry's revision's (``kept_version`` None: the conversation holds it no more)."""
    done = None if complete is False else (_COMPLETED_AT if complete is True else complete, version, 2)
    kept = None if kept_version is None else (kept_version, kept_completed)
    return [("pg_advisory_xact_lock", None, []),
            ('FROM "chat"."user_conversation" WHERE conversation_id', (1,) if owner else None, []),
            ("SELECT ar.dataset_version, ar.completed_at FROM", kept, []),
            ("ar.status = %s", done, []),
            ("SELECT COALESCE(SUM", (0,), []),
            ("turn_key = %s FOR UPDATE", None if row is None else (*row, calls), []),
            ("SELECT COUNT(*), COALESCE(MAX(seq), 0)", count, [])]


def test_a_kept_turn_records_the_version_of_the_sheets_its_answer_read():
    """An answer read one version of the conversation's sheets (engine/server.py: the version begin_analysis read under
    the conversation's lock), and the kept turn records it beside its workbook: an answer whose workbook could not be
    saved (the account full) named none, so no rule could say it was stale (the review of 2026-12-17 20:53Z). Recorded
    on a new turn and on a turn a later revision replaces; a value that is no version is refused at the request
    (engine/request_validation.py validate_turn_record)."""
    from engine.request_validation import RequestValidationError, validate_turn_record

    limit = patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000)
    turn = {"question": "total by tier", "status": "answered", "reply": "Gold: 940.75 USD", "analysis": None,
            "check": _CHECK, "dataset_version": 4}
    cursor = _Scripted(_turn_rules())
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), limit:
        conversations.TURNS.record("user", _CID, _KEY, turn)
    insert, params = cursor.writes()[0]
    assert "dataset_version" in insert and params[-1] == 4, (insert, params)
    cursor = _Scripted(_turn_rules(row=(3, "total by tier", "answered", "Gold: 900 USD", {**_ANALYSIS, "revision": 1},
                                        _CHECK, 90, None)))
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), limit:
        conversations.TURNS.record("user", _CID, _KEY, {**turn, "analysis": _ANALYSIS})
    update, params = cursor.writes()[0]
    assert update.startswith('UPDATE "chat"."conversation_turn"') and "dataset_version = %s" in update, update
    assert 4 in params, params
    body = {"id": _CID, "key": _KEY, "question": "total by tier", "status": "answered", "reply": "940.75",
            "analysis": None, "check": None}
    assert validate_turn_record({**body, "dataset_version": 4})[2]["dataset_version"] == 4
    assert validate_turn_record(body)[2]["dataset_version"] is None
    assert validate_turn_record({"id": _CID, "key": _KEY, "retry": {"reply": "no", "check": None, "analysis": None,
                                                                    "dataset_version": 3}})[3]["dataset_version"] == 3
    for bad in (0, -1, "4", 2.5, True, 2 ** 31):
        try:
            validate_turn_record({**body, "dataset_version": bad})
            raise AssertionError(("kept a version that is none", bad))
        except RequestValidationError:
            pass


def test_a_settled_turn_is_kept_once_under_its_key_in_the_order_turns_settled():
    """T1 (plan 17.3): the browser alone kept a chat's turns, in a snapshot it saved as each turn settled, so a turn
    whose page went before the save was lost to every other tab and device (6 of 24 chats one turn short in the Chrome
    gate of 00542-sar, 2026-12-15). The server keeps each settled turn under the key its client made once for the
    question: a new turn takes the next place, the same turn kept again changes nothing, the same key with a newer
    analysis revision keeps its place and drops the retry the earlier answer had, an analysis the chat holds no complete revision
    of is not named, and another person's conversation or a chat at its turn cap keeps nothing."""
    turn = {"question": "total by tier", "status": "answered", "reply": "Gold: 940.75 USD", "analysis": _ANALYSIS,
            "check": _CHECK, "calls": _CALLS}
    limit = patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000)

    cursor = _Scripted(_turn_rules())
    connection = _Connection(cursor)
    with patch.object(conversations, "_pg", return_value=connection), limit:
        assert conversations.TURNS.record("user", _CID, _KEY, turn) == {"key": _KEY, "seq": 3, "recorded": True}
    (insert, params), touch = cursor.writes()
    assert insert.startswith('INSERT INTO "chat"."conversation_turn"'), insert
    assert params[:6] == (_CID, _KEY, 3, "total by tier", "answered", "Gold: 940.75 USD"), params
    assert json.loads(params[6]) == _ANALYSIS and json.loads(params[7]) == _CHECK
    assert json.loads(params[8]) == _CALLS and ", calls, " in insert, "the calls its read-as line is drawn from"
    assert params[9] == sum(len(part.encode("utf-8")) for part in ("total by tier", "Gold: 940.75 USD", *params[6:9]))
    assert touch[0].startswith('UPDATE "chat"."conversation" SET last_active_at'), touch
    assert "prereasoner-conversation-quota:user" in cursor.statements[0][1][0]
    assert connection.commits == 1 and connection.rollbacks == 0 and connection.closed

    same = (3, "total by tier", "answered", "Gold: 940.75 USD", _ANALYSIS, _CHECK, params[9], None)
    cursor = _Scripted(_turn_rules(row=same))
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), limit:
        assert conversations.TURNS.record("user", _CID, _KEY, turn) == {"key": _KEY, "seq": 3, "recorded": False}
    assert cursor.writes() == [], "the same turn kept again changes nothing"

    cursor = _Scripted(_turn_rules(row=(3, "total by tier", "answered", "Gold: 900 USD",
                                        {**_ANALYSIS, "revision": 1}, _CHECK, 90, None)))
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), limit:
        assert conversations.TURNS.record("user", _CID, _KEY, turn)["seq"] == 3
    update = cursor.writes()[0]
    assert update[0].startswith('UPDATE "chat"."conversation_turn"') and "retry = NULL" in update[0], update
    assert "calls = %s::jsonb" in update[0] and json.dumps(_CALLS, separators=(",", ":")) in update[1], update
    assert not any(text.startswith("INSERT") for text, _ in cursor.writes())

    cursor = _Scripted(_turn_rules(complete=False))
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), limit:
        conversations.TURNS.record("user", _CID, _KEY, turn)
    assert cursor.writes()[0][1][6] is None, "a turn never names an analysis the chat holds no complete revision of"

    for rules, error in ((_turn_rules(owner=False), conversations.NotOwned),
                         (_turn_rules(count=(conversations.MAX_TURNS_PER_CONVERSATION, 9)), conversations.QuotaExceeded)):
        cursor = _Scripted(rules)
        connection = _Connection(cursor)
        with patch.object(conversations, "_pg", return_value=connection), limit:
            try:
                conversations.TURNS.record("user", _CID, _KEY, turn)
                raise AssertionError(f"kept a turn that should raise {error.__name__}")
            except error:
                pass
        assert cursor.writes() == [] and connection.rollbacks == 1 and connection.commits == 0
    cursor = _Scripted(_turn_rules())
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), \
            patch.object(conversations.config, "max_conversation_storage_bytes", return_value=10):
        try:
            conversations.TURNS.record("user", _CID, _KEY, turn)
            raise AssertionError("kept a turn past the person's storage")
        except conversations.QuotaExceeded:
            pass


_SOURCE_ROW = 'SELECT c.source_hash, c.dataset_version FROM "chat"."conversation" c WHERE'


def test_a_retry_is_kept_beside_the_turn_it_retried_and_every_reader_sees_the_kept_turns():
    """A turn's retry outcome is kept beside the answer it retried, so a reload shows the retry's answer in its place
    (turn-renderer.js keptTurn); a turn the store never held keeps its retry in its client's snapshot only. The chat's
    kept turns come back in the order they settled with the conversation (get_conversation), alone
    (TurnStore.turns), and name the turn an analysis revision answered (get_analysis_turn), the retry's answer when
    the retry's analysis is that revision."""
    retry = {"reply": "Gold: 940.75 USD", "check": {"state": "retried", "level": "likely_correct"},
             "analysis": {**_ANALYSIS, "revision": 3}, "calls": [{"jobId": "j1", "read_as": "total by tier"}]}
    limit = patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000)
    row = (4, "total by tier", "Gold: 900 USD", _ANALYSIS, _CHECK, 120, None)
    cursor = _Scripted(_turn_rules(row=row, calls=_CALLS))
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), limit:
        assert conversations.TURNS.record_retry("user", _CID, _KEY, retry) == {"key": _KEY, "seq": 4, "recorded": True}
    (update, params), = cursor.writes()
    assert params[1] == sum(len(part.encode("utf-8")) for part in (
        "total by tier", "Gold: 900 USD", params[0], *(json.dumps(held, separators=(",", ":")) for held in (_ANALYSIS, _CHECK, _CALLS)))), \
        "the turn's own calls stay, and stay counted"
    assert update.startswith('UPDATE "chat"."conversation_turn" SET retry = %s::jsonb'), update
    assert json.loads(params[0]) == retry and params[2:] == (_CID, _KEY)
    cursor = _Scripted(_turn_rules(row=None))
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), limit:
        assert conversations.TURNS.record_retry("user", _CID, _KEY, retry) == {"key": _KEY, "recorded": False}
    assert cursor.writes() == []

    kept = [("m" * 32, 2, "and silver?", "failed", "something went wrong; try again in a moment", None, None, None, None),
            (_KEY, 1, "total by tier", "answered", "Gold: 900 USD", _ANALYSIS, _CHECK, retry, _CALLS)]   # latest first
    shaped = [{"key": _KEY, "seq": 1, "question": "total by tier", "status": "answered", "reply": "Gold: 900 USD",
               "analysis": _ANALYSIS, "check": _CHECK, "retry": retry, "calls": _CALLS},
              {"key": "m" * 32, "seq": 2, "question": "and silver?", "status": "failed",
               "reply": "something went wrong; try again in a moment", "analysis": None, "check": None, "retry": None, "calls": None}]
    rules = [('FROM "chat"."conversation_turn" WHERE conversation_id = %s ORDER BY seq DESC LIMIT %s', None, kept),
             ('SELECT c.initial_prompt', ("total by tier", [], {"v": 3}, "a" * 64, 1), []),
             ('FROM "chat"."user_conversation" WHERE conversation_id', (1,), []),
             (_SOURCE_ROW, ("a" * 64, 1), [])]
    cursor = _Scripted(rules)
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)):
        assert conversations.get_conversation("user", _CID)["turns"] == shaped
    with patch.object(conversations, "_pg", return_value=_Connection(_Scripted(rules))):
        assert conversations.TURNS.turns("user", _CID) == {"turns": shaped, "source_hash": "a" * 64, "stale": False}
    # A page reloaded in the tab that held the chat reads the turns alone, and with them the hash of the sheets the
    # store holds and its word on the answer shown: a reload drew the tab's own older copy as current after another
    # tab had synced newer sheets (Chrome, 2026-12-17 20:47Z). Synced since the answer read version 2: stale.
    synced = [('SELECT analysis, retry, dataset_version FROM', (_ANALYSIS, None, 2), []),
              (_SOURCE_ROW, ("b" * 64, 3), []), *rules]
    with patch.object(conversations, "_pg", return_value=_Connection(_Scripted(synced))):
        assert conversations.TURNS.turns("user", _CID) == {"turns": shaped, "source_hash": "b" * 64, "stale": True}
    with patch.object(conversations, "_pg", return_value=_Connection(_Scripted(rules[:1]))):
        try:
            conversations.TURNS.turns("someone else", _CID)
            raise AssertionError("read another person's turns")
        except conversations.NotOwned:
            pass
    rules = [('FROM "chat"."analysis" a', (1,), []), *rules[:1]]
    for revision, reply in ((3, "Gold: 940.75 USD"), (2, "Gold: 900 USD")):
        with patch.object(conversations, "_pg", return_value=_Connection(_Scripted(rules))):
            assert conversations.get_analysis_turn("user", _CID, _ANALYSIS["analysis_id"], revision=revision) == {
                "question": "total by tier", "reply": reply}, revision



class _WithdrawStore:
    """The store as TurnStore._withdraw and _user_metadata_bytes read and write it: the conversation's kept turns
    (each its workbook descriptor and kept retry) and its revisions ((analysis id, revision) -> status, question,
    response_bytes), with fixed source, state and turn bytes."""

    OTHER_BYTES = 1_000

    def __init__(self, turns, revisions):
        self.turns, self.revisions = turns, {key: dict(value) for key, value in revisions.items()}
        self.one = None

    @staticmethod
    def _names(analysis, analysis_id, revision):
        return isinstance(analysis, dict) and analysis.get("analysis_id") == analysis_id and int(analysis.get("revision") or 0) == revision

    def execute(self, statement, params=None):
        text = " ".join(str(statement).split())
        self.one = None
        if text.startswith('SELECT 1 FROM "chat"."conversation_turn"'):
            _cid, analysis_id, revision, _again, _revision = params
            named = any(self._names(turn["analysis"], analysis_id, revision) or self._names((turn.get("retry") or {}).get("analysis"), analysis_id, revision)
                        for turn in self.turns)
            self.one = (1,) if named else None
        elif text.startswith('UPDATE "chat"."analysis_revision" SET status = %s, response = NULL, response_bytes = 0'):
            status, analysis_id, revision, was = params
            held = self.revisions.get((analysis_id, revision))
            if held and held["status"] == was:
                held.update(status=status, response_bytes=0)
        elif text.startswith('SELECT revision, question FROM "chat"."analysis_revision"'):
            analysis_id, status = params
            done = sorted((key[1], held["question"]) for key, held in self.revisions.items() if key[0] == analysis_id and held["status"] == status)
            self.one = done[-1] if done else None
        elif "SUM(ar.response_bytes)" in text:
            self.one = (sum(held["response_bytes"] for held in self.revisions.values()),)
        elif "SUM(" in text:
            self.one = (self.OTHER_BYTES,)

    def fetchone(self):
        return self.one


def test_a_withdrawn_revision_frees_exactly_its_own_bytes_and_a_named_one_none():
    """The eleventh outside review (2026-12-17): a doubled delivery's refused run left its revision failed but its
    response stored, and its bytes counted against the account's 1 GiB. The refused run's revision, which no turn keeps,
    is withdrawn with its response, and the account's stored bytes fall by exactly its response_bytes; a revision a
    kept turn, a kept retry or a later turn's analysis names is never cleared, nor one already failed; every other
    revision keeps its bytes (the Accuracy review, 2026-12-17)."""
    aid = _ANALYSIS["analysis_id"]
    revisions = {(aid, 1): {"status": "complete", "question": "total by tier", "response_bytes": 4_000},
                 (aid, 2): {"status": "complete", "question": "total by tier", "response_bytes": 7_000},
                 (aid, 3): {"status": "complete", "question": "and by region?", "response_bytes": 5_000},
                 (aid, 4): {"status": "failed", "question": "total by tier", "response_bytes": 0}}
    revision = lambda number: {**_ANALYSIS, "revision": number}
    for case, turns, refused, freed in [
        ("the refused run's revision no turn keeps", [{"analysis": revision(1)}], 2, 7_000),
        ("a revision the kept turn names", [{"analysis": revision(2)}], 2, 0),
        ("a revision the kept retry names", [{"analysis": revision(1), "retry": {"analysis": revision(2), "check": {"state": "retried"}}}], 2, 0),
        ("a revision a later turn's analysis names", [{"analysis": revision(1)}, {"analysis": revision(3)}], 3, 0),
        ("a revision already failed", [{"analysis": revision(1)}], 4, 0),
    ]:
        store = _WithdrawStore(turns, revisions)
        before = conversations._user_metadata_bytes(store, "user")
        conversations.TurnStore._withdraw(store, _CID, revision(refused))
        after = conversations._user_metadata_bytes(store, "user")
        assert before - after == freed, (case, before, after)
        untouched = {key: held for key, held in store.revisions.items() if key != (aid, refused) or not freed}
        assert all(held == revisions[key] for key, held in untouched.items()), (case, store.revisions)
        if freed:
            assert store.revisions[(aid, refused)] == {**revisions[(aid, refused)], "status": "failed", "response_bytes": 0}, case


def test_a_late_completion_cannot_replace_the_kept_answer_or_its_newer_retry():
    """The row lock serializes writes, but their delivery order is not the answer's revision order. A refused write
    changes no turn; the workbook revision it names, which no turn keeps, is withdrawn (TurnStore._withdraw)."""
    answer = {"question": "total by tier", "status": "answered", "reply": "Gold: 940.75 USD",
              "analysis": _ANALYSIS, "check": _CHECK}
    newest = {"reply": "Gold: 960 USD", "analysis": {**_ANALYSIS, "revision": 4},
              "check": {"state": "retried", "level": "likely_correct"}}
    base = (4, answer["question"], "answered", answer["reply"], _ANALYSIS, _CHECK, 150, newest)
    errors = []
    for case, late, withdrawn in [
        ("prior revision", {**answer, "analysis": {**_ANALYSIS, "revision": 1}, "reply": "Gold: 700 USD"}, 1),
        ("conflicting replay", {**answer, "reply": "Gold: 800 USD"}, None),
        ("completion behind retry", {**answer, "analysis": {**_ANALYSIS, "revision": 3}}, 3),
        ("late failure", {**answer, "status": "failed", "analysis": None, "reply": "deadline"}, None),
        ("different question", {**answer, "question": "another ask", "analysis": {**_ANALYSIS, "revision": 9}}, 9)
    ]:
        cursor = _Scripted(_turn_rules(row=base))
        with patch.object(conversations, "_pg", return_value=_Connection(cursor)), \
                patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
            result = conversations.TURNS.record("user", _CID, _KEY, late)
        failed = [params for text, params in cursor.writes() if text.startswith('UPDATE "chat"."analysis_revision" SET status')]
        if (result.get("recorded") or [text for text, _ in cursor.writes() if "conversation_turn" in text]
                or failed != ([] if withdrawn is None else [("failed", _ANALYSIS["analysis_id"], withdrawn, "complete")])):
            errors.append(case)
    # The eleventh outside review (2026-12-17, on PostgreSQL): the same answer delivered again after a retry answered
    # it got the plain receipt, and its client drew the first answer where a reload draws the retry's. It is told the
    # turn kept, its retry with it, and nothing is written or withdrawn; with no retry kept, or one that did not answer,
    # the plain receipt as before.
    for retry, conflict in ((newest, True), ({"reply": "cannot", "analysis": None,
                                              "check": {"state": "retried", "answerable": False}}, True),
                            ({"reply": "timed out", "check": {"state": "erred"}}, False), (None, False)):
        cursor = _Scripted(_turn_rules(row=(*base[:7], retry)))
        with patch.object(conversations, "_pg", return_value=_Connection(cursor)), \
                patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
            echo = conversations.TURNS.record("user", _CID, _KEY, answer)
        if (echo.get("recorded") or bool(echo.get("conflict")) is not conflict or cursor.writes()
                or (conflict and (echo["turn"]["retry"] != retry or echo["turn"]["reply"] != answer["reply"]))):
            errors.append(("the same answer again", retry, echo))
    # A refused write naming a revision a kept turn or retry names withdraws nothing.
    cursor = _Scripted([('FROM "chat"."conversation_turn" WHERE conversation_id = %s AND (', (1,), []), *_turn_rules(row=base)])
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), \
            patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
        assert not conversations.TURNS.record("user", _CID, _KEY, {**answer, "analysis": {**_ANALYSIS, "revision": 1},
                                                                  "reply": "Gold: 700 USD"})["recorded"]
    assert cursor.writes() == [], cursor.writes()
    retry_row = (4, answer["question"], answer["reply"], _ANALYSIS, _CHECK, 150, newest)
    for case, late in [
        ("same retry twice", newest),
        ("late retry failure", {"reply": "timed out", "check": {"state": "erred"}}),
        ("earlier retry", {**newest, "analysis": {**_ANALYSIS, "revision": 3}, "reply": "Gold: 810 USD"})
    ]:
        cursor = _Scripted(_turn_rules(row=retry_row))
        with patch.object(conversations, "_pg", return_value=_Connection(cursor)), \
                patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
            result = conversations.TURNS.record_retry("user", _CID, _KEY, late)
        if result.get("recorded") or cursor.writes():
            errors.append(case)
    assert not errors, errors
    # A legitimate advance and a failed first delivery followed by success both remain possible.
    for row in [base, (4, answer["question"], "failed", "timeout", None, None, 60, None)]:
        cursor = _Scripted(_turn_rules(row=row))
        with patch.object(conversations, "_pg", return_value=_Connection(cursor)), \
                patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
            later = {**answer, "analysis": {**_ANALYSIS, "revision": 5}}
            assert conversations.TURNS.record("user", _CID, _KEY, later)["recorded"]
    cursor = _Scripted(_turn_rules(row=retry_row))
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), \
            patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
        later = {**newest, "analysis": {**_ANALYSIS, "revision": 5}}
        assert conversations.TURNS.record_retry("user", _CID, _KEY, later)["recorded"]


def test_a_retry_naming_an_unsaved_workbook_is_refused_and_bars_no_later_retry():
    """The outside review of 89e23b0c (2026-12-16), at the store on PostgreSQL 17: a retry naming a workbook revision
    the conversation never completed was kept with its workbook stripped (its answer then drawn on the first reading's
    workbook), and a retry kept with no workbook barred the verified retry that followed. Such a retry is refused,
    naming the retry the server keeps; a kept retry with no workbook gives way to a retry that answers on the sheet as
    it is now (of the turn's own analysis, a revision later than the turn's). Two answers in different analyses go by
    the sheet's version, then by when each workbook was completed (the review's probe of this change, 2026-12-17)."""
    row = (4, "total by tier", "Gold: 900 USD", _ANALYSIS, _CHECK, 120)
    answered = {"state": "retried", "level": "likely_correct"}
    unsaved = {"reply": "Gold: 940 USD", "analysis": {**_ANALYSIS, "revision": 5}, "check": answered}
    verified = {**unsaved, "analysis": {**_ANALYSIS, "revision": 3}}
    unbound = {**unsaved, "analysis": None}
    cannot = {"reply": "The sheet does not hold that.", "analysis": None,
              "check": {"state": "retried", "answerable": False}}
    other = {**verified, "analysis": {"analysis_id": "a_" + "9" * 32, "slug": "renamed", "revision": 2}}
    wrong = []
    before, stale = _KEPT_AT - timedelta(minutes=5), {"version": 1}
    for case, kept, proposed, complete, recorded, *sheet in [
        ("a workbook never saved", None, unsaved, False, False),
        ("a kept retry with no workbook, then a verified one", unbound, verified, True, True),
        ("a kept retry with no workbook, then the first reading's own revision", unbound,
         {**verified, "analysis": {**_ANALYSIS, "revision": 2}}, True, False),
        ("a kept retry with no workbook, then an older one", unbound,
         {**verified, "analysis": {**_ANALYSIS, "revision": 1}}, True, False),
        ("a retry with no workbook (the sheet cannot answer)", None, unbound, True, True),
        ("a kept retry with a workbook, then one with none", verified, unbound, True, False),
        ("a kept retry with no workbook, then a failed one", unbound, {**verified, "check": {"state": "erred"}},
         True, False),
        # The review's probe (2026-12-17): its client put a kept "cannot answer" in place of the verified answer it had
        # just drawn. An answer on the sheet as it is now replaces a kept "cannot answer", whenever it was completed;
        # one computed before a sync another tab made does not.
        ("a kept 'cannot answer', then one in another analysis completed after it was kept", cannot,
         other, True, True),
        ("a kept 'cannot answer', then one in another analysis completed before it was kept", cannot,
         other, before, True),
        ("a kept 'cannot answer', then one in another analysis on the sheet before a sync", cannot,
         other, True, False, stale),
        ("a kept 'cannot answer', then the turn's own later revision on the sheet before a sync", cannot,
         verified, True, False, stale),
        ("a kept 'cannot answer', then another", cannot, {**cannot, "reply": "No such column."}, True, False),
        ("a kept answer, then a 'cannot answer'", other, cannot, True, False),
        # Two answers in different analyses, which no revision orders: by the sheet's version, then by the clock.
        ("a kept retry in another analysis, then the turn's own later revision completed after it", other,
         verified, True, True),
        ("a kept retry in another analysis, then the turn's own revision completed before it", other,
         verified, before, False),
        ("a kept retry in another analysis, then one on the sheet before a sync, completed after it", other,
         verified, True, False, stale),
        ("a kept retry on the sheet before a sync, then one on the sheet now completed before it", other,
         verified, before, True, {"kept_version": 1}),
        ("a kept retry in another analysis, then its earlier revision", other,
         {**other, "analysis": {**other["analysis"], "revision": 1}, "reply": "Gold: 930 USD"}, True, False),
        ("a kept retry whose workbook the conversation holds no more, then one on the sheet now", other,
         verified, before, True, {"kept_version": None}),
    ]:
        cursor = _Scripted(_turn_rules(row=(*row, kept), complete=complete, **(sheet[0] if sheet else {})))
        with patch.object(conversations, "_pg", return_value=_Connection(cursor)), \
                patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
            result = conversations.TURNS.record_retry("user", _CID, _KEY, proposed)
        if (bool(cursor.writes()) is not recorded or result["recorded"] is not recorded
                or bool(result.get("conflict")) is recorded
                or (not recorded and result.get("retry") != kept)):
            wrong.append((case, result))
        if recorded and cursor.writes() and json.loads(cursor.writes()[0][1][0]) != proposed:
            wrong.append((case, "kept another retry than the one sent"))
    assert not wrong, wrong


def test_two_retries_in_different_analyses_keep_the_later_whichever_is_saved_first():
    """The outside review of 417f2d07 (2026-12-17, its pg-order run on PostgreSQL): two retries of one turn answered in
    workbooks of different analyses, both completed before either was saved, kept whichever was saved first (A then B
    kept A, B then A kept B), because the new workbook's completion was compared with the time the kept retry was
    saved. Each is now placed by its own workbook's record: the same sheet version, the later completed is kept in
    either order, and a tie of the clock goes the same way in either order. The sheet's version comes before the clock:
    a retry that began before a sync and was completed after another answered on the synced sheet does not replace it,
    whichever is saved first (the review of this change, 2026-12-17)."""
    answered = {"state": "retried", "level": "likely_correct"}

    def retry(digit, reply):
        return {"reply": reply, "check": answered,
                "analysis": {"analysis_id": "a_" + digit * 32, "slug": "renamed_" + digit, "revision": 2}}

    first_done, then_done = datetime(2026, 12, 17, 1, 0, tzinfo=timezone.utc), datetime(2026, 12, 17, 1, 0, 3, tzinfo=timezone.utc)
    a, b = retry("9", "Gold: 940 USD"), retry("6", "Gold: 945 USD")
    completed = {"9": first_done, "6": then_done}
    row = (4, "total by tier", "Gold: 900 USD", _ANALYSIS, _CHECK, 120)

    def saved(order, done, versions=None):
        versions = versions or {}
        kept = None
        for proposed in order:
            digit = proposed["analysis"]["analysis_id"][2]
            rules = {"complete": done[digit], "version": versions.get(digit, 2)}
            if kept is not None:
                held = kept["analysis"]["analysis_id"][2]
                rules.update(kept_completed=done[held], kept_version=versions.get(held, 2))
            cursor = _Scripted(_turn_rules(row=(*row, kept), **rules))
            with patch.object(conversations, "_pg", return_value=_Connection(cursor)), \
                    patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000):
                if conversations.TURNS.record_retry("user", _CID, _KEY, proposed)["recorded"]:
                    kept = proposed
        return kept

    assert saved((a, b), completed) == b and saved((b, a), completed) == b, "the later completed, in either order"
    tied = {"9": first_done, "6": first_done}
    assert saved((a, b), tied) == saved((b, a), tied), "a tie of the clock goes the same way in either order"
    # B completed later but on the sheet before a sync; A on the synced sheet (the conversation's version, 2)
    before_sync = {"6": 1}
    assert saved((a, b), completed, before_sync) == a and saved((b, a), completed, before_sync) == a, \
        "an answer on the synced sheet stays, whenever the other was completed"
    # The eleventh outside review (2026-12-17, on PostgreSQL): both completed on version 1, then another tab synced
    # version 2 before either was saved. Saved A then B kept A, B then A kept B: the second was refused for not being on
    # the current sheet, though neither is. Two answers on one sheet go by their own records in either order.
    both_before_sync = {"6": 1, "9": 1}
    assert saved((a, b), completed, both_before_sync) == b and saved((b, a), completed, both_before_sync) == b, \
        "two answers on the sheet before a sync: the later completed, in either order"
    assert saved((a, b), tied, both_before_sync) == saved((b, a), tied, both_before_sync), \
        "and a tie of the clock goes the same way in either order"


def test_a_refused_turn_names_the_turn_kept():
    """The Chrome gate of 417f2d07 (2026-12-17): a request delivered twice. The store refused the second run's write and
    kept the first run's answer (876.00 USD), and the page drew the second run's reply, the engine's refusal of its
    jobId. A refused write now names the turn kept, as ``turns`` gives it, which the chat hands the client that sent it
    (mcp_server/engine_client.py call_record_turn, turn-renderer.js keptAnswer); the second run's answer as a later
    revision of the first's analysis is the turn, and names nothing."""
    first = {"analysis_id": "a_" + "4" * 32, "slug": "highest_average_amount_by_country", "revision": 1,
             "action": "create"}
    mark = {"state": "answered", "level": "very_likely_correct", "reason": "I read this as the highest average."}
    question = "which country has the highest average amount in US dollars?"
    answer = "city \u2192 country: United States; average amount \u2192 USD: 876.00"
    row = (12, question, "answered", answer, first, mark, 140, None)
    shown = {"key": _KEY, "seq": 12, "question": question, "status": "answered", "reply": answer, "analysis": first,
             "check": mark, "retry": None, "calls": _CALLS}
    limit = patch.object(conversations.config, "max_conversation_storage_bytes", return_value=1_000_000)
    second = {**first, "analysis_id": "a_" + "5" * 32}
    withdrawn = ('UPDATE "chat"."analysis_revision" SET status = %s, response = NULL, response_bytes = 0 WHERE analysis_id = %s AND revision = %s AND status = %s',
                 ("failed", second["analysis_id"], 1, "complete"))
    removed = ('DELETE FROM "chat"."analysis" a WHERE a.analysis_id = %s AND a.conversation_id = %s AND NOT EXISTS '
               '(SELECT 1 FROM "chat"."analysis_revision" ar WHERE ar.analysis_id = a.analysis_id AND ar.status <> %s)',
               (second["analysis_id"], _CID, "failed"))
    for case, late, writes, deleted in [
        ("the refused run's failure", {"question": question, "status": "failed", "reply":
                                       "This request ID belongs to a different input. Start a new request.",
                                       "analysis": None, "check": None}, [], []),
        # Each run created an analysis: the refused run's, which no turn keeps, is withdrawn and, with no other
        # revision, removed, so the conversation lists the kept one alone (the review of 583a6911, check A).
        ("the second run's answer in another analysis", {"question": question, "status": "answered",
                                                         "reply": "United States: 876 USD", "check": mark,
                                                         "analysis": second}, [withdrawn], [removed]),
        ("the kept revision written again with another mark", {"question": question, "status": "answered",
                                                               "reply": answer, "analysis": first,
                                                               "check": {**mark, "level": "likely_correct"}}, [], []),
    ]:
        cursor = _Scripted(_turn_rules(row=row, calls=_CALLS))
        with patch.object(conversations, "_pg", return_value=_Connection(cursor)), limit:
            result = conversations.TURNS.record("user", _CID, _KEY, late)
        assert result == {"key": _KEY, "seq": 12, "recorded": False, "conflict": True, "turn": shown}, (case, result)
        assert cursor.writes() == writes, (case, cursor.writes())
        assert [(text, params) for text, params in cursor.statements if text.startswith("DELETE")] == deleted, case
    # The refused run's is an earlier revision of the kept turn's analysis (the later one was kept first): it is
    # failed, and the analysis's latest revision, the kept one's, stays (its guard names the withdrawn revision). Its
    # workbook goes with it: the analysis stays, and the bytes of a revision no one can open counted against the
    # account's storage (the eleventh outside review, 2026-12-17).
    kept_later = (12, question, "answered", answer, {**first, "revision": 2}, mark, 140, None)
    cursor = _Scripted([("ORDER BY revision DESC LIMIT 1", (2, question), []), *_turn_rules(row=kept_later)])
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), limit:
        result = conversations.TURNS.record("user", _CID, _KEY, {"question": question, "status": "answered",
                                                                  "reply": "United States: 876 USD", "check": mark,
                                                                  "analysis": first})
    assert result["conflict"] and result["turn"]["analysis"] == {**first, "revision": 2}, result
    assert cursor.writes() == [
        ('UPDATE "chat"."analysis_revision" SET status = %s, response = NULL, response_bytes = 0 WHERE analysis_id = %s AND revision = %s AND status = %s',
         ("failed", first["analysis_id"], 1, "complete")),
        ('UPDATE "chat"."analysis" SET latest_revision = %s, latest_question = %s, updated_at = now() '
         'WHERE analysis_id = %s AND latest_revision = %s', (2, question, first["analysis_id"], 1))], cursor.writes()
    assert not [text for text, _ in cursor.statements if text.startswith("DELETE")]
    cursor = _Scripted(_turn_rules(row=row))
    with patch.object(conversations, "_pg", return_value=_Connection(cursor)), limit:
        result = conversations.TURNS.record("user", _CID, _KEY, {"question": question, "status": "answered",
                                                                  "reply": "United States: 876 USD", "check": mark,
                                                                  "analysis": {**first, "revision": 2}})
    assert result == {"key": _KEY, "seq": 12, "recorded": True}, result


TESTS = [
    test_a_persons_conversations_hold_one_gib_by_default,
    test_a_refused_turn_names_the_turn_kept,
    test_two_retries_in_different_analyses_keep_the_later_whichever_is_saved_first,
    test_a_retry_naming_an_unsaved_workbook_is_refused_and_bars_no_later_retry,
    test_a_withdrawn_revision_frees_exactly_its_own_bytes_and_a_named_one_none,
    test_a_late_completion_cannot_replace_the_kept_answer_or_its_newer_retry,
    test_a_kept_turn_records_the_version_of_the_sheets_its_answer_read,
    test_a_settled_turn_is_kept_once_under_its_key_in_the_order_turns_settled,
    test_a_retry_is_kept_beside_the_turn_it_retried_and_every_reader_sees_the_kept_turns,
    test_an_api_keys_chat_is_one_conversation_named_by_its_key,
    test_an_api_keys_conversations_lapse_under_their_own_limits,
    test_a_sheet_uploaded_when_a_client_opened_is_no_chat_until_a_question_names_it,
    test_conversation_page_uses_a_stable_timestamp_and_id_cursor,
    test_save_state_locks_and_replaces_only_the_previous_state_bytes,
    test_the_answer_shown_is_stale_by_the_store_never_by_a_hash_the_page_sends,
    test_the_catalog_names_the_analysis_the_last_answer_showed,
    test_a_real_edit_makes_the_answer_shown_stale_in_the_syncs_own_response,
    test_a_late_save_cannot_replace_the_same_pages_newer_turn,
    test_save_state_rejects_an_oversized_snapshot_and_rolls_back,
    test_a_stored_sheet_keeps_its_own_name_and_a_sidebars_chat_its_hash,
    test_source_snapshot_hash_is_order_independent_but_value_sensitive,
    test_source_replacement_advances_dataset_version_and_marks_analyses_stale,
    test_new_conversation_quota_counts_only_unexpired_conversations,
    test_conversation_limit_error_tells_user_how_to_recover,
    test_source_sync_keeps_the_answer_but_marks_changed_data_stale,
    test_a_sync_edited_from_sheets_the_store_no_longer_holds_stores_nothing,
    test_the_sync_endpoint_answers_409_with_the_stored_hash_when_the_base_moved,
    test_a_gzip_sheets_upload_is_stored_as_its_plain_twin_and_one_past_its_bounds_is_refused_before_the_store,
    test_an_unchanged_source_is_not_stored_again,
    test_a_question_names_its_stored_sheets_by_hash,
    test_the_first_upload_starts_a_conversation,
    test_admin_deletion_drops_one_conversation_schema_per_transaction,
    test_deleting_a_conversation_removes_the_users_retry_records,
    test_append_dataset_ops_is_bounded_and_serialized,
    test_analysis_completion_marks_changed_sources_stale_and_advances_monotonically,
    test_analysis_reservation_uses_the_effective_request_input_hash,
    test_analysis_reservation_rejects_a_superseded_source_snapshot,
    test_modify_reclaims_abandoned_pending_rows_without_reusing_failed_numbers,
    test_modify_says_whether_a_decomposition_built_the_revision_it_revises,
    test_modify_renames_the_analysis_in_place_without_its_dropped_filter,
    test_failed_modify_keeps_a_zero_payload_revision_tombstone,
    test_decomposition_probe_cancels_its_empty_revision_without_a_gap,
    test_historical_revision_uses_its_own_input_hash_and_rejects_zero,
    test_analysis_turn_matches_exact_sheet_revision_before_web_state,
]


def main():
    failures = []
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failures.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\nconversations: {len(TESTS) - len(failures)} passed, {len(failures)} failed")
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
