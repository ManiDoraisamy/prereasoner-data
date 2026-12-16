"""Model-image/database release smoke run as the real serving identity."""
from __future__ import annotations

import json
import uuid

from engine.pg import _pg
from engine.sql_ast import (
    Aggregate,
    BinaryExpr,
    ColumnRef,
    SelectItem,
    SelectQuery,
    SQLType,
    render_query,
)
from engine.tables import TableQuery, table_from_rows


def _assert_reasoning_result(result: dict) -> None:
    rows = (result.get("result") or {}).get("rows")
    if result.get("error") or result.get("clarify") or rows != [["3.3"]]:
        raise RuntimeError(f"model-backed reasoning smoke mismatch: {result!r}")


def run() -> dict:
    # Prove retry storage is usable by the real serving role, not just present
    # under the migration administrator. The gate creates and removes only its
    # uniquely scoped fixture records.
    from engine.request_replay import DurableResponseReplay
    subject = 'release_smoke_' + uuid.uuid4().hex
    key = ('/api/reason', subject, 'retry')
    replay = DurableResponseReplay()
    terminal = (200, '{"ok":true}', 'application/json', None)
    try:
        assert replay.claim(key, 'smoke_input') == (True, None)
        replay.finish(key, terminal)
        assert DurableResponseReplay().claim(key, 'smoke_input') == (False, terminal)
    finally:
        connection = _pg()
        try:
            connection.cursor().execute('DELETE FROM chat.request_job WHERE subject_key=%s', (subject,))
            connection.commit()
        finally:
            connection.close()
    connection = _pg()
    try:
        cursor = connection.cursor()
        # Exercise the v2 request-budget schema through the serving role instead of
        # exposing the admin-only migration ledger to runtime.
        cursor.execute(
            "SELECT period, bucket_start, subject_key, operation, request_count "
            "FROM chat.request_usage WHERE false"
        )
        cursor.execute(
            "SELECT lease_id, subject_key, operation, expires_at "
            "FROM chat.request_lease WHERE false"
        )
        cursor.execute(
            "SELECT source_bytes, state_bytes, last_active_at, expires_at "
            "FROM chat.conversation WHERE false"
        )
        # A question keeps its tables' preparations here (engine/prepared.py).
        cursor.execute(
            "SELECT conversation_id, table_key, preparation_version, record, record_bytes, prepared_at "
            "FROM chat.prepared_table WHERE false"
        )
        # The questions each API key was answered (engine/api_usage.py).
        cursor.execute("SELECT principal, month, questions FROM chat.api_usage WHERE false")
        # Each settled turn of a chat (engine/conversations.py TurnStore).
        cursor.execute(
            "SELECT conversation_id, turn_key, seq, question, status, reply, analysis, mark, retry, turn_bytes "
            "FROM chat.conversation_turn WHERE false"
        )
        cursor.execute("SELECT to_regclass('knowledgebase.schedule'), to_regclass('knowledgebase.exchange_rate')")
        schedule, exchange_rate = cursor.fetchone()
        if schedule is None or exchange_rate is None:
            raise RuntimeError("seeded knowledgebase relations are missing")
    finally:
        connection.close()

    # A unique production-shaped conversation proves the runtime role can provision a
    # fresh conversation and keep its tables' preparations.
    conversation = f"c_{uuid.uuid4().hex}"
    table = table_from_rows(
        "ledger", ["amount", "rate"],
        [["9007199254740993.1", "0.1"], ["0.1", "0.2"]],
    )
    planner_schema = [
        {"table": "ledger", "name": "amount", "affinity": "REAL"},
        {"table": "ledger", "name": "rate", "affinity": "REAL"},
    ]
    amount = ColumnRef("ledger", "amount", SQLType.REAL)
    rate = ColumnRef("ledger", "rate", SQLType.REAL)
    query = SelectQuery((SelectItem(Aggregate("SUM", BinaryExpr(amount, "*", rate)), "total"),), "ledger")
    executor = TableQuery()
    reasoning = None
    connection = _pg()
    try:
        # The request path creates this durable identity before keeping chat.prepared_table rows.
        # Keep the smoke test on the same production-shaped path so its FK checks are real.
        cursor = connection.cursor()
        cursor.execute(
            "INSERT INTO chat.conversation (conversation_id, initial_prompt) VALUES (%s, %s)",
            (conversation, "release smoke"),
        )
        connection.commit()
    finally:
        connection.close()
    try:
        columns, rows = executor.execute(
            {"ledger": table}, planner_schema, render_query(query), query=query,
        )
        if columns != ["total"] or rows != [("900719925474099.33",)]:
            raise RuntimeError(f"exact calculation smoke mismatch: {columns!r} {rows!r}")

        # A health endpoint proves only that weights loaded. This request exercises the own-data path
        # (the stock reader, the Decisions API with the deployment's key, the typed AST and both
        # deterministic emitters), the request database and the knowledgebase it is prepared from, and
        # the result contract using the exact image being promoted, as engine/server.py serves it:
        # inside an analysis execution context.
        from engine.deterministic.context import analysis_execution_context
        from engine.knowledge import KnowledgeReasoner

        with analysis_execution_context(None, conversation):
            reasoning = KnowledgeReasoner().serve(
                [table_from_rows(
                    "orders", ["order_id", "amount"],
                    [["1", "1.10"], ["2", "2.20"]],
                )],
                "what is the total amount",
                conversation,
            )
        _assert_reasoning_result(reasoning)
    finally:
        connection = _pg()
        try:
            cursor = connection.cursor()
            cursor.execute("DELETE FROM chat.conversation WHERE conversation_id = %s", (conversation,))
            connection.commit()
        finally:
            connection.close()
    return {
        "ok": True,
        "request_budgets": True,
        "conversation_lifecycle": True,
        "exact_total": rows[0][0],
        "reasoning_sql": reasoning["sql"],
        "reasoning_total": reasoning["result"]["rows"][0][0],
    }


def main() -> int:
    print(json.dumps(run(), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
