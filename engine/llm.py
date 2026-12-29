"""llm.py — the ONE Gemini client for the whole product.

Gemini is the only external model, and it is always on: there is no switch. Four surfaces share this module:

- ``decide``: one call to the Gemini Developer API's closed-choice Decisions endpoint. A record's STATE (the
  question and the sheet's description) is the input; each of its questions is a closed choice among options the
  engine built, answered as a probability for every option. It returns probabilities only, never text, SQL or a
  program. It authenticates with GOOGLE_API_KEY (the Developer API; the endpoint is not on Vertex AI).
- ``embed``: the engine's text vectors when the deployment reads them from Gemini (engine/config.py VECTORS,
  gemini-embedding-2): one batchEmbedContents call on Vertex AI's global endpoint per EMBED_TEXTS texts, each text
  under Gemini Embedding 2's symmetric similarity task, VECTORS_DIMENSIONS wide and unit length. It authenticates with
  Application Default Credentials, as Vertex AI's other calls do. The same text always gets the same vector, whatever
  else a call holds, and Vertex AI's vector is the Developer API's (2026-12-13: identical floats on repeated calls, in
  batches of 1 and 8, and on both endpoints). The Developer API holds a project of its first paid tier to 3,000 texts a
  minute (a re-encoding of the knowledgebase's words was refused 429 after 9,300); Vertex AI to 300,000 a minute.
- ``write_query``: the own-data retry (engine/retry.py). One generateContent call to QUERY_MODEL (Gemini 4 Neon, on
  the Developer API only) that writes one SQLite SELECT over the request's tables, or says the tables cannot answer
  the question, as a JSON document; the caller guards and runs it. Owner's decision, 2026-11-21: the Decisions path
  never asks back for its own uncertainty, and its answer very likely wrong, or one the person retries, is retried
  by this call. It authenticates as ``decide`` does.

- The synchronous calls: ``generate_text`` (starter questions, orchestrator/suggestions.py) and
  ``stream_text`` (reference generation, /api/master/generate). One ``genai.Client`` per process, created lazily under a lock.
  Every call runs at temperature 0 with seed 0, and every failure, "not enabled" included, reaches
  the caller as ``LLMUnavailable``.
- ``AsyncGeminiClient``, driven by the chat orchestrator's tool loop (orchestrator/orchestrator.py).
  The loop speaks a small content-block protocol (``messages.stream``, ``text_stream``,
  ``get_final_message``, and ``text`` / ``tool_use`` / ``tool_result`` blocks); this class
  translates it to Gemini's content API.

Vertex AI authenticates with Application Default Credentials: the Cloud Run service account in a
deployment, ``gcloud auth application-default login`` locally. Nothing here logs a prompt, a
question, a cell, or a reply (engine/request_timing.py rules).
"""
from __future__ import annotations

import contextvars
import gzip
import hashlib
import json
import math
import threading
import time
import http.client
import ssl
import urllib.parse
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from engine import config


class LLMUnavailable(RuntimeError):
    """Gemini is unconfigured, or the call failed or timed out."""


_CLIENT = None
_CLIENT_LOCK = threading.Lock()

# A chat round waits this long for Gemini, then sends the round again. Vertex's shared pool held single requests
# for 50-120 s while its median stayed under 2 s (2026-10-10: 6 of 362 turns, every call answered 200), and the
# round had no timeout, so the turn waited them out. A 429 or 5xx is sent again on the same budget. The SDK retries a
# timeout raised by httpx, the chat image's transport (orchestrator/requirements.lock.txt holds no aiohttp).
# The SDK sends the timeout to Vertex as X-Server-Timeout, so it is a server deadline too: a round that needs longer
# is answered 504 every time it is sent. 10 s (2a82e2c) failed a compound follow-up's round twice in a row and raised
# Vertex's 504s from about 1 an hour to a quarter of its calls (2026-10-27). Its latency queues, not only holds: the
# same 87-token first round of a compound question took 5.6-38.4 s (median 27 s, 12 of 12 answered) that evening, so
# a 20 s round failed it three attempts running. A round waits 45 s, twice at most (90 s; the chat may run 300 s).
CHAT_ROUND_TIMEOUT_SECONDS = 45
CHAT_ROUND_ATTEMPTS = 2
CHAT_RETRY_STATUS_CODES = (408, 429, 500, 502, 503, 504)


def model_id() -> str:
    """The configured Gemini model id (GEMINI_MODEL)."""
    return config.llm_model()


def available() -> bool:
    """Whether Gemini on Vertex AI is configured (a project; credentials are Application Default Credentials)."""
    return config.llm_configured()



DECISIONS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"
DECISIONS_MAX_OPTIONS = 255              # the endpoint's limit on one question's options
DECISIONS_MAX_QUESTIONS = 1000           # and on one call's questions: a body of 1,800 was refused (400) and its workbook had no answers
NONE = "none"                            # the option of a question that says none of its others does
P_FLOOR = 1e-4                           # a probability is read no smaller than this
# A call answered in 0.4 s at the median and 2.2 s at p90 over 2,655 calls (decisions-probe-20261118), and the served
# reading call in 0.41 s at the median and 0.53 s at p90 (production [timing], 2026-12-01 to 12-07); a stalled call is
# sent again rather than waited out: at 20 s a stall held a question 21 s. 429 and 5xx are sent again on the same budget,
# with the server's Retry-After.
DECISIONS_TIMEOUT_SECONDS = 8.0
DECISIONS_ATTEMPTS = 4
DECISIONS_RETRY_STATUS_CODES = (408, 429, 500, 502, 503, 504)
# Connections to the Developer API kept open between calls, at most this many a host: a question makes four to six
# calls in three or four rounds, and each opened its own connection (a TLS handshake each) through urlopen.
KEPT_CONNECTIONS = 8
_KEPT: dict[str, list[http.client.HTTPSConnection]] = {}
_KEPT_LOCK = threading.Lock()
_TLS = ssl.create_default_context()


def _send(url: str, payload: bytes, headers: dict[str, str], timeout: float) -> tuple[int, str | None, bytes]:
    """POST ``payload`` to ``url`` over a kept connection: (the status, its Retry-After, the body). A kept connection
    the server closed meanwhile is opened again once; any other failure closes the connection and raises. The answer
    is asked for compressed (Google's APIs compress for a client that names gzip; an embedding call's 50 vectors came
    back in 200 KB where they took 829 KB, 2026-12-13) and read uncompressed."""
    headers = {**headers, "Accept-Encoding": "gzip", "User-Agent": "prereasoner (gzip)"}
    parts = urllib.parse.urlsplit(url)
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    for fresh_only in (False, True):
        with _KEPT_LOCK:
            idle = _KEPT.get(parts.netloc) or []
            connection = None if fresh_only or not idle else idle.pop()
        kept = connection is not None
        if connection is None:
            connection = http.client.HTTPSConnection(parts.netloc, timeout=timeout, context=_TLS)
        connection.timeout = timeout
        if connection.sock is not None:
            connection.sock.settimeout(timeout)
        try:
            connection.request("POST", path, body=payload, headers=headers)
            response = connection.getresponse()
            body = response.read()
            if (response.getheader("Content-Encoding") or "").lower() == "gzip":
                body = gzip.decompress(body)
        except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError):
            connection.close()
            if kept:
                continue                            # the server closed a kept connection: open one
            raise
        except BaseException:
            connection.close()
            raise
        if response.will_close:
            connection.close()
        else:
            with _KEPT_LOCK:
                idle = _KEPT.setdefault(parts.netloc, [])
                if len(idle) < KEPT_CONNECTIONS:
                    idle.append(connection)
                    connection = None
            if connection is not None:
                connection.close()
        return response.status, response.getheader("Retry-After"), body
    raise ConnectionError("the connection closed")


@dataclass(frozen=True)
class Decision:
    """One Decisions answer: for each question, the probability of each of its options; the input tokens billed."""
    fields: dict[str, dict[str, float]]
    tokens: int


def decisions_payload(state: dict, questions: dict) -> bytes:
    """The request body, as bytes: one STATE input and one closed choice per question. Keys are sorted, so a record
    gives one body, and an evaluation can replay a recorded answer by the body's hash (``decision_hash``)."""
    body = {"model": config.DECISIONS_MODEL, "input": "STATE:\n" + json.dumps(state, ensure_ascii=False), "questions": {}}
    for name, question in questions.items():
        criteria = question["criteria"]
        if not 2 <= len(criteria) <= DECISIONS_MAX_OPTIONS:
            raise ValueError(f"question {name} has {len(criteria)} options")
        body["questions"][name] = {"type": "choice", "instructions": question["instructions"], "criteria": criteria}
    return json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")


def decision_hash(payload: bytes) -> str:
    """The body's identity (sha256), the key a recorded answer is replayed by."""
    return hashlib.sha256(payload).hexdigest()


def _post_developer(url: str, payload: bytes, timeout_seconds: float, attempts: int, label: str) -> dict:
    """One body POSTed to a Gemini Developer API endpoint with the deployment's key, sent again on a stall, a 429 or a
    5xx (with the server's Retry-After) within the request's time; the parsed JSON answer. Raises LLMUnavailable."""
    from engine.request_deadline import remaining

    key = config.decisions_key()
    if not key:
        raise LLMUnavailable(f"the {label} call has no key for this deployment")
    wait = 1.0
    for attempt in range(attempts):
        budget = remaining()
        timeout = timeout_seconds if budget is None else max(0.1, min(timeout_seconds, budget))
        try:
            status, after, body = _send(url, payload, {"Content-Type": "application/json", "x-goog-api-key": key}, timeout)
            if status < 300:
                return json.loads(body.decode("utf-8"))
            if status not in DECISIONS_RETRY_STATUS_CODES or attempt + 1 == attempts:
                raise LLMUnavailable(f"{label} call failed ({status})")
            pause = float(after) if after and after.replace(".", "", 1).isdecimal() else wait
        except (TimeoutError, ConnectionError, OSError, http.client.HTTPException, ValueError) as exc:
            if attempt + 1 == attempts:
                raise LLMUnavailable(f"{label} call failed ({type(exc).__name__})") from None
            pause = wait
        budget = remaining()
        if budget is not None and budget <= pause:
            raise LLMUnavailable(f"{label} call ran out of the request's time")
        time.sleep(pause)
        wait = min(wait * 2, 8.0)
    raise LLMUnavailable(f"{label} call failed")


_VERTEX_CREDENTIALS = None
_VERTEX_LOCK = threading.Lock()


def _vertex_token() -> str:
    """An access token of the deployment's Application Default Credentials, refreshed when near its end."""
    global _VERTEX_CREDENTIALS
    import google.auth
    from google.auth.transport.requests import Request
    with _VERTEX_LOCK:
        if _VERTEX_CREDENTIALS is None:
            _VERTEX_CREDENTIALS, _project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        if not _VERTEX_CREDENTIALS.valid:
            _VERTEX_CREDENTIALS.refresh(Request())
        return _VERTEX_CREDENTIALS.token


def _post_vertex(url: str, payload: bytes, timeout_seconds: float, attempts: int, label: str) -> dict:
    """``_post_developer``'s rules for a Vertex AI endpoint, authenticated with Application Default Credentials."""
    from engine.request_deadline import remaining

    wait = 1.0
    for attempt in range(attempts):
        budget = remaining()
        timeout = timeout_seconds if budget is None else max(0.1, min(timeout_seconds, budget))
        try:
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {_vertex_token()}"}
            status, after, body = _send(url, payload, headers, timeout)
            if status < 300:
                return json.loads(body.decode("utf-8"))
            if status not in DECISIONS_RETRY_STATUS_CODES or attempt + 1 == attempts:
                raise LLMUnavailable(f"{label} call failed ({status})")
            pause = float(after) if after and after.replace(".", "", 1).isdecimal() else wait
        except LLMUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - credentials, transport and parse failures are one outage to callers
            if attempt + 1 == attempts:
                raise LLMUnavailable(f"{label} call failed ({type(exc).__name__})") from None
            pause = wait
        budget = remaining()
        if budget is not None and budget <= pause:
            raise LLMUnavailable(f"{label} call ran out of the request's time")
        time.sleep(pause)
        wait = min(wait * 2, 8.0)
    raise LLMUnavailable(f"{label} call failed")


def _post_decisions(payload: bytes) -> dict:
    """The endpoint's answer to one body: {"answers": {...}, "tokens": n}. Raises LLMUnavailable."""
    result = _post_developer(DECISIONS_ENDPOINT, payload, DECISIONS_TIMEOUT_SECONDS, DECISIONS_ATTEMPTS, "Decisions")
    if not isinstance(result, dict) or "answers" not in result:
        raise LLMUnavailable("Decisions call failed (no answers)")
    usage = result.get("usage")
    if usage is not None and not isinstance(usage, dict):     # an empty list was read as no usage, 0 tokens
        raise LLMUnavailable("Decisions call failed (its usage is no object)")
    return {"answers": result["answers"], "tokens": None if usage is None else usage.get("total_input_tokens")}     # decide checks it


# The transport ``decide`` sends a body through. An evaluation may set it to replay recorded answers by
# ``decision_hash``; serving never changes it.
DECISIONS_TRANSPORT = _post_decisions


EMBED_ENDPOINT = "https://aiplatform.googleapis.com/v1/projects/{project}/locations/global/publishers/google/models/{model}:batchEmbedContents"
EMBED_TEXTS = 50                 # texts one call holds (the endpoint takes 100 at most)
EMBED_CONCURRENT = 8             # a background encoding's calls a process has in flight at once
# A question's own texts (``embed(..., urgent=True)``) go on a pool of their own, which no background call enters, so a
# question's phrases never queue behind an upload's vectors; and as several small calls at once, since a call's time
# grows with its texts (2026-12-14, the global endpoint: 5 texts 0.37 s, 40 texts 1.1 s; a question's 34 phrases 0.86 s
# in one call, 0.33 s as calls of 5, 0.41 s as calls of 9). Spread over the pool's calls, EMBED_URGENT_TEXTS at least
# and EMBED_TEXTS at most a call.
EMBED_URGENT_TEXTS = 9
EMBED_URGENT_CONCURRENT = 8
EMBED_CHARACTERS = 512           # characters of a text read
EMBED_TASK = "task: sentence similarity | query: "     # Gemini Embedding 2's symmetric similarity task, as documented
# The endpoint reads about 100 texts a second for the project whatever the calls' size or number in flight (25 to 100
# texts a call, 1 to 64 calls at once, short or 40-word texts alike, 2026-12-13): a call of 25 texts takes 0.7 s alone
# and 7 s beside 31 others. A stalled call is sent again; 429 and 5xx on the same budget.
EMBED_TIMEOUT_SECONDS = 30.0
EMBED_ATTEMPTS = 4
_EMBED_POOLS = {}                # urgent -> the process's pool of embedding calls
_EMBED_POOL_LOCK = threading.Lock()


def embed_identity() -> str:
    """What makes two of embed's vectors alike beyond the model and width: the task they are asked under and the
    characters of a text read. A vector held under another is another source's (engine/program/stock.py
    vector_identity)."""
    return json.dumps({"task": EMBED_TASK, "characters": EMBED_CHARACTERS}, sort_keys=True)


def embed_payload(texts: list[str]) -> bytes:
    """The batchEmbedContents body of one call: each text, read to EMBED_CHARACTERS, under EMBED_TASK."""
    body = {"requests": [{"content": {"parts": [{"text": EMBED_TASK + text[:EMBED_CHARACTERS]}]},
                          "outputDimensionality": config.VECTORS_DIMENSIONS} for text in texts]}
    return json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _post_embed(texts: list[str]):
    """The vectors of one call's texts, [len(texts), VECTORS_DIMENSIONS] float32. Raises LLMUnavailable."""
    import numpy as np

    if not config.GOOGLE_CLOUD_PROJECT:
        raise LLMUnavailable("the Embedding call has no Google Cloud project for this deployment")
    result = _post_vertex(EMBED_ENDPOINT.format(project=config.GOOGLE_CLOUD_PROJECT, model=config.VECTORS),
                          embed_payload(texts), EMBED_TIMEOUT_SECONDS, EMBED_ATTEMPTS, "Embedding")
    try:
        vectors = np.array([item["values"] for item in result["embeddings"]], dtype=np.float32)
    except (KeyError, TypeError, ValueError) as exc:
        raise LLMUnavailable(f"Embedding call failed ({type(exc).__name__})") from None
    if vectors.shape != (len(texts), config.VECTORS_DIMENSIONS):
        raise LLMUnavailable("Embedding answer does not hold its texts' vectors")
    return vectors


# The transport ``embed`` sends one call's texts through: texts -> their vectors. An evaluation may set it to read
# vectors it stored by text (regress/eval_sets.py VectorStore); serving never changes it.
EMBED_TRANSPORT = _post_embed


def _embed_pool(urgent: bool):
    from concurrent.futures import ThreadPoolExecutor

    with _EMBED_POOL_LOCK:
        if urgent not in _EMBED_POOLS:
            _EMBED_POOLS[urgent] = ThreadPoolExecutor(max_workers=EMBED_URGENT_CONCURRENT if urgent else EMBED_CONCURRENT,
                                                      thread_name_prefix="embed-urgent" if urgent else "embed")
        return _EMBED_POOLS[urgent]


def _embed_call(texts: list[str]):
    """One embedding call as its lane runs it: not sent when the request's time ran out while it was queued
    (RequestTimedOut, as every call past the request's deadline)."""
    from engine.request_deadline import remaining

    remaining()
    return EMBED_TRANSPORT(texts)


def embed(texts: list[str], *, urgent: bool = False):
    """The unit vectors of ``texts`` from Gemini Embedding 2, [len(texts), VECTORS_DIMENSIONS] float32 in their order:
    the distinct texts EMBED_TEXTS a call, EMBED_CONCURRENT calls of the process in flight at once; a question's own
    (``urgent``) on their own pool, spread over its EMBED_URGENT_CONCURRENT calls. A text's vector does not depend on
    the call it is sent in. Raises LLMUnavailable, or RequestTimedOut past the request's deadline."""
    import numpy as np

    distinct = list(dict.fromkeys(texts))
    if not distinct:
        return np.zeros((0, config.VECTORS_DIMENSIONS), np.float32)
    size = min(EMBED_TEXTS, max(EMBED_URGENT_TEXTS, math.ceil(len(distinct) / EMBED_URGENT_CONCURRENT))) if urgent else EMBED_TEXTS
    calls = [distinct[start:start + size] for start in range(0, len(distinct), size)]
    # Every call, a lone one too, runs on its lane's pool (a lone call ran in its caller's thread, past the lane's bound:
    # 12 in flight at a bound of 8, the 2026-12-15 review), in its caller's context, so it sees the request's deadline
    # (engine/request_deadline: a ContextVar, which a pool's thread does not inherit). A process has at most
    # EMBED_CONCURRENT + EMBED_URGENT_CONCURRENT calls in flight, a question's own never behind a background encoding's.
    jobs = [_embed_pool(urgent).submit(contextvars.copy_context().run, _embed_call, call) for call in calls]
    try:
        parts = [job.result() for job in jobs]
    except BaseException:
        for job in jobs:     # one call failed: the texts' vectors are not had, and the calls still queued are not sent
            job.cancel()
        raise
    vectors = np.concatenate(parts).astype(np.float32)
    vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
    row = {text: at for at, text in enumerate(distinct)}
    return vectors[[row[text] for text in texts]]


QUERY_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# Gemini 4 Neon at its low thinking level wrote a probe's query in 5.3 s (2026-11-21); high, its default, thinks far
# longer. It takes no temperature or seed: the same body may be answered with another query.
QUERY_THINKING = "low"
QUERY_MAX_OUTPUT_TOKENS = 8192
QUERY_TIMEOUT_SECONDS = 60.0
QUERY_ATTEMPTS = 2
QUERY_SCHEMA = {
    "type": "object",
    "properties": {
        "answerable": {"type": "boolean", "description": "whether the tables hold what the question asks"},
        "sql": {"type": "string", "description": "one SQLite SELECT statement answering the question; empty when not answerable"},
        "reason": {"type": "string", "description": "one sentence: how the query reads the question, or why the tables cannot answer it"},
    },
    "required": ["answerable", "sql", "reason"],
}


@dataclass(frozen=True)
class WrittenQuery:
    """The retry model's answer: one SQLite SELECT, or that the tables cannot answer the question, with its one-sentence
    reason; the tokens billed (input, output with thinking)."""
    answerable: bool
    sql: str
    reason: str
    input_tokens: int = 0
    output_tokens: int = 0


def query_payload(system: str, prompt: str) -> bytes:
    """The generateContent body of one retry: the system instruction, the prompt, the JSON schema of its answer and the
    thinking level. Keys are sorted, so a prompt gives one body (``decision_hash`` keys a recorded answer)."""
    body = {"model": config.QUERY_MODEL,
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": QUERY_SCHEMA,
                                 "thinkingConfig": {"thinkingLevel": QUERY_THINKING},
                                 "maxOutputTokens": QUERY_MAX_OUTPUT_TOKENS}}
    return json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _post_query(payload: bytes) -> dict:
    """The model's answer to one retry body: {"text": its JSON answer, "usage": {...}}. Raises LLMUnavailable."""
    body = json.loads(payload.decode("utf-8"))
    model = body.pop("model")
    result = _post_developer(QUERY_ENDPOINT.format(model=model), json.dumps(body, ensure_ascii=False).encode("utf-8"),
                             QUERY_TIMEOUT_SECONDS, QUERY_ATTEMPTS, "Retry query")
    try:
        parts = result["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMUnavailable(f"Retry query call failed ({type(exc).__name__})") from None
    text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    return {"text": text, "usage": result.get("usageMetadata") or {}}


# The transport ``write_query`` sends a body through; an evaluation may replay recorded answers by ``decision_hash``.
QUERY_TRANSPORT = _post_query


def write_query(system: str, prompt: str) -> WrittenQuery:
    """One retry call: the query the model writes for ``prompt`` (engine/retry.py builds it), or its word that the
    tables cannot answer the question. Raises LLMUnavailable and nothing else: also for an answer that says it can be
    answered and holds no query, which was served as the model's word that it cannot (2026-12-25)."""
    answer = QUERY_TRANSPORT(query_payload(system, prompt))
    try:
        parsed = json.loads(answer.get("text") or "")
        answerable, sql, reason = bool(parsed["answerable"]), str(parsed.get("sql") or ""), str(parsed.get("reason") or "")
    except (ValueError, KeyError, TypeError) as exc:
        raise LLMUnavailable(f"Retry query answer is not its JSON ({type(exc).__name__})") from None
    if answerable and not sql.strip():
        raise LLMUnavailable("Retry query answer holds no query")
    usage = answer.get("usage") or {}
    return WrittenQuery(answerable, sql.strip(), reason.strip(),
                        int(usage.get("promptTokenCount") or 0),
                        int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0))


# The Decisions calls this process has left unanswered (``decide`` raised LLMUnavailable). A caller that reads a failed
# call as "no answer" (a key's or a cell's question, engine/relations.py decide_keys, engine/kb_columns.py decide_columns)
# derives a result its request alone may use: the process kept a workbook's keyless result by its content and a
# conversation stored a table's preparation without the cells the call left out, so one workbook got other links on
# another instance and every later question on this one, unmarked (review of 2026-12-06). What was derived while the
# count rose is neither kept nor stored (engine/relations.py memoized, engine/prepared.py Preparations.get), and the next
# request asks again. A call another request left unanswered meanwhile counts too: that result is derived again.
_UNANSWERED = [0]
_UNANSWERED_LOCK = threading.Lock()


def unanswered() -> int:
    """How many Decisions calls this process has left unanswered so far."""
    with _UNANSWERED_LOCK:
        return _UNANSWERED[0]


def _probability(name: str, value) -> float:
    """A probability the Decisions API answered: a finite number from 0 to 1, else the call is unanswered (a null, a
    string, NaN or 1.7 raised TypeError or ValueError, or passed, where ``decide`` promises LLMUnavailable alone)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= value <= 1.0:
        raise LLMUnavailable(f"Decisions answer for {name} holds {value!r}, not a probability")
    return float(value)


# The most tokens one answer can bill: the largest whole number JSON carries exactly. A count past it is no count.
MAX_TOKENS = 2 ** 53 - 1


def _tokens(value) -> int:
    """The input tokens a Decisions answer billed, as the provider wrote it: none (0), or a JSON integer from 0 to
    MAX_TOKENS; anything else leaves the call unanswered, never coerced (True was read as 1, "8" as 8, 1.9 as 1, and an
    infinite count raised OverflowError where ``decide`` promises LLMUnavailable alone)."""
    if value is None:
        return 0
    if type(value) is not int or not 0 <= value <= MAX_TOKENS:
        raise LLMUnavailable(f"Decisions answer bills {str(value)[:40]!r} tokens")
    return value


def in_parts(questions: dict) -> dict:
    """``questions`` as the endpoint takes them: one of more options than one question may hold as several, side by side
    under names of their own, each of as many of its options as one holds, in their order, and its NONE. Every other
    question, and one of too many options with no NONE to read its parts against, stays as it is."""
    out = {}
    for name, question in questions.items():
        criteria = question["criteria"]
        if len(criteria) <= DECISIONS_MAX_OPTIONS or NONE not in criteria:
            out[name] = question
            continue
        options = [option for option in criteria if option != NONE]
        for at in range(0, len(options), DECISIONS_MAX_OPTIONS - 1):
            held = options[at:at + DECISIONS_MAX_OPTIONS - 1]
            out[f"{name}__{at}" if at else name] = {**question, "criteria": {**{option: criteria[option] for option in held}, NONE: criteria[NONE]}}
    return out


def as_one(first: Mapping[str, float], others: Sequence[Mapping[str, float]]) -> tuple[dict[str, float], list[dict[str, float]]]:
    """The answers of the questions one question was asked in (``first``, and ``others``, each with a NONE) as one question
    over all their options would say: each option as likely against none as its own question holds it, none as likely as
    the first holds it. Returns the first's, none among them, and each other's without its none."""
    none = max(first[NONE], P_FLOOR)
    odds = [{option: none * p / max(part[NONE], P_FLOOR) for option, p in part.items() if option != NONE} for part in others]
    whole = sum(first.values()) + sum(odd for part in odds for odd in part.values())
    return {option: p / whole for option, p in first.items()}, [{option: odd / whole for option, odd in part.items()} for part in odds]


def decide(state: dict, questions: dict) -> Decision:
    """One closed-choice call: ``questions`` maps a name to {"instructions", "criteria": {option: description}}.
    Returns each question's probabilities over exactly its options. Raises LLMUnavailable and nothing else, and counts
    each call it leaves unanswered (``unanswered``): an answer whose envelope is no object where one is expected (a
    list raised AttributeError) is one. More questions than one call may hold are asked in several, each with the whole
    STATE: a sheet of any number of columns is read. More options than one question may hold are asked in several
    questions (in_parts) and read as one (as_one): over a sheet whose columns list hundreds of items one question offered
    257, no body was made of it, and the person had an error for an answer (a public test table, 2026-12-29). A question
    the endpoint takes in no form leaves its call unanswered too."""
    asked = in_parts(questions)
    if len(asked) > len(questions):
        said, fields = decide(state, asked), {}
        for name, question in questions.items():
            parts = [said.fields[part] for part in in_parts({name: question})]
            if len(parts) > 1:
                first, others = as_one(parts[0], parts[1:])
                parts = [first, *others]
            fields[name] = {option: p for part in parts for option, p in part.items()}
        return Decision(fields, said.tokens)
    if len(questions) > DECISIONS_MAX_QUESTIONS:
        names = list(questions)
        parts = [decide(state, {name: questions[name] for name in names[at:at + DECISIONS_MAX_QUESTIONS]}) for at in range(0, len(names), DECISIONS_MAX_QUESTIONS)]
        return Decision({name: held for part in parts for name, held in part.fields.items()}, sum(part.tokens for part in parts))
    try:
        try:
            payload = decisions_payload(state, questions)
        except ValueError as exc:
            raise LLMUnavailable(f"Decisions call not asked: {exc}") from None
        answer = DECISIONS_TRANSPORT(payload)
        answers = answer.get("answers") if isinstance(answer, dict) else None
        if not isinstance(answers, dict):
            raise LLMUnavailable("Decisions answer holds no answers")
        fields = {}
        for name, question in questions.items():
            entry = answers.get(name)
            probabilities = entry.get("probabilities") if isinstance(entry, dict) else None
            if not isinstance(probabilities, dict) or set(probabilities) != set(question["criteria"]):
                raise LLMUnavailable(f"Decisions answer for {name} does not hold its options")
            fields[name] = {option: _probability(name, value) for option, value in probabilities.items()}
        tokens = _tokens(answer.get("tokens"))
    except LLMUnavailable:
        with _UNANSWERED_LOCK:
            _UNANSWERED[0] += 1
        raise
    return Decision(fields, tokens)

def _client():
    """The process's one Vertex AI client. Its credentials are read on its first request."""
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            from google import genai

            _CLIENT = genai.Client(vertexai=True, project=config.GOOGLE_CLOUD_PROJECT,
                                   location=config.GEMINI_LOCATION)
        return _CLIENT


def _config(system: str, max_output_tokens: int, timeout_seconds: float,
            json_schema: dict | None = None, thinking: str | None = None):
    from google.genai import types
    from engine.request_deadline import remaining

    budget = remaining()
    if budget is not None:
        timeout_seconds = min(timeout_seconds, budget)

    json_mode = ({"response_mime_type": "application/json", "response_json_schema": json_schema}
                 if json_schema is not None else {})
    thinking_mode = ({"thinking_config": types.ThinkingConfig(thinking_level=thinking)}
                     if thinking is not None else {})
    return types.GenerateContentConfig(
        system_instruction=system,
        max_output_tokens=max_output_tokens,
        temperature=0.0,
        seed=0,
        http_options=types.HttpOptions(timeout=int(timeout_seconds * 1000)),
        **json_mode,
        **thinking_mode,
    )


def generate_text(*, system: str, prompt: str, max_output_tokens: int,
                  json_schema: dict | None = None, timeout_seconds: float = 30.0,
                  thinking: str | None = None) -> str:
    """Gemini's reply to ``prompt``: a JSON document of ``json_schema``'s shape when one is given.

    ``timeout_seconds`` bounds the call. ``thinking`` is the model's thinking level ("LOW", "HIGH");
    None leaves the model's default. Raises ``LLMUnavailable`` and nothing else."""
    if not available():
        raise LLMUnavailable("Gemini is not configured for this deployment")
    try:
        response = _client().models.generate_content(
            model=model_id(), contents=prompt,
            config=_config(system, max_output_tokens, timeout_seconds, json_schema, thinking),
        )
        text = response.text
    except Exception as exc:  # noqa: BLE001 — client, credential, API, and timeout failures are one outage to callers
        raise LLMUnavailable(f"Gemini call failed ({type(exc).__name__})") from exc
    if not text or not text.strip():
        raise LLMUnavailable("Gemini returned no text")
    return text


def stream_text(*, system: str, prompt: str, max_output_tokens: int,
                timeout_seconds: float = 60.0) -> Iterator[str]:
    """Yield Gemini's reply to ``prompt`` in chunks, as they arrive.

    ``timeout_seconds`` bounds each wait for the next chunk. Raises ``LLMUnavailable`` here when
    Gemini is not available, and from the iteration when the call fails or produces no text."""
    if not available():
        raise LLMUnavailable("Gemini is not configured for this deployment")
    return _stream(system, prompt, max_output_tokens, timeout_seconds)


def _stream(system: str, prompt: str, max_output_tokens: int, timeout_seconds: float) -> Iterator[str]:
    produced = False
    try:
        chunks = _client().models.generate_content_stream(
            model=model_id(), contents=prompt,
            config=_config(system, max_output_tokens, timeout_seconds),
        )
        for chunk in chunks:
            from engine.request_deadline import remaining
            remaining()
            text = chunk.text
            if text:
                produced = True
                yield text
    except Exception as exc:  # noqa: BLE001 — as in generate_text
        raise LLMUnavailable(f"Gemini stream failed ({type(exc).__name__})") from exc
    if not produced:
        raise LLMUnavailable("Gemini returned no text")


# ---------- the chat orchestrator's async client ----------

@dataclass
class GeminiBlock:
    type: str
    text: str = ""
    name: str = ""
    input: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    # Gemini signs its reasoning on the part that carries it. A function call sent back without its
    # signature is rejected by models that validate them, so every block keeps the one it came with.
    thought_signature: bytes | None = None


@dataclass
class GeminiResponse:
    content: list[GeminiBlock]
    stop_reason: str


def _field(block: Any, name: str, default: Any = None) -> Any:
    """A block's field, whether the block is a GeminiBlock or a dict the orchestrator built."""
    if isinstance(block, dict):
        return block.get(name, default)
    return getattr(block, name, default)


class _GeminiMessageStream:
    def __init__(self, client: "AsyncGeminiClient", kwargs: dict[str, Any]):
        self._client = client
        self._kwargs = kwargs
        self._response: GeminiResponse | None = None

    async def __aenter__(self) -> "_GeminiMessageStream":
        self._response = await self._client.generate(**self._kwargs)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    @property
    def text_stream(self):
        return self._text_stream()

    async def _text_stream(self):
        for block in (self._response.content if self._response else []):
            if block.type == "text" and block.text:
                yield block.text

    async def get_final_message(self) -> GeminiResponse:
        if self._response is None:
            raise RuntimeError("Gemini message stream was not entered")
        return self._response


class _GeminiMessages:
    def __init__(self, client: "AsyncGeminiClient"):
        self._client = client

    def stream(self, **kwargs: Any) -> _GeminiMessageStream:
        return _GeminiMessageStream(self._client, kwargs)


class AsyncGeminiClient:
    """The chat tool loop's content-block protocol over ``google-genai`` Vertex AI, one per turn."""

    def __init__(self, *, model: str, project: str | None = None, location: str = "global"):
        self.model = model
        self.project = project
        self.location = location
        self.messages = _GeminiMessages(self)
        self._client = None
        self._tool_names: dict[str, str] = {}

    async def __aenter__(self) -> "AsyncGeminiClient":
        from google import genai

        self._client = genai.Client(
            vertexai=True,
            project=self.project,
            location=self.location,
        )
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aio.aclose()
            client.close()

    @staticmethod
    def _tools(tools: list[dict[str, Any]]):
        from google.genai import types

        return types.Tool(function_declarations=[
            types.FunctionDeclaration(
                name=tool["name"],
                description=tool.get("description", ""),
                parameters_json_schema=tool.get("input_schema", {}),
            )
            for tool in tools
        ])

    @staticmethod
    def _tool_config(tool_choice: dict[str, Any] | None):
        """``{"type": "tool", "name": n}`` forces a call of ``n``; ``{"type": "any"}`` a call of one of the tools given;
        ``{"type": "none"}`` allows no call."""
        if tool_choice is None:
            return None
        from google.genai import types

        if tool_choice.get("type") == "tool":
            calling = types.FunctionCallingConfig(
                mode=types.FunctionCallingConfigMode.ANY,
                allowed_function_names=[tool_choice["name"]],
            )
        elif tool_choice.get("type") == "any":
            calling = types.FunctionCallingConfig(mode=types.FunctionCallingConfigMode.ANY)
        elif tool_choice.get("type") == "none":
            calling = types.FunctionCallingConfig(mode=types.FunctionCallingConfigMode.NONE)
        else:
            raise ValueError(f"unsupported tool_choice: {tool_choice.get('type')!r}")
        return types.ToolConfig(function_calling_config=calling)

    def _contents(self, messages: list[dict[str, Any]]):
        from google.genai import types

        contents = []
        for message in messages:
            role = "model" if message.get("role") == "assistant" else "user"
            raw = message.get("content", "")
            parts = []
            if isinstance(raw, str):
                parts.append(types.Part.from_text(text=raw))
            elif isinstance(raw, list):
                for block in raw:
                    block_type = _field(block, "type")
                    signature = _field(block, "thought_signature")
                    if block_type == "text":
                        text = _field(block, "text", "")
                        if text:
                            parts.append(types.Part(text=text, thought_signature=signature))
                    elif block_type == "tool_use":
                        name = _field(block, "name", "")
                        tool_id = _field(block, "id", "")
                        if tool_id:
                            self._tool_names[tool_id] = name
                        parts.append(types.Part(
                            function_call=types.FunctionCall(name=name, args=_field(block, "input") or {}),
                            thought_signature=signature,
                        ))
                    elif block_type == "tool_result":
                        tool_id = _field(block, "tool_use_id", "")
                        name = self._tool_names.get(tool_id, tool_id)
                        content = _field(block, "content", "")
                        response = {"error": content} if _field(block, "is_error", False) else {"result": content}
                        parts.append(types.Part.from_function_response(name=name, response=response))
            # A turn of function responses holds nothing else. With a text part beside them (the chat's
            # note after the tool results of a reopened conversation) Vertex answers 400 "Requests ending
            # with a model turn are not supported", and every follow-up's presentation fell back to plain
            # text (2026-10-02). The text follows as a user turn of its own.
            responses = [part for part in parts if part.function_response is not None]
            if responses and len(responses) < len(parts):
                contents.append(types.Content(role=role, parts=responses))
                parts = [part for part in parts if part.function_response is None]
            if parts:
                contents.append(types.Content(role=role, parts=parts))
        return contents

    def _response(self, response) -> GeminiResponse:
        candidates = getattr(response, "candidates", None) or []
        content = getattr(candidates[0], "content", None) if candidates else None
        text, text_signature, calls = "", None, []
        for part in (getattr(content, "parts", None) or []):
            call = part.function_call
            if call is not None:
                name = call.name or ""
                block_id = f"gemini:{name}:{uuid.uuid4().hex}"
                self._tool_names[block_id] = name
                calls.append(GeminiBlock(type="tool_use", name=name, input=dict(call.args or {}),
                                         id=block_id, thought_signature=part.thought_signature))
            elif not part.thought:
                text += part.text or ""
                text_signature = text_signature or part.thought_signature
        blocks = ([GeminiBlock(type="text", text=text, thought_signature=text_signature)] if text else []) + calls
        return GeminiResponse(content=blocks, stop_reason="tool_use" if calls else "end_turn")

    async def generate(self, *, model: str, max_tokens: int, system: str,
                       messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                       tool_choice: dict[str, Any] | None = None,
                       thinking: str | None = None) -> GeminiResponse:
        """``thinking`` is the model's thinking level ("LOW", "HIGH"); None leaves the model's default."""
        if self._client is None:
            raise RuntimeError("Gemini client was not entered")
        from google.genai import types

        response = await self._client.aio.models.generate_content(
            model=model or self.model,
            contents=self._contents(messages),
            config=types.GenerateContentConfig(
                system_instruction=system,
                max_output_tokens=max_tokens,
                # As every call (the module doc): the chat's turns repeat, so a gate rerun compares replies.
                temperature=0.0,
                seed=0,
                tools=[self._tools(tools)] if tools else None,
                tool_config=self._tool_config(tool_choice),
                thinking_config=(types.ThinkingConfig(thinking_level=thinking)
                                 if thinking is not None else None),
                http_options=types.HttpOptions(
                    timeout=CHAT_ROUND_TIMEOUT_SECONDS * 1000,
                    retry_options=types.HttpRetryOptions(attempts=CHAT_ROUND_ATTEMPTS,
                                                         http_status_codes=list(CHAT_RETRY_STATUS_CODES)),
                ),
            ),
        )
        return self._response(response)
