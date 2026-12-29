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
import re
import ssl
import threading
import time
from contextlib import contextmanager
from datetime import date
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import quote

import httpx

from engine import api_usage, auth, conversations
from engine import server as engine_server
from orchestrator import openai_api
from orchestrator import server as server_module

SALES = "region,amount\nEast,10\nWest,20\nEast,5\n"
KEY = "pr_test-key-0123456789"


def _data_url(text: str, media: str = "text/csv") -> str:
    return f"data:{media};base64," + base64.b64encode(text.encode("utf-8")).decode("ascii")


def _file(name: str, text: str, media: str = "text/csv") -> dict:
    return {"type": "file", "file": {"filename": name, "file_data": _data_url(text, media)}}


def _changed_rows(name: str, text: str, key: str) -> dict:
    """A file part of changed rows, its key column's header percent-encoded as a browser encodes it."""
    return _file(name, text, "text/csv;key=" + quote(key, safe="!'()*"))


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
    # A chat that names its session is asked over the tables that session holds, which the engine says.
    named = openai_api.parse_request(_request({"role": "user", "content": "how many?"}, session_id="form-1"))
    assert (named.tables, named.key, named.whole) == ([], "session:form-1", False), named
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


QUERY = ('SELECT "region", SUM("amount") AS "total"\n'
         'FROM "sales" WHERE "region" IN (\'East\', \'West\')\n'
         'GROUP BY "region" ORDER BY "total" DESC, "region"')
ANSWER = "- region: West; total: 20\n- region: East; total: 15\n\nVery likely correct.\n\n```sql\n" + QUERY + "\n```"


def test_an_answer_a_chat_resends_is_history_and_its_query_is_never_a_table():
    """Each answer carries its query in a fenced block. One whose lines hold as many commas each was read as a table
    named "table" when the chat was resent (review, 2026-12-26): beside the chat's own files it was one more, and in a
    session that holds its tables it was the whole set, so the session's own were gone."""
    assert openai_api._delimited(QUERY, None) is not None, "the query reads as rows: the case this is about"
    asked, follow_up = {"role": "user", "content": "total by region"}, {"role": "user", "content": "and North?"}
    for answer in (ANSWER, [{"type": "text", "text": ANSWER}]):
        named = openai_api.parse_request(_request(asked, {"role": "assistant", "content": answer}, follow_up, session_id="form-1"))
        assert named.tables == [] and named.message == "and North?", named
        assert named.history == [asked, {"role": "assistant", "content": ANSWER}], "the answer is history as it stands"
        whole = openai_api.parse_request(_request(
            {"role": "user", "content": [{"type": "text", "text": "total by region"}, _file("sales.csv", SALES)]},
            {"role": "assistant", "content": answer}, follow_up))
        assert whole.tables == [{"name": "sales", "data": SALES}] and whole.whole, whole.tables
    # The user's own fenced rows are a table still, whatever was answered before them.
    pasted = openai_api.parse_request(_request(asked, {"role": "assistant", "content": ANSWER},
                                               {"role": "user", "content": "```csv\n" + SALES + "```\nand here?"}, session_id="form-1"))
    assert pasted.tables == [{"name": "table", "data": SALES}] and pasted.message == "and here?", pasted
    # An answer whose query is no table to the reader was history before, and is.
    one_line = "15\n\n```sql\nSELECT SUM(\"amount\") FROM \"sales\"\n```"
    plain = openai_api.parse_request(_request(asked, {"role": "assistant", "content": one_line}, follow_up, session_id="form-1"))
    assert plain.tables == [] and plain.history[1]["content"] == one_line, plain


def test_a_file_of_changed_rows_names_its_key_column_and_stays_a_file_of_its_table():
    """``data:text/csv;key=<column>;base64,...`` was read as a whole table, its key passed over (2026-12-26): the rows
    that changed replaced every row the chat held. The key is the column's header, percent-decoded; the files of one
    table are kept in their order from its last whole file on."""
    header, key = "Response ID,Größe; cm,a=b\n", "Größe; cm"
    ask = {"type": "text", "text": "how many"}

    def files(*parts):
        call = openai_api.parse_request(_request({"role": "user", "content": [ask, *parts]}, session_id="form-1"))
        assert call.message == "how many"
        return call

    changed = files(_changed_rows("responses.csv", header + "r1,180,x\n", key))
    assert changed.tables == [{"name": "responses", "data": header + "r1,180,x\n", "key": key}] and not changed.whole
    assert files(_changed_rows("responses.csv", header + "r1,180,x\n", "a=b")).tables[0]["key"] == "a=b"
    named_base64 = files(_changed_rows("responses.csv", "base64,b\n1,2\n", "base64"))
    assert named_base64.tables == [{"name": "responses", "data": "base64,b\n1,2\n", "key": "base64"}], named_base64.tables
    whole, first, second = _file("responses.csv", header + "r1,170,x\n"), \
        _changed_rows("responses.csv", header + "r1,171,x\n", "Response ID"), \
        _changed_rows("responses.csv", header + "r1,172,x\n", "Response ID")
    other = _file("items.csv", SALES)

    def order(*parts):
        return [(file["name"], file["data"].splitlines()[1], file.get("key")) for file in files(*parts).tables]

    assert order(whole, first, other, second) == [
        ("responses", "r1,170,x", None), ("responses", "r1,171,x", "Response ID"), ("responses", "r1,172,x", "Response ID"),
        ("items", "East,10", None)]
    assert order(first, whole, second) == [("responses", "r1,170,x", None), ("responses", "r1,172,x", "Response ID")], \
        "a whole file is its table from then on"
    assert files(whole, other).whole and files(whole, other).tables == [
        {"name": "responses", "data": header + "r1,170,x\n"}, {"name": "items", "data": SALES}]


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
    # A decided answer runs in steps, and its `sql` is only the last: the reply's query is the whole program, as the
    # engine states it, so the filter the sum read is in it (the live East total, 2026-12-01, showed only
    # `decimal_sum(...) FROM "query_filtered"`; tests/test_connected.py holds the engine's own to every step it reads).
    total = 'SELECT decimal_sum("_t0__c4_n") AS "value" FROM "query_filtered"'
    whole = f'WITH "query_filtered" AS (\n  SELECT * FROM "main"."_t0" WHERE ("_t0__c2_f" = \'east\')\n)\n{total}'
    decided = {**result, "sql": total, "deterministic": {"sql": {"query": whole}}}
    assert openai_api.marked("195.75", decided).endswith(f"```sql\n{whole}\n```"), "the whole query, not its last step"
    assert openai_api.whole_query({"sql": total}) == total and openai_api.whole_query({}) == ""
    assert openai_api.usage(40, "15") == {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}
    held = [{"name": "sales", "rows": 3}]
    body = openai_api.completion("chatcmpl-1", "15", openai_api.usage(40, "15"), held, created=1)
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "15"} and body["object"] == "chat.completion"
    assert body["tables"] == held
    event = openai_api.chunk("chatcmpl-1", 1, {}, "stop", {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, held)
    assert event.startswith(b"data: ") and json.loads(event[6:])["usage"]["total_tokens"] == 2
    assert json.loads(event[6:])["tables"] == held
    assert "tables" not in json.loads(openai_api.chunk("chatcmpl-1", 1, {"content": "15"})[6:]), "the last chunk alone says them"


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
                "changed": len(synced) == 1, "source_hash": "a" * 64, "dataset_version": 1,
                "tables": [{"name": "sales", "rows": 3}]}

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
                assert reply["usage"]["prompt_tokens"] > 0 and reply["tables"] == [{"name": "sales", "rows": 3}]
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
                assert [chunk.get("tables") for chunk in chunks] == [None] * (len(chunks) - 1) + [[{"name": "sales", "rows": 3}]]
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


ANSWERED = {"status": "answered", "check": {"state": "answered", "level": "likely_correct", "reason": "Read."}}
UNAVAILABLE = ({"status": "error", "error": "request rate limit exceeded", "http_status": 429, "retry_after": 37},
               {"status": "error", "error": "Engine is busy; retry shortly", "http_status": 503},
               {"status": "error", "error": "internal server error", "http_status": 500},
               {"status": "error", "error": "engine returned non-JSON (HTTP 502): <html>", "http_status": 502},
               {"status": "error", "error": "could not reach the Prereasoner engine at http://engine: reset", "unreachable": True})


def test_an_engine_that_is_busy_or_failed_ends_the_request_in_an_error_and_never_in_words():
    """The engine takes 30 calls a minute from a key: its 429 reached the caller as a 200 reading "Prereasoner is busy
    right now. Please send your question again shortly.", 8 of 56 questions asked four at once (review, 2026-12-26),
    and a caller cannot tell that from an answer. It ends in 503 ``busy`` with the wait the engine names, uncounted; a
    stream already begun carries it as its error event. That the sheets cannot answer a question is an answer."""
    from engine.answer_presentation import UNREAD_REPLY, terminal_reply
    body = _request({"role": "user", "content": [{"type": "text", "text": "total amount"}, _file("sales.csv", SALES)]})
    erred = {"status": "error", "error": "OperationalError: no such column", "check": {
        "state": "erred", "level": "very_likely_wrong", "reason": "None of the readings is likely."}}
    with _asked_over(body) as ask:
        for result in UNAVAILABLE:
            for stream in (False, True):
                status, headers, text, counted = ask([result], stream)
                error = json.loads(text.split("data: ")[-2] if stream else text)["error"]
                assert error["code"] == "busy" and error["message"] == terminal_reply(result), (result, stream, text)
                assert counted == 0 and '"content": "Prereasoner' not in text, (result, stream, counted, text)
                assert status == (200 if stream else 503) and text.rstrip().endswith("[DONE]") == stream, (status, text)
                assert stream or headers["Retry-After"] == str(result.get("retry_after", 5)), (result, dict(headers))
        for stream in (False, True):
            # No reading of the sheets answers it: an answer, as before.
            unread = {"status": "error", "error": "planner: no valid AST candidate"}
            status, _headers, text, counted = ask([unread], stream)
            assert status == 200 and UNREAD_REPLY[:40] in text and '"error"' not in text and counted == 0, text
            # The answer stands when a look at the sheets beside its question was refused.
            status, _headers, text, _counted = ask([(ANSWERED, UNAVAILABLE[0])], stream)
            assert status == 200 and "15" in text and '"error"' not in text, text
            # A first answer that failed and is owed the retry: the retry's answer is the reply, alone.
            status, _headers, text, counted = ask([erred, ANSWERED], stream)
            assert status == 200 and "right now" not in text and "Revised answer" not in text and "15" in text, text
            assert counted == 1, counted
            # The retry fails as well: nothing was answered.
            status, _headers, text, counted = ask([erred, erred], stream)
            assert (status == 200) == stream and '"code": "busy"' in text and counted == 0, (status, text)


def test_half_of_a_character_in_any_text_is_refused_in_words_and_nothing_is_asked():
    """A question that ended in half of an emoji (JavaScript's slice, LEFT in a sheet) answered 500 "something went wrong;
    try again in a moment" every time, as did an earlier message, a file's name, a session and a user that held one
    (2026-12-26): the model and the engine are sent UTF-8, which has no form for it. A whole emoji is asked as it is."""
    body = _request({"role": "user", "content": [{"type": "text", "text": "total 😀"}, _file("sales 😀.csv", SALES)]},
                    {"role": "assistant", "content": "35 😀"}, {"role": "user", "content": "and East 😀?"},
                    session_id="form 😀", user="ann 😀")
    whole = json.dumps(body)
    ends = [match.end() for match in re.finditer(r"\\ud83d\\ude00", whole)]
    assert len(ends) == 6, whole
    with _asked_over(body) as ask:
        status, _headers, text, counted = ask([ANSWERED], False)
        assert (status, counted) == (200, 1), text
        for end in ends:
            body.update(json.loads(whole[:end - len(r"\ude00")] + whole[end:]))
            for stream in (False, True):
                status, _headers, text, counted = ask([ANSWERED], stream)
                assert status == 400 and "half of a character" in json.loads(text)["error"]["message"], (body, status, text)
                assert counted == 0, body


def test_a_sync_the_engine_is_too_busy_for_is_refused_as_busy_before_a_stream_begins():
    """A session's question names its tables only once they are stored: the refusal has its status, stream or not."""
    async def refuse(files, **kw):
        raise server_module.engine_client.EngineStatusError(429)

    with _asked_over(_request({"role": "user", "content": "total amount"}, session_id="form-1"), sync=refuse) as ask:
        for stream in (False, True):
            status, headers, text, counted = ask([ANSWERED], stream)
            assert (status, json.loads(text)["error"]["code"], headers["Retry-After"], counted) == (503, "busy", "5", 0), text


@contextmanager
def _asked_over(body, sync=None):
    """A function that posts ``body`` while the engine answers its question with ``results`` in turn (the first, then
    the retry's): (status, headers, body text, the questions counted). ``sync`` stands in for the upload."""
    from engine.answer_presentation import terminal_reply
    digest = hashlib.sha256(KEY.encode("utf-8")).hexdigest()
    httpd = _serve()

    def ask(results, stream):
        counted, left = [], list(results)

        async def run_chat(message, tables, history, **kw):
            json.dumps([message, history], ensure_ascii=False).encode("utf-8")      # as the model's client sends them
            result = left.pop(0)
            calls = result if isinstance(result, tuple) else (result,)      # the first call's result is the reply
            return {"reply": "15" if calls[0] is ANSWERED else terminal_reply(calls[0]),
                    "traces": [{"engine": call} for call in calls], "conversation_id": kw.get("conversation_id")}

        async def count(**kw):
            counted.append(1)
            return 1

        with patch.object(server_module, "run_chat", run_chat), \
                patch.object(server_module.engine_client, "call_question_count", count):
            connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=30)
            connection.request("POST", "/v1/chat/completions", body=json.dumps({**body, "stream": stream}),
                               headers={"Content-Type": "application/json", "Authorization": f"Bearer {KEY}"})
            response = connection.getresponse()
            text = response.read().decode("utf-8")
            for _ in range(20):                              # a stream's last event may go out before its count
                if counted:
                    break
                time.sleep(0.01)
        return response.status, response.headers, text, len(counted)

    try:
        with patch.dict(os.environ, {"PREREASONER_API_KEYS": f"openrouter:{digest}", "AUTH_TEST_SUB": ""}), \
                patch.object(server_module.llm, "available", lambda: True), \
                patch.object(server_module, "API_GATE", server_module.RequestGate(requests=100, window_seconds=60, in_flight=6)), \
                patch.object(server_module.engine_client, "call_conversation_sync", sync or _fake_turns("x")[3]):
            yield ask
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


@contextmanager
def _session(run_chat, store, counted=None):
    """The chat service over the engine's own sync route and its store (tests/test_conversations.py _Store), each behind
    HTTP, as a caller with an API key meets them: a function that posts one request of session form-1 and returns
    (status, body), a stream's body its last chunk with every chunk's content joined. ``text`` None sends no text part.
    ``counted`` takes a 1 for each question counted for the key."""
    digest = hashlib.sha256(KEY.encode("utf-8")).hexdigest()
    engine = ThreadingHTTPServer(("127.0.0.1", 0), engine_server.H)
    threading.Thread(target=engine.serve_forever, daemon=True).start()
    chat = _serve()
    certificates = ssl.create_default_context()              # read once: each call to the engine reading them took 0.4 s

    async def count(**kw):
        (counted if counted is not None else []).append(1)
        return 1

    def ask(*files, stream=False, text="how many responses", earlier=()):
        said = [] if text is None else [{"type": "text", "text": text}]
        body = _request(*earlier, {"role": "user", "content": [*said, *files]}, session_id="form-1",
                        **({"stream": True} if stream else {}))
        status, answer = _post(chat.server_port, body)
        if not stream or status != 200:
            return status, json.loads(answer)
        events = [line[6:] for line in answer.split("\n\n") if line.startswith("data: ")]
        assert events[-1] == "[DONE]"
        chunks = [json.loads(event) for event in events[:-1]]
        content = "".join(choice["delta"].get("content", "") for chunk in chunks for choice in chunk.get("choices", ()))
        return status, {**chunks[-1], "content": content}

    try:
        with patch.dict(os.environ, {"PREREASONER_API_KEYS": f"openrouter:{digest}", "AUTH_TEST_SUB": ""}), \
                patch.object(server_module.llm, "available", lambda: True), \
                patch.object(server_module.engine_client, "call_question_count", count), \
                patch.object(server_module.config, "ENGINE_BASE_URL", f"http://127.0.0.1:{engine.server_port}"), \
                patch.object(server_module.engine_client, "engine_transport",
                             lambda: httpx.AsyncHTTPTransport(verify=certificates)), \
                patch.object(engine_server, "MODEL", None), \
                patch.object(server_module, "API_GATE", server_module.RequestGate(requests=100, window_seconds=60, in_flight=6)), \
                patch.object(server_module, "run_chat", run_chat), \
                patch("engine.pg._pg", store.connect), patch.object(conversations, "_pg", store.connect):
            yield ask
    finally:
        chat.shutdown()
        engine.shutdown()


def test_a_session_sends_its_tables_whole_once_and_then_the_rows_that_changed():
    """One form is one session (2026-12-26): its responses are sent whole once, then each question carries
    the rows that changed since, or none. The request goes through the chat service and the engine's own route to the
    store: each reply says how many rows each table holds, and a request the session cannot take is refused by its
    status and code, in a stream as in one body, with nothing stored."""
    from tests.test_conversations import _Store

    header = "Response ID,Name,Score\n"
    whole = _file("responses.csv", header + "r1,Asha,10\nr2,Ben,20\n")
    items = _file("section_12.csv", "Response ID,Item\nr1,Pen\nr1,Pad\n")

    def changed(rows, name="responses.csv", columns=header, key="Response ID"):
        return _changed_rows(name, columns + rows, key)

    asked, _synced, run_chat, _sync = _fake_turns("likely_correct")
    store = _Store()
    with _session(run_chat, store) as ask:
        for stream in (False, True):
            status, body = ask(changed("r3,Chen,30\n"), stream=stream)
            assert (status, body["error"]["code"]) == (409, "table_not_held"), body
            status, body = ask(stream=stream)
            assert (status, body["error"]["code"]) == (400, "table_required"), body
            assert set(body["error"]) == {"message", "type", "code"} and body["error"]["type"] == "invalid_request_error"
        assert store.tables is None and not asked, "nothing is stored or asked for a request the session cannot take"

        status, body = ask(whole, items)
        assert status == 200 and body["choices"][0]["message"]["content"].startswith("15"), body
        assert body["tables"] == [{"name": "responses", "rows": 2}, {"name": "section_12", "rows": 2}], body["tables"]

        for stream in (False, True):
            status, body = ask(changed("r3,Chen,30\nr1,Asha,11\n"), stream=stream)
            assert status == 200 and body["tables"] == [{"name": "responses", "rows": 3}, {"name": "section_12", "rows": 2}], body
            assert store.tables[0]["data"] == header + "r1,Asha,11\nr2,Ben,20\nr3,Chen,30\n", "the same file twice is once"
        assert store.version == 2 and body["content"].startswith("15")
        assert asked[-1]["source_hash"] == conversations.source_snapshot_hash(store.tables) and asked[-1]["tables"] == []

        for stream in (False, True):
            status, body = ask(stream=stream)                # no file: the tables the session holds
            assert status == 200 and [table["rows"] for table in body["tables"]] == [3, 2], body
            status, body = ask(stream=stream, earlier=[{"role": "user", "content": "total by region"},
                                                       {"role": "assistant", "content": ANSWER}])
            assert status == 200 and [table["rows"] for table in body["tables"]] == [3, 2] and store.version == 2, \
                "an answer the chat resends takes no table's place"
            assert asked[-1]["history"][-1]["content"] == ANSWER, asked[-1]["history"]
        # A deleted response goes from every table; one it leaves with no row is held no more, and is sent whole again.
        status, body = ask(changed("r2,,\n"), changed("r1,\n", "section_12.csv", "Response ID,Item\n"))
        assert status == 200 and body["tables"] == [{"name": "responses", "rows": 2}], body["tables"]
        status, body = ask(changed("r2,,\n"), changed("r3,Cap\n", "section_12.csv", "Response ID,Item\n"))
        assert (status, body["error"]["code"]) == (409, "table_not_held"), body
        status, body = ask(changed("r4,Dina,40\n"), _file("section_12.csv", "Response ID,Item\nr3,Cap\n"))
        assert status == 200 and body["tables"] == [{"name": "responses", "rows": 3}, {"name": "section_12", "rows": 1}], \
            "a whole file beside changed rows is its own table alone"

        held, questions = json.dumps(store.tables), len(asked)
        for stream in (False, True):
            for files, expected in (
                    ([changed("r1,Asha,12\n"), changed("r1,Pen\n", "section_99.csv", "Response ID,Item\n")], (409, "table_not_held")),
                    ([changed("r1,Asha,12,7\n", columns="Response ID,Name,Score,Age\n")], (409, "columns_differ")),
                    ([changed("r1,Asha,12\n", key="Reference")], (400, "key_missing"))):
                status, body = ask(*files, stream=stream)
                assert (status, body["error"]["code"]) == expected, (expected, status, body)
        # An upload's limits hold for the tables the rows make, not for the rows sent.
        with patch("engine.request_validation.MAX_UPLOAD_CELLS", 6):
            status, body = ask(changed("r5,Eli,50\n"))
            assert status == 413 and "cells" in body["error"]["message"], body
        with patch("engine.request_validation.MAX_TABLE_TOTAL_CHARS", len(header) + 40):
            status, body = ask(changed("r5,Eli,50\n"))
            assert status == 413 and "too large" in body["error"]["message"], body
        many = [_file(f"t{at}.csv", "a,b\n1,2\n") for at in range(7)]
        status, body = ask(*many, changed("r5,Eli,50\n"))
        assert status == 413 and "at most 8" in body["error"]["message"], body
        assert json.dumps(store.tables) == held and len(asked) == questions, "nothing refused changed a table or was asked"

        # Whole files alone name every table of the session, as they do without one.
        status, body = ask(whole)
        assert status == 200 and body["tables"] == [{"name": "responses", "rows": 2}], body

        # The last response deleted: its row goes from the store, and there is nothing to ask until a table is sent.
        for stream in (False, True):
            assert ask(whole)[0] == 200
            questions = len(asked)
            status, body = ask(changed("r1,,\nr2,,\n"), stream=stream)
            assert (status, body["error"]["code"]) == (400, "table_required") and store.tables == [], body
            status, body = ask(stream=stream)
            assert (status, body["error"]["code"]) == (400, "table_required") and len(asked) == questions, body


def test_files_sent_with_no_question_are_stored_ahead_of_it_and_nothing_is_asked():
    """A caller sends a form's tables as its chat opens, so they are stored and their preparation begins while the
    person types (owner, 2026-12-26: "it will be synced by the time, he types the query and send so that its fast").
    A last message with files and no text is that sync: the files apply as a question's do, the reply is empty but for
    the tables held, and the question that follows carries none. Nothing is asked, counted for the key, kept as a turn
    or an analysis, or taken for the chat's title."""
    from tests.test_conversations import _Store

    header = "Response ID,Name,Score\n"
    whole = _file("responses.csv", header + "r1,Asha,10\nr2,Ben,20\n")

    def changed(rows, name="responses.csv", columns=header, key="Response ID"):
        return _changed_rows(name, columns + rows, key)

    asked, _synced, run_chat, _sync = _fake_turns("likely_correct")
    store, counted = _Store(), []
    with _session(run_chat, store, counted) as ask:
        for text in (None, "", " \n"):
            status, body = ask(whole, text=text)
            assert status == 200 and body["choices"] == [
                {"index": 0, "message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}], body
            assert body["tables"] == [{"name": "responses", "rows": 2}] and body["usage"]["completion_tokens"] == 0
        status, body = ask(changed("r3,Chen,30\n"), text=None)
        assert status == 200 and body["tables"] == [{"name": "responses", "rows": 3}], body
        status, body = ask(changed("r2,,\n"), text=None, stream=True)
        assert status == 200 and body["content"] == "" and body["tables"] == [{"name": "responses", "rows": 2}], body
        assert store.tables[0]["data"] == header + "r1,Asha,10\nr3,Chen,30\n"

        # Its files are refused as a question's are, by status in a stream too: nothing else is in its reply.
        held = json.dumps(store.tables)
        many = [_file(f"t{at}.csv", "a,b\n1,2\n") for at in range(9)]
        for stream in (False, True):
            for files, expected in (([changed("r1,Pen\n", "items.csv", "Response ID,Item\n")], (409, "table_not_held")),
                                    ([changed("r1,Asha\n", columns="Response ID,Name\n")], (409, "columns_differ")),
                                    ([changed("r1,Asha,12\n", key="Reference")], (400, "key_missing")),
                                    (many, (413, "413"))):
                status, body = ask(*files, text=None, stream=stream)
                assert (status, body["error"]["code"]) == expected, (expected, status, body)
            # With no file there is nothing to store: a request that says nothing is refused as it was.
            for text in (None, "", " "):
                status, body = ask(text=text, stream=stream)
                assert status == 400 and "question" in body["error"]["message"], body
        assert json.dumps(store.tables) == held

        assert not asked and not counted, "a sync asks nothing and is not counted"
        assert store.rows("SELECT initial_prompt FROM conversation") == [("",)], "nor does it name the chat"
        for kept in ("analysis", "analysis_revision", "conversation_turn"):
            assert store.rows(f"SELECT count(*) FROM {kept}") == [(0,)], kept

        status, body = ask()
        assert status == 200 and body["choices"][0]["message"]["content"].startswith("15"), body
        assert asked[-1]["source_hash"] == conversations.source_snapshot_hash(store.tables) and counted == [1]
        status, body = ask(changed("r1,,\nr3,,\n"), text=None)
        assert status == 200 and body["tables"] == [] and store.tables == [], "a sync may remove the last response too"

    # A chat resent whole keeps the sync out of its history: it said nothing, and neither did its reply.
    call = openai_api.parse_request(_request(
        {"role": "user", "content": [whole]}, {"role": "assistant", "content": ""}, {"role": "user", "content": "total"}))
    assert (call.message, call.history, len(call.tables)) == ("total", [], 1), call
    # A pasted table is the message's text, and a table alone asks nothing: attach it to sync it.
    _refused(_request({"role": "user", "content": "```\n" + SALES + "```"}), 400)


def test_a_session_asks_again_when_another_request_changed_its_tables_meanwhile():
    """The admins of one form share its session: rows one request stores while another's question is being asked end that
    question at 409, by the snapshot it named or while its workbook was reserved. It is asked again on the tables the
    session then holds, which hold its own rows too; a question that carried all its tables is asked over no others."""
    from tests.test_conversations import _Store

    header = "Response ID,Name\n"
    whole = _file("responses.csv", header + "r1,Asha\n")
    ours = _changed_rows("responses.csv", header + "r2,Ben\n", "Response ID")
    store, asked, moves = _Store(), [], []

    async def run_chat(message, tables, history, *, source_hash, conversation_id, **kw):
        asked.append(source_hash)
        if moves:
            refusal = moves.pop(0)
            conversations.sync_conversation_source(
                "api:openrouter", "", [{"name": "responses", "data": store.tables[0]["data"] + f"r{len(asked) + 2},{refusal}\n"}],
                key="session:form-1")
            if refusal == "snapshot":
                raise server_module.engine_client.StoredSourceError(
                    409, "the conversation's sheets changed", conversations.source_snapshot_hash(store.tables))
            return {"reply": "sorry", "traces": [{"engine": {"status": "error", "error": "source tables changed", "http_status": 409}}]}
        return {"reply": "15", "traces": [{"engine": {"status": "answered", "check": {"level": "likely_correct", "reason": "Read."}}}],
                "conversation_id": conversation_id}

    with _session(run_chat, store) as ask:
        assert ask(whole)[0] == 200 and len(asked) == 1
        for files, stream in (([ours], False), ([], True)):
            moves[:], asked[:] = ["snapshot", "reservation"], []
            status, body = ask(*files, stream=stream)
            content = body["content"] if stream else body["choices"][0]["message"]["content"]
            assert status == 200 and content.startswith("15"), body
            assert len(asked) == len(set(asked)) == 3 and asked[-1] == conversations.source_snapshot_hash(store.tables)
            assert "r2,Ben" in store.tables[0]["data"], "the request's own rows are in every snapshot it is asked over"
        # The tables change under every try: the caller is told by the status, however the engine said it, and asks again.
        for refusal in ("snapshot", "reservation"):
            moves[:], asked[:] = [refusal] * 5, []
            status, body = ask(ours)
            assert status == 409 and len(asked) == server_module.API_ASKS and body["error"]["code"] == "409", body
            moves[:], asked[:] = [refusal] * 5, []
            status, body = ask(ours, stream=True)
            assert status == 200 and body["error"]["code"] == "409" and body["content"] == "", body
            moves[:], asked[:] = [refusal], []
            status, body = ask(whole)
            assert status == 409 and len(asked) == 1, body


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
        with patch.object(engine_server, "_verify_principal", lambda token, conversation=None: identities.get(token, (None, None))), \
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
    test_an_answer_a_chat_resends_is_history_and_its_query_is_never_a_table,
    test_a_file_of_changed_rows_names_its_key_column_and_stays_a_file_of_its_table,
    test_a_routers_session_id_names_the_chat,
    test_a_session_sends_its_tables_whole_once_and_then_the_rows_that_changed,
    test_files_sent_with_no_question_are_stored_ahead_of_it_and_nothing_is_asked,
    test_a_session_asks_again_when_another_request_changed_its_tables_meanwhile,
    test_the_reply_carries_its_mark_in_words_its_query_and_usage_counts_characters,
    test_the_model_is_listed_hidden_until_it_has_a_price,
    test_an_api_key_verifies_as_its_principal_and_names_its_chats_conversations,
    test_the_route_answers_one_body_or_a_stream_with_the_retry_after_the_answer,
    test_a_request_with_no_table_is_refused_with_how_to_attach_one,
    test_a_question_counts_once_for_its_key_when_its_turn_delivers_an_answer,
    test_a_failed_retry_leaves_the_answer_and_a_retry_that_cannot_answer_counts_none,
    test_an_engine_that_is_busy_or_failed_ends_the_request_in_an_error_and_never_in_words,
    test_half_of_a_character_in_any_text_is_refused_in_words_and_nothing_is_asked,
    test_a_sync_the_engine_is_too_busy_for_is_refused_as_busy_before_a_stream_begins,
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
