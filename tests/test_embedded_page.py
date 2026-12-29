"""Hermetic tests of the embedded page (engine/page_token.py, orchestrator/server.py ``/v1/pages``, web/firebase.json):
an API key's caller opens one of its sessions in the web app's own page, in a frame on its site, with a token that opens
that conversation and nothing else. Both services run as themselves; the database, the turn and the engine are fakes."""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from engine import auth, conversations, page_token
from engine import server as engine_server
from orchestrator import server as chat_server

KEY = "pr_test-key-0123456789"
PRINCIPAL = "api:forms"
OWN = conversations.keyed_conversation_id(PRINCIPAL, "session:form-1")
OTHER = conversations.keyed_conversation_id(PRINCIPAL, "session:form-2")
HASH = "a" * 64


def _environment(**more):
    digest = hashlib.sha256(KEY.encode("utf-8")).hexdigest()
    return patch.dict(os.environ, {"PREREASONER_API_KEYS": f"forms:{digest}", "AUTH_TEST_SUB": "",
                                   "DATASET_ATTESTATION_KEY": "one-secret", **more})


@contextmanager
def _served(handler):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def ask(method, path, body=None, token=KEY, word=None):
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=30)
        connection.request(method, path, body=None if body is None else json.dumps(body),
                           headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}",
                                    **({page_token.HEADER: word} if word else {})})
        response = connection.getresponse()
        return response.status, json.loads(response.read().decode("utf-8") or "null")

    try:
        yield ask
    finally:
        httpd.shutdown()


def test_a_token_opens_its_own_conversation_for_as_long_as_it_lasts():
    with _environment():
        token, expires = page_token.mint(KEY, OWN)
        assert abs(expires - time.time() - page_token.SECONDS) < 5 and KEY not in token
        assert auth.verified_identity(token, OWN) == (PRINCIPAL, None)
        assert page_token.conversation_of(token) == OWN
        for conversation in (OTHER, None, "", OWN.upper(), [OWN]):
            assert auth.verified_identity(token, conversation) == (None, None), conversation
        assert auth.verified_identity(token) == (None, None), "a handler that names no conversation takes no page"
        body, _, signature = token[len(page_token.PREFIX):].partition(".")
        other = page_token.mint(KEY, OTHER)[0][len(page_token.PREFIX):].partition(".")[0]
        for forged in (f"pg_{other}.{signature}", f"pg_{body}.{'0' * 64}", f"pg_{body}", "pg_", "pg_.", f"pg_{body}.é",
                       f"pg_é.{signature}"):
            assert page_token.conversation_of(forged) is None, forged
        old = page_token.mint(KEY, OWN, now=time.time() - page_token.SECONDS)[0]
        assert auth.verified_identity(old, OWN) == (None, None), "ended"
    with _environment(DATASET_ATTESTATION_KEY="another-secret"):
        assert auth.verified_identity(token, OWN) == (None, None), "another deployment's"
    with _environment(PREREASONER_API_KEYS=""):
        assert auth.verified_identity(token, OWN) == (None, None), "its key was taken away"
        assert page_token.mint(KEY, OWN) is None
    another = hashlib.sha256(b"pr_another-key").hexdigest()
    with _environment(PREREASONER_API_KEYS=f"forms:{another}"):
        assert auth.verified_identity(token, OWN) == (None, None), "its key was replaced under the same name"
    with _environment(PREREASONER_API_KEYS=f"forms:{another},forms:{hashlib.sha256(KEY.encode()).hexdigest()}"):
        assert auth.verified_identity(token, OWN) == (PRINCIPAL, None), "both keys stand while the site changes over"
    with _environment(DATASET_ATTESTATION_KEY="", APP_ENV="production"):
        assert page_token.mint(KEY, OWN) is None and page_token.conversation_of(token) is None
        assert page_token.conversation_of(f"pg_{body}.") is None, "no secret signs nothing"
        assert not page_token.asked_by_service(token, "") and not page_token.asked_by_service(token, None)


# Every route of the engine that reads who is asking: what a page may do is in PAGE_ROUTES, and nothing else. Those of
# SERVICE_ROUTES answer it through the chat service alone, which counts its questions.
SERVICE_ROUTES = {"/api/conversation/turn", "/api/usage/question", "/api/reason", "/api/knowledge"}
PAGE_ROUTES = {
    ("GET", "/api/conversation?id={id}"), ("GET", "/api/conversation/turns?id={id}"),
    ("GET", "/api/analyses?conversation_id={id}"),
    ("GET", "/api/analysis?conversation_id={id}&analysis_id=a_" + "1" * 32 + "&revision=1"),
    ("POST", "/api/conversation/state"), ("POST", "/api/conversation/turn"), ("POST", "/api/usage/question"),
    ("POST", "/api/reason"), ("POST", "/api/knowledge"),
}
CLOSED_ROUTES = {
    ("GET", "/api/conversations"), ("GET", "/api/conversations?id={id}"), ("GET", "/api/conversation/quota?id={id}"),
    ("GET", "/api/master?id={id}"), ("POST", "/api/master"), ("POST", "/api/master/delete"), ("POST", "/api/master/generate"),
    ("POST", "/api/conversation/sync"), ("POST", "/api/conversation/delete"), ("POST", "/api/conversation/page"),
    ("POST", "/api/converse"), ("POST", "/api/dimension"), ("POST", "/api/spreadsheet/conversation/restore"),
    ("POST", "/api/spreadsheet/conversation/state"), ("POST", "/api/spreadsheet/conversation/clear"),
}


def _named(conversation):
    """A request body that names ``conversation`` under every name a route reads one by, with what each route needs."""
    return {"id": conversation, "conversation_id": conversation, "conversation_key": "session:form-1", "question": "how many",
            "source_hash": HASH, "state": {"v": 3}, "key": "turn-key-1", "status": "answered", "reply": "3", "name": "city",
            "columns": ["city"], "rows": [["Paris"]], "spreadsheet_id": "sheet-0123456789", "data": "a\n1\n", "mode": "analyze"}


def test_the_engine_serves_a_page_its_own_conversation_and_refuses_it_everything_else():
    asked = []

    def answer(name, value):
        def run(user, conversation, *_args, **_kw):
            asked.append((name, user, conversation))
            return value
        return run

    def not_stored(user, conversation, *_args, **_kw):
        asked.append(("reason", user, conversation))
        raise engine_server.NotOwned("conversation not found")

    routes = {"analyses": "list_analyses", "state": "save_state"}
    with _environment(), _served(engine_server.H) as ask, \
            patch.object(auth, "_storage_principal", lambda uid, sub: uid), \
            patch.object(engine_server, "get_conversation", answer("conversation", {"conversation_id": OWN})), \
            patch.object(engine_server, routes["analyses"], answer("analyses", [])), \
            patch.object(engine_server, "get_analysis_revision", answer("analysis", {})), \
            patch.object(engine_server, routes["state"], answer("state", {"saved": OWN})), \
            patch.object(engine_server, "stored_source", not_stored), \
            patch.object(engine_server.TURNS, "turns", answer("turns", {"turns": []})), \
            patch.object(engine_server.TURNS, "record", answer("turn", {"outcome": "kept"})), \
            patch("engine.api_usage.count_question", lambda principal: asked.append(("count", principal, None)) or 1):
        token, _ = page_token.mint(KEY, OWN)
        for method, path in sorted(PAGE_ROUTES):
            for conversation, taken in ((OWN, True), (OTHER, False)):
                body = _named(conversation) if method == "POST" else None
                if path in SERVICE_ROUTES and taken:
                    for word in (None, "0" * 64, "é", page_token.service_word(page_token.mint(KEY, OTHER)[0])):
                        asked.clear()
                        status, reply = ask(method, path, body, token, word and word.encode("utf-8"))
                        assert status == 403 and not asked, (method, path, status, reply, asked)
                asked.clear()
                status, reply = ask(method, path.format(id=conversation), body, token, page_token.service_word(token))
                if taken:
                    assert status in (200, 404) and asked and asked[0][1] == PRINCIPAL, (method, path, status, reply, asked)
                    assert asked[0][2] in (OWN, None), asked
                else:
                    assert status == 401 and not asked, (method, path, status, reply, asked)
        for method, path in sorted(CLOSED_ROUTES):
            asked.clear()
            status, reply = ask(method, path.format(id=OWN), _named(OWN) if method == "POST" else None, token)
            assert status == 401 and not asked, (method, path, status, reply)
        # The tables of its chat are the API key's to send: a page asks over them and never brings its own.
        status, reply = ask("POST", "/api/reason", {"conversation_id": OWN, "question": "how many",
                                                    "tables": [{"name": "mine", "data": "a\n1\n"}]}, token,
                            page_token.service_word(token))
        assert status == 400 and "page" in reply["error"] and not asked, (status, reply)
    source = Path(engine_server.__file__).read_text(encoding="utf-8")
    named = {path.split("?")[0] for _, path in PAGE_ROUTES | CLOSED_ROUTES}
    import re
    served = set(re.findall(r'"(/api/[a-z/]+)"', source)) - {"/api/healthz", "/api/version"}
    left = {path for path in served if path not in named and not path.startswith("/api/admin")}
    assert not left, f"a route of the engine this test does not say is a page's or not: {sorted(left)}"


def test_the_engine_makes_a_page_for_an_api_keys_session_that_holds_a_table():
    held = {OWN: ([{"name": "responses", "data": "a\n1\n"}], HASH)}
    with _environment(), _served(engine_server.H) as ask, \
            patch.object(auth, "_storage_principal", lambda uid, sub: uid), \
            patch.object(engine_server, "keyed_source",
                         lambda user, key: held.get(conversations.keyed_conversation_id(user, key), ([], ""))):
        status, page = ask("POST", "/api/conversation/page", {"conversation_key": "session:form-1"})
        assert status == 200 and page["conversation_id"] == OWN and page["expires_at"] > time.time(), page
        assert auth.verified_identity(page["token"], OWN) == (PRINCIPAL, None)
        status, refused = ask("POST", "/api/conversation/page", {"conversation_key": "session:form-2"})
        assert status == 404 and refused["code"] == "session_not_found", refused
        for key in (None, "", 7, "s" * 5000):
            assert ask("POST", "/api/conversation/page", {"conversation_key": key})[0] == 400, key
        assert ask("POST", "/api/conversation/page", {"conversation_key": "session:form-1"}, page["token"])[0] == 401
        with patch.object(engine_server, "_verify_principal", lambda token, conversation=None: ("google-sub-1", "uid-1")):
            assert ask("POST", "/api/conversation/page", {"conversation_key": "session:form-1"})[0] == 403


def test_an_api_key_is_given_its_sessions_link_and_no_one_else_is():
    made = []

    async def call_page(key, **kw):
        made.append((key, kw["token"]))
        if key == "session:empty":
            raise chat_server.engine_client.StoredSourceError(404, "this session holds no table", code="session_not_found")
        if key == "session:busy":
            raise chat_server.engine_client.EngineStatusError(503)
        return {"conversation_id": OWN, "token": "pg_x.y", "expires_at": 1798600000}

    with _environment(), _served(chat_server.H) as ask, patch.object(chat_server.engine_client, "call_page", call_page):
        assert ask("POST", "/v1/pages", {"session_id": "form-1"}) == (
            200, {"object": "page", "path": f"/embed/{OWN}#pg_x.y", "expires_at": 1798600000})
        assert made == [("session:form-1", KEY)]
        status, refused = ask("POST", "/v1/pages", {"session_id": "empty"})
        assert status == 404 and refused["error"]["code"] == "session_not_found", refused
        assert ask("POST", "/v1/pages", {"session_id": "busy"})[0] == 503
        assert ask("POST", "/v1/pages", {})[0] == 400
        made.clear()
        for token in ("pr_wrong", page_token.mint(KEY, OWN)[0], "firebase-token"):
            with patch.object(auth, "_FB_AUTH", None), patch.dict("sys.modules", {"firebase_admin": None}):
                assert ask("POST", "/v1/pages", {"session_id": "form-1"}, token)[0] in (401, 500), token
        assert not made


def test_a_page_asks_in_its_own_chat_and_each_answered_question_counts_once_for_its_key():
    turns, kept, counted = [], [], []

    async def run_chat(message, tables, history, **kw):
        turns.append({"message": message, "tables": tables, **kw})
        status = "clarify" if message == "unanswerable" else "answered"
        return {"reply": "15", "conversation_id": kw["conversation_id"], "history": [],
                "traces": [{"jobId": "job", "question": message, "engine": {"status": status}}]}

    async def record(conversation_id, key, **kw):
        kept.append((conversation_id, key, bool(kw.get("retry")), kw["token"]))
        return {"outcome": "not kept" if key == "turn-key-unknown" else "kept"}

    async def count(**kw):
        counted.append((kw["conversation_id"], kw["token"]))
        return 1

    def settled(number):
        for _ in range(100):                                 # the reply goes out before its question is counted
            if len(counted) >= number:
                break
            time.sleep(0.02)
        return len(counted)

    with _environment(), _served(chat_server.H) as ask, \
            patch.object(chat_server.llm, "available", lambda: True), patch.object(chat_server, "run_chat", run_chat), \
            patch.object(chat_server.engine_client, "call_record_turn", record), \
            patch.object(chat_server.engine_client, "call_question_count", count), \
            patch.object(chat_server, "CHAT_GATE", chat_server.RequestGate(requests=3, window_seconds=60, in_flight=8)), \
            patch("engine.trace.emitter", side_effect=AssertionError("a page follows no live trace")):
        token, other = page_token.mint(KEY, OWN)[0], page_token.mint(KEY, OTHER)[0]

        def question(message, token=token, conversation=OWN, **more):
            return ask("POST", "/chat", {"message": message, "conversation_id": conversation, "source_hash": HASH,
                                         "turnId": "turn", "turnKey": "turn-key-1", **more}, token)

        status, reply = question("total amount")
        assert status == 200 and reply["reply"] == "15" and reply["kept"] == {"outcome": "kept"}, reply
        assert turns[0]["principal"] == PRINCIPAL and turns[0]["conversation_id"] == OWN and turns[0]["bearer_token"] == token
        assert kept == [(OWN, "turn-key-1", False, token)] and settled(1) == 1 and counted == [(OWN, token)]
        assert question("total amount", retry=True)[0] == 200 and kept[1][2] is True
        assert question("unanswerable")[0] == 200
        time.sleep(0.1)
        assert len(counted) == 1, "neither a retry nor a question without an answer counts"
        assert question("a question sent as the retry of none", other, OTHER, retry=True, turnKey="turn-key-unknown")[0] == 200
        assert settled(2) == 2, "a retry of a turn the chat does not keep is a question"
        assert question("a retry that names no turn", other, OTHER, retry=True, turnKey=None)[0] == 200 and settled(3) == 3
        assert question("one too many")[0] == 429
        assert question("total amount", other, OTHER)[0] == 200, "each chat has its own bound: one key stands behind them all"
        asked = len(turns)
        assert question("total amount", token, OTHER)[0] == 401
        assert question("total amount", token, None)[0] in (400, 401), "a snapshot is a conversation's"
        assert ask("POST", "/chat", {"message": "hi", "tables": [{"name": "mine", "data": "a\n1\n"}]}, token)[0] == 401
        assert ask("POST", "/v1/chat/completions", {"model": "prereasoner", "messages": [], "session_id": "form-1"}, token)[0] == 401
        assert len(turns) == asked


def test_the_chat_service_gives_its_word_for_a_page_and_for_no_one_else():
    from mcp_server import engine_client

    with _environment():
        token = page_token.mint(KEY, OWN)[0]
        assert page_token.asked_by_service(token, engine_client._headers(token, None)[page_token.HEADER])
        for other in (KEY, "firebase-token", ""):
            assert page_token.HEADER not in engine_client._headers(other, None), other
            assert page_token.asked_by_service(other, None), "only a page needs it"


def test_an_answer_whose_steps_the_chat_no_longer_holds_is_read_without_them():
    turns = [{"key": key, "analysis": analysis and {"analysis_id": analysis, "revision": 1}, "retry": retry}
             for key, analysis, retry in (("1", "a_gone", None), ("2", "a_held", {"analysis": {"analysis_id": "a_gone"}}),
                                          ("3", None, {"analysis": None}), ("4", "a_gone", {"analysis": {"analysis_id": "a_held"}}))]

    class Cursor:
        def execute(self, sql, args):
            assert args == (OWN,)

        def fetchall(self):
            return [("a_held",)]

    conversations._without_retired(Cursor(), OWN, turns)
    assert [(turn["analysis"] or {}).get("analysis_id") for turn in turns] == [None, "a_held", None, None]
    assert [((turn["retry"] or {}).get("analysis") or {}).get("analysis_id") for turn in turns] == [None, None, None, "a_held"]


def test_a_page_is_offered_its_starter_questions():
    schema = {"sheets": [{"name": "responses", "columns": ["city", "amount"]}], "active_sheet": "responses", "scope": ["responses"]}
    offered = {"source": "gemini", "questions": ["a", "b", "c"]}
    with _environment(), _served(chat_server.H) as ask, patch("orchestrator.suggestions.starter_questions", lambda _schema: offered):
        assert ask("POST", "/chat/suggestions", schema, page_token.mint(KEY, OWN)[0]) == (200, offered)
        old = page_token.mint(KEY, OWN, now=time.time() - page_token.SECONDS)[0]
        assert ask("POST", "/chat/suggestions", schema, old)[0] == 401


def test_any_site_may_frame_the_embedded_page_and_no_other_page_of_the_app():
    """The embedded page opens on its token alone, so a site that frames it without one shows nothing. The app's own
    pages open on a person's sign-in: only the Office hosts frame them."""
    hosting = json.loads((Path(__file__).resolve().parent.parent / "web" / "firebase.json").read_text(encoding="utf-8"))["hosting"]
    assert {"source": "/embed/**", "destination": "/reason.html"} in hosting["rewrites"]
    policies = [(rule["source"], header["value"]) for rule in hosting["headers"] for header in rule["headers"]
                if header["key"] == "Content-Security-Policy"]
    assert [source for source, _ in policies] == ["**", "/embed/**"], "the later rule is the one Hosting sends"
    assert policies[1][1] == "frame-ancestors *" and "*;" not in policies[0][1] and " * " not in policies[0][1] + " "
    assert "'self'" in policies[0][1] and "https://excel.cloud.microsoft" in policies[0][1]


TESTS = [
    test_a_token_opens_its_own_conversation_for_as_long_as_it_lasts,
    test_the_engine_serves_a_page_its_own_conversation_and_refuses_it_everything_else,
    test_the_engine_makes_a_page_for_an_api_keys_session_that_holds_a_table,
    test_an_api_key_is_given_its_sessions_link_and_no_one_else_is,
    test_a_page_asks_in_its_own_chat_and_each_answered_question_counts_once_for_its_key,
    test_the_chat_service_gives_its_word_for_a_page_and_for_no_one_else,
    test_an_answer_whose_steps_the_chat_no_longer_holds_is_read_without_them,
    test_a_page_is_offered_its_starter_questions,
    test_any_site_may_frame_the_embedded_page_and_no_other_page_of_the_app,
]


def main():
    failed = []
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            failed.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"embedded page: {len(TESTS) - len(failed)} passed, {len(failed)} failed")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
