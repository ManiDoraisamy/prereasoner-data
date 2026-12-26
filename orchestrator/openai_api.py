"""The OpenAI-compatible chat completions a model router (OpenRouter) calls: POST /v1/chat/completions, GET /v1/models.

One path. A request becomes the web chat's own turn: its attached tables are uploaded to the conversation its chat
names (engine/conversations.py keyed_conversation_id, by ``conversation_key``) and the question runs through
``run_chat`` by the snapshot's hash, as the web clients ask (orchestrator/server.py). This module only reads the
request and writes the reply; orchestrator/server.py runs the turn.

Reading a request (``parse_request``):
- The tables are CSV (or TSV), attached as a ``file`` part (``file_data``, a base64 data URL: the shape OpenAI's and
  OpenRouter's chat completions carry), as a text part that is the file's contents (``File: "name"`` then the rows,
  as chat clients inline an attachment), or as a fenced block of delimited rows. A spreadsheet (.xlsx, .xls), a PDF,
  an image or a URL is refused (415) and the reply says to attach each worksheet as CSV. Every message's tables are
  read, a later one of the same name replacing an earlier: a router resends the whole chat on every turn. An answer's
  text is never one: each answer carries its query in a fenced block, and a query whose lines hold as many commas each
  reads as rows, which took the place of a session's tables (review, 2026-12-26).
- A chat that names its ``session_id`` keeps its tables between requests, so a caller sends each table whole once and
  then only what changed. A ``file`` part whose data URL carries ``key=<column>`` (``data:text/csv;key=Response%20ID;
  base64,...``, the column's header percent-encoded) holds the table's header and the rows that changed: each key
  value's rows take the place of the ones the chat holds, and a row that is empty but for its key removes them; a
  table left with no row is held no more (engine/changed_rows.py). Where the chat does not hold the table, or holds it
  with other columns, the request is refused (409, ``table_not_held`` or ``columns_differ``) and the caller sends its
  tables whole. A request that attaches nothing is asked over the tables the chat holds; where it holds none, or names
  no session, it is refused (400, ``table_required``). Until 2026-12-08 such a request was told it could not be
  answered "right now", which asks a caller to send it again, to no end.
- The question is the last message, the user's; the earlier messages of the user, their tables taken out, and of the
  assistant, as they stand, are the history. What system and tool messages say is not read: the chat's own instructions
  are the orchestrator's.
- A last message that attaches files and says nothing is a sync, not a question: its files are stored and their
  preparation begins, so the question that follows finds its tables ready. Nothing is asked, counted or kept as a turn;
  the reply's content is empty. Every message's files are read on every request, in order, so a caller that sends rows
  in requests of their own resends its earlier messages as text, without their files: an earlier file read again
  after them puts its older rows back.
- The chat's key is the router's ``session_id`` (body, or the ``x-session-id`` header) when it sends one, else the
  chat's first user message with its tables and the router's end-user id: what a resent chat holds the same on every
  turn, so each turn lands on one conversation, its tables unchanged stored once (sync's ``changed`` false).
  Requests of one session may be of different people asking at once: each is asked over the tables as they then are.

Writing a reply: the answer as the web chat renders it (engine/answer_presentation.py terminal_reply), then its mark
and the mark's reason in words (engine/tables.py answer_check), since a chat client shows no icons, then the SQL query
that computed it: each answer comes with its query. An answer served
very likely wrong is owed its retry (engine/retry.py): a streamed reply sends the answer first and the retry's answer
after it, so the answer never waits for the retry (owner, 2026-11-27); a reply that is one body carries the settled
answer, as the MCP tool does (mcp_server/engine_client.py settled_query). An engine that was busy or failed answered
nothing, and a caller cannot tell the web chat's words for it from an answer: the request ends in an error (503,
``busy``, ``unavailable``), in a stream already begun as its error event, and is not counted; that the tables cannot
answer the question is an answer. Usage counts tokens as characters / 4, the
same for the prompt (every message's text and tables) and the completion. ``tables`` names each table the chat holds
after the request with its data rows, by which a caller that sends changed rows checks its own count.
"""
from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import io
import json
import math
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from engine.answer_presentation import BUSY_REPLY, UNAVAILABLE_REPLY

MODEL_ID = "prereasoner/data"
CHARS_PER_TOKEN = 4
MAX_OUTPUT_TOKENS = 4096
KEEP_ALIVE = b": keep-alive\n\n"
TABLE_SUFFIXES = {".csv": ",", ".tsv": "\t", ".tab": "\t", ".txt": None}
TABLE_TYPES = {"text/csv": ",", "application/csv": ",", "text/tab-separated-values": "\t", "text/plain": None}
REFUSED_SUFFIXES = (".xlsx", ".xlsm", ".xls", ".ods", ".numbers", ".pdf", ".json", ".docx", ".png", ".jpg", ".jpeg")
ATTACH_AS_CSV = "Attach each worksheet as a CSV file (File > Download > CSV): this model reads CSV and TSV tables."
LEVELS = {"very_likely_correct": "Very likely correct", "likely_correct": "Likely correct",
          "likely_wrong": "Likely wrong", "very_likely_wrong": "Very likely wrong"}
_FENCE = re.compile(r"```[^\n`]*\n(.*?)```", re.S)
_FILE_HEADER = re.compile(r'\A\s*File:\s*"([^"\n]{1,200})"\s*\n')
_DATA_URL = re.compile(r"\Adata:([^;,]*)(;[^,]*)?,", re.S)
_KEY = "key="                   # the data URL's parameter that names a changed-rows file's key column
_FILE_PARTS = ("file", "input_file")


class ApiRequestError(Exception):
    """A request the endpoint refuses, with the HTTP status and the OpenAI error type it answers with."""

    def __init__(self, status: int, message: str, kind: str = "invalid_request_error", code: str | None = None,
                 retry_after: int | None = None):
        super().__init__(message)
        self.status, self.kind, self.code, self.retry_after = status, kind, code, retry_after


@dataclass
class ChatCall:
    """One chat completions request, read: the turn's inputs as the web chat takes them, ``message`` empty for a sync.
    ``tables`` are its files in their order, [{name, data}], one of changed rows with its "key"."""
    message: str
    tables: list[dict] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    key: str = ""
    stream: bool = False
    prompt_chars: int = 0

    @property
    def whole(self) -> bool:
        """Whether the request carries every table its question reads: files, and none of them changed rows."""
        return bool(self.tables) and not any("key" in table for table in self.tables)


# ------------------------------------------------------------------------------------------------ reading a request
def _delimited(text: str, delimiter: str | None) -> tuple[str, str] | None:
    """(the delimiter, the rows as CSV) when ``text`` is a table: two lines or more, two fields or more on its first,
    and nine lines in ten holding as many fields as the first; else None. A tab-separated table is written as CSV,
    the engine's inline shape."""
    lines = [line for line in text.strip("\n").splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    candidates = [delimiter] if delimiter else [",", "\t", ";", "|"]
    for mark in candidates:
        rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=mark))
        width = len(rows[0]) if rows else 0
        if width < 2:
            continue
        if sum(1 for row in rows if len(row) == width) < 0.9 * len(rows):
            continue
        if mark == ",":
            return mark, "\n".join(lines) + "\n"
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerows(rows)
        return mark, out.getvalue()
    return None


def _decoded(data: str) -> tuple[str, str | None, bytes]:
    """(the media type, the key column of a changed-rows file or None, the bytes) of a ``file_data`` value: a base64
    data URL, or plain base64."""
    match = _DATA_URL.match(data)
    media, payload = ((match[1] or "").lower(), data[match.end():]) if match else ("", data)
    parameters = (match[2] or "").split(";") if match else []
    key = next((unquote(given[len(_KEY):]) for given in parameters if given.startswith(_KEY)), None)
    is_base64 = any("base64" in given for given in parameters if not given.startswith(_KEY)) or not match
    try:
        raw = base64.b64decode(payload, validate=False) if is_base64 else payload.encode("utf-8")
    except (binascii.Error, ValueError) as exc:
        raise ApiRequestError(400, "an attached file's data is not valid base64") from exc
    return media, key, raw


def _file_table(part: dict) -> tuple[str, str, str | None]:
    """(name, CSV text, the key column of a changed-rows file or None) of a ``file`` part, or ApiRequestError(415) for a
    file that is not a CSV or TSV table."""
    held = part.get("file") if isinstance(part.get("file"), dict) else part
    name = str(held.get("filename") or "table")
    if held.get("file_id") or held.get("file_url") or held.get("url"):
        raise ApiRequestError(415, "send the file's contents in file_data; files by id or URL are not read. " + ATTACH_AS_CSV,
                              code="unsupported_attachment")
    data = held.get("file_data")
    if not isinstance(data, str) or not data:
        raise ApiRequestError(400, "an attached file has no file_data")
    media, key, raw = _decoded(data)
    suffix = os.path.splitext(name.lower())[1]
    refused_type = ("spreadsheetml" in media or media.startswith("image/") or media == "application/pdf"
                    or (media == "application/vnd.ms-excel" and suffix != ".csv"))      # a CSV is often labelled so
    if suffix in REFUSED_SUFFIXES or refused_type:
        raise ApiRequestError(415, f"{name} is not a CSV or TSV table. " + ATTACH_AS_CSV, code="unsupported_attachment")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ApiRequestError(415, f"{name} is not UTF-8 text. " + ATTACH_AS_CSV, code="unsupported_attachment") from exc
    delimiter = TABLE_SUFFIXES.get(suffix, TABLE_TYPES.get(media))
    table = _delimited(text, delimiter)
    if table is None:
        raise ApiRequestError(415, f"{name} holds no table of two rows and two columns or more. " + ATTACH_AS_CSV,
                              code="unsupported_attachment")
    return _stem(name), table[1], key


def _stem(name: str) -> str:
    stem = os.path.splitext(os.path.basename(name.strip()))[0].strip()
    return stem or "table"


def _text_tables(text: str) -> tuple[str, list[tuple[str, str, str | None]]]:
    """(the text without its tables, [(name, CSV, None)]) of a text part: the whole part when it is an inlined file
    (``File: "name"`` then its rows), else each fenced block of delimited rows. Each is a whole table."""
    header = _FILE_HEADER.match(text)
    if header:
        table = _delimited(text[header.end():], TABLE_SUFFIXES.get(os.path.splitext(header[1].lower())[1]))
        if table is not None:
            return "", [(_stem(header[1]), table[1], None)]
    found, kept, at = [], [], 0
    for match in _FENCE.finditer(text):
        table = _delimited(match[1], None)
        if table is None:
            continue
        kept.append(text[at:match.start()])
        at = match.end()
        found.append(("", table[1], None))
    kept.append(text[at:])
    return ("".join(kept).strip() if found else text), found


def _content(message: dict) -> tuple[str, list[tuple[str, str, str | None]]]:
    """(text, tables) of one message's content: a string or a list of parts. An answer's text holds no table."""
    read = (lambda text: (text, [])) if message.get("role") == "assistant" else _text_tables
    content = message.get("content")
    if content is None:
        return "", []
    if isinstance(content, str):
        return read(content)
    if not isinstance(content, list):
        raise ApiRequestError(400, "a message's content must be a string or a list of parts")
    texts, tables = [], []
    for part in content:
        if not isinstance(part, dict):
            raise ApiRequestError(400, "a content part must be an object")
        kind = part.get("type")
        if kind in ("text", "input_text"):
            text, found = read(str(part.get("text") or ""))
            if text:
                texts.append(text)
            tables.extend(found)
        elif kind in _FILE_PARTS:
            tables.append(_file_table(part))
        elif kind in ("image_url", "input_image", "input_audio", "audio", "video_url"):
            raise ApiRequestError(415, "images, audio and video are not read. " + ATTACH_AS_CSV, code="unsupported_attachment")
        else:
            raise ApiRequestError(400, f"unknown content part type: {kind}")
    return "\n\n".join(texts), tables


def _attaches(message: dict) -> bool:
    """Whether a message carries a file part."""
    content = message.get("content")
    return isinstance(content, list) and any(part.get("type") in _FILE_PARTS for part in content)


def _named(tables: list[tuple[str, str, str | None]]) -> list[dict]:
    """The files as the engine takes them, [{name, data}], one of changed rows with its "key". A later whole file of one
    name replaces every earlier file of it (an updated upload), and files of changed rows follow it in their order. The
    unnamed tables (fenced blocks) are named table, table_2, ... in the order their contents first appear, the same
    contents resent being the same table."""
    by_name: dict[str, list[dict]] = {}
    unnamed: list[str] = []
    for name, data, key in tables:
        if key is not None:
            by_name.setdefault(name, []).append({"name": name, "data": data, "key": key})
        elif name:
            by_name[name] = [{"name": name, "data": data}]
        elif data not in unnamed:
            unnamed.append(data)
    for at, data in enumerate(unnamed):
        name = "table" if at == 0 else f"table_{at + 1}"
        while name in by_name:
            name += "_"
        by_name[name] = [{"name": name, "data": data}]
    return [file for files in by_name.values() for file in files]


def parse_request(body: Any, headers: Any = None) -> ChatCall:
    """The chat completions request ``body`` (with its ``headers``, for x-session-id) read as the turn's inputs."""
    if not isinstance(body, dict):
        raise ApiRequestError(400, "the request must be a JSON object")
    model = body.get("model")
    if model not in (MODEL_ID, MODEL_ID.split("/", 1)[1]):
        raise ApiRequestError(404, f"model {model!r} is not served here; the model is {MODEL_ID}", code="model_not_found")
    if body.get("n") not in (None, 1):
        raise ApiRequestError(400, "n must be 1")
    if body.get("tools"):
        raise ApiRequestError(400, "tools are not supported")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ApiRequestError(400, "messages must be a non-empty list")
    read: list[tuple[str, str, list[tuple[str, str, str | None]]]] = []
    for message in messages:
        if not isinstance(message, dict) or not isinstance(message.get("role"), str):
            raise ApiRequestError(400, "each message must be an object with a role")
        text, tables = _content(message)
        read.append((message["role"], text, tables))
    role, question, _ = read[-1]
    if role != "user" or not (question.strip() or _attaches(messages[-1])):
        raise ApiRequestError(400, "the last message must be the user's question")
    all_tables = [table for _, _, tables in read for table in tables]
    session = body.get("session_id") or (headers.get("x-session-id") if headers is not None else None)
    if not all_tables and not session:
        raise ApiRequestError(400, "no table is attached: a request carries the tables its question reads, or names the "
                              "session_id of a chat that holds them. " + ATTACH_AS_CSV, code="table_required")
    history = [{"role": said, "content": text} for said, text, _ in read[:-1] if said in ("user", "assistant") and text]
    first = next(((text, tables) for said, text, tables in read if said == "user"), ("", []))
    if session:
        key = "session:" + str(session)[:400]
    else:
        digest = hashlib.sha256(json.dumps({"user": str(body.get("user") or ""), "first": first[0],
                                            "tables": [[name, hashlib.sha256(data.encode("utf-8")).hexdigest()]
                                                       for name, data, _ in first[1]]},
                                           ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        key = "chat:" + digest
    prompt_chars = sum(len(text) for _, text, _ in read) + sum(len(data) for _, data, _ in all_tables)
    stream = body.get("stream", False)
    if not isinstance(stream, bool):
        raise ApiRequestError(400, "stream must be true or false")
    return ChatCall(question.strip(), _named(all_tables), history, key, stream, prompt_chars)


# ------------------------------------------------------------------------------------------------- writing a reply
def tokens(chars: int) -> int:
    return max(1, math.ceil(chars / CHARS_PER_TOKEN)) if chars else 0


def usage(prompt_chars: int, completion: str) -> dict:
    prompt, done = tokens(prompt_chars), tokens(len(completion))
    return {"prompt_tokens": prompt, "completion_tokens": done, "total_tokens": prompt + done}


def terminal_result(turn: dict) -> dict | None:
    """The engine's answer a chat turn ended on (its last engine call), or None for a turn that asked none."""
    traces = turn.get("traces") or []
    engine = traces[-1].get("engine") if traces and isinstance(traces[-1], dict) else None
    return engine if isinstance(engine, dict) else None


def unavailable(turn: dict) -> ApiRequestError | None:
    """The error of a chat turn whose reply is the web chat's words for an engine that was busy or failed, or None. The
    reply says it, not the turn's last engine call: beside an answer, a refused look at the sheets is no failure."""
    if turn["reply"] not in (BUSY_REPLY, UNAVAILABLE_REPLY):
        return None
    return ApiRequestError(503, turn["reply"], "rate_limit_error", "busy", (terminal_result(turn) or {}).get("retry_after"))


def whole_query(result: dict) -> str:
    """The one SQL query that computed an answer from the request's rows. A decided answer runs as views, each reading
    the one before (the web chat's reasoning steps), and its `sql` is only the last of them: the query is that view
    with every view it reads, in their order, as one WITH query. A retried answer is one written query, its `sql`."""
    views = [view for view in result.get("views") or () if isinstance(view, dict) and str(view.get("sql") or "").strip()]
    output = next((view for view in views if view.get("is_output")), None)
    if output is None:
        sql = result.get("sql")
        return sql.strip() if isinstance(sql, str) else ""
    by_name = {view.get("name"): view for view in views}
    needed, reading = set(), [output]
    while reading:
        for name in reading.pop().get("inputs") or ():
            if name in by_name and name not in needed:
                needed.add(name)
                reading.append(by_name[name])
    steps = [view for view in views if view.get("name") in needed]
    final = str(output["sql"]).strip()
    if not steps:
        return final
    defined = ",\n".join('"' + str(view["name"]).replace('"', '""') + f'" AS (\n  {str(view["sql"]).strip()}\n)'
                         for view in steps)
    return f"WITH {defined}\n{final}"


def marked(reply: str, result: dict | None) -> str:
    """The reply with its mark and the mark's reason, as words (the web chat's icon and what it opens on), then the SQL
    query that computed the answer from the request's rows (whole_query), which a chat client can show."""
    result = result or {}
    check = result.get("check")
    text = reply
    if isinstance(check, dict) and check.get("level") in LEVELS:
        reason = str(check.get("reason") or "").strip()
        text += f"\n\n{LEVELS[check['level']]}." + (f" {reason}" if reason else "")
    sql = whole_query(result)
    if sql:
        text += f"\n\n```sql\n{sql}\n```"
    return text


def completion_id() -> str:
    return "chatcmpl-" + uuid.uuid4().hex


def completion(answer_id: str, content: str, use: dict, tables: list[dict], created: int | None = None) -> dict:
    """A reply that is one body: the answer, its usage and the ``tables`` the chat holds, [{name, rows}]."""
    return {"id": answer_id, "object": "chat.completion", "created": created or int(time.time()), "model": MODEL_ID,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": use, "tables": tables}


def chunk(answer_id: str, created: int, delta: dict, finish_reason: str | None = None, use: dict | None = None,
          tables: list[dict] | None = None) -> bytes:
    """One server-sent event of a streamed reply; the last carries the finish reason, the usage and the ``tables`` the
    chat holds."""
    body = {"id": answer_id, "object": "chat.completion.chunk", "created": created, "model": MODEL_ID,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}
    if use is not None:
        body["usage"] = use
    if tables is not None:
        body["tables"] = tables
    return b"data: " + json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n\n"


DONE = b"data: [DONE]\n\n"


def error_body(status: int, message: str, kind: str = "invalid_request_error", code: str | None = None) -> dict:
    return {"error": {"message": message, "type": kind, "code": code or str(status)}}


def models_feed(created: int = 1764547200) -> dict:
    """GET /v1/models: the one model this endpoint serves, with its prices from the deployment (USD, as decimal
    strings: OPENAI_PRICE_PROMPT and OPENAI_PRICE_COMPLETION per token, OPENAI_PRICE_REQUEST per request). Until a
    price is set it is listed not ready, so a router keeps it hidden."""
    prices = {name: os.environ.get(variable, "").strip() for name, variable in
              (("prompt", "OPENAI_PRICE_PROMPT"), ("completion", "OPENAI_PRICE_COMPLETION"), ("request", "OPENAI_PRICE_REQUEST"))}
    priced = any(_positive(value) for value in prices.values())

    def priced_as(entry: dict, kind: str, unit: str) -> dict:
        """The entry with its price, or as it is where the deployment sets none (a SKU not billed is left out)."""
        return {**entry, "pricing": [{"type": kind, "unit": unit, "cost_usd": prices[kind]}]} if _positive(prices[kind]) else entry

    context = 2_000_000
    model = {
        "schema_version": "2.4",
        "id": MODEL_ID,
        "name": "Prereasoner: Data",
        "created": created,
        "description": ("Interpretable AI for regulated businesses. Attach a CSV and ask in plain English: each answer "
                        "comes with the SQL query that computed it from your rows."),
        "input_modalities": [
            priced_as({"type": "text", "supported_inputs": {"max_context_length": {"value": context, "unit": "token"},
                                                            "max_prompt_length": {"value": context, "unit": "token"}}},
                      "prompt", "token"),
            {"type": "file"},
        ],
        "output_modalities": [
            priced_as({"type": "text", "max_length": {"value": MAX_OUTPUT_TOKENS, "unit": "token"}, "streaming": True,
                       "supported_parameters": {"max_tokens": {"type": "integer", "min": 1, "max": MAX_OUTPUT_TOKENS}}},
                      "completion", "token"),
        ],
        "datacenters": [{"country_code": "US", "region": "us-central1"}],
        "is_ready": priced,
    }
    return {"data": [priced_as(model, "request", "request")]}


def _positive(value: str) -> bool:
    try:
        return float(value) > 0
    except ValueError:
        return False
