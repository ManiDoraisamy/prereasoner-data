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


def _revision_status(analysis_id: str, revision: int) -> str | None:
    connection = _pg()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT status FROM chat.analysis_revision WHERE analysis_id = %s AND revision = %s",
                       (analysis_id, revision))
        row = cursor.fetchone()
        connection.commit()
        return row[0] if row else None
    finally:
        connection.close()


def _turn_withdrawal() -> dict:
    """A request delivered twice, kept and withdrawn on PostgreSQL as the serving role (engine/conversations.py
    TurnStore.record and _withdraw; the Accuracy review of 1ad6eec4, 2026-12-17): a refused turn write is rare, so no
    gate passes through its statements but this one. On a fixture user's conversation that holds a chat turn (no
    analysis, no retry) beside answered ones: a doubled create keeps the first run's analysis and removes the second's;
    a doubled modify arriving in order keeps the later revision and withdraws nothing; arriving reversed, the earlier
    revision is failed and the analysis's latest stays the kept one, which a follow-up modify revises; a refused write
    naming a revision another kept turn names leaves it complete; a refused run that modified another analysis than the
    kept turn's fails that revision and puts the analysis's latest back to the one before, with its question, which a
    follow-up then revises. Any error fails the release. The fixture user, its
    conversation and everything under it are deleted after."""
    import hashlib

    from engine.conversations import (TurnStore, begin_analysis, complete_analysis, list_analyses,
                                      resolve_conversation)

    user = "release_smoke_" + uuid.uuid4().hex
    store = TurnStore()
    conversation = None
    outcomes: dict = {}

    def fail(what: str) -> None:
        raise RuntimeError(f"turn withdrawal smoke: {what}: {outcomes!r}")

    try:
        conversation = resolve_conversation(user, None, "release smoke",
                                            [{"name": "orders", "data": "order_id,amount\n1,1.10\n2,2.20\n"}])
        connection = _pg()
        try:
            cursor = connection.cursor()
            cursor.execute("SELECT source_hash FROM chat.conversation WHERE conversation_id = %s", (conversation,))
            source_hash = cursor.fetchone()[0]
            connection.commit()
        finally:
            connection.close()

        def answered(spec: dict, question: str) -> dict:
            descriptor = begin_analysis(user, conversation, spec, question,
                                        request_input_hash=hashlib.sha256(question.encode()).hexdigest(),
                                        request_source_hash=source_hash)
            descriptor.pop("decomposed", None)
            complete_analysis(user, conversation, descriptor, question,
                              {"question": question, "result": {"columns": ["total"], "rows": [["3.3"]]},
                               "analysis": descriptor})
            return descriptor

        def turn(question: str, reply: str, analysis: dict | None, status: str = "answered") -> dict:
            return {"question": question, "status": status, "reply": reply, "analysis": analysis, "check": None}

        def key() -> str:
            return "smoke" + uuid.uuid4().hex[:24]

        if not store.record(user, conversation, key(), turn("hello", "Hello.", None, "chat"))["recorded"]:
            fail("the chat turn was not kept")

        asked = "what is the total amount"
        first = answered({"action": "create", "slug": "total_amount"}, asked)
        second = answered({"action": "create", "slug": "total_amount"}, asked)
        created = key()
        kept = store.record(user, conversation, created, turn(asked, "3.3", first))
        refused = store.record(user, conversation, created, turn(asked, "The total amount is 3.3.", second))
        catalog = list_analyses(user, conversation)
        outcomes["doubled_create"] = {"second_slug": second["slug"], "kept": kept.get("recorded"),
                                      "refused": bool(refused.get("conflict")),
                                      "named": ((refused.get("turn") or {}).get("analysis") or {}).get("analysis_id")
                                      == first["analysis_id"],
                                      "listed": [item["slug"] for item in catalog],
                                      "second_revision": _revision_status(second["analysis_id"], 1)}
        if not (kept.get("recorded") and outcomes["doubled_create"]["refused"] and outcomes["doubled_create"]["named"]
                and [item["analysis_id"] for item in catalog] == [first["analysis_id"]]
                and outcomes["doubled_create"]["second_revision"] is None):
            fail("a doubled create")

        modify = {"action": "modify", "analysis_id": first["analysis_id"], "slug": first["slug"]}
        follow = "and the average amount"
        earlier, later = answered(modify, follow), answered(modify, follow)
        in_order = key()
        store.record(user, conversation, in_order, turn(follow, "1.65", earlier))
        replaced = store.record(user, conversation, in_order, turn(follow, "The average amount is 1.65.", later))
        catalog = list_analyses(user, conversation)
        outcomes["modify_in_order"] = {"replaced": replaced.get("recorded"), "latest": catalog[0]["revision"],
                                       "earlier": _revision_status(first["analysis_id"], earlier["revision"])}
        if not (replaced.get("recorded") and not replaced.get("conflict") and catalog[0]["revision"] == later["revision"]
                and outcomes["modify_in_order"]["earlier"] == "complete"):
            fail("a doubled modify arriving in order")

        again = "and the largest amount"
        earlier, later = answered(modify, again), answered(modify, again)
        reversed_key = key()
        store.record(user, conversation, reversed_key, turn(again, "2.2", later))
        refused = store.record(user, conversation, reversed_key, turn(again, "The largest amount is 2.2.", earlier))
        catalog = list_analyses(user, conversation)
        outcomes["modify_reversed"] = {"refused": bool(refused.get("conflict")), "latest": catalog[0]["revision"],
                                       "kept": later["revision"],
                                       "earlier": _revision_status(first["analysis_id"], earlier["revision"])}
        if not (refused.get("conflict") and catalog[0]["revision"] == later["revision"]
                and outcomes["modify_reversed"]["earlier"] == "failed"):
            fail("a doubled modify arriving reversed")
        following = answered(modify, "and the smallest amount")
        outcomes["follow_up"] = {"revises": first["analysis_id"] == following["analysis_id"],
                                 "revision": following["revision"],
                                 "listed": list_analyses(user, conversation)[0]["revision"]}
        if not (outcomes["follow_up"]["revises"] and following["revision"] == later["revision"] + 1
                and outcomes["follow_up"]["listed"] == following["revision"]):
            fail("the follow-up modify")

        refused = store.record(user, conversation, reversed_key, turn("another question", "x", first))
        outcomes["named_elsewhere"] = {"refused": bool(refused.get("conflict")),
                                       "first": _revision_status(first["analysis_id"], first["revision"])}
        if not (refused.get("conflict") and outcomes["named_elsewhere"]["first"] == "complete"):
            fail("a revision another kept turn names")

        counted = "how many orders"
        counting = answered({"action": "create", "slug": "order_count"}, counted)
        modified = answered(modify, counted)
        other = key()
        store.record(user, conversation, other, turn(counted, "2", counting))
        refused = store.record(user, conversation, other, turn(counted, "There are 2 orders.", modified))
        listed = {item["analysis_id"]: item for item in list_analyses(user, conversation)}
        restored = listed.get(first["analysis_id"]) or {}
        revising = answered(modify, "and the median amount")
        outcomes["other_analysis"] = {
            "refused": bool(refused.get("conflict")), "kept_listed": counting["analysis_id"] in listed,
            "withdrawn": _revision_status(first["analysis_id"], modified["revision"]),
            "latest": restored.get("revision"), "question": restored.get("latest_question") == "and the smallest amount",
            "follow_up": revising["revision"],
            "listed": {item["analysis_id"]: item["revision"]
                       for item in list_analyses(user, conversation)}.get(first["analysis_id"])}
        if not (refused.get("conflict") and outcomes["other_analysis"]["kept_listed"]
                and outcomes["other_analysis"]["withdrawn"] == "failed"
                and restored.get("revision") == following["revision"] and outcomes["other_analysis"]["question"]
                and revising["revision"] == modified["revision"] + 1
                and outcomes["other_analysis"]["listed"] == revising["revision"]):
            fail("a refused run that modified another analysis")
    finally:
        connection = _pg()
        try:
            cursor = connection.cursor()
            cursor.execute("DELETE FROM chat.user_conversation WHERE user_id = %s", (user,))
            if conversation:
                cursor.execute("DELETE FROM chat.conversation WHERE conversation_id = %s", (conversation,))
            cursor.execute("DELETE FROM chat.user_profile WHERE user_id = %s", (user,))
            connection.commit()
        finally:
            connection.close()
    return outcomes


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
            "SELECT conversation_id, turn_key, seq, question, status, reply, analysis, mark, retry, calls, turn_bytes, "
            "dataset_version FROM chat.conversation_turn WHERE false"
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
    turn_withdrawal = _turn_withdrawal()
    return {
        "ok": True,
        "request_budgets": True,
        "conversation_lifecycle": True,
        "turn_withdrawal": turn_withdrawal,
        "exact_total": rows[0][0],
        "reasoning_sql": reasoning["sql"],
        "reasoning_total": reasoning["result"]["rows"][0][0],
    }


def main() -> int:
    print(json.dumps(run(), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
