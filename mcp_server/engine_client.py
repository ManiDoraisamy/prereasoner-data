"""engine_client.py — the HTTP call to the Prereasoner engine + response shaping.

Kept separate from the MCP transport (server.py) so it is unit-testable without the `mcp` package or a
subprocess: `shape_reason_response(...)` is a pure function over the engine's JSON, and `call_query(...)`
is the only thing that touches the network.

Contract reference (docs/MCP.md): the engine's /api/reason body is NOT one fixed shape. We map
it to a stable tool output whose `status` is one of "answered" | "decompose" | "clarify" | "error" — a mapping WE
compute (the engine has no top-level `status` field).
"""
from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import Any

import httpx

from engine import request_deadline, request_timing

DEFAULT_TIMEOUT = request_deadline.REPLY_SECONDS  # the longest an engine reply takes: its budget and its cleanup
QUESTION_COUNT_TIMEOUT = 30.0    # one row's update: an API key's answered question (call_question_count)
TURN_RECORD_TIMEOUT = 5.0        # one row's write: a chat turn the engine keeps (call_record_turn); its reply waits on it
TURN_KEPT, TURN_CONFLICT, TURN_NOT_KEPT = "kept", "conflict", "not kept"   # how call_record_turn ended
# Stored sheets this process fetched, by (principal, conversation, source hash). A hash names one content,
# and the principal keys the entry so a cached copy never answers a user the engine did not authorize. A copy found
# here may be one the conversation has replaced since: the turn's catalog read checks the hash it asks on against the
# store (call_analysis_catalog), so a replaced copy never answers.
_SOURCES: OrderedDict = OrderedDict()
_SOURCES_LOCK = threading.Lock()
_SOURCES_MAX_CHARS = 64_000_000


class StoredSourceError(Exception):
    """A question named stored sheets the engine does not hold for this user: 409 with the stored hash when
    they were replaced (the turn ends there and its client acts on the store's copy: the web page asks on it, an add-on
    uploads its live sheet), 404 when there is no such conversation. Or an API key's chat whose files the engine did
    not take, with the ``code`` its caller acts on where there is one (engine/changed_rows.py)."""

    def __init__(self, status: int, message: str, source_hash: str = "", code: str = ""):
        super().__init__(message)
        self.status = status
        self.source_hash = source_hash
        self.code = code


def _engine_base_url() -> str:
    return os.environ.get("ENGINE_BASE_URL") or "http://127.0.0.1:8080"


def _bearer_token() -> str | None:
    """The Firebase token the orchestrator injected into this MCP server's env for the session.
    Absent locally, where the engine runs with AUTH_TEST_SUB and needs no token."""
    return os.environ.get("ENGINE_BEARER_TOKEN") or None


def shape_reason_response(engine_json: dict[str, Any], job_id: str | None) -> dict[str, Any]:
    """Map a raw /api/reason response to the stable tool output (docs/MCP.md).

    Pure function — no I/O — so the full status-mapping matrix is unit-testable.
    """
    j = engine_json if isinstance(engine_json, dict) else {}

    # Status mapping (engine has no `status` field; derive it).
    if isinstance(j.get("sheets"), list):          # what the sheets hold (call_query's describe): no answer, so no more
        return {"status": "described", "sheets": j["sheets"], "conversation_id": j.get("conversation_id")}
    if j.get("decomposition_required"):
        status = "decompose"
    elif j.get("clarify") is True:
        status = "clarify"
    elif j.get("error"):  # `error` as a field (guard/exec) OR a top-level {"error": ...} rejection body
        status = "error"
    elif j.get("result") is not None:
        status = "answered"
    else:
        # No result, no clarify, no error — treat as an (unusual) error so the orchestrator never
        # confabulates a value out of an empty answer.
        status = "error"

    out: dict[str, Any] = {"status": status, "model": j.get("model")}
    if j.get("execution") is not None:
        out["execution"] = j["execution"]
    if j.get("check") is not None:
        out["check"] = j["check"]                  # the answer's mark and its reason (engine/tables.py answer_check)
    if j.get("dataset_version") is not None:
        out["dataset_version"] = j["dataset_version"]   # the version of the sheets read; a "cannot answer" read them too

    if status == "answered":
        out["answer"] = j.get("result")            # {columns, rows}
        if j.get("sql") is not None:
            out["sql"] = j.get("sql")
        if j.get("views") is not None:
            out["views"] = j.get("views")           # the reasoning stack the player renders
        for k in ("meaning_join", "provenance", "warnings", "as_of", "reference",
                  "dataset_semantics", "analysis", "deterministic", "decomposition", "calculations",
                  "read_as", "unit", "unmatched"):
            if j.get(k) is not None:
                out[k] = j.get(k)
        # trace coordinates: the browser knows its own uid; we return the jobId the engine streamed under.
        out["trace"] = {"jobId": job_id}
        if j.get("conversation_id"):
            out["conversation_id"] = j["conversation_id"]    # so the orchestrator reuses ONE conversation for the whole session (no per-call minting)
        if j.get("source_hash"):
            out["source_hash"] = j["source_hash"]            # a later question names these sheets instead of sending them
    elif status == "decompose":
        out["decomposition_required"] = j["decomposition_required"]
        out["trace"] = {"jobId": job_id}
        if j.get("conversation_id"):
            out["conversation_id"] = j["conversation_id"]
    elif status == "clarify":
        out["clarify"] = {k: j.get(k) for k in (
            "proposed", "dropped", "bindings", "original_sql", "reason", "unmet",
            "calculations", "currency",
        )
                          if j.get(k) is not None}
        if j.get("decomposition_rejected"):
            # A rejected proposal is correctable: surface the marker and the
            # engine's actionable detail so the orchestrator can grant its one
            # bounded retry instead of ending the turn on the humanized reason.
            out["decomposition_rejected"] = True
            out["rejection_detail"] = str(j.get("detail") or "")
        if j.get("dataset_ops_rejected"):
            # A rejected dataset op is correctable too: the orchestrator grants one repair.
            out["dataset_ops_rejected"] = True
            out["rejection_detail"] = str(j.get("reason") or "")
        out["trace"] = {"jobId": job_id}
        if j.get("conversation_id"):
            out["conversation_id"] = j["conversation_id"]
    else:  # error
        out["error"] = str(j.get("error") or "the engine returned no answer")

    return out


# Cloud Run answers 429 "no available instance" when every engine instance it runs is busy and none
# frees up while the request waits: a burst of questions, or a new instance still starting (about 70 s).
# That request never reached the engine. Asked again a little later it lands on a free or a new instance,
# and a repeated jobId never runs twice (engine/request_replay.py). The engine's own 429 (a principal's
# rate or budget) is JSON and goes back to the caller at once.
NO_INSTANCE_RETRY_SECONDS = (2.0, 4.0, 8.0, 16.0, 30.0)


def _no_instance(response: httpx.Response) -> bool:
    return (response.status_code == 429
            and not response.headers.get("content-type", "").startswith("application/json"))


async def _send(http: httpx.AsyncClient, method: str, url: str, **kwargs) -> httpx.Response:
    """``http.request(method, url, **kwargs)``, asked again while Cloud Run has no instance for it."""
    response = await http.request(method, url, **kwargs)
    for delay in NO_INSTANCE_RETRY_SECONDS:
        if not _no_instance(response):
            break
        request_timing.count("engine_no_instance_retry")
        await asyncio.sleep(delay)
        response = await http.request(method, url, **kwargs)
    return response


# A connection the network drops without a word leaves its caller waiting for the whole of its timeout: a question the
# engine had answered in 140 s was waited on for 58 minutes more, REPLY_SECONDS to the second (2026-12-22). Cloud Run
# has TCP keepalive off unless a socket asks for it. The engine's sockets ask: one silent for KEEPALIVE_IDLE_SECONDS is
# probed every KEEPALIVE_INTERVAL_SECONDS, and after KEEPALIVE_PROBES without a sign of the other end the wait ends as a
# transport error, about a minute after the connection died. call_query then asks once more under the same jobId, and
# the engine answers with the finished response. A question the engine is still computing is never cut short: its end of
# the connection answers the probes whatever the engine is doing.
KEEPALIVE_IDLE_SECONDS, KEEPALIVE_INTERVAL_SECONDS, KEEPALIVE_PROBES = 30, 10, 3


def engine_transport() -> httpx.AsyncHTTPTransport:
    """The transport of every client that calls the engine: its connections are noticed dead (TCP keepalive)."""
    timing = (("TCP_KEEPIDLE", KEEPALIVE_IDLE_SECONDS), ("TCP_KEEPINTVL", KEEPALIVE_INTERVAL_SECONDS),
              ("TCP_KEEPCNT", KEEPALIVE_PROBES))
    return httpx.AsyncHTTPTransport(socket_options=[
        (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
        *((socket.IPPROTO_TCP, getattr(socket, name), value) for name, value in timing if hasattr(socket, name)),
    ])


@asynccontextmanager
async def _http(client: httpx.AsyncClient | None, timeout: float | None):
    """Yield the caller's client (connection reuse across a chat turn's calls) or a temporary one."""
    if client is not None:
        yield client
        return
    async with httpx.AsyncClient(timeout=timeout or DEFAULT_TIMEOUT, transport=engine_transport()) as temporary:
        yield temporary


def _headers(token: str | None, request_id: str | None,
             dataset_attestation: str | None = None) -> dict[str, str]:
    """Per-call headers. `token` is passed EXPLICITLY by callers that have one: the env fallback is
    process-global, so an in-process caller serving concurrent users must never rely on it."""
    headers = {"content-type": "application/json"}
    tok = token if token is not None else _bearer_token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        from engine import page_token
        word = page_token.service_word(tok) if page_token.is_page_token(tok) and tok.isascii() else None
        if word:
            headers[page_token.HEADER] = word      # an embedded page asks the engine through this service alone
    if request_id:
        headers["X-Request-Id"] = request_id       # correlate this call with the chat turn that issued it
    if dataset_attestation:
        from engine.dataset_attestation import HEADER
        headers[HEADER] = dataset_attestation
    return headers


async def call_conversation_source(conversation_id: str, source_hash: str, *, principal: str,
                                   base_url: str | None = None, token: str | None = None,
                                   timeout: float | None = None, request_id: str | None = None,
                                   client: httpx.AsyncClient | None = None) -> list[dict]:
    """The sheets a conversation stores, when they are the snapshot ``source_hash`` names: a question names
    its sheets instead of carrying them (upload once, 2026-10-02), and the chat service still reads their
    headers and values for its own checks. Raises StoredSourceError."""
    key = (principal, conversation_id, source_hash)
    with _SOURCES_LOCK:
        cached = _SOURCES.get(key)
        if cached is not None:
            _SOURCES.move_to_end(key)
            return cached[0]
    base = (base_url or _engine_base_url()).rstrip("/")
    try:
        async with _http(client, timeout) as http:
            r = await _send(http, "GET", f"{base}/api/conversation", params={"id": conversation_id},
                            headers=_headers(token, request_id), timeout=timeout or DEFAULT_TIMEOUT)
    except httpx.HTTPError as e:
        raise StoredSourceError(502, f"could not reach the Prereasoner engine at {base}: {e}") from e
    if r.status_code == 404:
        raise StoredSourceError(404, "conversation not found")
    if r.status_code != 200:
        raise StoredSourceError(502, f"the engine returned HTTP {r.status_code} for the conversation")
    body = r.json()
    if body.get("source_hash") != source_hash:
        raise StoredSourceError(409, "the conversation's sheets changed; upload them again",
                                str(body.get("source_hash") or ""))
    tables = list(body.get("tables") or [])
    chars = sum(len(str(table.get("data") or "")) for table in tables)
    if chars <= _SOURCES_MAX_CHARS:
        with _SOURCES_LOCK:
            _SOURCES[key] = (tables, chars)
            while sum(entry[1] for entry in _SOURCES.values()) > _SOURCES_MAX_CHARS:
                _SOURCES.popitem(last=False)
    return tables


async def call_conversation_sync(tables: list[dict], *, conversation_key: str, question: str = "",
                                 base_url: str | None = None, token: str | None = None,
                                 timeout: float | None = None, request_id: str | None = None,
                                 client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Upload the files of an API key's request to the conversation its chat's key names (engine/conversations.py
    sync_conversation_source): {conversation_id, changed, source_hash, dataset_version, tables}, ``tables`` each table
    the conversation then holds with its data rows. A file with a "key" holds the rows that changed since, and with no
    file the conversation's tables stay as they are (engine/changed_rows.py). The same sheets store nothing again
    (changed false); its questions then name them by ``source_hash`` and carry no rows, as the web clients' do. Raises
    StoredSourceError when the files are not taken (400, 409, or 413 past a limit), EngineStatusError on another refusal."""
    base = (base_url or _engine_base_url()).rstrip("/")
    body = {"tables": tables, "conversation_key": conversation_key, "question": question[:2000]}
    try:
        async with _http(client, timeout) as http:
            r = await _send(http, "POST", f"{base}/api/conversation/sync", json=body,
                            headers=_headers(token, request_id), timeout=timeout or DEFAULT_TIMEOUT)
    except httpx.HTTPError as e:
        raise EngineStatusError(503, f"could not reach the Prereasoner engine at {base}: {e}") from e
    if r.status_code in (400, 409, 413):
        try:
            refusal = r.json()
        except ValueError:
            refusal = {}
        raise StoredSourceError(r.status_code, str(refusal.get("error") or "")
                                or f"the engine refused the tables (HTTP {r.status_code})",
                                code=str(refusal.get("code") or ""))
    if r.status_code != 200:
        raise EngineStatusError(r.status_code)
    return r.json()


async def call_page(conversation_key: str, *, base_url: str | None = None, token: str | None = None,
                    timeout: float | None = None, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """The page token of the API key ``token``'s chat ``conversation_key`` (engine/page_token.py): {conversation_id, token,
    expires_at}. Raises StoredSourceError where the chat holds no table (404) or its key is refused (400),
    EngineStatusError on another refusal."""
    base = (base_url or _engine_base_url()).rstrip("/")
    try:
        async with _http(client, timeout) as http:
            r = await _send(http, "POST", f"{base}/api/conversation/page", json={"conversation_key": conversation_key},
                            headers=_headers(token, None), timeout=timeout or DEFAULT_TIMEOUT)
    except httpx.HTTPError as e:
        raise EngineStatusError(503, f"could not reach the Prereasoner engine at {base}: {e}") from e
    if r.status_code in (400, 404):
        refusal = r.json()
        raise StoredSourceError(r.status_code, str(refusal.get("error") or ""), code=str(refusal.get("code") or ""))
    if r.status_code != 200:
        raise EngineStatusError(r.status_code)
    return r.json()


async def call_question_count(*, conversation_id: str | None = None, base_url: str | None = None,
                              token: str | None = None, timeout: float | None = None,
                              client: httpx.AsyncClient | None = None) -> int:
    """Count one answered question for the API key ``token`` (engine/api_usage.py), or for the key of the page token
    ``token`` opens ``conversation_id`` with; returns the key's questions. Raises EngineStatusError when the engine does
    not count it."""
    base = (base_url or _engine_base_url()).rstrip("/")
    try:
        async with _http(client, timeout) as http:
            r = await _send(http, "POST", f"{base}/api/usage/question",
                            json={"conversation_id": conversation_id} if conversation_id else {},
                            headers=_headers(token, None), timeout=timeout or QUESTION_COUNT_TIMEOUT)
    except httpx.HTTPError as e:
        raise EngineStatusError(503, f"could not reach the Prereasoner engine at {base}: {e}") from e
    if r.status_code != 200:
        raise EngineStatusError(r.status_code)
    return int(r.json()["questions"])


async def call_query(question: str, tables: list[dict], job_id: str | None = None,
                     conversation_id: str | None = None,
                     *, base_url: str | None = None, token: str | None = None,
                     timeout: float | None = None, request_id: str | None = None,
                     client: httpx.AsyncClient | None = None,
                     dataset_ops: list[dict] | None = None,
                     dataset_attestation: str | None = None,
                     analysis: dict[str, Any] | None = None,
                     decomposition: dict[str, Any] | None = None,
                     use: str | None = None,
                     source_hash: str | None = None,
                     active_sheet: str | None = None,
                     retry: bool = False,
                     describe: bool = False) -> dict[str, Any]:
    """POST the question + inline tables to the engine's /api/reason and return the shaped tool output.

    `tables` is [{name, data}] where data is raw CSV text — exactly the engine's inline shape (no dataset_id).
    With `source_hash`, the question names the sheets `conversation_id` stores instead (the tables stay
    out of the request; the engine answers 409 when they were replaced).
    `conversation_id`, when given, keeps every call on ONE conversation schema (else the engine mints a fresh
    one per call — the orchestrated-mode conversation-spam bug).

    ASYNC because both callers are async: the MCP tool (FastMCP awaits it) and the orchestrator's chat
    loop, which runs on one shared event loop and would stall every concurrent turn on a blocking POST.
    One implementation serves both; pass `client` to reuse a connection across a turn's calls. `retry`: an answer's
    retry, and the engine's retry writes the query (engine/retry.py). `describe`: the message asks what the sheets
    are, and the engine says what each holds (status "described", engine/tables.py sheets_held) instead of answering it.

    The answer comes with its mark (`check`: one of four levels, from the engine alone; owner, 2026-11-27). One served
    very likely wrong is owed its retry (`owes_retry`): a chat client asks it in the background after it has shown
    the answer; `settled_query` asks it at once, for a caller that cannot show an answer and revise it."""
    base = (base_url or _engine_base_url()).rstrip("/")
    body: dict[str, Any] = ({"source_hash": source_hash} if source_hash else {"tables": tables})
    body["question"] = question
    if active_sheet:
        body["active_sheet"] = active_sheet      # of tabs that could all answer, the one on screen (engine.tables)
    if job_id:
        body["jobId"] = job_id
    if conversation_id:
        body["conversation_id"] = conversation_id
    if dataset_ops:
        body["dataset_ops"] = dataset_ops        # conversation-stated measure metadata (docs/DATASET_FORMATTER.md)
    if analysis:
        body["analysis"] = analysis
    if decomposition:
        body["decomposition"] = decomposition
    if use:
        body["use"] = use
    if retry:
        body["retry"] = True
    if describe:
        body["describe"] = True
    try:
        async with _http(client, timeout) as http:
            for attempt in (1, 2):
                started = time.perf_counter()
                try:
                    r = await _send(http, "POST", f"{base}/api/reason", json=body,
                                    headers=_headers(token, request_id, dataset_attestation),
                                    timeout=timeout or DEFAULT_TIMEOUT)
                    break
                except (httpx.ReadTimeout, httpx.PoolTimeout):
                    raise                            # the engine is slow, not unreachable: asking again waits again
                except httpx.TransportError as e:
                    # A response lost between the services ended a chat turn with "send the question
                    # again" although the engine had answered (Chrome gate, 2026-10-02). The engine
                    # answers a repeated jobId with the first request's response
                    # (engine.request_replay.DurableResponseReplay), so asking once more never runs it twice.
                    request_timing.mark(f"engine_transport_{type(e).__name__}", time.perf_counter() - started)
                    if attempt == 2 or not job_id:
                        raise
                    await asyncio.sleep(1.0)
    except httpx.HTTPError as e:
        return {"status": "error", "error": f"could not reach the Prereasoner engine at {base}: {e}",
                "unreachable": True}
    # The engine returns 200 for most in-band outcomes; 401/500 carry a top-level {"error": ...}. The
    # status travels with the shaped error so the reply can say what the user can do about it.
    try:
        j = r.json()
    except ValueError:
        return {"status": "error", "http_status": r.status_code,
                "error": f"engine returned non-JSON (HTTP {r.status_code}): {r.text[:200]}"}
    if r.status_code == 409 and isinstance(j, dict) and isinstance(j.get("source_hash"), str):
        # The sheets the question named were replaced since: the caller's turn ends here and its client asks on the
        # store's sheets. Handed to the model as a tool error, the refusal became the turn's reply and was kept
        # (Chrome, 2026-12-17).
        raise StoredSourceError(409, str(j.get("error") or "the conversation's sheets changed"), j["source_hash"])
    shaped = shape_reason_response(j, job_id)
    if r.status_code >= 400:
        shaped["http_status"] = r.status_code
        if r.headers.get("retry-after", "").isdigit():
            shaped["retry_after"] = int(r.headers["retry-after"])   # how long the engine asks a refused caller to wait
    return shaped


# A prefetch is answered at once (engine/server.py start_prefetch): it waits no longer than this for that answer.
PREFETCH_TIMEOUT_SECONDS = 10.0


async def call_prefetch(question: str, tables: list[dict], conversation_id: str, *, base_url: str | None = None,
                        token: str | None = None, request_id: str | None = None,
                        client: httpx.AsyncClient | None = None, source_hash: str | None = None,
                        active_sheet: str | None = None) -> bool:
    """Have the engine read ``question`` ahead of the query that will ask it (engine/knowledge.py
    KnowledgeReasoner.prefetch): the chat turn sends the person's typed question beside its model's first round, and a
    query in the same words finds the reading made. True when the engine started it. Never raises: a prefetch that
    fails leaves the query to read the question itself."""
    base = (base_url or _engine_base_url()).rstrip("/")
    body: dict[str, Any] = ({"source_hash": source_hash} if source_hash else {"tables": tables})
    body.update({"question": question, "conversation_id": conversation_id, "prefetch": True})
    if active_sheet:
        body["active_sheet"] = active_sheet
    try:
        async with _http(client, PREFETCH_TIMEOUT_SECONDS) as http:
            r = await http.post(f"{base}/api/reason", json=body, headers=_headers(token, request_id),
                                timeout=PREFETCH_TIMEOUT_SECONDS)
        return r.status_code == 202 and bool(r.json().get("prefetch"))
    except (httpx.HTTPError, ValueError) as error:
        request_timing.count(f"prefetch_{type(error).__name__}")
        return False


def owes_retry(shaped: Any) -> bool:
    """Whether an engine answer is owed the retry: it was served very likely wrong (engine/tables.py owes_retry), with
    its likeliest reading or, where the path listed nothing, with none (its status is then an error)."""
    check = shaped.get("check") if isinstance(shaped, dict) else None
    return (isinstance(check, dict) and check.get("level") == "very_likely_wrong" and check.get("state") == "erred"
            and "retry" not in check)


async def settled_query(question: str, tables: list[dict], job_id: str | None = None,
                        conversation_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
    """`call_query`, then the retry its answer is owed when it was served very likely wrong: one settled answer, for
    a caller that cannot show an answer and revise it (the MCP tool). The retry's answer, or its word that the sheet
    cannot answer the question, takes the served answer's place and is stored as the next revision of its analysis; a
    retry that cannot answer leaves the served answer and its mark."""
    shaped = await call_query(question, tables, job_id, conversation_id, **kwargs)
    if not owes_retry(shaped):
        return shaped
    stored = shaped.get("analysis") if isinstance(shaped.get("analysis"), dict) else None
    follow = {key: kwargs[key] for key in ("base_url", "token", "timeout", "request_id", "client", "use", "active_sheet")
              if key in kwargs}
    spec = ({"action": "modify", "analysis_id": stored["analysis_id"], "slug": stored["slug"]}
            if stored and stored.get("analysis_id") and stored.get("slug") else kwargs.get("analysis"))
    again = await call_query(question, tables, None, shaped.get("conversation_id") or conversation_id, analysis=spec,
                             source_hash=shaped.get("source_hash") or kwargs.get("source_hash"), retry=True, **follow)
    return again if again.get("status") in ("answered", "clarify") else shaped


class EngineStatusError(RuntimeError):
    """The engine refused a call the chat turn depends on: 404 (the conversation is gone), 401, or
    429/503 (busy). The chat service answers with the same status, so a client can recover."""

    def __init__(self, status: int, message: str = ""):
        super().__init__(message or f"engine returned HTTP {status}")
        self.status = status


async def call_record_turn(conversation_id: str, key: str, *, turn: dict[str, Any] | None = None,
                           retry: dict[str, Any] | None = None, base_url: str | None = None,
                           token: str | None = None, request_id: str | None = None,
                           client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Keep one settled turn of a chat on the engine (engine/conversations.py TurnStore), or with ``retry`` the outcome
    of its retry: asked once more when the first try did not reach the engine or the engine failed, never after a
    timeout (the turn's reply waits on this call: at most about one TURN_RECORD_TIMEOUT). Returns how it ended,
    {"outcome": TURN_KEPT | TURN_CONFLICT | TURN_NOT_KEPT}: kept (recorded, or the same turn kept before); conflict,
    the engine keeping another outcome under the key, with ``retry`` the retry it keeps and with ``turn`` the turn it
    keeps (its answer is the turn's on every reload, so the client that asked shows it now: the outside review of
    89e23b0c, 2026-12-16, found the two told apart by the engine and not by the chat; the Chrome gate of 417f2d07,
    2026-12-17, a request delivered twice whose second run's reply was drawn over the first's kept answer); or not kept (no turn under the key, a refusal such as the person's
    storage full, no answer). A refused turn is not asked again."""
    base = (base_url or _engine_base_url()).rstrip("/")
    body: dict[str, Any] = {"id": conversation_id, "key": key}
    body.update({"retry": retry} if retry is not None else (turn or {}))
    for attempt in range(2):
        try:
            async with _http(client, TURN_RECORD_TIMEOUT) as http:
                response = await _send(http, "POST", f"{base}/api/conversation/turn", json=body,
                                       headers=_headers(token, request_id), timeout=TURN_RECORD_TIMEOUT)
        except httpx.TimeoutException:
            return {"outcome": TURN_NOT_KEPT}
        except httpx.HTTPError:
            continue
        if response.status_code == 200:
            try:
                ack = response.json()
            except ValueError:
                return {"outcome": TURN_NOT_KEPT}
            # A duplicate has a sequence. A retry without its original turn has none.
            if not (isinstance(ack, dict) and ack.get("key") == key and type(ack.get("seq")) is int and ack["seq"] > 0
                    and type(ack.get("recorded")) is bool):
                return {"outcome": TURN_NOT_KEPT}
            if ack.get("conflict"):
                kept, held = ack.get("retry"), ack.get("turn")
                return {"outcome": TURN_CONFLICT, "retry": kept if isinstance(kept, dict) else None,
                        "turn": held if isinstance(held, dict) else None}
            return {"outcome": TURN_KEPT}
        if response.status_code < 500:
            return {"outcome": TURN_NOT_KEPT}
    return {"outcome": TURN_NOT_KEPT}


async def call_analysis_catalog(conversation_id: str, *, base_url: str | None = None,
                                token: str | None = None, timeout: float | None = None,
                                request_id: str | None = None,
                                client: httpx.AsyncClient | None = None,
                                source_hash: str | None = None) -> list[dict[str, Any]] | None:
    """Load the engine-owned analysis catalog used to constrain create/modify selection. A refusal the
    client can act on raises EngineStatusError; any other failure returns None. With ``source_hash``, the snapshot
    the turn asks on, the engine checks it against the store first: replaced since, it raises StoredSourceError(409)
    and this process forgets its copies of the conversation's sheets (call_conversation_source answers from them, and
    a copy older than the store's is never answered on: the review, 2026-12-17)."""
    base = (base_url or _engine_base_url()).rstrip("/")
    params = {"conversation_id": conversation_id, **({"source_hash": source_hash} if source_hash else {})}
    try:
        async with _http(client, timeout) as http:
            response = await _send(
                http, "GET",
                f"{base}/api/analyses",
                params=params,
                headers=_headers(token, request_id),
                timeout=timeout or DEFAULT_TIMEOUT,
            )
            payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if response.status_code in (401, 404, 429, 503):
        raise EngineStatusError(response.status_code,
                                str(payload.get("error") or "") if isinstance(payload, dict) else "")
    if response.status_code == 409 and isinstance(payload, dict) and isinstance(payload.get("source_hash"), str):
        with _SOURCES_LOCK:
            for key in [key for key in _SOURCES if key[1] == conversation_id]:
                del _SOURCES[key]
        raise StoredSourceError(409, str(payload.get("error") or "the conversation's sheets changed"),
                                payload["source_hash"])
    if response.status_code != 200 or not isinstance(payload, dict):
        return None
    analyses = payload.get("analyses")
    return analyses if isinstance(analyses, list) else []


async def call_describe(tables: list[dict], *, base_url: str | None = None,
                        token: str | None = None, timeout: float | None = None,
                        request_id: str | None = None,
                        client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Per-table coverage hint via the engine's stateless /api/dimension, its SQL datatype readout.

    Honest scope limit (docs/MCP.md): this reports each column's SQL type, its key and the knowledgebase type the
    engine reads it as, not which cells actually resolved to world entities. Returns one readout per table, under the
    name its person gave it, which the reply calls it by.
    """
    base = (base_url or _engine_base_url()).rstrip("/")
    headers = _headers(token, request_id)
    out: list[dict[str, Any]] = []
    async with _http(client, timeout) as http:
        for t in tables or []:
            name = t.get("display_name") or t.get("name") or "data"
            data = t.get("data") or ""
            if not data.strip():
                continue
            try:
                r = await _send(http, "POST", f"{base}/api/dimension",
                                json={"data": data, "table": name, "mode": "analyze"},
                                headers=headers,
                                timeout=timeout or DEFAULT_TIMEOUT)
                j = r.json()
            except (httpx.HTTPError, ValueError) as e:
                out.append({"table": name, "error": str(e)})
                continue
            if j.get("error"):
                out.append({"table": name, "error": j["error"]})
                continue
            cols = [{key: c.get(key) for key in ("name", "sql_type", "key", "knowledgebase_type", "row_type")}
                    for c in (j.get("columns") or []) if isinstance(c, dict)]
            out.append({
                "table": name,
                "columns": cols,
                # the columns the engine can join to the knowledgebase: the coverage hint
                "knowledgebase_columns": [c["name"] for c in cols if c.get("knowledgebase_type")],
            })
    return {"tables": out}
