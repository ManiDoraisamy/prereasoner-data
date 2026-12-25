"""Hermetic tests for per-Google-Sheet sidebar restoration."""
from __future__ import annotations

import json
from unittest.mock import patch

from engine import sheet_sessions
from engine.conversations import source_snapshot_hash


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


def test_restore_returns_the_mapped_sidebar_snapshot():
    cid = "c_" + "1" * 32
    tables = [{"name": "Customers", "data": "order ID,customer\n101,Sherlock Holmes\n"}]
    source_hash = source_snapshot_hash(tables)
    saved = {"client": "google-sheets-addon", "version": 1, "turns": [{"question": "Who?"}]}

    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'FROM "chat"."sheet_session" ss' in text:
                self.one = (cid, json.dumps(saved), cid, "Who?", source_hash, 3)

        def fetchone(self):
            return self.one

        def fetchall(self):
            # the chat's kept turns, latest first (conversations._turn_rows): one the snapshot never saved
            assert 'FROM "chat"."conversation_turn"' in self.statements[-1][0] and self.statements[-1][1][0] == cid
            return [("k" * 12, 2, "Where?", "answered", "Paris", None, None, None, None),
                    ("j" * 12, 1, "Who?", "answered", "Sherlock Holmes", None, None, None,
                     [{"question": "Who?", "read_as": '"customer" of "Customers"'}])]

    cursor = Cursor()
    connection = _Connection(cursor)
    with patch.object(sheet_sessions, "_pg", return_value=connection):
        restored = sheet_sessions.restore_sheet_session("user", "sheet_1234567890", tables)
    assert restored["conversation_id"] == cid
    assert restored["state"] == saved
    assert restored["source_changed"] is False and restored["legacy"] is False
    # the server's turns, in the order they settled, beside the snapshot that drew one of them
    assert [(turn["seq"], turn["question"], turn["reply"]) for turn in restored["turns"]] == [
        (1, "Who?", "Sherlock Holmes"), (2, "Where?", "Paris")]
    # each with the calls its read-as line is drawn from: a chat opened again in the sidebar showed its answers without it
    assert [turn["calls"] for turn in restored["turns"]] == [[{"question": "Who?", "read_as": '"customer" of "Customers"'}], None]
    assert connection.commits == 1 and connection.rollbacks == 0 and connection.closed


def test_a_restore_without_cells_returns_the_session_and_its_stored_hash():
    """A script that uploads a sheet once restores without sending the cells (2026-10-05): the sidebar opened
    by sending a 9 MB workbook before its first question. The session and the stored hash come back; whether
    the sheet changed is the sidebar's fingerprint comparison, and no binding by contents runs."""
    cid = "c_" + "5" * 32
    saved = {"client": "google-sheets-addon", "version": 2, "syncedFingerprint": "f" * 64, "turns": []}

    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'FROM "chat"."sheet_session" ss' in text:
                self.one = (cid, json.dumps(saved), cid, "Who?", "a" * 64, 2)

        def fetchone(self):
            return self.one

        def fetchall(self):
            return []

    cursor = Cursor()
    with patch.object(sheet_sessions, "_pg", return_value=_Connection(cursor)):
        restored = sheet_sessions.restore_sheet_session("user", "sheet_uploadonce", None)
    assert restored["conversation_id"] == cid and restored["state"] == saved
    assert restored["source_hash"] == "a" * 64 and restored["source_changed"] is False
    # Contrast: with no session yet, no conversation is bound by contents it was not sent.
    class Fresh(Cursor):
        def execute(self, statement, params=None):
            self.statements.append((str(statement), params))
            self.one = (0,) if 'SELECT count(*)' in str(statement) else None

    fresh = Fresh()
    with patch.object(sheet_sessions, "_pg", return_value=_Connection(fresh)):
        restored = sheet_sessions.restore_sheet_session("user", "sheet_newsheet1", None)
    assert restored["conversation_id"] is None and restored["legacy"] is False
    assert not any('ORDER BY c.last_active_at DESC' in statement for statement, _ in fresh.statements)


def test_restore_backfills_the_latest_exact_source_conversation_once():
    cid = "c_" + "2" * 32
    tables = [{"name": "Customers", "data": "id,name\n1,Nancy Drew\n"}]
    source_hash = source_snapshot_hash(tables)

    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'FROM "chat"."sheet_session" ss' in text:
                self.one = None
            elif 'ORDER BY c.last_active_at DESC' in text:
                self.one = (cid, cid, "Who has the most orders?", source_hash, 4)
            elif 'SELECT count(*) FROM "chat"."sheet_session"' in text:
                self.one = (0,)

        def fetchone(self):
            return self.one

        def fetchall(self):
            return []

    cursor = Cursor()
    connection = _Connection(cursor)
    with patch.object(sheet_sessions, "_pg", return_value=connection):
        restored = sheet_sessions.restore_sheet_session("user", "sheet_abcdefghij", tables)
    assert restored["conversation_id"] == cid and restored["legacy"] is True
    insert = next(item for item in cursor.statements if item[0].startswith('INSERT INTO "chat"."sheet_session"'))
    assert insert[1][3] == cid
    limit_query = next(statement for statement, _ in cursor.statements
                       if statement.startswith('SELECT count(*) FROM "chat"."sheet_session"'))
    assert 'expires_at > now()' in limit_query


def test_excel_restore_does_not_bind_a_google_sheet_by_matching_contents():
    tables = [{"name": "Customers", "data": "id,name\n1,Nancy Drew\n"}]

    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'FROM "chat"."sheet_session" ss' in text:
                self.one = None
            elif 'SELECT count(*) FROM "chat"."sheet_session"' in text:
                self.one = (0,)

        def fetchone(self):
            return self.one

        def fetchall(self):
            return []

    cursor = Cursor()
    connection = _Connection(cursor)
    with patch.object(sheet_sessions, "_pg", return_value=connection):
        restored = sheet_sessions.restore_sheet_session("user", "excel_abcdefghij", tables, host="excel")
    assert restored["conversation_id"] is None and restored["legacy"] is False
    assert restored["host"] == "excel"
    assert not any("ORDER BY c.last_active_at DESC" in statement for statement, _ in cursor.statements)
    insert = next(item for item in cursor.statements if item[0].startswith('INSERT INTO "chat"."sheet_session"'))
    assert insert[1][2] == "excel" and "VALUES (%s, %s, %s, NULL, %s)" in insert[0]


def test_restore_clears_a_dangling_conversation_and_sidebar_snapshot():
    cid = "c_" + "4" * 32
    tables = [{"name": "Customers", "data": "id,name\n1,Nancy Drew\n"}]

    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'FROM "chat"."sheet_session" ss' in text:
                self.one = (cid, json.dumps({"turns": [{"question": "old"}]}), None,
                            "old question", "old hash", 1)

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    with patch.object(sheet_sessions, "_pg", return_value=connection):
        restored = sheet_sessions.restore_sheet_session("user", "sheet_orphan123", tables)
    assert restored["conversation_id"] is None
    assert restored["state"] is None
    assert restored["source_changed"] is False
    repair = next((params for statement, params in cursor.statements
                   if "SET conversation_id = NULL, sidebar_state = NULL" in statement), None)
    assert repair == ("user", "sheet_orphan123", "sheets")
    assert connection.commits == 1 and connection.rollbacks == 0


def test_save_requires_ownership_and_persists_a_bounded_snapshot():
    cid = "c_" + "3" * 32
    state = {"client": "google-sheets-addon", "version": 1, "turns": []}

    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'SELECT 1 FROM "chat"."user_conversation"' in text:
                self.one = (1,)
            elif 'SELECT state_bytes FROM "chat"."sheet_session"' in text:
                self.one = None
            elif 'SELECT count(*) FROM "chat"."sheet_session"' in text:
                self.one = (0,)

        def fetchone(self):
            return self.one

        def fetchall(self):
            return []

    cursor = Cursor()
    connection = _Connection(cursor)
    with patch.object(sheet_sessions, "_pg", return_value=connection):
        result = sheet_sessions.save_sheet_session("user", "sheet_klmnopqrst", cid, state)
    assert result["saved"] == cid
    upsert = next(item for item in cursor.statements if 'sidebar_state = EXCLUDED.sidebar_state' in item[0])
    assert json.loads(upsert[1][4]) == state
    assert upsert[1][5] == len(upsert[1][4].encode("utf-8"))


def test_clear_persists_a_blank_marker_instead_of_deleting_the_mapping():
    class Cursor:
        def __init__(self):
            self.one = None
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'SELECT 1 FROM "chat"."sheet_session"' in text:
                self.one = (1,)

        def fetchone(self):
            return self.one

    cursor = Cursor()
    connection = _Connection(cursor)
    with patch.object(sheet_sessions, "_pg", return_value=connection):
        result = sheet_sessions.clear_sheet_session("user", "sheet_uvwx123456")
    assert result == {"cleared": "sheet_uvwx123456"}
    assert any('conversation_id = NULL' in statement for statement, _ in cursor.statements)


TESTS = (
    test_restore_returns_the_mapped_sidebar_snapshot,
    test_a_restore_without_cells_returns_the_session_and_its_stored_hash,
    test_restore_backfills_the_latest_exact_source_conversation_once,
    test_excel_restore_does_not_bind_a_google_sheet_by_matching_contents,
    test_restore_clears_a_dangling_conversation_and_sidebar_snapshot,
    test_save_requires_ownership_and_persists_a_bounded_snapshot,
    test_clear_persists_a_blank_marker_instead_of_deleting_the_mapping,
)


if __name__ == "__main__":
    failures = []
    for test in TESTS:
        try:
            test()
        except Exception as exc:  # noqa: BLE001
            failures.append((test.__name__, exc))
            print(f"FAIL {test.__name__}: {exc}")
    if failures:
        raise SystemExit(1)
    print(f"sheet sessions: {len(TESTS)} passed")
