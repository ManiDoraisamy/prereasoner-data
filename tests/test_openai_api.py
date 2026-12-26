"""Hermetic tests of the OpenAI-compatible chat completions (orchestrator/openai_api.py, orchestrator/server.py).

A router (OpenRouter) resends a whole chat on every turn, its tables attached as CSV: the request is read as the web
chat's own turn, every turn of one chat names one conversation, and the reply carries the answer, its mark in words
and, when the answer was served very likely wrong, the retry's answer after it. The turn and the engine are fakes.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import http.client
import json
import os
import threading
import time
from datetime import date
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from engine import api_usage, auth, conversations
from orchestrator import openai_api
from orchestrator import server as server_module

SALES = "region,amount\nEast,10\nWest,20\nEast,5\n"
KEY = "pr_test-key-0123456789"


def _data_url(text: str, media: str = "text/csv") -> str:
    return f"data:{media};base64," + base64.b64encode(text.encode("utf-8")).decode("ascii")


def _file(name: str, text: str, media: str = "text/csv") -> dict:
    return {"type": "file", "file": {"filename": name, "file_data": _data_url(text, media)}}


def _request(*messages, **more) -> dict:
    return {"model": openai_api.MODEL_ID, "messages": list(messages), **more}


def _refused(body, status, code=None):
    try:
        openai_api.parse_request(body)
    except openai_api.ApiRequestError as exc:
        assert exc.status == status, (exc.status, str(exc))
        assert code is None or exc.code == code, exc.code
        return str(exc)
    raise AssertionError("the request was read")


def test_a_csv_attached_as_a_file_is_the_turns_table_and_the_text_its_question():
    call = openai_api.parse_request(_request({"role": "user", "content": [
        {"type": "text", "text": "total amount for East"}, _file("sales.csv", SALES)]}))
    assert call.message == "total amount for East"
    assert call.tables == [{"name": "sales", "data": SALES}], call.tables
    assert call.history == [] and not call.stream


def test_a_tab_separated_file_is_written_as_csv():
    call = openai_api.parse_request(_request({"role": "user", "content": [
        {"type": "text", "text": "how many rows"}, _file("sales.tsv", SALES.replace(",", "\t"), "text/tab-separated-values")]}))
    assert call.tables[0]["data"] == SALES, call.tables


def test_a_file_a_client_inlines_as_text_and_a_fenced_table_are_tables_too():
    inlined = openai_api.parse_request(_request({"role": "user", "content": [
        {"type": "text", "text": 'File: "orders.csv"\n\n' + SALES}, {"type": "text", "text": "which region sold most"}]}))
    assert inlined.tables == [{"name": "orders", "data": SALES}] and inlined.message == "which region sold most"
    fenced = openai_api.parse_request(_request({"role": "user", "content": "Here is my data:\n```csv\n" + SALES + "```\nwhat is the total amount?"}))
    assert fenced.tables == [{"name": "table", "data": SALES}], fenced.tables
    assert "```" not in fenced.message and "total amount" in fenced.message, fenced.message


def test_a_spreadsheet_an_image_or_a_url_is_refused_with_the_way_to_attach_it():
    xlsx = _request({"role": "user", "content": [{"type": "text", "text": "total"},
                                                 _file("book.xlsx", "PK...", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")]})
    assert "CSV" in _refused(xlsx, 415, "unsupported_attachment")
    image = _request({"role": "user", "content": [{"type": "text", "text": "total"},
                                                  {"type": "image_url", "image_url": {"url": "https://example.test/a.png"}}]})
    _refused(image, 415, "unsupported_attachment")
    by_url = _request({"role": "user", "content": [{"type": "text", "text": "total"},
                                                   {"type": "file", "file": {"filename": "a.csv", "file_url": "https://example.test/a.csv"}}]})
    _refused(by_url, 415, "unsupported_attachment")
    prose = _request({"role": "user", "content": [{"type": "text", "text": "total"}, _file("notes.txt", "just a sentence")]})
    _refused(prose, 415, "unsupported_attachment")


def test_the_question_is_the_last_user_message_and_the_model_is_named():
    _refused(_request({"role": "user", "content": "total"}, {"role": "assistant", "content": "35"}), 400)
    _refused({"model": "other/model", "messages": [{"role": "user", "content": "total"}]}, 404, "model_not_found")
    _refused(_request({"role": "user", "content": "total"}, n=2), 400)


def test_a_request_with_no_table_is_refused_with_how_to_attach_one():
    """A question with no table attached was answered 200 "Prereasoner couldn't answer that right now. Please ask again
    in a moment." (live, 2026-12-08): the turn asked over nothing, and the reply read as a fault to retry. It is refused,
    saying to attach the table as CSV on every request."""
    assert "CSV" in _refused(_request({"role": "user", "content": "how many orders in GBP?"}), 400, "table_required")
    _refused(_request({"role": "system", "content": "be brief"}, {"role": "user", "content": "total"}), 400, "table_required")
    _refused(_request({"role": "user", "content": [{"type": "text", "text": "total"}]}), 400, "table_required")
    # A follow-up that resends the chat carries the first message's table: it is read, not refused.
    follow_up = openai_api.parse_request(_request({"role": "user", "content": [{"type": "text", "text": "total"},
                                                                               _file("sales.csv", SALES)]},
                                                  {"role": "assistant", "content": "35"}, {"role": "user", "content": "and East?"}))
    assert follow_up.tables == [{"name": "sales", "data": SALES}] and follow_up.message == "and East?"


def test_a_resent_chat_is_one_conversation_and_its_history_holds_no_tables():
    """The router resends the whole chat: the second turn's key is the first's, its history the first exchange
    without the table's rows, system messages not read. A later file of the same name replaces the earlier."""
    opening = {"role": "user", "content": [{"type": "text", "text": "total amount for East"}, _file("sales.csv", SALES)]}
    first = openai_api.parse_request(_request({"role": "system", "content": "be brief"}, opening))
    second = openai_api.parse_request(_request({"role": "system", "content": "be brief"}, opening,
                                               {"role": "assistant", "content": "15\n\nLikely correct."},
                                               {"role": "user", "content": "and West?"}))
    assert first.key == second.key and first.key.startswith("chat:")
    assert second.message == "and West?"
    assert second.history == [{"role": "user", "content": "total amount for East"},
                              {"role": "assistant", "content": "15\n\nLikely correct."}], second.history
    assert second.tables == first.tables
    grown = SALES + "North,7\n"
    third = openai_api.parse_request(_request(opening, {"role": "assistant", "content": "15"},
                                              {"role": "user", "content": [{"type": "text", "text": "now?"}, _file("sales.csv", grown)]}))
    assert third.tables == [{"name": "sales", "data": grown}] and third.key == first.key
    other = openai_api.parse_request(_request(opening, user="someone-else"))
    assert other.key != first.key, "another end user's chat is another conversation"


def test_a_routers_session_id_names_the_chat():
    body = _request({"role": "user", "content": [{"type": "text", "text": "total"}, _file("sales.csv", SALES)]})
    assert openai_api.parse_request({**body, "session_id": "s-42"}).key == "session:s-42"
    assert openai_api.parse_request(body, {"x-session-id": "s-43"}).key == "session:s-43"


def test_the_reply_carries_its_mark_in_words_its_query_and_usage_counts_characters():
    result = {"status": "answered", "check": {"state": "answered", "level": "likely_correct",
                                              "reason": "I read this as “the total of amount where region is East”, 81% sure."}}
    assert openai_api.marked("15", result) == ("15\n\nLikely correct. I read this as “the total of amount where region is "
                                               "East”, 81% sure.")
    assert openai_api.marked("Hello", None) == "Hello"
    queried = {**result, "sql": 'SELECT SUM("amount") FROM "sales" WHERE "region" = \'East\''}
    assert openai_api.marked("15", queried).endswith(
        "81% sure.\n\n```sql\nSELECT SUM(\"amount\") FROM \"sales\" WHERE \"region\" = 'East'\n```"), "each answer comes with its query"
    # A decided answer runs as views, and its `sql` is only the last: the reply's query is the whole chain, so the filter
    # the sum read is in it (the live East total, 2026-12-01, showed only `decimal_sum(...) FROM "query_filtered"`).
    filtered = ('SELECT * FROM (SELECT "main"."_t0"."c2_f" AS "_t0__c2_f", "main"."_t0"."c4_n" AS "_t0__c4_n" '
                'FROM "main"."_t0") AS "query_combined" WHERE ("_t0__c2_f" = \'east\')')
    total = 'SELECT decimal_sum("_t0__c4_n") AS "value" FROM "query_filtered"'
    decided = {**result, "sql": total, "views": [
        {"name": "query_filtered", "inputs": ["_t0"], "sql": filtered, "is_output": False},
        {"name": "query_unread", "inputs": ["_t0"], "sql": 'SELECT 1 FROM "main"."_t0"', "is_output": False},
        {"name": "query_total", "inputs": ["query_filtered"], "sql": total, "is_output": True}]}
    assert openai_api.marked("195.75", decided).endswith(
        f'```sql\nWITH "query_filtered" AS (\n  {filtered}\n)\n{total}\n```'), "the whole query, not its last view"
    assert openai_api.whole_query({"views": [{"name": "query_total", "inputs": ["_t0"], "sql": total,
                                              "is_output": True}]}) == total
    assert openai_api.usage(40, "15") == {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}
    body = openai_api.completion("chatcmpl-1", "15", openai_api.usage(40, "15"), created=1)
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "15"} and body["object"] == "chat.completion"
    event = openai_api.chunk("chatcmpl-1", 1, {}, "stop", {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
    assert event.startswith(b"data: ") and json.loads(event[6:])["usage"]["total_tokens"] == 2


def test_the_model_is_listed_hidden_until_it_has_a_price():
    with patch.dict(os.environ, {"OPENAI_PRICE_PROMPT": "", "OPENAI_PRICE_COMPLETION": "", "OPENAI_PRICE_REQUEST": ""}):
        unpriced = openai_api.models_feed()["data"][0]
    assert unpriced["id"] == openai_api.MODEL_ID and unpriced["is_ready"] is False and "pricing" not in unpriced
    with patch.dict(os.environ, {"OPENAI_PRICE_REQUEST": "0.01"}):
        priced = openai_api.models_feed()["data"][0]
    assert priced["is_ready"] is True and priced["pricing"] == [{"type": "request", "unit": "request", "cost_usd": "0.01"}]


def test_an_api_key_verifies_as_its_principal_and_names_its_chats_conversations():
    digest = hashlib.sha256(KEY.encode("utf-8")).hexdigest()
    with patch.dict(os.environ, {"PREREASONER_API_KEYS": f"openrouter:{digest}", "AUTH_TEST_SUB": ""}):
        assert auth.verified_identity(KEY) == ("api:openrouter", None)
        assert auth.verified_identity(KEY + "x") == (None, None)
        assert auth.is_api_principal("api:openrouter") and not auth.is_api_principal("google-sub-1")
    with patch.dict(os.environ, {"PREREASONER_API_KEYS": "", "AUTH_TEST_SUB": ""}):
        assert auth.verified_identity(KEY) == (None, None), "no key is accepted where none is configured"
    one = conversations.keyed_conversation_id("api:openrouter", "chat:abc")
    assert one == conversations.keyed_conversation_id("api:openrouter", "chat:abc") and conversations._ID_RE.match(one)
    assert one != conversations.keyed_conversation_id("api:other", "chat:abc"), "a key reaches only its principal's chats"


# ------------------------------------------------------------------------------------------- the route, end to end
def _serve():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_module.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _post(port, body, token=KEY):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    connection.request("POST", "/v1/chat/completions", body=json.dumps(body),
                       headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    response = connection.getresponse()
    return response.status, response.read().decode("utf-8")


def _fake_turns(served_level):
    """A fake chat turn: the first answer at ``served_level``, the retry's answer when asked; and a fake sync."""
    asked = []

    async def run_chat(message, tables, history, **kw):
        asked.append({"message": message, "tables": tables, "history": history, **kw})
        if kw.get("retry"):
            return {"reply": "17", "traces": [{"engine": {"status": "answered", "check": {
                "state": "answered", "level": "likely_correct", "reason": "Retried: Gemini 4 Neon wrote this query.", "retry": {}}}}],
                "conversation_id": kw.get("conversation_id")}
        state = "erred" if served_level == "very_likely_wrong" else "answered"
        return {"reply": "15", "traces": [{"engine": {"status": "answered", "check": {
            "state": state, "level": served_level, "reason": "I read this as “the total of amount”."}}}],
            "conversation_id": kw.get("conversation_id")}

    synced = []

    async def call_conversation_sync(tables, *, conversation_key, question="", **kw):
        synced.append({"tables": tables, "key": conversation_key})
        return {"conversation_id": conversations.keyed_conversation_id("api:openrouter", conversation_key),
                "changed": len(synced) == 1, "source_hash": "a" * 64, "dataset_version": 1}

    return asked, synced, run_chat, call_conversation_sync


def test_the_route_answers_one_body_or_a_stream_with_the_retry_after_the_answer():
    digest = hashlib.sha256(KEY.encode("utf-8")).hexdigest()
    body = _request({"role": "user", "content": [{"type": "text", "text": "total amount"}, _file("sales.csv", SALES)]})
    httpd = _serve()

    async def count(**kw):
        return 1

    try:
        with patch.dict(os.environ, {"PREREASONER_API_KEYS": f"openrouter:{digest}", "AUTH_TEST_SUB": ""}), \
                patch.object(server_module.llm, "available", lambda: True), \
                patch.object(server_module.engine_client, "call_question_count", count):
            asked, synced, run_chat, sync = _fake_turns("likely_correct")
            with patch.object(server_module, "run_chat", run_chat), \
                    patch.object(server_module.engine_client, "call_conversation_sync", sync):
                status, text = _post(httpd.server_port, body)
                assert status == 200, text
                reply = json.loads(text)
                assert reply["choices"][0]["message"]["content"].startswith("15\n\nLikely correct.")
                assert reply["usage"]["prompt_tokens"] > 0
                assert synced[0]["tables"] == [{"name": "sales", "display_name": "sales", "data": SALES}]
                assert asked[0]["tables"] == [] and asked[0]["source_hash"] == "a" * 64, "asked by the snapshot, carrying no rows"
                assert asked[0]["principal"] == "api:openrouter" and not asked[0].get("retry")
                status, text = _post(httpd.server_port, body, token="pr_wrong")
                assert status == 401 and json.loads(text)["error"]["type"] == "authentication_error"
            asked, synced, run_chat, sync = _fake_turns("very_likely_wrong")
            with patch.object(server_module, "run_chat", run_chat), \
                    patch.object(server_module.engine_client, "call_conversation_sync", sync):
                status, text = _post(httpd.server_port, {**body, "stream": True})
                assert status == 200
                events = [line[6:] for line in text.split("\n\n") if line.startswith("data: ")]
                assert events[-1] == "[DONE]"
                chunks = [json.loads(event) for event in events[:-1]]
                content = "".join(choice["delta"].get("content", "") for event in chunks for choice in event["choices"])
                assert content.startswith("15\n\nVery likely wrong.") and "Revised answer: 17" in content, content
                assert content.index("15") < content.index("Revised answer"), "the answer comes before its retry"
                assert chunks[-1]["choices"][0]["finish_reason"] == "stop" and chunks[-1]["usage"]["completion_tokens"] > 0
                assert [entry.get("retry", False) for entry in asked] == [False, True]
                status, text = _post(httpd.server_port, body)
                assert json.loads(text)["choices"][0]["message"]["content"].startswith("17"), "one body carries the settled answer"
    finally:
        httpd.shutdown()


def test_a_failed_retry_leaves_the_answer_and_a_retry_that_cannot_answer_counts_none():
    """The review of 2026-12-25: a first answer marked very likely wrong was computed and counted, then its retry's
    chat turn failed and the caller got 500 or 503 for it, counted again on every try; and a retry saying the sheet
    cannot answer was the whole reply, and counted. The answer stands when its retry fails or outlasts the wait, in one
    body and in a stream, and the count is made once, on the reply that stands."""
    reason = "The sheet has no column of costs."
    cannot = {"reply": reason, "traces": [{"engine": {"status": "clarify", "clarify": {"reason": reason}, "check": {
        "state": "retried", "level": None, "answerable": False, "reason": reason}}}]}
    digest = hashlib.sha256(KEY.encode("utf-8")).hexdigest()
    body = _request({"role": "user", "content": [{"type": "text", "text": "total cost"}, _file("sales.csv", SALES)]})
    httpd = _serve()
    try:
        for outcome, told, count in ((RuntimeError("model round failed"), "15", 1), ("no end", "15", 1),
                                     (server_module.engine_client.EngineStatusError(503), "15", 1), (cannot, reason, 0)):
            for stream in (False, True):
                counted, (_asked, _synced, first_turn, sync) = [], _fake_turns("very_likely_wrong")

                async def run_chat(*args, **kw):
                    if not kw.get("retry"):
                        return await first_turn(*args, **kw)
                    if isinstance(outcome, Exception):
                        raise outcome
                    if outcome == "no end":
                        await asyncio.sleep(60)
                    return outcome

                async def question_count(**kw):
                    counted.append(kw["token"])

                with patch.dict(os.environ, {"PREREASONER_API_KEYS": f"openrouter:{digest}", "AUTH_TEST_SUB": ""}), \
                        patch.object(server_module.llm, "available", lambda: True), \
                        patch.object(server_module, "run_chat", run_chat), \
                        patch.object(server_module, "CHAT_TIMEOUT_SECONDS", 0.5 if outcome == "no end" else 30), \
                        patch.object(server_module, "API_KEEPALIVE_SECONDS", 0.2), \
                        patch.object(server_module.engine_client, "call_conversation_sync", sync), \
                        patch.object(server_module.engine_client, "call_question_count", question_count):
                    status, text = _post(httpd.server_port, {**body, "stream": stream})
                    for _ in range(100):                     # a stream's last event may go out before its count
                        if len(counted) >= count:
                            break
                        time.sleep(0.02)
                assert status == 200 and '"error"' not in text, (outcome, stream, text)
                if stream:
                    assert "15" in text and (reason in text) == (told == reason) and text.rstrip().endswith("[DONE]"), text
                else:
                    assert json.loads(text)["choices"][0]["message"]["content"].startswith(told), text
                assert len(counted) == count, (outcome, stream, counted)
    finally:
        httpd.shutdown()


def _answer_turns(first_status, traced=True):
    """A fake chat turn ending on an engine answer of ``first_status`` (or, untraced, on no engine call at all)."""
    async def run_chat(message, tables, history, **kw):
        if not traced:
            return {"reply": "Hello.", "traces": [], "conversation_id": kw.get("conversation_id")}
        engine = {"status": first_status, "check": {"state": "answered", "level": "likely_correct", "reason": "Read."}}
        return {"reply": "15", "traces": [{"engine": engine}], "conversation_id": kw.get("conversation_id")}
    return run_chat


def test_a_question_counts_once_for_its_key_when_its_turn_delivers_an_answer():
    """The Prereasoner API is billed per question, each key's first 100 free (owner, 2026-12-08), and nothing counted
    a key's questions. A turn counts its question once, through the engine (the chat service has no database), when a
    reply it delivered is an answer: the first, or the retry's when the first was not one. A turn ending on a
    clarification or on no engine call counts none, and a count the engine refuses never fails the answer sent."""
    digest = hashlib.sha256(KEY.encode("utf-8")).hexdigest()
    body = _request({"role": "user", "content": [{"type": "text", "text": "total amount"}, _file("sales.csv", SALES)]})
    counted = []

    async def count(**kw):
        counted.append(kw["token"])
        return len(counted)

    async def refuse(**kw):
        raise server_module.engine_client.EngineStatusError(500)

    httpd = _serve()
    try:
        with patch.dict(os.environ, {"PREREASONER_API_KEYS": f"openrouter:{digest}", "AUTH_TEST_SUB": ""}), \
                patch.object(server_module.llm, "available", lambda: True), \
                patch.object(server_module.engine_client, "call_question_count", count):
            _asked, _synced, run_chat, sync = _fake_turns("likely_correct")
            with patch.object(server_module, "run_chat", run_chat), \
                    patch.object(server_module.engine_client, "call_conversation_sync", sync):
                assert _post(httpd.server_port, body)[0] == 200
                assert counted == [KEY], "an answer counts its question for the key that asked"
                assert _post(httpd.server_port, {**body, "stream": True})[0] == 200
                assert counted == [KEY, KEY]
                assert _post(httpd.server_port, {"model": openai_api.MODEL_ID,
                                                 "messages": [{"role": "user", "content": "total"}]})[0] == 400
                assert len(counted) == 2, "a refused request counts none"
            asked, _synced, run_chat, sync = _fake_turns("very_likely_wrong")
            with patch.object(server_module, "run_chat", run_chat), \
                    patch.object(server_module.engine_client, "call_conversation_sync", sync):
                assert _post(httpd.server_port, body)[0] == 200
                assert [entry.get("retry", False) for entry in asked] == [False, True] and len(counted) == 3, \
                    "an answer and its retry are one question"
            for run_chat in (_answer_turns("clarify"), _answer_turns("answered", traced=False)):
                with patch.object(server_module, "run_chat", run_chat), \
                        patch.object(server_module.engine_client, "call_conversation_sync", _fake_turns("x")[3]):
                    assert _post(httpd.server_port, body)[0] == 200
            assert len(counted) == 3, "a clarification or a turn that asked the engine nothing counts none"
            with patch.object(server_module, "run_chat", _answer_turns("answered")), \
                    patch.object(server_module.engine_client, "call_conversation_sync", _fake_turns("x")[3]), \
                    patch.object(server_module.engine_client, "call_question_count", refuse):
                status, text = _post(httpd.server_port, body)
            assert status == 200 and json.loads(text)["choices"][0]["message"]["content"].startswith("15"), text
    finally:
        httpd.shutdown()


def test_each_keys_first_hundred_questions_are_free_and_the_rest_billable():
    rows = [("api:openrouter", date(2026, 12, 1), 37), ("api:acme", date(2027, 1, 1), 70),
            ("api:acme", date(2026, 12, 1), 60), ("api:acme", date(2027, 2, 1), 5)]
    assert api_usage.FREE_QUESTIONS == 100
    assert [(m.principal, f"{m.month:%Y-%m}", m.questions, m.free, m.billable) for m in api_usage.months(rows)] == [
        ("api:acme", "2026-12", 60, 60, 0), ("api:acme", "2027-01", 70, 40, 30), ("api:acme", "2027-02", 5, 0, 5),
        ("api:openrouter", "2026-12", 37, 37, 0)]


def test_the_engine_counts_an_api_keys_question_and_only_an_api_keys():
    """POST /api/usage/question adds one to the calling key's month and answers its total; a signed-in person's token
    is refused, so only API keys are counted."""
    from http.server import ThreadingHTTPServer as Server

    from engine import server as engine_server

    class Cursor:
        def __init__(self, rows):
            self.rows, self.found = rows, None

        def execute(self, statement, params=()):
            principal = params[0]
            if statement.startswith('INSERT INTO "chat"."api_usage"'):
                assert "ON CONFLICT (principal, month)" in statement
                self.rows[principal] = self.rows.get(principal, 0) + 1
            else:
                self.found = (self.rows[principal],)

        def fetchone(self):
            return self.found

    class Connection:
        def __init__(self, rows):
            self.rows, self.commits, self.closed = rows, 0, False

        def cursor(self):
            return Cursor(self.rows)

        def commit(self):
            self.commits += 1

        def close(self):
            self.closed = True

    rows = {}
    connections = []

    def connect():
        connections.append(Connection(rows))
        return connections[-1]

    def post(token):
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=30)
        connection.request("POST", "/api/usage/question", body="{}",
                           headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        response = connection.getresponse()
        return response.status, json.loads(response.read().decode("utf-8"))

    identities = {KEY: ("api:openrouter", None), "firebase-token": ("google-sub-1", "uid-1")}
    httpd = Server(("127.0.0.1", 0), engine_server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with patch.object(engine_server, "_verify_principal", lambda token: identities.get(token, (None, None))), \
                patch.object(api_usage.count_question, "__defaults__", (connect,)):
            assert post(KEY) == (200, {"questions": 1})
            assert post(KEY) == (200, {"questions": 2})
            assert post("firebase-token")[0] == 403 and post("pr_unknown")[0] == 401
    finally:
        httpd.shutdown()
    assert rows == {"api:openrouter": 2} and all(c.commits == 1 and c.closed for c in connections)
    try:
        api_usage.count_question("google-sub-1", connect)
    except ValueError:
        pass
    else:
        raise AssertionError("a person's questions are not an API key's")


TESTS = [
    test_a_csv_attached_as_a_file_is_the_turns_table_and_the_text_its_question,
    test_a_tab_separated_file_is_written_as_csv,
    test_a_file_a_client_inlines_as_text_and_a_fenced_table_are_tables_too,
    test_a_spreadsheet_an_image_or_a_url_is_refused_with_the_way_to_attach_it,
    test_the_question_is_the_last_user_message_and_the_model_is_named,
    test_a_resent_chat_is_one_conversation_and_its_history_holds_no_tables,
    test_a_routers_session_id_names_the_chat,
    test_the_reply_carries_its_mark_in_words_its_query_and_usage_counts_characters,
    test_the_model_is_listed_hidden_until_it_has_a_price,
    test_an_api_key_verifies_as_its_principal_and_names_its_chats_conversations,
    test_the_route_answers_one_body_or_a_stream_with_the_retry_after_the_answer,
    test_a_request_with_no_table_is_refused_with_how_to_attach_one,
    test_a_question_counts_once_for_its_key_when_its_turn_delivers_an_answer,
    test_a_failed_retry_leaves_the_answer_and_a_retry_that_cannot_answer_counts_none,
    test_each_keys_first_hundred_questions_are_free_and_the_rest_billable,
    test_the_engine_counts_an_api_keys_question_and_only_an_api_keys,
]


def main():
    failed = []
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"openai api: {len(TESTS) - len(failed)} passed, {len(failed)} failed")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
