"""orchestrator/server.py — the chat backend + a single local origin for the chat UI.

Routes:
  POST /chat        {message, tables, history} + optional Bearer  -> {reply, traces, history}
  POST /v1/chat/completions   OpenAI-compatible chat completions for an API key (orchestrator/openai_api.py)
  GET  /v1/models             the model those serve, as a router's provider feed reads it
  POST /v1/pages              the link that opens an API key's session in the web app's page, for a frame in its site
  GET  /healthz     liveness
  ANY  /api/**      proxied to the engine (ENGINE_BASE_URL) — pre-warm pings, direct engine calls
  GET  /...         static files from web/public (the chat UI); / -> index.html

In production Firebase Hosting serves the static UI and rewrites /chat + /api to the respective Cloud Run
services (docs/MCP.md); this single-origin server is the local-dev equivalent so the whole
browser -> orchestrator -> shared engine client loop runs from one URL.

Run: python -m orchestrator.server
"""
from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as FutureTimeoutError
import importlib
import queue
import threading
import hashlib
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from engine import config, dataset_attestation, llm, page_token
from engine.numeric import json_dumps
from engine.request_limits import (
    JSONBodyError, RequestBody, RequestGate, body_encoding, cors_headers, parse_content_length, read_json_object,
)
from mcp_server import engine_client
from orchestrator import openai_api
from orchestrator.orchestrator import retried_turn, run_chat, settled_turn
from engine.request_validation import (
    MAX_REQUEST_BYTES, RequestValidationError, validate_chat_request, validate_files,
)
from engine.trace import drain_request

WEB_ROOT = Path(config.__file__).resolve().parent.parent / "web" / "public"
MAX_BODY = MAX_REQUEST_BYTES
# A turn: the engine's longest reply and the model's rounds around it, within the chat service's request timeout
# (infra/orchestrator.tf).
CHAT_TIMEOUT_SECONDS = engine_client.DEFAULT_TIMEOUT + 40
CHAT_GATE = RequestGate(requests=10, window_seconds=60, in_flight=8)
# The in-flight bound is per process across all users: one let a second user's sidebar open fail
# while any suggestion call ran (2026-10-04).
SUGGESTION_GATE = RequestGate(requests=6, window_seconds=60, in_flight=4)
CHAT_FAILURE = "something went wrong; try again in a moment"
# An engine refusal a chat turn passes on, as (status, body); clients act on `code`.
_BUSY = (503, {"error": "Prereasoner is busy; try again shortly", "code": "busy", "retryable": True})
CHAT_REFUSALS = {
    404: (404, {"error": "conversation not found", "code": "conversation_not_found"}),
    401: (401, {"error": "sign in required", "code": "sign_in_required"}),
    429: _BUSY,
    503: _BUSY,
}
# One API key serves a router's every user: its own bound, under the engine's capacity (a router retries an early
# 429 with another provider rather than queueing it).
API_GATE = RequestGate(requests=20, window_seconds=60, in_flight=6)
API_KEEPALIVE_SECONDS = 10
API_ASKS = 3             # an API question's tries while other requests of its session change the tables under it
_SUGGESTIONS = OrderedDict()
_SUGGESTIONS_LOCK = threading.Lock()

# One asyncio loop in a background thread keeps Gemini and engine HTTP work off request threads
# and avoids per-request event-loop churn.
_LOOP = asyncio.new_event_loop()
threading.Thread(target=_LOOP.run_forever, name="orch-loop", daemon=True).start()


def _keep_turn(conversation_id, key, token, *, turn=None, retry=None):
    """Keep a web chat turn on the engine as it settles (engine/conversations.py TurnStore), before its reply leaves:
    the turn is kept whether or not the page that asked it is still open to save it. A turn the engine does not keep
    is still answered; its page's snapshot holds it, as before turns were kept. Returns how it ended
    (engine_client.call_record_turn), which the reply carries as ``kept``, or None when there was nothing to keep: a
    retry the engine kept another outcome of is answered with the retry it keeps (turn-renderer.js keptRetry), and a
    turn it kept another answer of (a request delivered twice) with the turn it keeps (keptAnswer)."""
    if not conversation_id or not key or (turn is None and retry is None):
        return None
    try:
        kept = asyncio.run_coroutine_threadsafe(engine_client.call_record_turn(
            conversation_id, key, turn=turn, retry=retry, base_url=config.ENGINE_BASE_URL, token=token,
        ), _LOOP).result(timeout=2 * engine_client.TURN_RECORD_TIMEOUT)
    except Exception as exc:                                 # noqa: BLE001 - the answer goes out either way
        print(f"chat turn not kept: {type(exc).__name__}", flush=True)
        return {"outcome": engine_client.TURN_NOT_KEPT}
    if kept["outcome"] != engine_client.TURN_KEPT:
        print(f"chat turn not kept: {kept['outcome']}", flush=True)
    return kept

_MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/json",
         ".png": "image/png", ".ico": "image/x-icon"}


class H(BaseHTTPRequestHandler):
    request_body = None                                  # a POST's body (RequestBody), from do_POST on

    def log_message(self, *a):  # quiet
        pass

    def _cors(self):
        for name, value in cors_headers(self.headers.get("Origin"), config.CORS_ORIGINS):
            self.send_header(name, value)

    def _send(self, code, body, ctype="application/json", retry_after=None):
        drain_request()                                  # the turn's queued trace writes, the final reply included, first
        if self.request_body is not None:
            self.request_body.discard()                  # a refusal sent over an unread body is lost with its connection
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self._cors()
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _bearer(self):
        h = self.headers.get("Authorization") or self.headers.get("authorization") or ""
        return h[7:].strip() if h.lower().startswith("bearer ") else None

    def _read_json(self):
        try:
            body_encoding(self.headers)                   # an encoded body is the sheets upload's alone (_proxy_api)
            return read_json_object(self.request_body, self.headers.get("Content-Length"), MAX_BODY)
        except JSONBodyError as exc:
            self._send(exc.status_code, json_dumps({"error": str(exc)}))
            return None

    def do_OPTIONS(self):
        self.send_response(204); self._cors(); self.send_header("Content-Length", "0"); self.end_headers()

    # ---------- GET: health, /api proxy, static ----------
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path.rstrip("/") == "/healthz":
            self._send(200, json_dumps({"ok": True, "service": "orchestrator"}))
        elif path.rstrip('/') == '/version':
            from engine.release_identity import release_identity
            from pathlib import Path
            self._send(200, json_dumps(release_identity(Path(__file__).with_name('build_provenance.json'))))
        elif path.rstrip("/") == "/readyz":
            # Readiness must check what a turn actually uses. That is the engine client this process
            # calls in-process — NOT mcp_server.server, which is now only the entry point for
            # external MCP clients and whose health says nothing about this service's ability to serve.
            ready = llm.available() and dataset_attestation.configured()
            try:
                module = importlib.import_module("mcp_server.engine_client")
                ready = ready and hasattr(module, "call_query")
            except Exception:  # noqa: BLE001 - readiness must not expose import details
                ready = False
            self._send(200 if ready else 503, json_dumps({"ok": ready, "service": "orchestrator"}))
        elif path.rstrip("/") == "/v1/models":
            self._send(200, json_dumps(openai_api.models_feed()))
        elif path.rstrip("/") == "/config":
            # The chat UI reads this to decide sign-in: "test" => local AUTH_TEST_SUB bypass,
            # "firebase" => real Google sign-in (talking to the deployed engine).
            self._send(200, json_dumps({"authMode": config.ORCH_AUTH_MODE,
                                        "engine": config.ENGINE_BASE_URL}))
        elif path.startswith("/api/"):
            self._proxy_api("GET")
        else:
            self._static(path)

    def do_POST(self):
        self.request_body = RequestBody(self.rfile, self.headers.get("Content-Length"))
        path = self.path.split("?", 1)[0]
        if path.rstrip("/") == "/chat/suggestions":
            self._suggestions()
        elif path.rstrip("/") == "/chat":
            self._chat()
        elif path.rstrip("/") == "/v1/chat/completions":
            self._completions()
        elif path.rstrip("/") == "/v1/pages":
            self._page()
        elif path.startswith("/api/"):
            self._proxy_api("POST")
        else:
            self._send(404, json_dumps({"error": "POST /chat"}))

    # ---------- /chat ----------
    def _suggestions(self):
        from engine.auth import verified_identity
        from orchestrator.suggestions import validate_schema, starter_questions
        lease = None
        try:
            token = self._bearer()
            page = page_token.conversation_of(token)         # the names of columns belong to no conversation
            try:
                uid, _ = verified_identity(token, page)
            except Exception:  # noqa: BLE001 - same verification boundary as chat
                uid = None
            if not uid:
                self._send(401, json_dumps({"error": "sign in required"})); return
            try:
                body_encoding(self.headers)
                body = read_json_object(self.request_body, self.headers.get("Content-Length"), 512 * 1024)
                schema = validate_schema(body)
            except JSONBodyError as exc:
                self._send(exc.status_code, json_dumps({"error": str(exc)})); return
            except ValueError as exc:
                self._send(400, json_dumps({"error": str(exc)})); return
            key = (uid, hashlib.sha256(json_dumps(schema, sort_keys=True).encode()).hexdigest())
            with _SUGGESTIONS_LOCK:
                cached = _SUGGESTIONS.get(key)
            if cached and cached[0] > time.monotonic():
                self._send(200, json_dumps(cached[1])); return
            lease, retry_after, reason = SUGGESTION_GATE.acquire(_person(uid, page))
            if lease is None:
                self._send(429, json_dumps({"error": "suggestion request budget exceeded", "reason": reason}),
                           retry_after=retry_after); return
            result = starter_questions(schema)
            # Cache only validated Gemini output; a failed generation must never look cached as
            # a personalized result on a later retry.
            if result.get("source") == "gemini":
                with _SUGGESTIONS_LOCK:
                    _SUGGESTIONS[key] = (time.monotonic() + 1800, result)
                    _SUGGESTIONS.move_to_end(key)
                    while len(_SUGGESTIONS) > 256:
                        _SUGGESTIONS.popitem(last=False)
            self._send(200, json_dumps(result))
        except Exception as exc:  # noqa: BLE001 - no schema/prompt logging
            print(f"suggestions failed: {type(exc).__name__}", flush=True)
            self._send(503, json_dumps({"error": "suggestions temporarily unavailable"}))
        finally:
            if lease is not None:
                lease.release()

    def _failed_turn(self, message, conversation_id, turn_key, token, retry, error):
        """A web chat turn that failed after it began, kept with the error its page shows: the page dropped the
        failure's words when the next question archived it (T1). A failed retry leaves the answer it retried."""
        if not retry:
            _keep_turn(conversation_id, turn_key, token,
                       turn={"question": message, "status": "failed", "reply": error, "analysis": None, "check": None})

    def _chat(self):
        emit = None
        fut = None
        lease = None
        message = conversation_id = turn_key = token = None
        retry = False
        try:
            req = self._read_json()
            if req is None:
                return
            try:
                (message, tables, history, turn_id, conversation_id, use, analysis,
                 source_hash, active_sheet, retry, turn_key) = validate_chat_request(req)
            except RequestValidationError as exc:
                self._send(exc.status_code, json_dumps({"error": str(exc)})); return
            token = self._bearer()
            page = conversation_id if page_token.is_page_token(token) else None
            # AUTH GATE (required): run_chat drives Gemini inference billed to the operator, so demand a verified
            # identity BEFORE any work — otherwise an anonymous caller is denial-of-wallet. In local dev the engine's
            # AUTH_TEST_SUB makes verified_identity accept without a token, so this is a no-op there; in prod it
            # requires a real Firebase token. The browser always sends Authorization: Bearer <token> to /chat.
            # Verification only: this service has no database, so the storage principal stays the engine's
            # (engine.auth._verify_principal), and the verified Firebase UID keys the gate, the trace stream
            # and the dataset attestation.
            try:
                from engine.auth import verified_identity
                uid, _google_sub = verified_identity(token, conversation_id)
            except Exception as e:                           # noqa: BLE001
                print(f"orchestrator auth verify failed: {type(e).__name__}", flush=True)
                uid = None
            if not uid:
                self._send(401, json_dumps({"error": "sign in required"})); return
            if not llm.available():                         # a configured project to call
                self._send(503, json_dumps({
                    "error": "assistant processing is unavailable for this request"
                })); return
            lease, retry_after, reason = CHAT_GATE.acquire(_person(uid, page))
            if lease is None:
                self._send(429, json_dumps({"error": "chat request budget exceeded", "reason": reason}),
                           retry_after=retry_after)
                return
            # LIVE TRACE: stream this turn under /runs/{uid}/{turnId} — the SAME verified uid the browser subscribes
            # to (never client-supplied). Each engine call is announced there. Best-effort; a no-op if RTDB is absent.
            # An embedded page holds no Firebase sign-in to read it with.
            if turn_id and uid and not page:
                try:
                    from engine.trace import emitter
                    emit = emitter(uid, turn_id)
                    emit("status", "running")
                except Exception as e:                       # noqa: BLE001 — streaming must never block the answer
                    print(f"orchestrator stream setup skipped: {type(e).__name__}", flush=True)
            fut = asyncio.run_coroutine_threadsafe(
                run_chat(message, tables, history,
                         engine_base_url=config.ENGINE_BASE_URL, bearer_token=token,
                         model=config.llm_model(), project=config.GOOGLE_CLOUD_PROJECT,
                         location=config.GEMINI_LOCATION,
                         turn_id=turn_id, emit=emit, conversation_id=conversation_id,
                         principal=uid, use=use, analysis_override=analysis,
                         source_hash=source_hash, active_sheet=active_sheet, retry=retry),
                _LOOP,
            )
            res = fut.result(timeout=CHAT_TIMEOUT_SECONDS)
            if retry:
                kept = _keep_turn(res.get("conversation_id") or conversation_id, turn_key, token,
                                  retry=retried_turn(res))
            else:
                kept = _keep_turn(res.get("conversation_id") or conversation_id, turn_key, token,
                                  turn=settled_turn(message, res))
            if kept is not None:
                res = {**res, "kept": kept}
            try:
                self._send(200, json_dumps(res))
            finally:                                         # answered and kept, whether or not the gateway still waited
                if page and not (retry and (kept or {}).get("outcome") in (engine_client.TURN_KEPT, engine_client.TURN_CONFLICT)):
                    _count_page_question(res, token, uid, page)
        except RequestValidationError as exc:
            # The turn names an analysis its conversation does not hold: nothing was asked, and nothing is kept.
            if emit:
                emit("status", "error")
            self._send(exc.status_code, json_dumps({"error": str(exc)}))
        except engine_client.StoredSourceError as exc:
            # The question named stored sheets the engine no longer holds as that snapshot: the turn ends here and
            # keeps nothing, and the client acts on the store's copy (the web page asks on it; an add-on uploads its
            # live sheet, unless the person's own edit is what the page sends).
            if emit:
                emit("status", "error")
            self._send(exc.status, json_dumps({"error": str(exc), "source_hash": exc.source_hash}))
        except FutureTimeoutError:
            if fut is not None:
                fut.cancel()
            if emit:
                emit("error", "request timed out"); emit("status", "error")
            self._failed_turn(message, conversation_id, turn_key, token, retry, "chat request timed out")
            self._send(504, json_dumps({"error": "chat request timed out"}))
        except engine_client.EngineStatusError as e:
            # A deleted conversation answered 500 "internal server error" to every later question
            # (2026-10-04). Its 404 tells the client to drop the id and ask again as a new chat.
            status, body = CHAT_REFUSALS.get(e.status, CHAT_REFUSALS[503])
            if emit:
                try:
                    emit("error", body["error"]); emit("status", "error")
                except Exception:                            # noqa: BLE001
                    pass
            if status != 404:
                self._failed_turn(message, conversation_id, turn_key, token, retry, body["error"])
            self._send(status, json_dumps(body), retry_after=5 if status == 503 else None)
        except Exception as e:  # noqa: BLE001
            if emit:
                try:
                    emit("error", CHAT_FAILURE); emit("status", "error")
                except Exception:                            # noqa: BLE001
                    pass
            print(f"orchestrator chat failed: {type(e).__name__} turn={getattr(self, 'path', '-')}", flush=True)
            self._failed_turn(message, conversation_id, turn_key, token, retry, CHAT_FAILURE)
            self._send(500, json_dumps({"error": CHAT_FAILURE}))
        finally:
            if lease is not None:
                lease.release()

    # ---------- /v1/chat/completions ----------
    def _api_error(self, status, message, kind="invalid_request_error", code=None, retry_after=None):
        self._send(status, json_dumps(openai_api.error_body(status, message, kind, code)), retry_after=retry_after)

    def _page(self):
        """POST /v1/pages {session_id}: the link that opens the calling API key's session in the web app's own page, its
        sheets, steps and chat, for a frame in the caller's site: ``path`` on the web app's address, its token after the
        ``#``, which no server is sent (engine/page_token.py), and ``expires_at``. An API key's alone: a page token makes
        no other. 404 (``session_not_found``) until the session holds a table."""
        from engine.auth import is_api_principal, verified_identity
        try:
            token = self._bearer()
            uid, _ = verified_identity(token)
            if not is_api_principal(uid):
                self._api_error(401, "a valid API key is required", "authentication_error", "invalid_api_key"); return
            body = self._read_json()
            if body is None:
                return
            key = openai_api.session_key(body, self.headers)
            if key is None:
                self._api_error(400, "session_id is required: it names the chat that holds the tables"); return
            page = asyncio.run_coroutine_threadsafe(engine_client.call_page(
                key, base_url=config.ENGINE_BASE_URL, token=token,
            ), _LOOP).result(timeout=CHAT_TIMEOUT_SECONDS)
            self._send(200, json_dumps({"object": "page", "path": f"/embed/{page['conversation_id']}#{page['token']}",
                                        "expires_at": page["expires_at"]}))
        except Exception as exc:                             # noqa: BLE001
            status, kind, message, code = _api_failure(exc)
            print(f"orchestrator page failed: {type(exc).__name__}", flush=True)
            self._api_error(status, message, kind, code, retry_after=5 if status == 503 else None)

    def _completions(self):
        """OpenAI-compatible chat completions for an API key: the web chat's own turn over the tables the request
        attaches or its session holds (orchestrator/openai_api.py), streamed with keep-alives or as one body."""
        from engine.auth import is_api_principal, verified_identity
        from engine.config import auth_test_sub
        lease = None
        try:
            try:
                uid, _ = verified_identity(self._bearer())
            except Exception:                                # noqa: BLE001 - same verification boundary as chat
                uid = None
            if not uid or not (is_api_principal(uid) or auth_test_sub()):
                self._api_error(401, "a valid API key is required", "authentication_error", "invalid_api_key"); return
            if not llm.available():
                self._api_error(503, "the model is unavailable; try again shortly", "server_error"); return
            try:
                body_encoding(self.headers)
                body = read_json_object(self.request_body, self.headers.get("Content-Length"), MAX_BODY)
            except JSONBodyError as exc:
                self._api_error(exc.status_code, str(exc)); return
            try:
                call = openai_api.parse_request(body, self.headers)
                message, history = "", []
                if call.message:
                    # A question's inputs bounded as the web chat's are: one validator for both. A sync asks nothing.
                    message, _, history = validate_chat_request({"message": call.message, "history": call.history})[:3]
                files = validate_files(call.tables)
            except openai_api.ApiRequestError as exc:
                self._api_error(exc.status, str(exc), exc.kind, exc.code); return
            except RequestValidationError as exc:
                self._api_error(exc.status_code, str(exc), code=exc.code or None); return
            lease, retry_after, _reason = API_GATE.acquire(uid)
            if lease is None:
                self._api_error(429, "the model is busy; try again shortly", "rate_limit_error", retry_after=retry_after)
                return
            parts: queue.Queue = queue.Queue()
            fut = asyncio.run_coroutine_threadsafe(
                _api_turn(message, files, history, call.key, call.whole, self._bearer(), uid, parts.put), _LOOP)
            answer_id, created = openai_api.completion_id(), int(time.time())
            if call.stream:
                # Whether the session can take changed rows, or holds a table at all, only its stored tables say: a
                # request it cannot take is refused with its status, before the stream begins. So is a sync, whose
                # stream has nothing else to say.
                held = None if call.whole and message else _held(fut, parts)
                self._stream_completion(fut, parts, answer_id, created, call.prompt_chars, held)
                return
            turn = _settled(fut, parts)
            content = turn.get("retry") or turn.get("answer", "")
            self._send(200, json_dumps(openai_api.completion(
                answer_id, content, openai_api.usage(call.prompt_chars, content), turn["tables"], created)))
        except FutureTimeoutError:
            self._api_error(504, "the answer timed out", "server_error")
        except Exception as exc:                             # noqa: BLE001
            status, kind, message, code = _api_failure(exc)
            print(f"orchestrator completions failed: {type(exc).__name__}", flush=True)
            self._api_error(status, message, kind, code,
                            retry_after=getattr(exc, "retry_after", None) or (5 if status == 503 else None))
        finally:
            if lease is not None:
                lease.release()

    def _stream_completion(self, fut, parts, answer_id, created, prompt_chars, held):
        """The reply as server-sent events: a keep-alive comment while the answer is computed, the answer as soon as
        it is, the retry's answer after it when one is owed, then the finish with the usage and the tables the chat
        holds (``held``, when the turn has said them already)."""
        drain_request()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        sent = ""

        def write(data: bytes) -> None:
            self.wfile.write(data)
            self.wfile.flush()

        write(openai_api.chunk(answer_id, created, {"role": "assistant", "content": ""}))
        deadline = time.monotonic() + 2 * CHAT_TIMEOUT_SECONDS
        try:
            while True:
                try:
                    kind, text = parts.get(timeout=API_KEEPALIVE_SECONDS)
                except queue.Empty:
                    if fut.done() and fut.exception() is not None:
                        raise fut.exception()
                    if time.monotonic() > deadline:
                        fut.cancel()
                        if sent:
                            break                            # the answer went out; its retry never came
                        raise FutureTimeoutError()
                    write(openai_api.KEEP_ALIVE)
                    continue
                if kind == "done":
                    if fut.exception() is not None:
                        raise fut.exception()
                    break
                if kind == "tables":
                    held = text
                    continue
                piece = text if kind == "answer" else "\n\nRevised answer: " + text
                write(openai_api.chunk(answer_id, created, {"content": piece}))
                sent += piece
            write(openai_api.chunk(answer_id, created, {}, "stop", openai_api.usage(prompt_chars, sent), held))
        except Exception as exc:                             # noqa: BLE001 - a stream ends with its error event
            status, kind, message, code = ((504, "server_error", "the answer timed out", None)
                                           if isinstance(exc, FutureTimeoutError) else _api_failure(exc))
            print(f"orchestrator completions stream failed: {type(exc).__name__}", flush=True)
            write(b"data: " + json_dumps(openai_api.error_body(status, message, kind, code)).encode("utf-8") + b"\n\n")
        write(openai_api.DONE)

    # ---------- /api proxy ----------
    def _proxy_api(self, method):
        try:
            url = config.ENGINE_BASE_URL.rstrip("/") + self.path
            headers = {}
            if self.headers.get("Authorization"):
                headers["Authorization"] = self.headers["Authorization"]
            body = None
            if method == "POST":
                try:
                    # A sheets upload alone may travel gzip-compressed (web/public/lib/upload-limits.js syncBody): its
                    # bytes pass as they came, bounded as sent, and the engine expands them within its own bound.
                    encoding = body_encoding(self.headers, gzip=self.path.split("?", 1)[0] == "/api/conversation/sync")
                    n = parse_content_length(self.headers.get("Content-Length"), MAX_BODY)
                except JSONBodyError as exc:
                    self._send(exc.status_code, json_dumps({"error": str(exc)})); return
                body = self.request_body.read(n) if n else None
                headers["content-type"] = self.headers.get("content-type", "application/json")
                if encoding:
                    headers["content-encoding"] = encoding
            r = httpx.request(method, url, content=body, headers=headers, timeout=engine_client.DEFAULT_TIMEOUT)
            self._send(r.status_code, r.content,
                       r.headers.get("content-type", "application/json"))
        except Exception as e:  # noqa: BLE001
            print(f"orchestrator engine proxy failed: {type(e).__name__}", flush=True)
            self._send(502, json_dumps({"error": "engine proxy unavailable"}))

    # ---------- static ----------
    def _static(self, path):
        # "/" is the home page and workbook (web/public/index.html), which also runs the chat.
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        f = (WEB_ROOT / rel).resolve()
        if not f.suffix and not f.is_file():
            f = (WEB_ROOT / (rel + ".html")).resolve()   # Firebase Hosting cleanUrls parity: /reason -> reason.html
        try:
            f.relative_to(WEB_ROOT.resolve())  # no path traversal
        except ValueError:
            self._send(403, json_dumps({"error": "forbidden"})); return
        if not f.is_file():
            self._send(404, json_dumps({"error": "not found"})); return
        ctype = _MIME.get(f.suffix.lower(), "application/octet-stream")
        self._send(200, f.read_bytes(), ctype)


async def _api_turn(message, files, history, key, whole, token, uid, deliver):
    """One chat completions turn: the request's files uploaded to the conversation its key names (stored again only
    when they change its tables), the question asked by the tables' snapshot as the web chat asks it, the answer
    delivered with its mark, then the retry's answer when the answer was served very likely wrong. A retry that fails
    leaves the answer as it was delivered: until 2026-12-25 it took the whole turn with it, and the caller got an error
    for an answer. An engine that was busy or failed has given no answer to deliver: the retry's, where one is owed and
    comes, is the answer; else the turn fails (openai_api.py unavailable). The question is counted for the key when the
    reply that stands at the end is an answer (engine/api_usage.py). With no ``message`` the turn is a sync and ends
    once its files are stored: nothing is asked, counted or kept as a turn. Delivers ("tables", what the conversation
    holds), ("answer", text), maybe ("retry", text), then ("done", None), the last also when the turn fails. ``whole``:
    the request carried every table its question reads (openai_api.py ChatCall)."""
    async def sync(files):
        return await engine_client.call_conversation_sync(
            files, conversation_key=key, question=message, base_url=config.ENGINE_BASE_URL, token=token)

    try:
        synced = await sync(files)
        if message and not synced["tables"]:
            raise engine_client.StoredSourceError(400, "this session holds no table now that its last row is removed: "
                                                  "send a table whole to ask over it", code="table_required")
        deliver(("tables", synced["tables"]))
        if not message:
            return
        conversation, source_hash = synced["conversation_id"], synced["source_hash"]
        common = dict(engine_base_url=config.ENGINE_BASE_URL, bearer_token=token, model=config.llm_model(),
                      project=config.GOOGLE_CLOUD_PROJECT, location=config.GEMINI_LOCATION, principal=uid)

        async def ask(conversation, **more):
            """The question asked on the snapshot. One over the tables its session holds is asked again when another
            request of the session changed them meanwhile (409), on the tables as they then are: they hold this
            request's rows too. One that carried its own tables is asked over no others. A question that found them
            changed on its last try fails with that 409."""
            nonlocal source_hash
            for tries_left in reversed(range(API_ASKS)):
                try:
                    turn = await run_chat(message, [], history, conversation_id=conversation, source_hash=source_hash,
                                          **common, **more)
                    result = openai_api.terminal_result(turn) or {}
                    if result.get("http_status") != 409:
                        return turn
                    changed = engine_client.StoredSourceError(409, str(result.get("error") or "the tables changed"))
                except engine_client.StoredSourceError as exc:
                    if exc.status != 409:
                        raise
                    changed = exc
                if whole or not tries_left:
                    raise changed
                source_hash = (await sync([]))["source_hash"]

        first = await ask(conversation)
        result = openai_api.terminal_result(first)
        failure = openai_api.unavailable(first)
        if failure is None:
            deliver(("answer", openai_api.marked(first["reply"], result)))
        if result is not None and engine_client.owes_retry(result):
            try:
                again = await ask(first.get("conversation_id") or conversation, retry=True)
            except (Exception, asyncio.CancelledError) as exc:   # noqa: BLE001 - the delivered answer stands, and is counted
                print(f"orchestrator api retry failed: {type(exc).__name__}", flush=True)
            else:
                retried = openai_api.terminal_result(again)
                if retried is not None and retried.get("status") in ("answered", "clarify"):
                    deliver(("retry" if failure is None else "answer", openai_api.marked(again["reply"], retried)))
                    result, failure = retried, None
        if failure is not None:
            raise failure
        await _count_question(result, token, uid)
    finally:
        deliver(("done", None))


def _person(uid, page):
    """Whom a request gate counts for: the signed-in user, or, on an embedded page, its chat (``page``, the conversation
    its token opens), since one API key stands behind every page of its caller's site."""
    return f"{uid} {page}" if page else uid


def _count_page_question(res, token, uid, page) -> None:
    """Count an embedded page's question for its API key, as _api_turn counts one: once, when the question's own turn is
    answered. Its retry is the same question's, and a retry of a turn the chat does not keep is a question of its own. The
    reply has gone by then: nothing here fails it."""
    try:
        asyncio.run_coroutine_threadsafe(_count_question(openai_api.terminal_result(res), token, uid, page), _LOOP).result(
            timeout=2 * engine_client.QUESTION_COUNT_TIMEOUT)
    except Exception as exc:                                 # noqa: BLE001 - the answer is delivered
        print(f"orchestrator page question not counted: {type(exc).__name__}", flush=True)


async def _count_question(result, token, uid, page=None) -> None:
    """Count the turn's question for the API key when ``result``, the reply that stands at its end, is an answer. The
    reply has been delivered by then, so a count the engine refuses is logged and never fails the turn."""
    from engine.auth import is_api_principal
    if result is None or result.get("status") != "answered" or not is_api_principal(uid):
        return
    try:
        await engine_client.call_question_count(conversation_id=page, base_url=config.ENGINE_BASE_URL, token=token)
    except engine_client.EngineStatusError as exc:
        print(f"orchestrator api question count failed: HTTP {exc.status}", flush=True)


def _delivered(fut, parts, deadline):
    """The next (kind, value) a turn delivers, or FutureTimeoutError past the ``deadline``."""
    try:
        return parts.get(timeout=max(1.0, deadline - time.monotonic()))
    except queue.Empty:
        fut.cancel()
        raise FutureTimeoutError()


def _held(fut, parts):
    """The tables the chat holds, the first thing a turn delivers; the failure of a turn that ended before it."""
    kind, tables = _delivered(fut, parts, time.monotonic() + CHAT_TIMEOUT_SECONDS)
    if kind != "tables":
        fut.result(timeout=5)
    return tables


def _settled(fut, parts):
    """All a turn delivered, by kind, once it is done ({"tables"}, with "answer" where it asked a question and "retry"
    where that was retried): a reply that is one body carries the settled answer, as the MCP tool's does. An answer
    whose retry outlasts the wait is the reply."""
    turn = {}
    deadline = time.monotonic() + 2 * CHAT_TIMEOUT_SECONDS
    while True:
        try:
            kind, value = _delivered(fut, parts, deadline)
        except FutureTimeoutError:
            if "answer" in turn:
                return turn
            raise
        if kind == "done":
            break
        turn[kind] = value
    fut.result(timeout=5)                                    # the turn's own failure, raised here
    return turn


def _api_failure(exc):
    """(HTTP status, OpenAI error type, message, the code its caller acts on or None) of a turn that failed."""
    if isinstance(exc, openai_api.ApiRequestError):
        return exc.status, exc.kind, str(exc), exc.code
    if isinstance(exc, engine_client.StoredSourceError):
        status = exc.status if exc.status in (400, 404, 409, 413) else 502
        return status, "invalid_request_error", str(exc), exc.code or None
    if isinstance(exc, engine_client.EngineStatusError):
        status, body = CHAT_REFUSALS.get(exc.status, CHAT_REFUSALS[503])
        return status, ("rate_limit_error" if status in (429, 503) else "invalid_request_error"), body["error"], body["code"]
    return 500, "server_error", CHAT_FAILURE, None


def main():
    # engine.config autoloads the repo .env at import, so GOOGLE_CLOUD_PROJECT / ENGINE_BASE_URL are already
    # in place here. Nothing else to bootstrap.
    print(f"orchestrator ready: http://{config.ORCH_HOST}:{config.ORCH_PORT}  "
          f"(POST /chat; auth={config.ORCH_AUTH_MODE}; engine at {config.ENGINE_BASE_URL})", flush=True)
    ThreadingHTTPServer((config.ORCH_HOST, config.ORCH_PORT), H).serve_forever()


if __name__ == "__main__":
    main()
