"""Hermetic security and resource-bound tests."""
from __future__ import annotations

import json
from io import BytesIO
from unittest.mock import patch

from engine import config
from engine.request_budget import BudgetPolicy, PostgresRequestBudget
from engine.request_limits import (
    MAX_JSON_DEPTH,
    JSONBodyError,
    RequestGate,
    SlidingWindowLimiter,
    allowed_origin,
    parse_content_length,
    read_json_object,
)
from engine.request_validation import (
    MAX_QUESTION_CHARS,
    MAX_TABLE_IDENTIFIER_BYTES,
    MAX_TABLE_TOTAL_CHARS,
    MAX_UPLOAD_CELLS,
    RequestValidationError,
    canonical_table_name,
    canonical_table_names,
    upload_shape_error,
    validate_tables,
    validate_chat_request,
    validate_reason_request,
    validate_turn_record,
)


def test_sliding_window_limiter_is_bounded_and_expires():
    limiter = SlidingWindowLimiter(limit=2, window_seconds=10)
    assert limiter.allow("u", now=100) == (True, 0)
    assert limiter.allow("u", now=101) == (True, 0)
    allowed, retry = limiter.allow("u", now=102)
    assert not allowed and retry > 0
    assert limiter.allow("u", now=111) == (True, 0)
    bounded = SlidingWindowLimiter(limit=1, window_seconds=10, max_keys=1)
    assert bounded.allow("first", now=100)[0]
    assert bounded.allow("second", now=100)[0]


def test_server_500_logs_where_it_failed_without_user_data():
    """Regression for a 2026-09-07 production diagnosis dead-end: `world request failed: TypeError`
    named no location, so the failing line could not be found without reproducing against
    production. The handler now records code positions (file:line:function) and MUST NOT record the
    exception message, which can quote a cell value or the user's question."""
    import pathlib
    source = pathlib.Path("engine/server.py").read_text(encoding="utf-8")
    handler = source[source.index("world request failed"):]
    handler = handler[:handler.index("self._send(500")]
    assert "traceback.extract_tb" in source, "the 500 path must capture the traceback frames"
    assert "f.lineno" in source and "f.name" in source, "log file:line:function, not just the class"
    assert "{e}" not in handler and "str(e)" not in handler, (
        "the exception MESSAGE may quote user data — log positions only")


def test_an_answer_leaves_nothing_to_settle():
    """Owner, 2026-11-27: the answer comes with its mark, from the engine alone. No route settles a mark after the
    answer (POST /api/check answered the second judge's mark from 2026-11-27's first release until its second), and a
    retry is the question with ``retry`` and nothing else: a request names no token."""
    from engine import server
    from engine.request_validation import validate_reason_request

    assert not hasattr(server, "CHECK_ROUTE") and "/api/check" not in server.WORLD_ROUTES
    request = validate_reason_request({"question": "total amount", "tables": [{"name": "orders", "data": "a\n1\n"}], "retry": True})
    assert request["retry"] is True and "pending" not in request


def test_chat_authenticates_without_a_database_and_signs_with_the_firebase_uid():
    """Release review of c8533ca (2026-09-24): the storage principal moved into Postgres
    (chat.auth_principal), and the chat server resolved it on every turn. The chat image ships no
    database driver and the chat service has no database, so every chat turn would have answered
    "sign in required". The chat now only verifies the token, the engine alone resolves the storage
    principal, and dataset attestations are keyed by the verified Firebase UID both sides know."""
    import json
    import pathlib
    import re
    import sys
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import auth
    from orchestrator import server

    class Firebase:
        @staticmethod
        def verify_id_token(token):
            assert token == "id-token"
            return {"uid": "fb-uid-1", "firebase": {"identities": {"google.com": ["google-sub-1"]}}}

    def storage_principal(*_args):
        raise AssertionError("the chat service must not resolve the storage principal")

    seen = {}

    async def run_chat(message, tables, history, **kwargs):
        seen.update(kwargs)
        return {"reply": "ok", "traces": [], "history": [], "conversation_id": None}

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    body = json.dumps({"message": "total amount",
                       "tables": [{"name": "orders", "data": "id,amount\n1,2\n"}]}).encode()
    try:
        with patch.object(auth, "_FB_AUTH", Firebase), \
                patch.object(auth, "auth_test_sub", lambda: None), \
                patch.object(auth, "_storage_principal", storage_principal), \
                patch.dict(sys.modules, {"engine.pg": None}), \
                patch.object(server.llm, "available", lambda: True), \
                patch.object(server, "run_chat", run_chat):
            request = urllib.request.Request(
                f"http://127.0.0.1:{httpd.server_address[1]}/chat", data=body, method="POST",
                headers={"Authorization": "Bearer id-token", "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=30) as response:
                assert response.status == 200
            assert seen["principal"] == "fb-uid-1", seen
            # The turn runs on the configured Gemini model in the operator's project; there is no key.
            assert (seen["model"], seen["project"], seen["location"]) == (
                config.GEMINI_MODEL, config.GOOGLE_CLOUD_PROJECT, config.GEMINI_LOCATION), seen
            assert "api_key" not in seen
            # The engine maps the same identity to its storage principal.
            with patch.object(auth, "_storage_principal", lambda uid, google: f"owner:{google}"):
                assert auth._verify_principal("id-token") == ("owner:google-sub-1", "fb-uid-1")
            # Switched off, or switched on without a project to call, chat refuses before any turn runs.
            seen.clear()
            with patch.object(server.llm, "available", lambda: False):
                try:
                    urllib.request.urlopen(request, timeout=30)
                    raise AssertionError("a chat turn ran while Gemini was unavailable")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 503, exc.code
            assert not seen
    finally:
        httpd.shutdown()
    source = pathlib.Path("engine/server.py").read_text(encoding="utf-8")
    assert re.search(r"dataset_attestation\.verify\(\s*uid\b", source), \
        "the engine must verify a dataset attestation against the key the chat signs with"


def _refused(validate, request):
    try:
        validate(request)
    except RequestValidationError as exc:
        return exc
    raise AssertionError(f"accepted {request}")


def test_a_turn_names_its_conversation_and_its_key_and_keeps_only_its_bounded_fields():
    """POST /api/conversation/turn (engine/conversations.py TurnStore): a settled turn is {id, key, question, status,
    reply, analysis, check}; its retry's outcome {id, key, retry}. The key is the one its client made for the question
    (turnKey on /chat); an analysis keeps only its descriptor's fields, a retry's calls only their ids and words."""
    cid, key = "c_" + "3" * 32, "k" * 32
    analysis = {"analysis_id": "a_" + "4" * 32, "slug": "tier_totals", "revision": 2, "action": "create",
                "stale": False, "dataset_version": 1, "views": ["dropped"]}
    turn = {"id": cid, "key": key, "question": " total by tier ", "status": "answered", "reply": "Gold: 940.75 USD",
            "analysis": analysis, "check": {"state": "decided", "level": "likely_correct"},
            "calls": [{"jobId": "j0", "question": "total by tier", "read_as": "x" * (MAX_QUESTION_CHARS + 5), "sql": "dropped"}]}
    conversation, kept_key, kept, retry = validate_turn_record(turn)
    assert (conversation, kept_key, retry) == (cid, key, None)
    assert kept == {"question": "total by tier", "status": "answered", "reply": "Gold: 940.75 USD",
                    "analysis": {k: v for k, v in analysis.items() if k != "views"},
                    "check": {"state": "decided", "level": "likely_correct"}, "dataset_version": None,
                    # a line longer than a question is cut to one: the answer is kept all the same
                    "calls": [{"jobId": "j0", "question": "total by tier", "read_as": "x" * (MAX_QUESTION_CHARS - 1) + "…"}]}, kept
    assert validate_turn_record({**turn, "calls": None})[2]["calls"] == [], "a chat service from before the calls were kept"
    _, _, none, retried = validate_turn_record({"id": cid, "key": key, "retry": {
        "reply": "Gold: 941 USD", "check": None, "analysis": None,
        "calls": [{"jobId": "j1", "question": "total", "read_as": "total by tier", "sql": "dropped"}]}})
    assert none is None and retried == {"reply": "Gold: 941 USD", "check": None, "analysis": None,
                                        "calls": [{"jobId": "j1", "question": "total", "read_as": "total by tier"}]}
    for bad in ({**turn, "id": "c_short"}, {**turn, "key": "short"}, {**turn, "key": "k" * 65},
                {**turn, "key": "bad key " * 2}, {**turn, "status": "done"}, {**turn, "question": " "},
                {**turn, "reply": 3}, {**turn, "analysis": {"slug": "x"}}, {**turn, "analysis": {**analysis, "revision": 0}},
                {**turn, "check": ["level"]}, {"id": cid, "key": key, "retry": "yes"},
                {"id": cid, "key": key, "retry": {"calls": [{}] * 21}}, {**turn, "calls": [{}] * 21}, {**turn, "calls": ["j0"]},
                {**turn, "calls": [{"read_as": 3}]}, {"key": key, "status": "chat", "question": "x"},
                {**turn, "question": "a\x00b"}, {**turn, "reply": "a\ud83d"}, {"id": cid, "key": key, "retry": {"reply": "a\x00b"}}):
        _refused(validate_turn_record, bad)
    assert _refused(validate_turn_record, {**turn, "reply": "x" * 100_001}).status_code == 413
    assert _refused(validate_turn_record, {**turn, "check": {"reason": "x" * 70_000}}).status_code == 413
    # The chat request carries the key; a request without one keeps no turn, a malformed one is refused.
    assert validate_chat_request({"message": "total", "turnKey": key})[10] == key
    assert validate_chat_request({"message": "total"})[10] is None
    _refused(validate_chat_request, {"message": "total", "turnKey": "k"})


def test_a_web_chat_turn_is_kept_as_it_settles_before_its_reply_leaves():
    """T1: a turn's page saved it; one whose page went first (a closed tab, a reload) was lost to the chat on every
    other device (the Chrome gate of 00542-sar, 2026-12-15). The chat service keeps each turn of the web chat on the
    engine before its reply leaves: how it ended, its reply, its analysis and its mark; a retry's outcome beside the
    turn it retried; a turn that failed after it began with the error its page shows. Negative: a request with no turn
    key, a refused attempt (409, the stored sheets replaced) and a conversation gone (404) keep nothing."""
    import json
    import sys
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import auth
    from mcp_server import engine_client
    from orchestrator import server

    class Firebase:
        @staticmethod
        def verify_id_token(token):
            return {"uid": "fb-uid-1", "firebase": {"identities": {"google.com": ["google-sub-1"]}}}

    cid, key = "c_" + "5" * 32, "t" * 32
    analysis = {"analysis_id": "a_" + "6" * 32, "slug": "tier_totals", "revision": 1, "action": "create"}
    check = {"state": "decided", "level": "very_likely_correct", "reason": "stock reading"}
    kept, outcome, delivered, replies = [], {}, [], []
    ack = {"outcome": "kept"}

    async def record_turn(conversation_id, turn_key, *, turn=None, retry=None, **kwargs):
        assert not delivered, "the turn is kept before its reply leaves"
        kept.append((conversation_id, turn_key, turn, retry, kwargs.get("token")))
        return dict(ack)

    async def run_chat(message, tables, history, **kwargs):
        if isinstance(outcome.get("raise"), BaseException):
            raise outcome["raise"]
        return outcome["result"]

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def ask(**fields):
        delivered.clear()
        kept.clear()
        body = json.dumps({"message": "total by tier", "conversation_id": cid, "source_hash": "a" * 64,
                           **fields}).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_address[1]}/chat", data=body, method="POST",
            headers={"Authorization": "Bearer id-token", "Content-Type": "application/json"})
        replies.clear()
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                status = response.status
                replies.append(json.loads(response.read()))
        except urllib.error.HTTPError as exc:
            status = exc.code
        delivered.append(status)
        return status, list(kept)

    answered = {"reply": "Gold: 940.75 USD", "conversation_id": cid, "history": [],
                "traces": [{"jobId": "j0", "question": "total by tier", "engine": {"status": "clarify"}},
                           {"jobId": "j1", "question": "total by tier", "read_as": "total by customer tier",
                            "engine": {"status": "answered", "analysis": analysis, "check": check,
                                       "dataset_version": 3}}]}
    try:
        with patch.object(auth, "_FB_AUTH", Firebase), patch.object(auth, "auth_test_sub", lambda: None), \
                patch.dict(sys.modules, {"engine.pg": None}), \
                patch.object(server.llm, "available", lambda: True), patch.object(server, "run_chat", run_chat), \
                patch.object(server.engine_client, "call_record_turn", record_turn), \
                patch.object(server, "CHAT_GATE", RequestGate(requests=100, window_seconds=60, in_flight=8)):
            outcome.update({"result": answered, "raise": None})
            assert ask(turnKey=key) == (200, [(cid, key, {"question": "total by tier", "status": "answered",
                                                          "reply": "Gold: 940.75 USD", "analysis": analysis,
                                                          "check": check, "dataset_version": 3,
                                                          "calls": [{"jobId": "j0", "question": "total by tier"},
                                                                    {"jobId": "j1", "question": "total by tier",
                                                                     "read_as": "total by customer tier"}]}, None,
                                                    "id-token")])
            assert ask() == (200, []), "a request with no turn key keeps nothing"
            outcome["result"] = {"reply": "Which tier do you mean?", "conversation_id": cid, "history": [],
                                 "traces": [{"jobId": "j2", "engine": {"status": "clarify"}}]}
            assert ask(turnKey=key)[1][0][2]["status"] == "clarified"
            outcome["result"] = {"reply": "Hello! Ask me about your sheet.", "conversation_id": cid, "history": [],
                                 "traces": []}
            assert ask(turnKey=key)[1][0][2] == {"question": "total by tier", "status": "chat",
                                                 "reply": "Hello! Ask me about your sheet.", "analysis": None,
                                                 "check": None, "calls": [], "dataset_version": None}
            retried = {"state": "retried", "level": "likely_correct", "sql": "SELECT 1"}
            outcome["result"] = {"reply": "Gold: 941 USD", "conversation_id": cid, "history": [],
                                 "traces": [{"jobId": "j3", "question": "total by tier", "read_as": "total",
                                             "engine": {"status": "answered", "check": retried,
                                                        "dataset_version": 4}}]}
            status, recorded = ask(turnKey=key, retry=True)
            assert status == 200 and recorded == [(cid, key, None, {
                "reply": "Gold: 941 USD", "check": retried, "analysis": None,
                "calls": [{"jobId": "j3", "question": "total by tier", "read_as": "total"}], "dataset_version": 4},
                                                   "id-token")], recorded
            assert replies[-1]["kept"] == {"outcome": "kept"}, "the reply says the server keeps its turn"
            # The outside review of 89e23b0c (2026-12-16): the engine told a conflict from a kept turn and the chat
            # did not. A retry the engine keeps another outcome of is answered with the retry it keeps.
            newer = {"reply": "Gold: 960 USD", "check": retried, "analysis": {**analysis, "revision": 4}, "calls": []}
            ack.update({"outcome": "conflict", "retry": newer})
            status, _ = ask(turnKey=key, retry=True)
            assert status == 200 and replies[-1]["kept"] == {"outcome": "conflict", "retry": newer}, replies
            assert replies[-1]["reply"] == "Gold: 941 USD", "the retry's own reply is still sent"
            # A question whose turn the engine keeps another answer of (a request delivered twice: the Chrome gate of
            # 417f2d07, 2026-12-17) is answered with the turn kept, which its client draws (turn-renderer.js keptAnswer).
            first = {"key": key, "seq": 12, "question": "total by tier", "status": "answered", "reply": "Gold: 940 USD",
                     "analysis": analysis, "check": check, "retry": None}
            ack.clear()
            ack.update({"outcome": "conflict", "retry": None, "turn": first})
            status, _ = ask(turnKey=key)
            assert status == 200 and replies[-1]["kept"] == {"outcome": "conflict", "retry": None, "turn": first}, replies
            ack.clear()
            ack["outcome"] = "kept"
            assert ask()[0] == 200 and "kept" not in replies[-1], "a request with no turn key says nothing kept"
            outcome["raise"] = RuntimeError("boom")
            status, recorded = ask(turnKey=key)
            assert status == 500 and recorded[0][2] == {"question": "total by tier", "status": "failed",
                                                        "reply": server.CHAT_FAILURE, "analysis": None, "check": None}
            assert ask(turnKey=key, retry=True) == (500, []), "a failed retry leaves the answer it retried"
            outcome["raise"] = engine_client.StoredSourceError(409, "source changed", "b" * 64)
            assert ask(turnKey=key)[1] == [], "a refused attempt is asked again under the same key"
            outcome["raise"] = engine_client.EngineStatusError(404, "conversation not found")
            assert ask(turnKey=key) == (404, [])
            outcome["raise"] = engine_client.EngineStatusError(503, "busy")
            assert ask(turnKey=key)[1][0][2]["status"] == "failed"
    finally:
        httpd.shutdown()


def test_a_chat_turn_that_names_an_analysis_its_chat_does_not_hold_is_refused():
    """POST /chat naming one answered 500 "something went wrong; try again in a moment" (production, 2026-12-26), whether
    it named no conversation or one that holds other analyses. It is refused as the engine refuses to show one, and no
    turn is kept. The refusal passes through a ``with`` written as a generator, which sets its traceback: the exception
    was frozen, and a FrozenInstanceError took its place."""
    import json
    import threading
    import urllib.error
    import urllib.request
    from contextlib import asynccontextmanager
    from http.server import ThreadingHTTPServer

    from engine import auth
    from orchestrator import orchestrator, server

    named = {"action": "modify", "analysis_id": "a_" + "1" * 32, "slug": "sales"}
    held, kept, asked = {"analysis_id": "a_" + "2" * 32, "slug": "tier_totals", "latest_question": "total by tier"}, [], []

    @asynccontextmanager
    async def client(**_kw):
        yield None                                       # no model is asked: a round would raise on it

    async def catalog(conversation_id, **_kw):
        asked.append(conversation_id)
        return [held]

    async def record_turn(*turn, **_kw):
        kept.append(turn)
        return {"outcome": "kept"}

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(**more):
        request = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_address[1]}/chat", method="POST",
            data=json.dumps({"message": "total by tier", "analysis": named, **more}).encode(),
            headers={"Authorization": "Bearer id-token", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        with patch.object(auth, "verified_identity", lambda _token, conversation=None: ("uid", "sub")), \
                patch.object(server.llm, "available", lambda: True), \
                patch.object(orchestrator, "AsyncGeminiClient", client), \
                patch.object(server.engine_client, "call_analysis_catalog", catalog), \
                patch.object(server.engine_client, "call_record_turn", record_turn), \
                patch.object(server, "CHAT_GATE", RequestGate(requests=100, window_seconds=60, in_flight=8)):
            refused = (404, {"error": "analysis not found"})
            assert post() == refused
            assert post(conversation_id="c_" + "7" * 32, turnKey="k" * 24) == refused and asked == ["c_" + "7" * 32]
            assert not kept, kept
    finally:
        httpd.shutdown()


def test_a_refusal_made_before_the_body_is_read_reaches_its_caller():
    """A refusal sent before the request's body was read was lost with its connection, which a close over unread bytes
    resets (production, 2026-12-24): an 8 MB sheet uploaded on a sign-in that had run out got an empty 502 or 503 in
    place of "sign in required", and an API request of 12 KB with a mistyped key an empty 502. Both services read the
    rest of the body before they answer (engine/request_limits.py RequestBody), whatever refused it."""
    import http.client
    import json
    import threading
    from http.server import ThreadingHTTPServer

    from engine import auth
    from engine import server as engine_server
    from orchestrator import server as chat_server

    large = bytes(engine_server.MAX_BODY)               # the largest upload taken: more than a connection holds unread
    past = bytes(engine_server.MAX_BODY + 1)
    unsigned, signed = (None, None), ("tester", "uid")
    refusals = [
        (engine_server, "/api/conversation/sync", "gzip", unsigned, large, 401, "sign in required"),
        (engine_server, "/api/conversation/sync", "gzip", signed, large, 400, "invalid gzip body"),
        (engine_server, "/api/reason", "br", signed, large, 415, "unsupported content encoding"),
        (engine_server, "/api/reason", None, signed, past, 413, "payload too large"),
        (engine_server, "/api/nothing", None, signed, large, 404, "POST /api/reason"),
        (chat_server, "/chat", "br", signed, large, 415, "unsupported content encoding"),
        (chat_server, "/chat", None, signed, past, 413, "payload too large"),
        (chat_server, "/chat/suggestions", None, unsigned, large, 401, "sign in required"),
        (chat_server, "/v1/chat/completions", None, unsigned, large, 401, "a valid API key is required"),
        (chat_server, "/nothing", None, signed, large, 404, "POST /chat"),
    ]
    lost = []
    for module, path, encoding, principal, body, status, word in refusals:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), module.H)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=30)
        try:
            with patch.object(engine_server, "_verify_principal", lambda _token, conversation=None: principal), \
                    patch.object(auth, "verified_identity", lambda _token, conversation=None: principal), \
                    patch.object(auth, "auth_test_sub", lambda: None):
                connection.request("POST", path, body=body, headers={
                    "Content-Type": "application/json", "Authorization": "Bearer run-out",
                    **({"Content-Encoding": encoding} if encoding else {})})
                response = connection.getresponse()
                answer = response.read().decode("utf-8")
            if response.status != status or word not in json.dumps(json.loads(answer)):
                lost.append((path, encoding, response.status, answer[:80]))
        except OSError as exc:                                     # the connection was reset under the answer
            lost.append((path, encoding, type(exc).__name__))
        finally:
            connection.close()
            httpd.shutdown()
            httpd.server_close()
    assert not lost, lost


def test_a_chat_on_a_deleted_conversation_answers_404_not_500():
    """A conversation deleted on the web made every later Sheets question fail with 500 "internal
    server error", and the sidebar kept sending the dead id (2026-10-04). The engine's 404 on the
    analysis catalog reaches the client as 404 conversation_not_found, a busy engine as a retryable
    503, and an unexpected failure as a sentence rather than "internal server error"."""
    import asyncio
    import json
    import sys
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    import httpx

    from engine import auth
    from mcp_server import engine_client
    from orchestrator import server

    def catalog_status(status):
        def handler(request):
            return httpx.Response(status, json={"error": "conversation not found"})
        async def call():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await engine_client.call_analysis_catalog("c_" + "1" * 32, base_url="http://engine",
                                                                 token="t", client=client)
        try:
            asyncio.run(call())
        except engine_client.EngineStatusError as exc:
            return exc.status
        return None
    assert catalog_status(404) == 404 and catalog_status(503) == 503 and catalog_status(500) is None

    class Firebase:
        @staticmethod
        def verify_id_token(token):
            return {"uid": "fb-uid-1", "firebase": {"identities": {"google.com": ["google-sub-1"]}}}

    raised = {}

    async def run_chat(message, tables, history, **kwargs):
        raise raised["error"]

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    body = json.dumps({"message": "total amount", "conversation_id": "c_" + "1" * 32,
                       "tables": [{"name": "orders", "data": "id,amount\n1,2\n"}]}).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{httpd.server_address[1]}/chat", data=body, method="POST",
        headers={"Authorization": "Bearer id-token", "Content-Type": "application/json"})

    def answer():
        try:
            urllib.request.urlopen(request, timeout=30)
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")
        raise AssertionError("the failed turn answered 200")
    try:
        with patch.object(auth, "_FB_AUTH", Firebase), patch.object(auth, "auth_test_sub", lambda: None), \
                patch.dict(sys.modules, {"engine.pg": None}), \
                patch.object(server.llm, "available", lambda: True), patch.object(server, "run_chat", run_chat):
            raised["error"] = engine_client.EngineStatusError(404, "conversation not found")
            assert answer() == (404, {"error": "conversation not found", "code": "conversation_not_found"})
            raised["error"] = engine_client.EngineStatusError(503, "analysis catalog unavailable")
            status, payload = answer()
            assert status == 503 and payload["code"] == "busy" and payload["retryable"] is True, payload
            raised["error"] = RuntimeError("boom")
            status, payload = answer()
            assert status == 500 and payload == {"error": server.CHAT_FAILURE}, payload
            assert "internal server error" not in json.dumps(payload)
    finally:
        httpd.shutdown()


def test_cors_requires_exact_configured_origin():
    assert allowed_origin("https://app.example", "https://app.example") == "https://app.example"
    assert allowed_origin("https://evil.example", "https://app.example") is None
    assert allowed_origin("https://app.example.evil", "https://app.example") is None
    sidebar = "https://chat.example,https://*-script.googleusercontent.com"
    assert allowed_origin("https://n-abc-0lu-script.googleusercontent.com", sidebar)
    assert allowed_origin("https://chat.example", sidebar) == "https://chat.example"
    # One host label only: another domain's label, a deeper host and an empty label are not the sidebar's.
    assert allowed_origin("https://evil.example/-script.googleusercontent.com", sidebar) is None
    assert allowed_origin("https://a.b-script.googleusercontent.com", sidebar) is None
    assert allowed_origin("https://-script.googleusercontent.com", sidebar) is None
    assert allowed_origin("https://n-abc-script.googleusercontent.com.evil", sidebar) is None
    assert allowed_origin("http://n-abc-script.googleusercontent.com", sidebar) is None


def test_the_sheets_sidebar_may_send_its_upload_across_origins():
    """2026-12-24: a question in the Sheets sidebar was answered "Failed to fetch". The sidebar posts the sheet straight
    to the engine from Google's script origin, and since 2026-12-20 the body travels gzip-compressed (upload-limits.js
    syncBody), which names its Content-Encoding. Chrome asks the service first (a preflight naming each header the
    request sets) and sends nothing when the answer leaves one out: both services allowed Content-Type and
    Authorization alone, so every signed-in sidebar's upload was refused in the browser, unseen by the service (its log
    held the preflight and no upload). Each service answers the preflight Chrome sends for that upload with every
    header the sidebar and syncBody set allowed, and names no other origin than an allowed one."""
    import re
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    from pathlib import Path

    from engine import server as engine_server
    from orchestrator import server as chat_server

    root = Path(__file__).resolve().parents[1]
    sidebar = (root / "web/public/office/sheets/sidebar.js").read_text(encoding="utf-8")
    compressed = (root / "web/public/lib/upload-limits.js").read_text(encoding="utf-8")
    call = re.search(r"fetch\(SYNC_URL, \{method: 'POST',\s*headers: Object\.assign\(\{(.*?)\}, posted\.headers\)", sidebar, re.S)
    assert call, "the sidebar's upload is the fetch this test reads"
    sent = re.findall(r"'?([A-Za-z-]+)'?:\s", call[1]) + re.findall(r"headers:\{'([A-Za-z-]+)':", compressed)
    assert sorted(sent) == ["Authorization", "Content-Encoding", "Content-Type"], sent
    asked = sorted(name.lower() for name in sent)                # as Chrome names them: lower case, in order
    sidebar_origin = "https://n-abc123-0lu-script.googleusercontent.com"
    for service in (engine_server, chat_server):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), service.H)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def preflight(origin):
            request = urllib.request.Request(
                f"http://127.0.0.1:{httpd.server_address[1]}/api/conversation/sync", method="OPTIONS",
                headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                         "Access-Control-Request-Headers": ",".join(asked)})
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, response.headers

        try:
            with patch.object(config, "CORS_ORIGINS", "https://*-script.googleusercontent.com"):
                status, headers = preflight(sidebar_origin)
                allowed = {name.strip().lower() for name in headers["Access-Control-Allow-Headers"].split(",")}
                assert status == 204 and headers["Access-Control-Allow-Origin"] == sidebar_origin, (service.__name__, status)
                assert "POST" in headers["Access-Control-Allow-Methods"].split(", "), service.__name__
                assert set(asked) <= allowed, (service.__name__, "not allowed: " + ", ".join(sorted(set(asked) - allowed)))
                status, headers = preflight("https://evil.example")
                assert status == 204 and headers["Access-Control-Allow-Origin"] is None, service.__name__
        finally:
            httpd.shutdown()


def test_auth_test_sub_is_ignored_outside_explicit_nonproduction():
    with patch.dict("os.environ", {"AUTH_TEST_SUB": "local", "APP_ENV": "production"}, clear=False):
        with patch.object(config, "APP_ENV", "production"):
            assert config.auth_test_sub() is None
    with patch.dict("os.environ", {"AUTH_TEST_SUB": "local", "APP_ENV": "test"}, clear=False):
        with patch.object(config, "APP_ENV", "test"):
            assert config.auth_test_sub() == "local"


def test_conversation_lifecycle_limits_are_bounded_and_configurable():
    with patch.dict("os.environ", {
        "CONVERSATION_RETENTION_DAYS": "99999",
        "MAX_CONVERSATIONS_PER_USER": "0",
        "MAX_CONVERSATION_STORAGE_BYTES": "1",
    }, clear=False):
        assert config.conversation_retention_days() == 3650
        assert config.max_conversations_per_user() == 1
        assert config.max_conversation_storage_bytes() == 1024 * 1024
    with patch.dict("os.environ", {}, clear=True):
        assert config.max_conversations_per_user() == 1000


def test_admin_access_fails_closed_without_an_explicit_allowlist():
    from engine.admin import _admins

    with patch.dict("os.environ", {}, clear=True):
        assert _admins() == set()
    with patch.dict("os.environ", {"ADMIN_EMAILS": "a@example.com, B@example.com"}, clear=True):
        assert _admins() == {"a@example.com", "b@example.com"}


def test_postgres_connect_retries_transport_errors_but_not_authentication():
    import psycopg2

    from engine import pg

    connection = object()
    transient = psycopg2.OperationalError("connection timed out")
    with patch.object(pg, "kb_pg_password", return_value="secret"), \
            patch.object(pg.time, "sleep") as sleep, \
            patch.object(pg.psycopg2, "connect", side_effect=[transient, connection]) as connect:
        assert pg._pg() is connection
        assert connect.call_count == 2
        sleep.assert_called_once_with(0.25)

    denied = psycopg2.OperationalError("password authentication failed for user serving")
    with patch.object(pg, "kb_pg_password", return_value="wrong"), \
            patch.object(pg.time, "sleep") as sleep, \
            patch.object(pg.psycopg2, "connect", side_effect=denied) as connect:
        try:
            pg._pg()
            raise AssertionError
        except psycopg2.OperationalError:
            pass
        assert connect.call_count == 1
        sleep.assert_not_called()


def test_postgres_connect_retries_wait_only_for_the_budget_left():
    """The connect retry read the request's budget once: with 2.9 seconds left every attempt was
    given a 2-second connect timeout, and the waits between them ran past the budget (release review,
    2026-10-07). Each attempt now waits for what is left, and no retry starts without time for it."""
    import psycopg2

    from engine import pg

    transient = psycopg2.OperationalError("connection timed out")
    left = iter([2.9, 2.6, 1.7, 0.4])      # the second pause (0.5 s) no longer fits
    with patch.object(pg, "kb_pg_password", return_value="secret"), \
            patch("engine.request_deadline.remaining", side_effect=lambda: next(left)), \
            patch.object(pg.time, "sleep") as sleep, \
            patch.object(pg.psycopg2, "connect", side_effect=transient) as connect:
        try:
            pg._pg()
            raise AssertionError("the third failure is raised")
        except psycopg2.OperationalError:
            pass
    assert [call.kwargs["connect_timeout"] for call in connect.call_args_list] == [2, 1], connect.call_args_list
    assert [call.args[0] for call in sleep.call_args_list] == [0.25], sleep.call_args_list

    short = iter([1.4, 0.2])                     # less left than the pause before a retry
    with patch.object(pg, "kb_pg_password", return_value="secret"), \
            patch("engine.request_deadline.remaining", side_effect=lambda: next(short)), \
            patch.object(pg.time, "sleep") as sleep, \
            patch.object(pg.psycopg2, "connect", side_effect=transient) as connect:
        try:
            pg._pg()
            raise AssertionError("no retry without time for it")
        except psycopg2.OperationalError:
            pass
    assert connect.call_count == 1 and not sleep.called


def test_cached_connection_dropped_between_requests_is_replaced_before_use():
    """2026-09-25 15:44 UTC (the Sheets add-on; five times since 08-30): the engine's one
    cross-request connection was dropped between requests, `_rconn()` handed it back, and the
    world bridge's first statement failed with `server closed the connection unexpectedly`
    (HTTP 500). psycopg2 marks a connection closed only after a statement fails on it, so the dead
    connection looked healthy until a user's request paid for it. The shortest observed gap
    between the last good use and the failing request was 8 s (09-10)."""
    import contextlib
    import io
    from types import SimpleNamespace

    import psycopg2

    from engine import entities, request_timing

    class Connection:
        def __init__(self):
            self.alive, self.closed, self.autocommit, self.statements = True, 0, False, []

        def cursor(self):
            connection = self

            class Cursor:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def execute(self, sql, params=None):
                    connection.statements.append(sql)
                    if not connection.alive:
                        connection.closed = 2
                        raise psycopg2.OperationalError("server closed the connection unexpectedly")

            return Cursor()

        def close(self):
            self.closed = self.closed or 1

    def resolver():
        query = entities.EntityQuery.__new__(entities.EntityQuery)   # the connection cache only
        query._rcn = None
        return query

    clock = SimpleNamespace(now=1000.0)
    fake_time = SimpleNamespace(monotonic=lambda: clock.now)

    # The production failure: the session dies between requests, then the next request arrives.
    dropped, fresh = Connection(), Connection()
    query = resolver()
    with patch.object(entities, "_pg", side_effect=[dropped, fresh]), \
            patch.object(entities, "time", fake_time, create=True):
        assert query._rconn() is dropped and dropped.autocommit
        dropped.alive = False
        clock.now += 8                                          # the shortest measured gap
        timing = request_timing.begin("stale")
        try:
            handed = query._rconn()
            line = io.StringIO()
            with contextlib.redirect_stdout(line):
                request_timing.emit("reason")
        finally:
            request_timing.end(timing)
    assert handed is not dropped, "a connection dropped between requests was handed to a request"
    assert handed is fresh and fresh.autocommit and dropped.closed
    assert "pg_stale_reconnect_ms=" in line.getvalue(), "the replacement must be visible in the timing line"

    # Contrast: a live connection reached after a pause costs one probe and is kept; statements
    # within a request, milliseconds apart, are never probed, so a busy request pays nothing.
    live = Connection()
    query = resolver()
    with patch.object(entities, "_pg", side_effect=[live]) as connect, \
            patch.object(entities, "time", fake_time, create=True):
        assert query._rconn() is live
        clock.now += 0.004
        assert query._rconn() is live and live.statements == []
        clock.now += 8
        assert query._rconn() is live and live.statements == ["SELECT 1"]
        assert connect.call_count == 1


def test_chat_validation_normalizes_and_bounds_inputs():
    out = validate_chat_request({
        "message": "  total amount  ",
        "tables": [{"name": " orders ", "data": "id,amount\n1,2\n"}],
        "history": [{"role": "user", "content": "hello"}],
        "turnId": " t1 ",
        "use": "both",
        "analysis": {"action": "modify", "analysis_id": "a_" + "1" * 32,
                     "slug": "total_amount"},
    })
    assert out[:3] == ("total amount", [{"name": "orders", "display_name": "orders", "data": "id,amount\n1,2\n"}],
                       [{"role": "user", "content": "hello"}])
    assert out[4] is None and out[5] == "verify"
    assert out[6] == {"action": "modify", "analysis_id": "a_" + "1" * 32,
                      "slug": "total_amount", "revision": None}
    assert out[7] is None
    # A question over stored sheets names them instead of carrying them (upload once, 2026-10-02).
    cid = "c_" + "2" * 32
    reference = validate_chat_request({"message": "total", "conversation_id": cid, "source_hash": "a" * 64})
    assert reference[1] == [] and reference[4] == cid and reference[7] == "a" * 64
    assert out[8] is None and out[9] is False
    assert validate_chat_request({"message": "total", "active_sheet": " Checklist "})[8] == "Checklist"
    # The person's Retry of an answer (engine/retry.py) is a flag on the turn and on the engine call, nothing else.
    assert validate_chat_request({"message": "total", "retry": True})[9] is True
    assert validate_reason_request({"question": "total", "data": "a\n1\n", "retry": True})["retry"] is True
    for bad in ({"message": "x", "retry": "yes"}, {"message": "x", "retry": 1}):
        try:
            validate_chat_request(bad)
            raise AssertionError(f"accepted {bad}")
        except RequestValidationError:
            pass
    assert validate_reason_request({"question": "total", "data": "a\n1\n", "active_sheet": "Checklist"})["active_sheet"] == "Checklist"
    for bad in ({"message": "x", "active_sheet": 3}, {"message": "x", "active_sheet": "x" * 1000}):
        try:
            validate_chat_request(bad)
        except RequestValidationError:
            pass
        else:
            raise AssertionError(bad)
    for bad in ({"message": "x", "source_hash": "a" * 64},
                {"message": "x", "conversation_id": cid, "source_hash": "A" * 64},
                {"message": "x", "conversation_id": cid, "source_hash": "a" * 64,
                 "tables": [{"name": "orders", "data": "id\n1\n"}]}):
        try:
            validate_chat_request(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    for bad in ({"message": "x" * 20_001}, {"message": "x", "tables": [{}] * 9}):
        try:
            validate_chat_request(bad)
            raise AssertionError
        except ValueError:
            pass


def test_a_long_conversation_keeps_its_most_recent_history_window():
    """Chrome pass (2026-09-24): a conversation past twelve turns failed every new message with
    "history is too long", because the browser sends the whole transcript and the limit rejected
    it. The chat request now keeps the most recent window, starting at a user message."""
    from engine.request_validation import MAX_HISTORY_CHARS, MAX_HISTORY_ITEMS

    turns = [{"role": role, "content": f"{role} {i}"}
             for i in range(17) for role in ("user", "assistant")]
    history = validate_chat_request({"message": "total", "history": turns})[2]
    assert history == turns[-MAX_HISTORY_ITEMS:] and history[0]["role"] == "user"
    # A character budget cut keeps whole messages and still starts at a user message.
    wide = [{"role": role, "content": role[0] * 9_000} for _ in range(6)
            for role in ("user", "assistant")]
    history = validate_chat_request({"message": "total", "history": wide})[2]
    assert sum(len(item["content"]) for item in history) <= MAX_HISTORY_CHARS
    assert history == wide[-len(history):] and history[0]["role"] == "user" and len(history) == 8
    # Malformed input inside the window is still refused; a role that is no text raised a TypeError (2026-12-26).
    for bad in ([{"role": "system", "content": "x"}], "not a list", [{"role": ["user"], "content": "x"}],
                [{"role": {}, "content": "x"}], [{"role": "user", "content": "x" * 20_001}]):
        try:
            validate_chat_request({"message": "total", "history": bad})
            raise AssertionError(bad)
        except ValueError:
            pass


def test_table_names_are_canonical_bounded_and_unique_at_every_boundary():
    """An identifier apiece for a workbook's tabs, whatever their names. Two that keep the same letters and digits
    ("2024 売上" and "2024 顧客", "Sales (US)" and "Sales - US", a file and a sheet of one name) shared one, and every
    question on the workbook was refused (2026-12-24). The names decide and never their order, which the Sheets
    sidebar changes with the tab in view."""
    long_name = "Quarterly Revenue " * 20
    canonical = canonical_table_name(long_name)
    assert len(canonical.encode("ascii")) <= MAX_TABLE_IDENTIFIER_BYTES
    assert canonical == canonical_table_name(long_name)
    assert canonical_table_name("Sales.csv") == "sales"
    assert canonical_table_name("***", 3) == "t3"

    for named, identifiers in (
        (["2024 売上", "2024 顧客"], ["2024", "2024_2"]),
        (["Sales (US)", "Sales - US", "Sales US 2"], ["sales_us", "sales_us_3", "sales_us_2"]),   # a tab's own is no other's
        (["Sales.csv", "sales", "SALES.xlsx"], ["sales_2", "sales_3", "sales"]),
        (["売上", "Sales", "顧客", "T1"], ["t0", "sales", "t1_2", "t1"]),
        (["", "", "orders"], ["t0", "t1", "orders"]),
        ([long_name, long_name + "(2)", long_name + "!"], None),
    ):
        got = canonical_table_names(named)
        assert identifiers is None or got == identifiers, (named, got)
        assert len(set(got)) == len(named) and all(len(name.encode("ascii")) <= MAX_TABLE_IDENTIFIER_BYTES for name in got), got
        assert canonical_table_names(got) == got, "the chat service sends the engine the names it gave"
        if "" not in named:
            assert canonical_table_names(named[::-1]) == got[::-1], "the order the tabs came in named them"

    tables = [{"name": "2024 顧客", "data": "amount\n1"}, {"name": "2024 売上", "data": "amount\n2"}]
    for sent in (validate_reason_request({"question": "total amount", "tables": tables})["tables"],
                 validate_chat_request({"message": "total amount", "tables": tables})[1]):
        assert [(table["name"], table["data"]) for table in sent] == [("2024_2", "amount\n1"), ("2024", "amount\n2")], sent


def test_a_sheet_keeps_the_name_on_its_tab_beside_its_identifier():
    """The identifier alone went on to the engine and into the store, so an answer and a chat opened again read "sheet1"
    and "sales_us" (the owner's sidebar, 2026-12-25). The person's own name travels beside it, through the chat
    service's own validation of an API chat's tables too, and a stored table's is read from its import record."""
    from engine.request_validation import display_names

    names = ["Sheet1", "Sales (US)", "Sales - US", "2024 売上", "2024 顧客", "Orders.csv"]
    sent = [{"name": name, "data": "amount\n1"} for name in names]
    once = validate_tables(sent)
    assert [table["display_name"] for table in once] == names
    assert [table["name"] for table in once] == canonical_table_names(names)
    twice = validate_tables(once)
    assert twice == once, "the engine names a table the chat service sent it as the chat service did"
    assert [table["display_name"] for table in validate_tables(once[::-1])] == names[::-1]

    def tab(name, sheet, **own):
        return {"name": name, "data": "id,amount\n1,2", "import": {**_physical_import_metadata(), "sourceSheet": sheet}, **own}

    for stored, shown in (
        ([tab("sheet1", "Sheet1"), tab("sales_us", "Sales (US)")], ["Sheet1", "Sales (US)"]),        # a sidebar's chat
        ([tab("sales_us", "Sales (US)"), tab("sales_us_2", "Sales - US")], ["Sales (US)", "Sales - US"]),
        ([tab("jan", "Jan"), tab("jan_summaries", "Jan")], ["Jan", "Jan summaries"]),                # its total rows, set aside
        ([tab("orders", "Sheet1")], ["orders"]),                 # a file of one sheet, kept before names were
        ([tab("orders", "Sheet1", display_name="Orders 2026")], ["Orders 2026"]),
        ([{"name": "orders", "data": "id\n1"}], ["orders"]),     # a table with no record of a sheet
    ):
        assert display_names(stored) == shown, (stored, display_names(stored))


def test_the_tab_in_view_is_found_by_its_own_name():
    """A client names the tab in view as the sheet does. Named in no Latin letter it was always "t0", so in a workbook of
    Japanese tabs another tab was read as the one the person was looking at (2026-12-24). The import record holds each
    table's tab; a tab that was not sent is none of them."""
    from engine.request_validation import table_in_view, validate_tables

    def sheet(tab, name=None):
        return {"name": name or tab, "data": "id,amount\n1,2\n3,4", "import": {**_physical_import_metadata(), "sourceSheet": tab}}

    sent = validate_tables([sheet("顧客"), sheet("売上"), sheet("売上", "売上 summaries"), sheet("Sales (US)"), sheet("Sales - US"), sheet("Costs ")])
    held = {table["name"]: table["import"]["sourceSheet"] for table in sent}
    for tab in ("顧客", "売上", "Sales (US)", "Sales - US"):
        assert held[table_in_view(sent, tab)] == tab, (tab, held)
    assert table_in_view(sent, "売上") == sent[1]["name"], "the tab's own rows before the totals set apart from them"
    # the request's word for a tab is read without the spaces at its ends; its record holds the name as it is
    viewed = validate_reason_request({"question": "total amount", "tables": [sheet("Costs ")], "active_sheet": "Costs "})["active_sheet"]
    assert table_in_view(sent, viewed) == "costs", viewed
    assert table_in_view(sent, "在庫") is None and table_in_view(sent, "Sales/US") is None and table_in_view(sent, None) is None
    bare = validate_tables([{"name": "Sales 2024", "data": "a\n1"}, {"name": "Orders", "data": "a\n1"}])
    assert table_in_view(bare, "Orders") == "orders" and table_in_view(bare, "Notes") is None
    # Sent with no record, a tab is known by its own name first: "Sales - US" was read as "Sales (US)" beside it, whose
    # identifier is "sales_us", and a tab named in no Latin letter as whichever is "t0" (2026-12-25).
    names = ("Sales (US)", "Sales - US", "売上", "予算", "2024 顧客")
    plain = validate_tables([{"name": name, "data": "a\n1"} for name in names])
    assert [table_in_view(plain, name) for name in names] == [table["name"] for table in plain], plain
    assert table_in_view(plain, "在庫") is None


def test_reason_validation_rejects_unbounded_or_invalid_fields():
    valid = validate_reason_request({
        "question": " total amount ",
        "tables": {"name": "Revenue Report.xlsx", "data": "amount\n1"},
        "jobId": "job_1",
    })
    assert valid["question"] == "total amount"
    assert valid["tables"] == [{"name": "revenue_report", "display_name": "Revenue Report.xlsx", "data": "amount\n1"}]
    assert valid["jobId"] == "job_1"
    sourced = validate_reason_request({
        "question": "total amount",
        "tables": {"name": "Orders", "data": "amount\n1", "source": {"kind": "google-sheets-addon"}},
    })
    assert sourced["tables"][0]["source"] == {"kind": "google-sheets-addon"}
    assert validate_reason_request({
        "question": "total amount", "tables": [], "use": "py",
    })["use"] == "python"
    named = validate_reason_request({
        "question": "total amount", "tables": {"name": "orders", "data": "amount\n1"},
        "analysis": {"action": "create", "slug": "Total Sales"},
    })
    assert named["analysis"] == {
        "action": "create", "analysis_id": None, "slug": "total_sales", "revision": None,
    }
    for body in (
        {"question": 1, "tables": []},
        {"question": "x", "tables": [], "jobId": "bad/path"},
        {"question": "x", "tables": [], "as_of": "yesterday"},
        {"question": "x", "tables": [], "conversation_id": "c_not-an-id"},
        {"question": "x", "tables": [{"name": 0, "data": "a\n1"}]},
        {"question": "x", "tables": [{"name": "data", "data": 0}]},
        {"question": "x", "tables": [{"name": "data", "data": "a\n1", "source": {"kind": "unknown"}}]},
        {"question": "x", "tables": [], "analysis": {"action": "modify", "slug": "sales"}},
        {"question": "x", "tables": [], "analysis": {"action": "create", "slug": "sales",
                                                           "analysis_id": "a_" + "1" * 32}},
        {"question": "x", "tables": [], "use": "javascript"},
        {"question": "x", "tables": [], "use": 1},
        {"question": "a\x00b", "tables": []},
        {"question": "a\ud83d", "tables": []},
    ):
        try:
            validate_reason_request(body)
            raise AssertionError("invalid reasoning request was accepted")
        except RequestValidationError:
            pass
    # The question's sheets pass: the store checks them as it encodes them (test_conversations.py test_a_body_of_the_wrong_
    # shape_...). Encoded here as well, 34,500 rows added 37 ms to a question (2026-12-26).
    kept = "note\na\x00b"
    assert validate_reason_request({"question": "x", "tables": [{"name": "data", "data": kept}]})["tables"][0]["data"] == kept
    assert validate_reason_request({"question": "x", "data": kept})["data"] == kept


def test_a_tabs_rows_and_a_tables_characters_are_bounded_by_the_workbooks_cells_and_the_requests_characters():
    """A tab had 50,000 rows and a table 8,000,000 characters of their own, below what the workbook's 1,000,000 cells
    and the request's 20,000,000 characters allow: fresh dev's Seattle bicycle counter (122,675 rows of 4), New York's
    maternity file (61,725 rows) and the CDC's excess deaths (56,700 rows, 8.5 million characters) were refused, 14
    questions the engine answers 13 of right (the owner's decision, 2026-12-16). The cells and the request's characters
    are the limits, refused without truncating."""
    columns = ["date", "east", "west", "total"]
    assert upload_shape_error([("bridge", len(columns), 122_675)]) is None
    past = MAX_UPLOAD_CELLS // len(columns) + 1          # one row more than fills the cells (250,001 while they are 1,000,000)
    assert past * len(columns) == MAX_UPLOAD_CELLS + 4
    assert upload_shape_error([("bridge", len(columns), past)]) == f"The uploaded workbook has too many cells; maximum is {MAX_UPLOAD_CELLS}"
    halves = [(name, len(columns), past // 2 - 1) for name in ("a", "b", "c")]     # two tabs fill the cells, a third is past them
    assert upload_shape_error(halves[:2]) is None
    assert upload_shape_error(halves) == f"The uploaded workbook has too many cells; maximum is {MAX_UPLOAD_CELLS}"

    long_text = "note\n" + "x" * 8_000_001
    assert [sent["name"] for sent in validate_tables([{"name": "notes", "data": long_text}])] == ["notes"]
    try:
        validate_tables([{"name": "notes", "data": long_text}, {"name": "more", "data": "y" * (MAX_TABLE_TOTAL_CHARS - len(long_text) + 1)}])
    except RequestValidationError as error:
        assert (str(error), error.status_code) == ("uploaded tables are too large", 413), error
    else:
        raise AssertionError("the request's characters bound its tables")


def test_a_csv_cell_as_long_as_the_request_allows_is_read():
    """Python's csv reader refuses a field over 131,072 characters, so a CSV whose cell held a long text (a review, a
    log) inside the request's characters raised _csv.Error where the table was read, and the question failed with no
    answer (found 2026-12-16, when a table's own limit of 8,000,000 characters went). The reader takes a field as long
    as the request's characters."""
    from engine.tables import csv_table
    text = "id,review\n1," + "w" * 200_000 + "\n2,short\n"
    table = csv_table(text, "reviews")
    assert [len(str(row[1])) for row in table["rows"]] == [200_000, 5], table["columns"]


def test_decomposition_request_is_closed_bounded_and_fully_connected():
    proposal = {
        "subquestions": [
            {"id": "products", "question": "top 3 products by quantity"},
            {"id": "customers", "question": "top 2 customers by spend"},
        ],
        "merges": [
            {"id": "pairs", "op": "cross", "inputs": ["customers", "products"]},
        ],
        "output": "pairs",
        "grain": "one customer-product pair",
    }
    request = {
        "question": "promotion gaps", "tables": [],
        "analysis": {"action": "create", "slug": "promotion_gaps"},
        "decomposition": proposal,
    }
    normalized = validate_reason_request(request)
    # The validator returns JSON-safe normalized values.  Internal dependency
    # sets may use tuples, but the request boundary must remain list-shaped so
    # the normalized request can be serialized and sent back through the API.
    assert normalized["decomposition"]["merges"][0]["inputs"] == [
        "customers", "products",
    ]

    for bad in (
        {**proposal, "sql": "SELECT * FROM secrets"},
        {**proposal, "subquestions": proposal["subquestions"] + [
            {"id": "unused", "question": "unrelated totals"},
        ]},
        {**proposal, "merges": [
            {"id": "pairs", "op": "join", "inputs": ["customers", "products"]},
        ]},
    ):
        try:
            validate_reason_request({**request, "decomposition": bad})
            raise AssertionError("unsafe decomposition was accepted")
        except RequestValidationError:
            pass

    for body in (
        {"message": "x", "tables": [{"name": 0, "data": "a\n1"}]},
        {"message": "x", "tables": [{"name": "data", "data": 0}]},
    ):
        try:
            validate_chat_request(body)
            raise AssertionError("invalid chat table was accepted")
        except RequestValidationError:
            pass


def test_json_body_guard_rejects_bad_lengths_payloads_and_shapes():
    assert parse_content_length(None, 10) == 0
    assert parse_content_length("4", 10) == 4
    for value, status in (("-1", 400), ("abc", 400), ("11", 413)):
        try:
            parse_content_length(value, 10)
            raise AssertionError
        except JSONBodyError as exc:
            assert exc.status_code == status
    assert read_json_object(BytesIO(b'{"ok":true}'), "11", 20) == {"ok": True}
    def nested(depth):
        return b'{"a":' * (depth - 1) + b"[]" + b"}" * (depth - 1)

    # The last three raised past the reader and answered 500 on every route of both services (2026-12-26): a number of
    # more digits than Python reads, and nesting past its stack, at a depth that differed by version and by handler.
    # Half of a surrogate pair, as an escape or as bytes, in a text or in a name, raised in whatever wrote it as UTF-8.
    for raw in (b"[1]", b"{bad", b'{"a":' + b"9" * 5000 + b"}", nested(100_000), nested(MAX_JSON_DEPTH + 1),
                rb'{"a":"x\ud83d"}', rb'{"a":["\uDE00x"]}', rb'{"\ud83d":1}', rb'{"a":"\ude00\ud83d"}', b'{"a":"\xed\xa0\xbd"}'):
        try:
            read_json_object(BytesIO(raw), str(len(raw)), 1_000_000)
            raise AssertionError
        except JSONBodyError as exc:
            assert exc.status_code == 400
    deepest = nested(MAX_JSON_DEPTH)
    assert read_json_object(BytesIO(deepest), str(len(deepest)), 1_000_000) == json.loads(deepest)
    for raw, held in ((rb'{"a":"\ud83d\uDE00"}', "\U0001f600"), ('{"a":"\U0001f600 서울"}'.encode(), "\U0001f600 서울"),
                      (rb'{"a":"\\ud83d"}', "\\ud83d"), (b'\xef\xbb\xbf{"a":"K\xc3\xb6ln"}', "Köln")):
        assert read_json_object(BytesIO(raw), str(len(raw)), 100) == {"a": held}, raw


def test_shared_request_gate_releases_capacity_and_limits_rate():
    gate = RequestGate(requests=2, window_seconds=60, in_flight=1)
    lease, _, reason = gate.acquire("user")
    assert lease is not None and reason is None
    blocked, retry, reason = gate.acquire("other")
    assert blocked is None and retry == 1 and reason == "concurrency"
    lease.release(); lease.release()
    second, _, _ = gate.acquire("user")
    assert second is not None
    second.release()
    denied, retry, reason = gate.acquire("user")
    assert denied is None and retry > 0 and reason == "rate"


def test_distributed_paid_budget_is_atomic_and_releases_lease():
    class Connection:
        def __init__(self, usage=(), active=(0, 0)):
            self.usage, self.active = usage, active
            self.statements, self.commits, self.rollbacks, self.closed = [], 0, 0, False
            self.last = ""

        def cursor(self): return self
        def execute(self, statement, params=None):
            self.last = str(statement); self.statements.append((self.last, params))
        def fetchall(self): return list(self.usage)
        def fetchone(self): return self.active
        def commit(self): self.commits += 1
        def rollback(self): self.rollbacks += 1
        def close(self): self.closed = True

    acquired, released = Connection(), Connection()
    connections = iter((acquired, released))
    budget = PostgresRequestBudget(
        lambda: next(connections),
        {"generate": BudgetPolicy(2, 10, 1, 3)},
    )
    lease, retry, reason = budget.acquire("private-user-id", "generate")
    assert lease is not None and retry == 0 and reason is None and acquired.commits == 1
    parameters = repr([params for _, params in acquired.statements])
    assert "private-user-id" not in parameters and "__global__" in parameters
    assert any("period,bucket_start" in statement for statement, _ in acquired.statements)
    assert any(params and params[0] == "day" for _, params in acquired.statements)
    lease.release(); lease.release()
    assert released.commits == 1
    assert any("DELETE FROM chat.request_lease" in statement for statement, _ in released.statements)


class _RequestJobs:
    """`chat.request_job` in memory, for the statements engine/request_replay.py sends. One
    transaction runs at a time (the row lock its SELECT ... FOR UPDATE takes). Times are seconds on
    `clock`; Postgres keeps them as timestamps. The live gate (tests/test_request_replay_live.py) runs
    the same class against PostgreSQL."""

    def __init__(self):
        import threading
        import time
        self.rows, self.lock, self.offset, self._time = {}, threading.Lock(), 0.0, time.monotonic

    def clock(self):
        return self._time() + self.offset

    def connect(self):
        return _RequestJobTransaction(self)


class _RequestJobTransaction:
    def __init__(self, store):
        self.store, self.held, self.row = store, False, None

    def cursor(self):
        return self

    def execute(self, statement, params=()):
        import json
        if not self.held:
            self.store.lock.acquire()
            self.held = True
        now, rows, sql = self.store.clock(), self.store.rows, " ".join(statement.split())
        if sql.startswith("INSERT INTO chat.request_job"):
            route, subject, job, digest, owner = params
            rows.setdefault((route, subject, job), {"payload_hash": digest, "lease_owner": owner,
                                                    "lease_until": now + 250, "response": None,
                                                    "expires_at": now + 86400})
        elif sql.startswith("SELECT payload_hash"):
            row = rows[tuple(params)]
            self.row = (row["payload_hash"], row["lease_owner"], row["lease_until"] > now, row["response"],
                        row["expires_at"] < now)
        elif sql.startswith("UPDATE chat.request_job SET payload_hash"):
            digest, owner, *key = params
            rows[tuple(key)].update(payload_hash=digest, response=None, lease_owner=owner,
                                    lease_until=now + 250, expires_at=now + 600)
        elif sql.startswith("UPDATE chat.request_job SET lease_owner"):
            owner, *key = params
            rows[tuple(key)].update(lease_owner=owner, lease_until=now + 250)
        elif sql.startswith("UPDATE chat.request_job SET response"):
            body, *key, owner = params
            row = rows.get(tuple(key))
            if row is not None and row["lease_owner"] == owner:
                row.update(response=None if body is None else json.loads(body), lease_until=now,
                           expires_at=now + 600)
        elif sql.startswith("DELETE FROM chat.request_job WHERE subject_key=%s AND expires_at"):
            for key in [key for key, row in rows.items()
                        if key[1] == params[0] and row["expires_at"] < now and row["lease_until"] < now]:
                del rows[key]
        else:
            raise AssertionError("unexpected statement: " + sql)

    def fetchone(self):
        return self.row

    def commit(self):
        self._end()

    def close(self):
        self._end()

    def _end(self):
        if self.held:
            self.held = False
            self.store.lock.release()


def test_a_repeated_request_id_is_answered_once_with_the_first_response():
    """The guard behind a lost /api/reason response (Chrome gate, 2026-10-02), on the serving class
    (engine.request_replay.DurableResponseReplay): a repeat of a running request waits for its
    response, from any instance; a finished one is sent again; ids are per principal; a request that
    ends without a response hands its id to the next caller; another input under the same id is
    refused; and a finished response past its retention is never sent again."""
    import threading
    import time

    from engine.request_replay import DurableResponseReplay, ReplayConflict

    jobs = _RequestJobs()
    key = ("/api/reason", "sub-1", "turn_1")
    answer = (200, '{"result": 1}', "application/json", None)
    with patch("engine.pg._pg", jobs.connect):
        first, other_instance = DurableResponseReplay(), DurableResponseReplay()
        assert first.claim(key, "input") == (True, None)
        waited = []
        repeat = threading.Thread(target=lambda: waited.append(other_instance.claim(key, "input")))
        repeat.start()
        time.sleep(0.3)
        assert not waited, "a repeat waits while the first request runs"
        first.finish(key, answer)
        repeat.join(5)
        assert waited == [(False, answer)], waited
        assert DurableResponseReplay().claim(key, "input") == (False, answer)
        try:
            DurableResponseReplay().claim(key, "other input")
            raise AssertionError("another input under the same id was answered")
        except ReplayConflict:
            pass
        assert first.claim(("/api/reason", "sub-2", "turn_1"), "input") == (True, None), "ids are per principal"
        unanswered = ("/api/reason", "sub-1", "turn_2")
        assert first.claim(unanswered, "input") == (True, None)
        first.release(unanswered)
        assert other_instance.claim(unanswered, "input") == (True, None), \
            "an id released without a response runs again"
        jobs.offset += 601
        assert DurableResponseReplay().claim(key, "input") == (True, None), "a finished response expires"


def test_a_lost_reason_response_is_sent_again_and_the_question_runs_once():
    """Chrome gate, 2026-10-02 (complex-category-gaps, second question): the engine answered in 65 s
    and its response never reached the chat service, so the reply asked the user to send the
    question again. The chat service repeats the request with its jobId, and the engine answers the
    repeat with the response it produced, waiting while the question still runs, instead of
    running the question a second time behind the model lock."""
    import json
    import socket
    import threading
    import time
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import server
    from engine.request_replay import DurableResponseReplay

    served, proceed = [], threading.Event()

    class Model:
        def serve(self, tables, question, conversation, as_of, **_kwargs):
            served.append(question)
            proceed.wait(5)
            return {"question": question, "result": {"columns": ["runs"], "rows": [[len(served)]]},
                    "error": None}

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    httpd.handle_error = lambda *_args: None          # the lost response's write fails, as it should
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    host, port = httpd.server_address[:2]

    def body(job):
        return json.dumps({"tables": [{"name": "orders", "data": "id,amount\n1,2\n"}],
                           "question": "total amount", "jobId": job}).encode()

    def post(job):
        request = urllib.request.Request(
            f"http://{host}:{port}/api/reason", data=body(job), method="POST",
            headers={"Authorization": "Bearer token", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())["result"]["rows"]

    principal = {"value": ("sub-1", "uid-1")}
    try:
        with (
            patch.object(server, "_verify_principal", lambda _token, conversation=None: principal["value"]),
            patch.object(server, "resolve_conversation", lambda *_args: "c_" + "0" * 32),
            patch.object(server.master, "relevant_tables", lambda *_args: {"tables": [], "warnings": []}),
            patch.object(server, "emitter", lambda *_args: (lambda *_a, **_k: None)),
            patch.object(server, "MODEL", Model()),
            patch.object(server, "WORLD_REPLAY", DurableResponseReplay()),
            patch("engine.pg._pg", _RequestJobs().connect),
        ):
            # The first request's caller is gone before the answer: its response is lost.
            payload = body("turn_1")
            lost = socket.create_connection((host, port))
            lost.sendall(b"POST /api/reason HTTP/1.1\r\nHost: engine\r\nAuthorization: Bearer token\r\n"
                         b"Content-Type: application/json\r\nContent-Length: "
                         + str(len(payload)).encode() + b"\r\n\r\n" + payload)
            deadline = time.time() + 5
            while not served and time.time() < deadline:
                time.sleep(0.01)
            lost.close()
            # The repeat arrives while the question still runs, and gets its response.
            repeated = []
            repeat = threading.Thread(target=lambda: repeated.append(post("turn_1")))
            repeat.start()
            time.sleep(0.2)
            proceed.set()
            repeat.join(10)
            assert repeated == [(200, [[1]])], repeated
            assert served == ["total amount"], f"the question ran {len(served)} times"
            assert post("turn_1") == (200, [[1]]), "a finished response is sent again"
            principal["value"] = ("sub-2", "uid-2")
            assert post("turn_1") == (200, [[2]]), "another principal's jobId is its own question"
            assert len(served) == 2
    finally:
        httpd.shutdown()


def test_messy_import_warnings_and_explicit_scope_survive_validation_and_storage():
    from engine.request_validation import RequestValidationError, validate_tables
    from engine.conversations import _store_tables, source_snapshot_hash
    source = {'kind': 'google-sheets-addon', 'warnings': ['Repeated headers were kept.'],
              'scope': {'mode': 'active', 'included': ['NT'], 'available': ['NT', 'Archive']}}
    table = {'name': 'NT', 'data': 'id,amount [column B],amount [column C]\n1,10,20', 'source': source}
    normalized = validate_tables([table])
    assert normalized[0]['source'] == source
    assert _store_tables(normalized)[0]['source'] == source
    assert source_snapshot_hash(normalized) != source_snapshot_hash([{**normalized[0], 'source': {'kind': 'google-sheets-addon'}}])
    for invalid in ({'kind': []}, {'kind': 'excel', 'warnings': 'bad'},
                    {'kind': 'excel', 'scope': {'mode': []}}):
        try:
            validate_tables([{**table, 'source': invalid}])
        except RequestValidationError:
            pass
        else:
            raise AssertionError('invalid source metadata was accepted')


def test_raw_csv_repeated_blank_and_long_headers_preserve_every_value():
    from engine.tables import csv_table, table_from_rows
    from engine.column_names import canonical_columns
    headers = ['Amount', 'Amount', '', '東京'*40]
    names = canonical_columns(headers)
    table = csv_table(','.join(headers)+'\n1,2,3,4', 'orders')
    assert table['columns'] == names and table['rows'] == [[1,2,3,4]]
    # The planner reads a saved reference's cells as it reads an upload's; only an upload carries its sheet's own grid
    # (engine/tables.py table_grid), the rows as the CSV holds them.
    assert table_from_rows('orders', headers, [[1,2,3,4]]) == {key: value for key, value in table.items() if key != 'grid'}
    assert table['grid'] == {'name': 'orders', 'rows': [headers[:3] + ['東京'*40], [1, 2, 3, 4]]}, table['grid']
    assert len(set(names)) == 4 and all(len(name.encode('utf-8')) <= 63 for name in names)
    # A pre-existing positional name must not create a truncation collision loop.
    names = canonical_columns(['x'*52+' [column C]', 'id', 'x'*100])
    assert len(set(names)) == 3 and all(len(name.encode('utf-8')) <= 63 for name in names)
    uneven = csv_table('[id],Amount\n1,10,keep this note\n2,20', 'orders')
    assert uneven['columns'] == ['[id]', 'Amount', 'Column C']
    assert uneven['rows'] == [[1,10,'keep this note'],[2,20,None]]
    assert csv_table('id,amount,,\n1,10,,,\n2,20,,', 'orders')['columns'] == ['id','amount']


def test_an_answer_still_goes_out_when_its_replay_record_cannot_be_kept():
    """The replay record is written before the response, and a failed write raised out of the send,
    so a database blip turned a computed answer into a 500 (review, 2026-10-04)."""
    import json
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import server
    from engine.request_replay import DurableResponseReplay

    class Model:
        def serve(self, tables, question, conversation, as_of, **_kwargs):
            return {"question": question, "result": {"columns": ["total"], "rows": [[2]]}, "error": None}

    jobs = _RequestJobs()

    class Unkept(_RequestJobTransaction):
        def execute(self, statement, params=()):
            if statement.startswith("UPDATE chat.request_job SET response"):
                raise OSError("server closed the connection unexpectedly")
            return super().execute(statement, params)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    body = json.dumps({"tables": [{"name": "orders", "data": "id,amount\n1,2\n"}],
                       "question": "total amount", "jobId": "turn_1"}).encode()
    try:
        with (
            patch.object(server, "_verify_principal", lambda _token, conversation=None: ("sub-1", "uid-1")),
            patch.object(server, "resolve_conversation", lambda *_args: "c_" + "0" * 32),
            patch.object(server.master, "relevant_tables", lambda *_args: {"tables": [], "warnings": []}),
            patch.object(server, "emitter", lambda *_args: (lambda *_a, **_k: None)),
            patch.object(server, "MODEL", Model()),
            patch.object(server, "WORLD_REPLAY", DurableResponseReplay()),
            patch("engine.pg._pg", lambda: Unkept(jobs)),
        ):
            request = urllib.request.Request(
                f"http://127.0.0.1:{httpd.server_address[1]}/api/reason", data=body, method="POST",
                headers={"Authorization": "Bearer token", "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=30) as response:
                assert response.status == 200
                assert json.loads(response.read())["result"]["rows"] == [[2]]
    finally:
        httpd.shutdown()


def test_a_question_names_its_stored_sheets_and_a_changed_sheet_is_uploaded_again():
    """Upload once (2026-10-02): a client uploads its sheets when they change and asks by conversation and
    source hash, so a question carries no rows. The engine serves the stored sheets, parsed once per
    content; a replaced snapshot answers 409 with the stored hash, and another user's conversation 404. The sheets it
    read are never written back: that undid the rows another request had synced while this one read them (2026-12-26)."""
    import json
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import conversations, server

    cid = "c_" + "9" * 32
    stored = [{"name": "orders", "data": "id,amount\n1,2\n2,5\n"}]
    served, parsed, written = [], [], []

    reads = []

    def stored_source(user_id, conversation_id, source_hash, *, tables=True):
        if user_id != "sub-1":
            raise conversations.NotOwned("conversation not found")
        if source_hash != "a" * 64:
            raise conversations.SourceChanged("a" * 64)
        reads.append(tables)
        return stored if tables else None

    def csv_table(data, name, cells=None, imported=None):
        parsed.append(name)
        return original_csv_table(data, name, cells, imported)

    class Model:
        def serve(self, tables, question, conversation, as_of, **_kwargs):
            served.append([(table["name"], table["rows"]) for table in tables])
            return {"question": question, "result": {"columns": ["n"], "rows": [[len(tables[0]["rows"])]]},
                    "error": None}

    original_csv_table = server.csv_table
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    host, port = httpd.server_address[:2]
    principal = {"value": ("sub-1", "uid-1")}

    def post(body):
        request = urllib.request.Request(
            f"http://{host}:{port}/api/reason", data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": "Bearer token", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        with (
            patch.object(server, "_verify_principal", lambda _token, conversation=None: principal["value"]),
            patch.object(server, "stored_source", stored_source),
            patch.object(server, "load_dataset_ops", lambda _conversation: []),
            patch.object(server, "csv_table", csv_table),
            patch.object(server, "resolve_conversation", lambda _user, _conversation, _question, sheets: written.append(sheets) or cid),
            patch.object(server.master, "relevant_tables", lambda *_args: {"tables": [], "warnings": []}),
            patch.object(server, "emitter", lambda *_args: (lambda *_a, **_k: None)),
            patch.object(server, "MODEL", Model()),
            patch.object(server, "_PARSED_TABLES", server.OrderedDict()),
        ):
            reference = {"question": "how many orders", "conversation_id": cid, "source_hash": "a" * 64}
            first, second = post(reference), post(reference)
            assert first[0] == 200 and first[1]["result"]["rows"] == [[2]] and second == first, (first, second)
            assert served[0] == [("orders", [[1, 2], [2, 5]])], served
            assert len(served) == 2 and parsed == ["orders"], "the same sheets are parsed once"
            # Each request checks the snapshot's hash first; its rows are read once, by the instance that has
            # not parsed them.
            assert reads == [False, True, False], reads
            status, body = post({**reference, "source_hash": "b" * 64})
            assert status == 409 and body["source_hash"] == "a" * 64, (status, body)
            # A replaced snapshot does not use up its jobId: the client's one re-send, naming the hash its new
            # upload returned, runs under the same jobId (it met the first request's recorded 409 before).
            from engine.request_replay import DurableResponseReplay
            jobs = _RequestJobs()
            with patch.object(server, "WORLD_REPLAY", DurableResponseReplay()), \
                    patch("engine.pg._pg", lambda: _RequestJobTransaction(jobs)):
                stale = post({**reference, "source_hash": "b" * 64, "jobId": "turn_7"})
                fresh = post({**reference, "jobId": "turn_7"})
            assert stale[0] == 409 and fresh[0] == 200 and fresh[1]["result"]["rows"] == [[2]], (stale, fresh)
            principal["value"] = ("sub-2", "uid-2")
            assert post(reference)[0] == 404, "another user's conversation does not exist"
            assert len(served) == 3, "the two questions and the re-send ran; the refused ones did not"
            assert written == [None, None, None], "the store's own sheets are not stored again"
    finally:
        httpd.shutdown()


def test_every_answer_carries_the_version_of_the_sheets_it_read():
    """The version of the conversation's sheets a request read (begin_analysis, under the conversation's lock, with the
    hash the request named) travels on the response: on an answer whose workbook is saved, on one whose workbook the
    account had no room for (its analysis dropped from the response: the version was then lost, and no rule could say
    the answer was stale), and on a retry that found the sheets cannot answer (a clarify, with no workbook). A request
    that names no analysis read no version and carries none."""
    import json
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import conversations, server

    cid = "c_" + "8" * 32
    stored = [{"name": "orders", "data": "id,amount\n1,2\n2,5\n"}]
    outcome = {"save": "kept", "answer": "rows"}
    began = []

    def begin(user_id, conversation_id, spec, question, **_kwargs):
        began.append(spec["slug"])
        return {"analysis_id": "a_" + "1" * 32, "slug": spec["slug"], "revision": 1, "dataset_version": 7,
                "action": "create", "stale": False, "decomposed": False}

    def complete(user_id, conversation_id, descriptor, question, response):
        if outcome["save"] == "full":
            raise conversations.QuotaExceeded("conversation storage is full")
        return {"analysis": descriptor}

    class Model:
        def serve(self, tables, question, conversation, as_of, **_kwargs):
            if outcome["answer"] == "cannot":
                return {"question": question, "result": None, "error": None, "clarify": True,
                        "reason": "the sheet holds no dates",
                        "check": {"state": "retried", "level": None, "answerable": False}}
            return {"question": question, "result": {"columns": ["n"], "rows": [[len(tables[0]["rows"])]]},
                    "error": None}

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    host, port = httpd.server_address[:2]

    def post(body):
        request = urllib.request.Request(
            f"http://{host}:{port}/api/reason", data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": "Bearer token", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        with (
            patch.object(server, "_verify_principal", lambda _token, conversation=None: ("sub-1", "uid-1")),
            patch.object(server, "stored_source", lambda *_args, tables=True: stored if tables else None),
            patch.object(server, "load_dataset_ops", lambda _conversation: []),
            patch.object(server, "resolve_conversation", lambda *_args: cid),
            patch.object(server.master, "relevant_tables", lambda *_args: {"tables": [], "warnings": []}),
            patch.object(server, "emitter", lambda *_args: (lambda *_a, **_k: None)),
            patch.object(server, "MODEL", Model()),
            patch.object(server, "_PARSED_TABLES", server.OrderedDict()),
            patch.object(server, "begin_analysis", begin),
            patch.object(server, "complete_analysis", complete),
            patch.object(server, "fail_analysis", lambda *_args: None),
        ):
            ask = {"question": "how many orders", "conversation_id": cid, "source_hash": "a" * 64,
                   "analysis": {"action": "create", "slug": "order_count"}}
            status, saved = post(ask)
            assert status == 200 and saved["dataset_version"] == 7 and saved["analysis"]["dataset_version"] == 7, saved
            outcome["save"] = "full"
            status, unsaved = post(ask)
            assert status == 200 and "analysis" not in unsaved and unsaved["persistence"]["status"] == "unsaved"
            assert unsaved["dataset_version"] == 7, "an answer whose workbook was not saved still says what it read"
            outcome["answer"] = "cannot"
            status, cannot = post(ask)
            assert status == 200 and cannot.get("clarify") and cannot["dataset_version"] == 7, cannot
            status, bare = post({key: value for key, value in ask.items() if key != "analysis"})
            assert status == 200 and "dataset_version" not in bare, bare
            assert began == ["order_count"] * 3
    finally:
        httpd.shutdown()


def test_the_catalog_read_refuses_a_replaced_snapshot_it_is_named():
    """The chat reads the analysis catalog at the start of every turn, naming the snapshot the turn asks on, which it
    may hold from its own cache (mcp_server/engine_client.py call_conversation_source): replaced since, the catalog read
    answers 409 with the stored hash, as /api/reason does, so a copy older than the store's never answers (the review,
    2026-12-17). Named nothing, or the snapshot the store holds, the catalog is listed as before."""
    import json
    import threading
    import urllib.error
    import urllib.parse
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import conversations, server

    cid, held = "c_" + "7" * 32, {"hash": "b" * 64}
    checked = []

    def stored_source(user_id, conversation_id, source_hash, *, tables=True):
        checked.append((user_id, conversation_id, source_hash, tables))
        if source_hash != held["hash"]:
            raise conversations.SourceChanged(held["hash"])
        return None

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    host, port = httpd.server_address[:2]

    def get(**params):
        request = urllib.request.Request(f"http://{host}:{port}/api/analyses?" + urllib.parse.urlencode(params),
                                         headers={"Authorization": "Bearer token"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        with (
            patch.object(server, "_verify_principal", lambda _token, conversation=None: ("sub-1", "uid-1")),
            patch.object(server, "stored_source", stored_source),
            patch.object(server, "list_analyses", lambda user_id, conversation_id: [{"analysis_id": "a_1"}]),
        ):
            status, body = get(conversation_id=cid, source_hash="a" * 64)
            assert status == 409 and body["source_hash"] == "b" * 64, (status, body)
            assert checked == [("sub-1", cid, "a" * 64, False)], checked
            assert get(conversation_id=cid, source_hash="b" * 64) == (200, {"analyses": [{"analysis_id": "a_1"}]})
            checked.clear()
            assert get(conversation_id=cid) == (200, {"analyses": [{"analysis_id": "a_1"}]})
            assert checked == [], "a catalog read naming no snapshot checks none"
    finally:
        httpd.shutdown()


def test_a_new_accounts_concurrent_first_requests_share_one_principal():
    """Regression for an OBSERVED 500 (2026-10-08, the Community launch test on a new account): the master
    lookup and the conversation sync both inserted the account's principal. The second collided on principal_id,
    which `ON CONFLICT (firebase_uid)` does not absorb, and raised UniqueViolation. The fake models PostgreSQL:
    a conflict target names the only unique key it absorbs."""
    from unittest.mock import patch

    import engine.pg as pg
    from engine import auth

    class UniqueViolation(Exception):
        pass

    rows = {"fb-uid-1": "google-sub-1"}   # the concurrent first request already inserted this row

    class Cursor:
        def __init__(self):
            self.found = None

        def execute(self, sql, params):
            if sql.startswith("INSERT"):
                uid, principal = params
                target = sql.split("ON CONFLICT", 1)[1]
                if "(firebase_uid)" in target and principal in rows.values() and uid in rows:
                    # PostgreSQL waits for the other insert, then checks principal_id: not the arbiter.
                    raise UniqueViolation('auth_principal_principal_id_key')
                rows.setdefault(uid, principal)
            else:
                self.found = (rows[params[0]],) if params[0] in rows else None

        def fetchone(self):
            return self.found

    class Connection:
        def cursor(self):
            return Cursor()

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    with patch.object(pg, "_pg", lambda: Connection()):
        assert auth._storage_principal("fb-uid-1", "google-sub-1") == "google-sub-1"
        # A brand-new account maps to its own subject, and a Firebase-only account to its uid.
        assert auth._storage_principal("fb-uid-2", "google-sub-2") == "google-sub-2"
        assert auth._storage_principal("fb-uid-3", None) == "fb-uid-3"


def _physical_import_metadata(row=2):
    return {"sourceSheet": "Original", "sourceRange": "A1:B4", "headerRow": 1,
            "sourceRows": {"encoding": "ranges", "count": 1, "ranges": [[0, row, 1]]},
            "columnBindings": [{"name": "id", "column": "A"}, {"name": "amount", "column": "B"}]}


def test_physical_import_metadata_survives_validation_storage_and_source_identity():
    from engine.conversations import _store_tables, source_snapshot_hash
    from engine.request_validation import validate_tables

    source = [{"name": "Data", "data": "id,amount\n1,2", "import": _physical_import_metadata()}]
    validated = validate_tables(source)
    stored = _store_tables(validated)
    assert stored[0]["import"]["sourceRows"]["ranges"] == [[0, 2, 1]]
    moved = [{**validated[0], "import": _physical_import_metadata(3)}]
    assert source_snapshot_hash(validated) != source_snapshot_hash(moved)
    # Descriptive metadata must not become a data-rewrite instruction.
    injected = [{**source[0], "import": {**source[0]["import"], "fill_missing_values": True}}]
    assert "fill_missing_values" not in validate_tables(injected)[0]["import"]


def test_a_sheets_rows_are_built_once_and_a_parse_no_one_keeps_is_not_copied():
    """A sheet's planner rows were built as a dict a row keyed by the header, then copied into lists (csv_table), and
    the server copied every row of a parse it does not keep (past _PARSED_TABLES_MAX_CELLS) before giving it to the
    request: 4.8 million cells' rows held twice at once, twice (DataBench test's 068_WorldBank_Awards,
    2026-12-21). Each row is built once, a list in the header's order, the table as it was; a parse past the cache is
    the request's own tables. Contrastive: a parse the cache keeps is still given as fresh copies."""
    import tracemalloc

    from engine import server
    import engine.tables as tables

    text = "Name,Team,Score,Day\n" + "".join(f"name {row},team {row % 7},{row}.5,2024-01-0{1 + row % 9}\n" for row in range(20000))
    tracemalloc.start()
    try:
        built = tables.csv_table(text, "t")
        held, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert built["columns"] == ["Name", "Team", "Score", "Day"] and len(built["rows"]) == 20000
    assert built["rows"][3] == ["name 3", "team 3", tables._typed("3.5"), "2024-01-04"], built["rows"][3]
    assert peak - held < held / 2, (peak - held, held)       # the reading's own lists alone: 0.30 of the table, 0.69 with a dict a row
    sheets = [{"name": "t", "data": text}]
    with patch.dict(server._PARSED_TABLES, {}, clear=True), patch.object(server, "_PARSED_TABLES_MAX_CELLS", 1000):
        real_table, made = server.sheet_table, []
        with patch.object(server, "sheet_table", lambda *args: made.append(real_table(*args)) or made[-1]):
            given = server._parsed_tables(sheets)
        assert given[0] is made[0] and given[0]["rows"] is made[0]["rows"] and not server._PARSED_TABLES
    with patch.dict(server._PARSED_TABLES, {}, clear=True):
        first, again = server._parsed_tables(sheets), server._parsed_tables(sheets)
        assert first[0]["rows"] == again[0]["rows"] == built["rows"] and first[0]["rows"] is not again[0]["rows"]
        assert first[0]["rows"][0] is not again[0]["rows"][0] and len(server._PARSED_TABLES) == 1


def test_parsed_table_cache_binds_source_positions_and_returns_fresh_metadata():
    from engine import server

    a = [{"name": "data", "data": "id,amount\n1,2", "import": _physical_import_metadata()}]
    b = [{**a[0], "import": _physical_import_metadata(3)}]
    with patch.dict(server._PARSED_TABLES, {}, clear=True):
        first = server._parsed_tables(a)
        second = server._parsed_tables(b)
        assert first[0]["rows"] == second[0]["rows"]
        assert first[0]["import"]["sourceRows"]["ranges"] != second[0]["import"]["sourceRows"]["ranges"]
        first[0]["import"]["sourceRows"]["ranges"][0][1] = 999
        assert server._parsed_tables(a)[0]["import"]["sourceRows"]["ranges"] == [[0, 2, 1]]
        wrong = [{**a[0], "import": {**a[0]["import"], "sourceRows": {"encoding": "ranges", "count": 2, "ranges": [[0, 2, 2]]}}}]
        try:
            server._parsed_tables(wrong)
        except RequestValidationError:
            pass
        else:
            raise AssertionError("a row map for different CSV rows entered the parsed source cache")


def test_a_blank_column_between_two_tables_reaches_the_compiler_as_a_gap():
    """The census workbook as the clients sent it at b57b802a: its tab holds state-to-state flows (A to D), a blank
    column, and the movers by state (F to L), and the importer named the blank column "Column E", so the sheet compiler
    found no gap and read one table of 2,704 lines with the 52 states' figures on its first lines. The importer
    (web/public/lib/workbook-import.js) sends such a column with an empty header cell and binds it by the name the
    engine gives that cell (engine/column_names.py canonical_columns: its place in the CSV, a clash shortened with it);
    the upload is accepted as the importer sends it, and the compiler cuts the two tables there. A map that binds the
    gap by its sheet letter, past column A, is not the CSV's own columns and is refused."""
    from engine import server
    from engine.program.catalog import Catalog
    from engine.sheet import compile_workbook, workbook_from_json

    def meta(range_, bindings):
        return {"sourceSheet": "S", "sourceRange": range_, "headerRow": 1,
                "sourceRows": {"encoding": "ranges", "count": 2, "ranges": [[0, 2, 2]]},
                "columnBindings": [{"name": name, "column": column} for name, column in bindings]}

    # as the importer sends them (web/tests/workbook_import.test.js pins the same CSV and map)
    beside = {"name": "flows", "data": "From,To,Estimate,,State,In-movers\nOhio,Iowa,12,,Ohio,40\nIowa,Ohio,7,,Iowa,33",
              "import": meta("A1:F3", [("From", "A"), ("To", "B"), ("Estimate", "C"), ("Column D", "D"), ("State", "E"), ("In-movers", "F")])}
    clash = {"name": "offset", "data": "State,Amount,Column D,,Region,Total\nCA,1,9,,West,5\nNY,2,8,,East,7",
             "import": meta("B1:G3", [("State", "B"), ("Amount", "C"), ("Column D [column C]", "D"), ("Column D [column D]", "E"),
                                      ("Region", "F"), ("Total", "G")])}
    with patch.dict(server._PARSED_TABLES, {}, clear=True):
        for sheet in (beside, clash):
            table = server._parsed_tables([sheet])[0]
            assert table["columns"] == [binding["name"] for binding in sheet["import"]["columnBindings"]], table["columns"]
        table = server._parsed_tables([beside])[0]
        assert table["grid"]["rows"][0][3] == "", "the gap reaches the compiler as an empty header cell"
        catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [table["grid"]]})))
        assert [[column.name for column in compiled.columns] for compiled in catalog.tables] == [["From", "To", "Estimate"], ["State", "In-movers"]], \
            [[column.name for column in compiled.columns] for compiled in catalog.tables]
        named = {**beside, "data": beside["data"].replace(",,State", ",Column D,State", 1)}     # as the importer sent it before
        grid = server._parsed_tables([named])[0]["grid"]
        assert len(Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [grid]}))).tables) == 1, \
            "a blank column named in the header hides the gap"
        lettered = {**clash, "import": meta("B1:G3", [("State", "B"), ("Amount", "C"), ("Column D [column C]", "D"), ("Column E", "E"),
                                                      ("Region", "F"), ("Total", "G")])}
        try:
            server._parsed_tables([lettered])
        except RequestValidationError:
            pass
        else:
            raise AssertionError("a map naming the gap by its sheet letter matched the CSV's columns")


def test_a_worksheet_as_wide_as_the_column_limit_is_read_and_one_column_more_is_refused():
    """The hospital workbook's tab of 354 columns (fresh dev FD-0278 to FD-0283) was refused by every client at 256
    columns, though the engine reads a table of any width (8c0c805d). The limit is MAX_UPLOAD_COLUMNS, half the 2,000
    columns SQLite holds, so every copy the request database keeps of a table, with the columns it adds, fits: a sheet
    of the limit is parsed with its import map, passes the engine's checks, is held by the request database and joined
    to itself (twice its columns). One column more is refused, as the clients refuse it
    (web/public/lib/upload-limits.js holds the same number)."""
    import sqlite3
    from engine import server
    from engine.column_names import column_letter
    from engine.prepared import RequestDatabase
    from engine.request_validation import MAX_UPLOAD_COLUMNS

    assert 2 * MAX_UPLOAD_COLUMNS <= sqlite3.connect(":memory:").getlimit(sqlite3.SQLITE_LIMIT_COLUMN)
    width = MAX_UPLOAD_COLUMNS
    names = [f"c{index}" for index in range(width)]
    data = "\n".join([",".join(names), ",".join(str(index) for index in range(width)),
                      ",".join(str(2 * index) for index in range(width))])
    sheet = {"name": "wide", "data": data,
             "import": {"sourceSheet": "S", "sourceRange": f"A1:{column_letter(width - 1)}3", "headerRow": 1,
                        "sourceRows": {"encoding": "ranges", "count": 2, "ranges": [[0, 2, 2]]},
                        "columnBindings": [{"name": name, "column": column_letter(index)} for index, name in enumerate(names)]}}
    with patch.dict(server._PARSED_TABLES, {}, clear=True):
        table = server._parsed_tables([sheet])[0]
    assert table["columns"] == names
    assert upload_shape_error([("wide", len(table["columns"]), len(table["rows"]))]) is None
    wider = sheet | {"data": "\n".join([",".join(names + ["one more"]), *data.split("\n")[1:]])}
    try:
        server._sheet_readings([wider])
        raise AssertionError("one column more is read")
    except RequestValidationError as error:
        assert (str(error), error.status_code) == (f"wide has too many columns; maximum is {MAX_UPLOAD_COLUMNS}", 413)

    database = RequestDatabase()
    try:
        connection = database.load({"wide": table}, [{"table": "wide", "name": name, "affinity": "INTEGER"} for name in names])
        joined = connection.execute('SELECT * FROM wide AS a JOIN wide AS b ON a."c1" = b."c1" ORDER BY a."c1"').fetchall()
        assert [len(row) for row in joined] == [2 * width, 2 * width]
        assert joined[1][width - 1] == 2 * (width - 1)
    finally:
        database.close()


def test_title_lines_over_a_header_reach_the_sheet_the_compiler_reads():
    """The lines over a header that name no column (a table's name, its period, the unit of its figures) come with the
    import record (web/public/lib/workbook-import.js), and the grid the sheet compiler reads holds them over the header
    as the sheet does: sent as a CSV, the Washington DOR's collections lost "Fiscal Years 2020 to 2024 ($000)", and
    "over 100 million dollars" could not be read as 100,000 in that table (fresh dev, 2026-12-02). They are bounded,
    their columns the record's own; they are stored with the snapshot and part of its identity; the planner's table is
    the same with them or without."""
    from engine import server
    from engine.conversations import _store_tables, source_snapshot_hash
    from engine.request_validation import (MAX_IMPORT_TITLE_CHARS, MAX_IMPORT_TITLE_LINES, RequestValidationError,
                                           validate_import_metadata, validate_tables)
    from engine.sheet import compile_workbook, workbook_from_json

    titles = [[1, [["A", "Fiscal Years 2020 to 2024 ($000)"]]], [3, [["A", "NET COLLECTIONS:"], ["B", "Table 2"]]]]
    sheet = {"name": "Data", "data": "id,amount\n1,2", "import": {**_physical_import_metadata(), "titles": titles}}
    table = server.sheet_table(sheet)
    plain = server.sheet_table({**sheet, "import": _physical_import_metadata()})
    assert (table["columns"], table["rows"]) == (plain["columns"], plain["rows"])
    assert table["grid"]["rows"] == [["NET COLLECTIONS:", "Table 2"], [], ["Fiscal Years 2020 to 2024 ($000)"],
                                     *plain["grid"]["rows"]], table["grid"]
    compiled = compile_workbook(workbook_from_json({"name": "", "tabs": [table["grid"]]}))
    read = [text for tab in compiled.tabs for one in tab.tables for _address, text in one.context.titles]
    assert "Fiscal Years 2020 to 2024 ($000)" in read and "NET COLLECTIONS:" in read, read
    stored = _store_tables(validate_tables([sheet]))
    assert stored[0]["import"]["titles"] == titles, stored
    assert source_snapshot_hash([sheet]) != source_snapshot_hash([{**sheet, "import": _physical_import_metadata()}])
    for wrong in ([[1, [["C", "a column the record does not hold"]]]], [[2, [["A", "far"]]], [1, [["A", "near"]]]],
                  [[1, [["A", ""]]]], [[1, [["A", "x" * (MAX_IMPORT_TITLE_CHARS + 1)]]]], [[65, [["A", "too far"]]]],
                  [[at, [["A", "a line"]]] for at in range(1, MAX_IMPORT_TITLE_LINES + 2)], [[1, [["A", "a"], ["A", "b"]]]], [],
                  [[1, [[["A"], "a list for a column"]]]], [[1, [[{}, "an object for one"]]]]):       # raised a TypeError
        try:
            validate_import_metadata({**_physical_import_metadata(), "titles": wrong})
        except RequestValidationError:
            continue
        raise AssertionError(f"import titles accepted: {wrong!r:.120}")


def test_an_imported_sheets_grid_is_built_once():
    """A sheet whose import record carries title lines or cell indents had its grid built without them and then again
    with them (engine/server.py sheet_table): two grids of every cell held at once (2026-12-21). The
    grid is built once, with the record (engine/tables.py csv_table's imported), and is the grid it was; a record
    holding neither, and no record, give the grid as before. Negative: a record the table refuses is refused."""
    from engine import server
    import engine.tables as tables
    from engine.request_validation import RequestValidationError

    levels = [[0, 1, 1], [1, 2, 1]]
    sheet = {"name": "Data", "data": "id,amount\n1,2\n3,4", "import": {**_physical_import_metadata(), "indentLevels": levels}}
    sheet["import"]["sourceRows"] = {"encoding": "ranges", "count": 2, "ranges": [[0, 2, 2]]}
    plain_record = {key: value for key, value in sheet["import"].items() if key != "indentLevels"}
    built, real_grid = [], tables.table_grid

    def counted(*args, **kwargs):
        built.append(args[0])
        return real_grid(*args, **kwargs)

    for each, record in ((sheet, sheet["import"]), ({**sheet, "import": plain_record}, plain_record), ({"name": "Data", "data": sheet["data"]}, None)):
        built.clear()
        with patch.object(tables, "table_grid", counted), patch.object(server, "table_grid", counted, create=True):
            table = server.sheet_table(each)
        assert built == ["Data"], built
        validated = None if record is None else table["import"]
        assert table["grid"] == real_grid("Data", each["data"], imported=validated), (table["grid"], record)
        assert (table["columns"], table["rows"]) == (["id", "amount"], [[1, 2], [3, 4]]) and ("import" in table) == (record is not None)
    assert server.sheet_table(sheet)["grid"]["rowIndents"] == [[1, 3], [2, 6]]
    assert server.sheet_table({**sheet, "import": plain_record})["grid"] == real_grid("Data", sheet["data"]), "a record of neither is no grid's"
    wrong = {**sheet, "import": {**sheet["import"], "sourceRows": {"encoding": "ranges", "count": 2, "ranges": [[0, 2, 9]]}}}
    try:
        server.sheet_table(wrong)
    except RequestValidationError:
        pass
    else:
        raise AssertionError("a record the table refuses was taken")


def test_a_labels_indent_reaches_the_sheet_the_compiler_reads():
    """A sheet says which line stands under which by indenting its labels: "  OECD Americas" under "OECD", "    Canada"
    under that. The CSV every client sends keeps the spaces a label begins with, and every reader of its cells dropped
    them, so the sheet compiler was given a flat list (the EIA's energy consumption by region, fresh dev, 2026-12-04).
    The grid carries each line's indent (engine/tables.py table_grid, rowIndents): the spaces its first filled cell
    begins with, and three characters for each level of the cell indent an import record carries (an Excel cell's
    alignment indent, which no text holds). The planner's table is the same with them or without; the record's levels
    are bounded and stored with the snapshot."""
    from engine import server
    from engine.conversations import _store_tables
    from engine.request_validation import RequestValidationError, validate_import_metadata, validate_tables
    from engine.sheet import compile_workbook, workbook_from_json
    from engine.tables import table_grid

    text = "Region,2015,2020\nOECD,,\n  OECD Americas,121.9,124.4\n    United States,97.5,100.2\n    Canada,24.4,24.2\n  OECD Europe,79.8,80.5\n,,\nNon-OECD,,\n  Africa,22.7,24.2\n"
    grid = table_grid("energy", text)
    assert grid["rowIndents"] == [[2, 2], [3, 4], [4, 4], [5, 2], [8, 2]], grid
    assert grid["rows"][3] == ["United States", 97.5, 100.2], "the cells are read as before"
    assert "rowIndents" not in table_grid("flat", "a,b\nx,1\ny,2\n")
    assert table_grid("quoted", 'a,b\n"  x, y",1\nz, "p,q"\n').get("rowIndents") == [[1, 2]], "a space before a quoted cell is no indent of the line"
    compiled = compile_workbook(workbook_from_json({"name": "", "tabs": [grid]}))
    table = compiled.tabs[0].tables[0]
    sections = {line.label: line.section for line in [*table.lines, *table.printed]}
    assert sections["Canada"][-1] == "OECD Americas" and sections["United States"][-1] == "OECD Americas", sections
    levels = [[0, 1, 1], [1, 2, 1]]
    sheet = {"name": "Data", "data": "id,amount\n1,2\n3,4", "import": {**_physical_import_metadata(), "indentLevels": levels}}
    sheet["import"]["sourceRows"] = {"encoding": "ranges", "count": 2, "ranges": [[0, 2, 2]]}
    table = server.sheet_table(sheet)
    plain = server.sheet_table({**sheet, "import": {key: value for key, value in sheet["import"].items() if key != "indentLevels"}})
    assert (table["columns"], table["rows"]) == (plain["columns"], plain["rows"])
    assert table["grid"]["rowIndents"] == [[1, 3], [2, 6]] and "rowIndents" not in plain["grid"], table["grid"]
    assert _store_tables(validate_tables([sheet]))[0]["import"]["indentLevels"] == levels
    run = {**sheet, "import": {**sheet["import"], "indentLevels": [[0, 2, 5]]}}      # a run past the sheet's last line ends with it
    assert server.sheet_table(run)["grid"]["rowIndents"] == [[1, 6], [2, 6]]
    for wrong in ([], [[0, 0, 1]], [[0, 251, 1]], [[1, 1, 1], [0, 1, 1]], [[0, 1, 2], [1, 2, 1]], [[-1, 1, 1]], [[0, 1]], [[0, 1, 0]],
                  [["0", 1, 1]], [[0, 1.5, 1]], [[0, 1, True]], [[1_048_576, 1, 1]], [[0, 1, 1_048_577]], "levels"):
        try:
            validate_import_metadata({**sheet["import"], "indentLevels": wrong})
        except RequestValidationError:
            continue
        raise AssertionError(f"import indent levels accepted: {wrong!r:.120}")


def test_what_a_number_format_shows_reaches_the_sheet_the_compiler_reads():
    """A rent typed as 85 and shown as "$85.00" reached the engine as 85, for a CSV holds a cell's digits: 10 of 83 real
    workbooks show their currency by the number format alone, and "what is the total in euros?" found nothing that said what
    the rents were in (2026-12-29). The import record carries what a format shows on either side of the numbers of a run of
    lines, the grid gives it to the compiler, and each cell of a number holds it. The table's rows, its kinds and its
    figures are the same with it or without; it is bounded, stored with the snapshot, and kept of a sheet edited in the app,
    whose record holds no row map."""
    from engine import server
    from engine.conversations import _store_tables
    from engine.request_validation import MAX_IMPORT_BESIDE_CHARS, RequestValidationError, validate_import_metadata, validate_tables
    from engine.sheet import compile_workbook, workbook_from_json
    from engine.sheet.payload import tab_from_json, tab_hash

    shown = [["B", "$", "", [[0, 2], [3, 9]]], ["B", "", " kr", [[2, 1]]]]
    record = {**_physical_import_metadata(), "titles": [[2, [["A", "Rents"]]]], "besideNumbers": shown}
    record |= {"sourceRange": "A1:B6", "sourceRows": {"encoding": "ranges", "count": 5, "ranges": [[0, 2, 5]]}}
    sheet = {"name": "Data", "data": "id,amount\nA1,85\nA2,155\nA3,700\nA4,free\nA5,90", "import": record}
    bare = {**sheet, "import": {key: value for key, value in record.items() if key != "besideNumbers"}}
    table, plain = server.sheet_table(sheet), server.sheet_table(bare)
    assert (table["columns"], table["rows"]) == (plain["columns"], plain["rows"])
    assert table["grid"]["besideNumbers"] == [[1, "$", "", [[3, 2], [6, 9]]], [1, "", " kr", [[5, 1]]]], table["grid"]
    assert {key: value for key, value in table["grid"].items() if key != "besideNumbers"} == plain["grid"]
    read, without = (compile_workbook(workbook_from_json({"name": "", "tabs": [one["grid"]]})).tabs[0].tables[0] for one in (table, plain))
    cells = [line.cells[1] for line in read.lines]
    assert [(cell.value, cell.beside, cell.wrote) for cell in cells] == [
        (85.0, ("$", ""), "$"), (155.0, ("$", ""), "$"), (700.0, ("", " kr"), " kr"), ("free", None, "free"), (90.0, ("$", ""), "$")], cells
    assert [(cell.value, cell.kind) for cell in cells] == [(line.cells[1].value, line.cells[1].kind) for line in without.lines]
    assert [(column.name, column.kind, column.unit) for column in read.columns] == [(column.name, column.kind, column.unit) for column in without.columns]
    assert [line.cells[1].wrote for line in without.lines] == ["", "", "", "free", ""]
    tabs = [tab_from_json(one["grid"]) for one in (table, plain)]
    assert tab_hash(tabs[0]) != tab_hash(tabs[1]) and not tabs[1].beside
    assert _store_tables(validate_tables([sheet]))[0]["import"]["besideNumbers"] == shown
    unplaced = {key: value for key, value in record.items() if key not in ("sourceRows", "sourceRange", "titles")}
    edited = server.sheet_table({**sheet, "data": sheet["data"] + "\nA6,45", "import": unplaced})
    assert edited["grid"]["besideNumbers"][1] == [1, "", " kr", [[3, 1]]] and "sourceRows" not in edited["import"], edited["grid"]
    for wrong in ([], "$", [["C", "$", "", [[0, 1]]]], [["B", "", "", [[0, 1]]]], [["B", "$", "", []]], [["B", "$", [[0, 1]]]], [["B", 1, "", [[0, 1]]]],
                  [["B", "x" * (MAX_IMPORT_BESIDE_CHARS + 1), "", [[0, 1]]]], [["B", "$", "", [[1, 1], [0, 1]]]], [["B", "$", "", [[0, 2], [1, 1]]]],
                  [["B", "$", "", [[0, 0]]]], [["B", "$", "", [[-1, 1]]]], [["B", "$", "", [[0, True]]]], [["B", "$", "", [[0, 1_048_577]]]], [[["B"], "$", "", [[0, 1]]]]):
        try:
            validate_import_metadata({**record, "besideNumbers": wrong})
        except RequestValidationError:
            continue
        raise AssertionError(f"import number texts accepted: {wrong!r:.120}")


def test_a_sheet_with_a_row_or_a_column_typed_in_the_app_keeps_what_it_is_read_by():
    """A person adds a row or a column to an uploaded sheet on the chat page: its record can name no place in the file
    for it, and the row map of the file refused every question after it (2026-12-24). The page sends the record
    without the map (web/public/lib/workbook.js editedSheet), and the title lines and cell indents reach the compiler
    as before; its column map names the file's columns, the first ones. With neither, it is the display-only record
    of before, kept by no one. A record with a map is held to the sheet's rows and columns as before."""
    from engine import server
    from engine.conversations import _store_tables, source_snapshot_hash
    from engine.request_validation import RequestValidationError, validate_import_metadata, validate_tables

    placed = {**_physical_import_metadata(), "titles": [[1, [["B", "in $000"]]]], "indentLevels": [[0, 2, 1]]}
    unplaced = {key: value for key, value in placed.items() if key not in ("sourceRows", "sourceRange")}
    sheet = {"name": "Data", "data": "id,amount\n1,2\n3,4", "import": unplaced}
    wider = {**sheet, "data": "id,amount,column 3\n1,2,x\n3,4,y"}
    for edited, columns in ((sheet, ["id", "amount"]), (wider, ["id", "amount", "column 3"])):
        table = server.sheet_table(edited)
        assert table["columns"] == columns and len(table["rows"]) == 2, table
        assert table["grid"]["rows"][0] == ["", "in $000"] and table["grid"]["rowIndents"] == [[2, 6]], table["grid"]
        assert "sourceRows" not in table["import"] and table["import"]["sourceRange"] is None, table["import"]
        stored = _store_tables(validate_tables([edited]))
        assert stored[0]["import"]["titles"] == placed["titles"] and stored[0]["import"]["indentLevels"] == placed["indentLevels"]
        assert source_snapshot_hash(validate_tables([edited])) != source_snapshot_hash([{**edited, "import": None}])
    bare = {key: value for key, value in unplaced.items() if key not in ("titles", "indentLevels")}
    assert validate_import_metadata(bare) is None
    for refused in ({**sheet, "import": placed}, {**wider, "import": placed}, {**sheet, "data": "amount,id\n1,2"}, {**sheet, "data": "id\n1"}):
        try:
            server.sheet_table(refused)
        except RequestValidationError:
            continue
        raise AssertionError(f"a record that does not fit its sheet was read: {refused!r:.160}")


def test_every_client_reads_the_one_upload_limits_definition():
    """web/public/lib/upload-limits.js is the upload limits' one definition (2026-12-20): the engine and
    the chat service read its JSON (engine/request_validation.py), the page, its import worker and the Excel task pane
    load the file, and the Sheets add-on's script, which loads no file of the page's, is given them by the sidebar on
    each call that reads or sends the sheet (sheets-addon/tests/addon.test.js). Until then the engine, the file and
    Code.js each held a copy. The numbers stay 1,000,000 cells and 30 MB until Cloud Run measures large files: gzip
    shortens a sheets upload and raises no limit. The support page states them to the person (its "20 MB of text"
    outlived the 30 MiB body since 2026-12-17), and both images carry the file the engine reads at import."""
    import json
    import re
    from pathlib import Path

    import engine.request_validation as limits
    root = Path(__file__).resolve().parents[1]
    text = (root / "web/public/lib/upload-limits.js").read_text(encoding="utf-8")
    held = json.loads(re.search(r"/\*LIMITS\*/(.*?)/\*END LIMITS\*/", text, re.S)[1])
    assert held == limits.UPLOAD_LIMITS, held
    assert (limits.MAX_TABLES, limits.MAX_UPLOAD_COLUMNS, limits.MAX_UPLOAD_CELLS, limits.MAX_REQUEST_BYTES,
            limits.MAX_SYNC_BYTES, limits.MAX_TABLE_TOTAL_CHARS, limits.MAX_QUESTION_CHARS, limits.MAX_HISTORY_ITEMS,
            limits.MAX_HISTORY_CHARS, limits.MAX_IMPORT_TITLE_LINES, limits.MAX_IMPORT_TITLE_CELLS,
            limits.MAX_IMPORT_TITLE_CHARS) == (
        held["sheets"], held["columns"], held["cells"], held["requestBytes"], held["syncBytes"], held["totalChars"],
        held["questionChars"], held["historyItems"], held["historyChars"], held["titles"]["lines"],
        held["titles"]["cells"], held["titles"]["chars"])
    assert (held["sheets"], held["columns"], held["cells"]) == (8, 1_000, 1_000_000), held
    assert held["requestBytes"] == held["syncBytes"] == held["textBytes"] == held["totalChars"] == 30 * 1024 * 1024, \
        "no limit is raised before Cloud Run measures large files; a text file, one table, may fill one body"
    assert not {"rows", "tableChars"} & set(held), "a tab's rows and a table's characters have no limit of their own"
    page = (root / "web/public/support.html").read_text(encoding="utf-8")
    said = re.findall(r"up to ([\d,]+)\s+columns,\s+([\d,]+)\s+cells\s+and\s+(\d+)\s+MB\s+of\s+text\s+in\s+all", page)
    assert len(said) == 2 and {tuple(int(figure.replace(",", "")) for figure in figures) for figures in said} == {
        (held["columns"], held["cells"], held["requestBytes"] // (1024 * 1024))}, said
    addon = (root / "sheets-addon/Code.js").read_text(encoding="utf-8")
    assert not re.search(r"GRID_LIMITS|REQUEST_LIMITS|REQUEST_BYTES|1000000|30 \* 1024", addon), \
        "the add-on's script holds no copy of a limit"
    assert 'src="https://chat.prereasoner.com/lib/upload-limits.js"' in (root / "web/public/office/sheets/sidebar.html").read_text(
        encoding="utf-8")
    assert "import '../../lib/upload-limits.js';" in (root / "web/public/office/excel/host.js").read_text(encoding="utf-8")
    for image in ("Dockerfile", "Dockerfile.orchestrator"):
        lines = (root / image).read_text(encoding="utf-8").splitlines()
        copy = [at for at, line in enumerate(lines)
                if line == "COPY web/public/lib/upload-limits.js /app/web/public/lib/upload-limits.js"]
        assert len(copy) == 1, image
        checks = [at for at, line in enumerate(lines) if line.startswith("RUN python -m mcp_server.healthcheck")]
        assert all(copy[0] < at for at in checks), f"{image} carries the limits before its image is checked"


def test_a_gzip_body_expands_in_pieces_within_its_bound_and_only_a_sheets_upload_may_send_one():
    """Section 25, K4 (2026-12-20): a sheets upload (POST /api/conversation/sync) alone may travel gzip-compressed
    (web/public/lib/upload-limits.js syncBody). Its body is read in pieces and expanded no further than its bound: a
    small body that expands past it is refused (413) once it does, never held whole; a second member, a cut or corrupt
    body, or one followed by other bytes is refused (400); two encodings stacked, one the route does not take, or gzip
    on any other route, 415. The chat service passes a sheets upload's gzip body on as it came and refuses any other
    encoded body (orchestrator/server.py _proxy_api)."""
    import gzip
    import json
    import random
    from email.message import Message

    from engine.request_limits import body_encoding

    def headers(*encodings):
        message = Message()
        for encoding in encodings:
            message["Content-Encoding"] = encoding
        return message

    assert body_encoding(headers()) == body_encoding(headers("identity")) == ""
    assert body_encoding(headers("gzip"), gzip=True) == body_encoding(headers("GZip"), gzip=True) == "gzip"
    assert body_encoding({"content-encoding": "gzip"}, gzip=True) == "gzip"
    for refused, sync in ((("gzip",), False), (("gzip", "gzip"), True), (("gzip, gzip",), True), (("br",), True),
                          (("deflate",), True)):
        try:
            body_encoding(headers(*refused), gzip=sync)
            raise AssertionError(refused)
        except JSONBodyError as exc:
            assert exc.status_code == 415, refused

    def read(raw, expanded, travel=1 << 20):
        return read_json_object(BytesIO(raw), str(len(raw)), travel, encoding="gzip", expanded_bytes=expanded)

    rng = random.Random(20261220)
    for size in (0, 1, 1000, 65_535, 65_536, 300_000):
        value = {"data": "".join(rng.choice("ab,\n\u00e9\u20ac") for _ in range(size))}
        plain = json.dumps(value).encode()
        packed = gzip.compress(plain, compresslevel=rng.choice((1, 6, 9)))
        assert read(packed, len(plain)) == value, size
        try:
            read(packed, len(plain) - 1)
            raise AssertionError(size)
        except JSONBodyError as exc:
            assert exc.status_code == 413, size
    bomb = gzip.compress(b'{"data":"' + b"x" * 50_000_000 + b'"}')
    assert len(bomb) < 100_000
    try:
        read(bomb, 1_000_000)
        raise AssertionError("a small body expanding past its bound is read")
    except JSONBodyError as exc:
        assert exc.status_code == 413
    one = gzip.compress(b'{"a":1}')
    for broken in (one + gzip.compress(b'{"b":2}'), one + b"x", one[:-4], one[:10] + bytes([one[10] ^ 0xFF]) + one[11:],
                   b"not gzip"):
        try:
            read(broken, 1000)
            raise AssertionError(broken)
        except JSONBodyError as exc:
            assert exc.status_code == 400, broken
    try:
        read_json_object(BytesIO(one), str(len(one)), 4, encoding="gzip", expanded_bytes=1000)
        raise AssertionError("the body as it travels is bounded too")
    except JSONBodyError as exc:
        assert exc.status_code == 413

    # The chat service: a sheets upload's gzip body goes on to the engine as it came, with its encoding; any other
    # route's encoded body is refused before anything is sent on.
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from orchestrator import server

    sent = []

    class Reply:
        status_code, content, headers = 200, b'{"ok": true}', {"content-type": "application/json"}

    def engine(method, url, content=None, headers=None, timeout=None):
        sent.append((url, content, dict(headers or {})))
        return Reply()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(path, body, **extra):
        request = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}{path}", data=body, method="POST",
                                         headers={"Authorization": "Bearer t", "Content-Type": "application/json", **extra})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    try:
        with patch.object(server.httpx, "request", engine), patch.object(server.config, "ENGINE_BASE_URL", "http://engine"):
            assert post("/api/conversation/sync", one, **{"Content-Encoding": "gzip"}) == 200
            assert post("/api/conversation/sync", b'{"a":1}') == 200
            assert post("/api/reference", one, **{"Content-Encoding": "gzip"}) == 415
            assert post("/api/conversation/sync", one, **{"Content-Encoding": "br"}) == 415
    finally:
        httpd.shutdown()
    assert [(url, content, headers.get("content-encoding")) for url, content, headers in sent] == [
        ("http://engine/api/conversation/sync", one, "gzip"), ("http://engine/api/conversation/sync", b'{"a":1}', None)], sent


def test_a_sheets_csv_is_read_a_line_at_a_time_as_it_was():
    """An uploaded sheet's CSV was read through io.StringIO, which holds the whole text again at four bytes a character
    (386 MB for the 96 million characters of DataBench test's 068_WorldBank_Awards), and the grid's indents read every
    cell a second time, held whole (2026-12-21). Both read the text a line at a time now (_csv_lines):
    on any CSV the cells, the stripped reading and the line indents are the ones the whole-text reading gave; and
    neither holds a copy of the text or a second reading of its cells."""
    import csv
    import io
    import random
    import tracemalloc

    import engine.tables as tables

    def indents_as_they_were(csv_text, cells):
        out = {}
        spaced = list(csv.reader(io.StringIO(csv_text)))
        if len(spaced) == len(cells):
            for at, (row, kept) in enumerate(zip(spaced, cells)):
                first = next((value for value in row if value.strip()), None) if len(row) == len(kept) else None
                if first is not None and first[0] in " \u00a0":
                    out[at] = len(first) - len(first.lstrip(" \u00a0"))
        return out

    def outcome(read):      # the cells, or the error the CSV reader raises (a lone carriage return in an unquoted cell)
        try:
            return "cells", read()
        except csv.Error as error:
            return "error", str(error)

    rng = random.Random(25_21)
    pieces = ["a", "b", "1", " ", "  ", ",", ", ", "\n", "\n", "\r\n", "\r", '"', '"x, y"', '"p\nq"', " \"z\"", "\t",
              "\u00a0", "\u00e9", "\u2028", "\n  OECD", ",\u00a0b"]
    for case in range(4000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 40)))
        if rng.random() < 0.3:
            text = rng.choice([" ", "\n", "\t", "\u00a0", ""]) + text + rng.choice([" ", "\n", "\r\n", "\u00a0", ""])
        read = outcome(lambda: tables.read_csv(text))
        assert read == outcome(lambda: list(csv.reader(io.StringIO(text), skipinitialspace=True))), (case, text)
        assert outcome(lambda: tables._row_reading(text, None)) == \
            outcome(lambda: list(csv.reader(io.StringIO(text.strip()), skipinitialspace=True))), (case, text)
        if read[0] == "cells":
            assert outcome(lambda: tables._line_indents(text, read[1], None)) == outcome(lambda: indents_as_they_were(text, read[1])), (case, text)
    # negative: a line too many or too few on the spaced reading reads no spaces, as before
    assert tables._line_indents("a\n  b\n", [["a"]], None) == {} and tables._line_indents("a\n  b\n", [["a"], ["b"], ["c"]], None) == {}
    # the reading holds no copy of the text, and the indents no second reading of the cells
    text = "".join(f"  label {row}, {row}, x y {row}, \u00e9t\u00e9\n" for row in range(20000))
    tracemalloc.start()
    try:
        cells = tables.read_csv(text)
        held, peak = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        indents = tables._line_indents(text, cells, None)
        after, indent_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak - held < len(text), (peak - held, len(text))
    assert indents and indent_peak - after < len(text), (indent_peak - after, len(text))


def test_a_sheets_blank_lines_count_and_the_ones_after_its_last_line_are_not_read():
    """The review of 2026-12-25: an upload's cells were counted on its filled lines alone, and its grid built every line,
    so two rows of 1,000 columns with 2,000 lines of commas between them passed as 2,000 cells and were 2,000,000. The
    blank lines between a sheet's lines set its blocks apart and stay in the grid, so they count; the ones after its last
    filled line say nothing and are not in it."""
    import tracemalloc

    import engine.server as engine_server
    import engine.tables as tables

    header, row = ",".join(f"c{at}" for at in range(1000)), ",".join("1" for _ in range(1000))
    sparse = {"name": "sparse", "display_name": "Sparse", "data": header + "\n" + row + "\n" + ("," * 999 + "\n") * 2000 + row}
    built = []
    with patch.object(engine_server, "csv_table", lambda *args, **kwargs: built.append(args)):
        try:
            engine_server._parsed_tables([sparse])
            raise AssertionError("2,002,000 cells were let through")
        except RequestValidationError as exc:
            assert exc.status_code == 413 and "too many cells" in str(exc), exc
    assert not built, "refused before a row is built"
    text = "item,amount\na,1\n\n,\nb,2\n" + ",\n" * 5 + "\n\n"
    [table] = engine_server._parsed_tables([{"name": "kept", "display_name": "Kept", "data": text}])
    assert [["" if cell is None else cell for cell in line] for line in table["grid"]["rows"]] == \
        [["item", "amount"], ["a", 1.0], [], ["", ""], ["b", 2.0]], table["grid"]["rows"]
    assert tables.csv_shape(text) == (2, 4) and len(table["rows"]) == 2
    # an indent an import record states for a blank line at the sheet's end is no line of the grid
    grid = tables.table_grid("t", "a\n  b\n,\n", imported={"indentLevels": [[0, 1, 2]]})
    assert len(grid["rows"]) == 2 and [at for at, _indent in grid["rowIndents"]] == [1], grid
    # millions of empty lines are read without a list for each
    empty = "a\n1" + "\n" * 1_000_000
    tracemalloc.start()
    try:
        assert tables.csv_shape(empty) == (1, 1)
        _held, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 20_000_000, peak


def test_a_sheets_csv_is_read_once_and_its_cells_counted_before_any_row_is_built():
    """Section 25, K4 (2026-12-20): an uploaded sheet's CSV was read two or three times over (its rows, its grid, the
    stripped text again), and its cells were counted on the built rows, so a workbook past the limit was built whole
    before it was refused. One reading now feeds its rows, its grid and its shape: on any CSV the rows are the ones the
    stripped reading gives, and the shape is what the built sheet holds, its columns by its grid's lines under the
    first; past the cells or columns, the upload is refused (413) before a row is built, and an upload within them reads
    each sheet's CSV once."""
    import random

    import engine.server as engine_server
    import engine.tables as tables
    import engine.request_validation as request_validation

    rng = random.Random(25_4)
    pieces = ["a", "b", "1", "2.5", " ", "  ", ",", ",", "\n", "\n", "\r\n", '"', '"x, y"', "'q'", "\t", "\u00a0",
              "\u00e9", "-3", "25%", "\n\n"]
    for case in range(4000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 40)))
        if rng.random() < 0.3:
            text = rng.choice([" ", "\n", "\t", "\u00a0", ""]) + text + rng.choice([" ", "\n", "\r\n", "\u00a0", ""])
        cells = tables.read_csv(text)
        assert tables.parse_rows(text, cells) == tables.parse_rows(text), (case, text)
        header, rows = tables.parse_rows(text)
        width = len(header)
        assert all(len(row) == width for row in rows) and bool(header) == bool(rows), (case, text)
        built = tables.csv_table(text, "t")
        lines = built["grid"]["rows"]
        assert not lines or any(str(cell).strip() for cell in lines[-1]), (case, text)
        shape = (width, len(lines) - 1) if rows else (0, 0)
        assert tables.csv_shape(text, cells) == shape == tables.csv_shape(text) and shape[1] >= len(rows), (case, text, shape, len(rows))
        assert tables.csv_table(text, "t", cells) == built, (case, text)
        with patch.object(request_validation, "MAX_UPLOAD_CELLS", 3), patch.object(request_validation, "MAX_UPLOAD_COLUMNS", 2):
            assert request_validation.upload_shape_error([("t", *shape)]) == \
                request_validation.upload_shape_error([("t", *tables.csv_shape(text, cells))]), (case, text)

    built = []
    real_csv_table = tables.csv_table

    def counted_table(*args, **kwargs):
        built.append(args[1])
        return real_csv_table(*args, **kwargs)

    readings = []
    real_reader = tables._csv.reader

    class Csv:
        field_size_limit = staticmethod(tables._csv.field_size_limit)

        @staticmethod
        def reader(*args, **kwargs):
            readings.append(1)
            return real_reader(*args, **kwargs)

    sheets = [{"name": "orders", "data": "id,amount,region\n1,15,north\n2,20,south\n"},
              {"name": "notes", "data": "note,day\nkeep,mon\n"}]
    with patch.object(engine_server, "csv_table", counted_table), patch.object(tables, "_csv", Csv), \
            patch.dict(engine_server._PARSED_TABLES, clear=True):
        with patch.object(request_validation, "MAX_UPLOAD_CELLS", 7):
            try:
                engine_server._parsed_tables(sheets)
                raise AssertionError("a workbook past its cells is built")
            except RequestValidationError as exc:
                assert exc.status_code == 413 and "too many cells" in str(exc), exc
        assert not built and len(readings) == 2, (built, readings)
        with patch.object(request_validation, "MAX_UPLOAD_COLUMNS", 2):
            try:
                engine_server._sheet_readings(sheets)
                raise AssertionError("a sheet past its columns is read on")
            except RequestValidationError as exc:
                assert exc.status_code == 413 and "orders has too many columns" in str(exc), exc
        readings.clear()
        parsed = engine_server._parsed_tables(sheets)
        assert [table["name"] for table in parsed] == ["orders", "notes"] and built == ["orders", "notes"]
        assert len(readings) == 2, f"each sheet's CSV is read once, not {len(readings)} times for two sheets"


def test_a_requests_tables_are_bounded_by_its_body_alone():
    """DataBench's TripAdvisor (20,000 reviews, 22,984,378 characters, about 23.5 MB as the page sends it) was refused by
    the request's 20,000,000 characters though its body fits the 30 MiB the engine and the chat read (the ninth outside
    review, 2026-12-16; B0). One number bounds a request: its body's bytes, engine.request_validation MAX_REQUEST_BYTES,
    which both servers read and the tables' characters equal, each character being at least one byte."""
    import engine.server as engine_server
    import orchestrator.server as chat_server
    from engine.request_validation import MAX_REQUEST_BYTES
    assert engine_server.MAX_BODY == chat_server.MAX_BODY == MAX_REQUEST_BYTES == MAX_TABLE_TOTAL_CHARS == 30 * 1024 * 1024
    reviews = "author,review\n" + "a,\"" + "r" * 22_984_000 + "\"\n"
    assert [sent["name"] for sent in validate_tables([{"name": "tripadvisor", "data": reviews}])] == ["tripadvisor"]


def test_physical_columns_obey_excel_bounds_even_without_a_declared_range():
    from engine.request_validation import RequestValidationError, validate_import_metadata

    meta = _physical_import_metadata()
    meta.pop("sourceRange")
    meta["columnBindings"][1]["column"] = "XFD"
    assert validate_import_metadata(meta)["columnBindings"][1]["column"] == "XFD"
    for column in ("XFE", "ZZZ"):
        meta["columnBindings"][1]["column"] = column
        try:
            validate_import_metadata(meta)
        except RequestValidationError:
            pass
        else:
            raise AssertionError("out-of-sheet physical address was accepted without sourceRange")


def test_a_describe_says_what_the_sheets_hold_and_answers_nothing():
    """The chat's question about the sheets themselves (orchestrator.py prereasoner_sheets) reaches the engine as a
    describe: the engine says what each uploaded sheet holds on the conversation the question belongs to, minting one as
    a first question does, and no question is served. A describe records no answer, so it carries nothing to record."""
    import json
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import server
    from mcp_server import engine_client

    base = {"question": "what's in my sheets?", "tables": [{"name": "Sales (US)", "data": "Region,Amount\nEast,1\n"}],
            "describe": True}
    assert validate_reason_request(base)["describe"] is True
    assert validate_reason_request({key: value for key, value in base.items() if key != "describe"})["describe"] is False
    for extra in ({"describe": "yes"}, {"retry": True}, {"analysis": {"action": "create", "slug": "sheets"}},
                  {"prefetch": True, "conversation_id": "c_" + "7" * 32}):
        try:
            validate_reason_request({**base, **extra})
            raise AssertionError(f"accepted a describe with {extra}")
        except RequestValidationError:
            pass

    told = []

    def sheets_held(tables, uploaded, conversation):
        told.append(([table["name"] for table in tables], uploaded, conversation))
        return [{"sheet": tables[0]["display_name"], "tables": [{"title": None, "rows": 1, "columns": ["Region", "Amount"]}]}]

    class Model:
        def serve(self, *_args, **_kwargs):
            raise AssertionError("a describe is not a question to serve")

    cid = "c_" + "5" * 32
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    reference = {"name": "tiers", "columns": ["Tier"], "rows": [["Gold"]]}
    try:
        with (
            patch.object(server, "_verify_principal", lambda _token, conversation=None: ("sub-1", "uid-1")),
            patch.object(server, "resolve_conversation", lambda *_args: cid),
            patch.object(server.master, "relevant_tables", lambda *_args: {"tables": [reference], "warnings": []}),
            patch.object(server, "ENRICHMENT", None),
            patch.object(server, "MODEL", Model()),
            patch.object(server, "sheets_held", sheets_held),
        ):
            request = urllib.request.Request(
                f"http://127.0.0.1:{httpd.server_address[1]}/api/reason", data=json.dumps(base).encode(), method="POST",
                headers={"Authorization": "Bearer token", "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=30) as response:
                status, body = response.status, json.loads(response.read())
    finally:
        httpd.shutdown()
    assert status == 200 and body["conversation_id"] == cid and body["source_hash"], (status, body)
    assert len(told) == 1 and told[0][1:] == (1, cid) and len(told[0][0]) == 2, told
    shaped = engine_client.shape_reason_response(body, None)
    assert shaped == {"status": "described", "sheets": body["sheets"], "conversation_id": cid}, shaped
    assert shaped["sheets"][0]["sheet"] == "Sales (US)"


def test_a_prefetch_is_answered_at_once_and_read_in_the_background():
    """The chat service ran its model's first round and then the engine's reading of the query it chose, one after the
    other (1.9 s and 2.3 s at the median, 2026-12-01 to 12-07). It now sends the typed question as a prefetch when the
    turn begins: the engine answers at once and reads the question in a thread of its own, inside an analysis context
    naming the conversation, so the query in the same words finds the reading kept (engine/prepared.py kept_reading).
    A prefetch names its conversation and records nothing; an instance reads at most PREFETCHES at once."""
    import threading
    import time
    from engine import server
    from engine.deterministic.context import current_analysis_context

    base = {"question": "total amount by tier", "data": "tier,amount\nGold,1\n", "conversation_id": "c_" + "7" * 32,
            "prefetch": True}
    assert validate_reason_request(base)["prefetch"] is True
    assert validate_reason_request({k: v for k, v in base.items() if k != "prefetch"})["prefetch"] is False
    for extra in ({"conversation_id": None}, {"jobId": "job-1"}, {"retry": True}, {"prefetch": "yes"},
                  {"analysis": {"action": "create", "slug": "tier_total"}}):
        try:
            validate_reason_request({**base, **extra})
            raise AssertionError(f"accepted a prefetch with {extra}")
        except RequestValidationError:
            pass

    read, release = [], threading.Event()

    class Model:
        def prefetch(self, tabs, question, as_of=None, active_sheet=None):
            context = current_analysis_context()
            read.append((question, context.conversation_id if context else None, active_sheet))
            release.wait(10)

    held = server.MODEL
    server.MODEL = Model()
    try:
        started = [server.start_prefetch([], "total amount by tier", base["conversation_id"], active_sheet="orders")
                   for _ in range(server.PREFETCHES._initial_value + 1)]
        assert started == [True] * server.PREFETCHES._initial_value + [False], started
        release.set()
        deadline = time.time() + 10
        while len(read) < server.PREFETCHES._initial_value and time.time() < deadline:
            time.sleep(0.01)
        assert read and read[0] == ("total amount by tier", base["conversation_id"], "orders"), read
        while not server.PREFETCHES.acquire(blocking=False) and time.time() < deadline:
            time.sleep(0.01)
        server.PREFETCHES.release()
    finally:
        server.MODEL = held



def test_a_turn_write_needs_a_matching_acknowledgement():
    """A missing parent for a retry returns HTTP 200 without a stored sequence. A conflict is told apart from a kept turn,
    with the retry the engine keeps (the outside review of 89e23b0c, 2026-12-16)."""
    import asyncio
    import httpx
    from mcp_server import engine_client

    async def probe():
        key = "a" * 32
        valid = {"key": key, "seq": 10, "recorded": True}
        failures = []
        newer = {"reply": "43", "check": {"state": "retried"}, "analysis": None}
        first = {"key": key, "seq": 10, "question": "total", "status": "answered", "reply": "41", "analysis": None,
                 "check": None, "retry": None}
        kept, lost = {"outcome": "kept"}, {"outcome": "not kept"}
        conflict = {"outcome": "conflict", "retry": newer, "turn": None}
        for body, wanted in [
            (valid, kept), ({**valid, "recorded": False}, kept),
            ({"key": key, "recorded": False}, lost),
            ({**valid, "recorded": False, "conflict": True, "retry": newer}, conflict),
            ({**valid, "recorded": False, "conflict": True, "retry": None},
             {"outcome": "conflict", "retry": None, "turn": None}),
            ({**valid, "recorded": False, "conflict": True, "turn": first},
             {"outcome": "conflict", "retry": None, "turn": first}),
            ({**valid, "recorded": False, "conflict": True, "turn": "words"},
             {"outcome": "conflict", "retry": None, "turn": None}),
            ({**valid, "key": "otherkey", "conflict": True}, lost), ({"seq": 10}, lost),
            ({**valid, "seq": 0}, lost), ([], lost)
        ]:
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json=body))) as client:
                accepted = await engine_client.call_record_turn(
                    "c_" + "1" * 32, key, retry={"reply": "42"}, base_url="https://example.invalid",
                    client=client, token="")
                if accepted != wanted:
                    failures.append((body, accepted))
        assert not failures, failures

    asyncio.run(probe())


TESTS = [
    test_a_turn_write_needs_a_matching_acknowledgement,
    test_a_describe_says_what_the_sheets_hold_and_answers_nothing,
    test_a_prefetch_is_answered_at_once_and_read_in_the_background,
    test_an_answer_leaves_nothing_to_settle,
    test_a_labels_indent_reaches_the_sheet_the_compiler_reads, test_what_a_number_format_shows_reaches_the_sheet_the_compiler_reads,
    test_a_sheet_with_a_row_or_a_column_typed_in_the_app_keeps_what_it_is_read_by,
    test_a_worksheet_as_wide_as_the_column_limit_is_read_and_one_column_more_is_refused,
    test_physical_columns_obey_excel_bounds_even_without_a_declared_range,
    test_title_lines_over_a_header_reach_the_sheet_the_compiler_reads,
    test_every_client_reads_the_one_upload_limits_definition,
    test_a_gzip_body_expands_in_pieces_within_its_bound_and_only_a_sheets_upload_may_send_one,
    test_the_sheets_sidebar_may_send_its_upload_across_origins,
    test_a_sheets_blank_lines_count_and_the_ones_after_its_last_line_are_not_read,
    test_a_sheets_csv_is_read_once_and_its_cells_counted_before_any_row_is_built,
    test_a_sheets_csv_is_read_a_line_at_a_time_as_it_was,
    test_a_sheets_rows_are_built_once_and_a_parse_no_one_keeps_is_not_copied,
    test_an_imported_sheets_grid_is_built_once,
    test_a_blank_column_between_two_tables_reaches_the_compiler_as_a_gap,
    test_physical_import_metadata_survives_validation_storage_and_source_identity,
    test_parsed_table_cache_binds_source_positions_and_returns_fresh_metadata,
    test_a_new_accounts_concurrent_first_requests_share_one_principal,
    test_a_chat_turn_that_names_an_analysis_its_chat_does_not_hold_is_refused,
    test_a_refusal_made_before_the_body_is_read_reaches_its_caller,
    test_a_chat_on_a_deleted_conversation_answers_404_not_500,
    test_a_turn_names_its_conversation_and_its_key_and_keeps_only_its_bounded_fields,
    test_a_web_chat_turn_is_kept_as_it_settles_before_its_reply_leaves,
    test_raw_csv_repeated_blank_and_long_headers_preserve_every_value,
    test_messy_import_warnings_and_explicit_scope_survive_validation_and_storage,
    test_sliding_window_limiter_is_bounded_and_expires,
    test_server_500_logs_where_it_failed_without_user_data,
    test_chat_authenticates_without_a_database_and_signs_with_the_firebase_uid,
    test_cors_requires_exact_configured_origin,
    test_auth_test_sub_is_ignored_outside_explicit_nonproduction,
    test_conversation_lifecycle_limits_are_bounded_and_configurable,
    test_admin_access_fails_closed_without_an_explicit_allowlist,
    test_postgres_connect_retries_transport_errors_but_not_authentication,
    test_postgres_connect_retries_wait_only_for_the_budget_left,
    test_cached_connection_dropped_between_requests_is_replaced_before_use,
    test_chat_validation_normalizes_and_bounds_inputs,
    test_a_long_conversation_keeps_its_most_recent_history_window,
    test_table_names_are_canonical_bounded_and_unique_at_every_boundary,
    test_a_sheet_keeps_the_name_on_its_tab_beside_its_identifier,
    test_the_tab_in_view_is_found_by_its_own_name,
    test_reason_validation_rejects_unbounded_or_invalid_fields,
    test_a_tabs_rows_and_a_tables_characters_are_bounded_by_the_workbooks_cells_and_the_requests_characters,
    test_a_csv_cell_as_long_as_the_request_allows_is_read,
    test_decomposition_request_is_closed_bounded_and_fully_connected,
    test_json_body_guard_rejects_bad_lengths_payloads_and_shapes,
    test_shared_request_gate_releases_capacity_and_limits_rate,
    test_distributed_paid_budget_is_atomic_and_releases_lease,
    test_a_repeated_request_id_is_answered_once_with_the_first_response,
    test_a_lost_reason_response_is_sent_again_and_the_question_runs_once, test_a_requests_tables_are_bounded_by_its_body_alone,
    test_an_answer_still_goes_out_when_its_replay_record_cannot_be_kept,


    test_a_question_names_its_stored_sheets_and_a_changed_sheet_is_uploaded_again,
    test_every_answer_carries_the_version_of_the_sheets_it_read,
    test_the_catalog_read_refuses_a_replaced_snapshot_it_is_named,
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
    print(f"\nrequest limits: {len(TESTS) - len(failed)} passed, {len(failed)} failed")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
