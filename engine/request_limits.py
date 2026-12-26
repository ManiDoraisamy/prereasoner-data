"""Small, dependency-free request guards shared by the HTTP entry points.

These guards are deliberately process-local.  Cloud Run can run several instances, so
they are a last-mile protection against one instance being exhausted, not an accounting
or billing control.  Global quotas belong at the edge or in an authenticated gateway.
"""
from __future__ import annotations

import json
import re
import threading
import time
import zlib
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Callable


class JSONBodyError(ValueError):
    """A client-correctable request-body failure with its HTTP status."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def parse_content_length(value: str | None, max_bytes: int) -> int:
    """Validate a request Content-Length before any blocking body read."""
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 0:
        raise ValueError("max_bytes must be a non-negative integer")
    if value in (None, ""):
        return 0
    try:
        length = int(value)
    except (TypeError, ValueError) as exc:
        raise JSONBodyError("invalid Content-Length") from exc
    if length < 0:
        raise JSONBodyError("invalid Content-Length")
    if length > max_bytes:
        raise JSONBodyError("payload too large", 413)
    return length


def body_encoding(headers, *, gzip: bool = False) -> str:
    """The body's Content-Encoding, read before the body: "" for none (or identity), "gzip" where the route takes it
    (``gzip``: a sheets upload, POST /api/conversation/sync, alone), and a 415 for any other, two stacked included."""
    if hasattr(headers, "get_all"):                    # http.server's headers: each Content-Encoding line it was sent
        values = headers.get_all("Content-Encoding") or []
    else:
        values = [headers.get("Content-Encoding") or headers.get("content-encoding") or ""]
    encoding = ",".join(value.strip() for value in values).lower()
    if encoding in ("", "identity"):
        return ""
    if gzip and encoding == "gzip":
        return "gzip"
    raise JSONBodyError("unsupported content encoding", 415)


_READ_BYTES = 64 * 1024                                # read at a time of a body taken in pieces


def _gunzipped(stream, length: int, expanded_bytes: int) -> bytes:
    """One gzip member of ``length`` bytes read from ``stream`` in pieces and expanded no further than
    ``expanded_bytes``: a body that expands past them is refused (413) as soon as it does, so a small compressed body
    never makes a large one in memory; a truncated, corrupt or trailing body is refused (400)."""
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = bytearray()
    remaining = length
    while remaining:
        piece = stream.read(min(remaining, _READ_BYTES))
        if not piece:
            raise JSONBodyError("incomplete request body")
        remaining -= len(piece)
        while piece:
            try:
                out += decoder.decompress(piece, expanded_bytes - len(out) + 1)
            except zlib.error as exc:
                raise JSONBodyError("invalid gzip body") from exc
            if len(out) > expanded_bytes:
                raise JSONBodyError("payload too large", 413)
            if decoder.unused_data:
                raise JSONBodyError("one gzip member expected")
            piece = decoder.unconsumed_tail
    if not decoder.eof:
        raise JSONBodyError("incomplete gzip body")
    return bytes(out)


MAX_JSON_DEPTH = 100           # objects and lists inside one another; none of 426 saved chats nests past 8 (2026-12-26)
_JSON_NESTS = frozenset((dict, list))


def _nested_past(value, depth: int) -> bool:
    """Whether ``value``, as the JSON reader built it, holds objects and lists nested deeper than ``depth``, itself the
    first. Every cell of a saved chat's or a reference's rows is looked at, so by its type alone."""
    level = [value]
    for _ in range(depth):
        level = [inner for outer in level for inner in (outer.values() if type(outer) is dict else outer)
                 if type(inner) in _JSON_NESTS]
        if not level:
            return False
    return True


_HALF = re.compile(r"\\u[dD][89a-fA-F]")                 # the escape of half a surrogate pair, its other half beside it or not


def _half_a_character(text: str, value) -> bool:
    """Whether a text of ``value``, the JSON ``text`` as read, holds half of a surrogate pair without its other half (an
    emoji cut in two). Only an escape writes one, so a text with none is not looked at again."""
    if not _HALF.search(text):
        return False
    try:
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def read_json_object(stream, content_length: str | None, max_bytes: int, *, encoding: str = "",
                     expanded_bytes: int | None = None) -> dict:
    """Read one bounded JSON object, rejecting malformed JSON and top-level arrays. ``max_bytes`` bounds the body as it
    travels; a gzip body (``encoding``, body_encoding) is expanded no further than ``expanded_bytes``. A body nested past
    MAX_JSON_DEPTH is refused here: past Python's stack it raised in the reader, or in the handler that wrote it again.
    So is one that holds half of a character: UTF-8 has no form for it, so no model, no store and no other service can be
    sent it, and a question, an earlier message or a file's name that held one answered 500 (2026-12-26)."""
    length = parse_content_length(content_length, max_bytes)
    if encoding == "gzip":
        if not length or expanded_bytes is None:
            raise JSONBodyError("missing gzip body")
        raw = _gunzipped(stream, length, expanded_bytes)
    else:
        raw = stream.read(length) if length else b"{}"
    try:
        text = raw.decode(json.detect_encoding(raw))
        value = json.loads(text)
    except (ValueError, RecursionError) as exc:        # no JSON, no text, a number of more digits than Python reads
        raise JSONBodyError("invalid JSON payload") from exc
    if not isinstance(value, dict):
        raise JSONBodyError("request must be a JSON object")
    if _nested_past(value, MAX_JSON_DEPTH):
        raise JSONBodyError("request is nested too deeply")
    if _half_a_character(text, value):
        raise JSONBodyError("the text sent holds half of a character, such as an emoji cut in two")
    return value


_DISCARD_BYTES = 32 * 1024 * 1024                      # of one refused body: all Cloud Run passes on of an HTTP/1 request


class RequestBody:
    """A request's body as its handler reads it, no further than the Content-Length it names.

    A refusal made before the body was read (a sign-in run out, an encoding or a size not taken, no such route) reads
    the rest first (``discard``, in both services' ``_send``): closed with bytes unread, a connection is reset and the
    refusal on it is lost. An 8 MB sheet uploaded on a sign-in that had run out was answered an empty 502 or 503 in
    place of "sign in required", and an API request of 12 KB with a mistyped key an empty 502 (2026-12-24)."""

    def __init__(self, stream, content_length: str | None):
        self._stream = stream
        try:
            self.unread = max(0, int(content_length or 0))
        except ValueError:
            self.unread = 0                            # refused by parse_content_length; how long it is cannot be told

    def read(self, size: int) -> bytes:
        data = self._stream.read(min(size, self.unread))
        self.unread -= len(data)
        return data

    def discard(self) -> None:
        """Read what is left of the body and keep none of it."""
        budget = _DISCARD_BYTES
        try:
            while self.unread and budget > 0 and (piece := self.read(_READ_BYTES)):
                budget -= len(piece)
        except OSError:
            pass                                       # the caller has gone: the answer's own write says so


class SlidingWindowLimiter:
    """Bounded in-memory request limiter keyed by a verified principal or client address."""

    def __init__(self, limit: int, window_seconds: float, max_keys: int = 4096):
        self.limit = int(limit)
        self.window_seconds = float(window_seconds)
        self.max_keys = int(max_keys)
        self._events = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> tuple[bool, int]:
        now = time.monotonic() if now is None else float(now)
        key = key or "anonymous"
        with self._lock:
            if key not in self._events and len(self._events) >= self.max_keys:
                cutoff = now - self.window_seconds
                for candidate in list(self._events):
                    events = self._events[candidate]
                    while events and events[0] <= cutoff:
                        events.popleft()
                    if not events:
                        del self._events[candidate]
                if len(self._events) >= self.max_keys:
                    del self._events[next(iter(self._events))]
            events = self._events[key]
            cutoff = now - self.window_seconds
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= self.limit:
                retry = max(1, int(events[0] + self.window_seconds - now + 0.999))
                return False, retry
            events.append(now)
            return True, 0


@dataclass
class RequestLease:
    """Idempotent release handle returned by a request gate."""

    release_callback: Callable[[], None]
    _released: bool = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            self.release_callback()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.release()


class RequestGate:
    """One reusable process-local rate and concurrency boundary."""

    def __init__(self, *, requests: int, window_seconds: float, in_flight: int, max_keys: int = 4096):
        self.limiter = SlidingWindowLimiter(requests, window_seconds, max_keys=max_keys)
        self.semaphore = threading.BoundedSemaphore(in_flight)

    def acquire(self, key: str) -> tuple[RequestLease | None, int, str | None]:
        allowed, retry_after = self.limiter.allow(key)
        if not allowed:
            return None, retry_after, "rate"
        if not self.semaphore.acquire(blocking=False):
            return None, 1, "concurrency"
        return RequestLease(self.semaphore.release), 0, None


def allowed_origin(origin: str | None, configured: str) -> str | None:
    """Return the allowed origin; never turn an allowlist into ``*``. An entry's one ``*`` stands for part of a single
    host label: Google serves the Sheets sidebar from https://n-<hash>-script.googleusercontent.com, a new host for
    each script version. Every call still carries the user's bearer token; no origin holds an ambient credential."""
    if not origin:
        return None
    for item in configured.split(","):
        item = item.strip()
        if item == origin:
            return origin
        if item.count("*") == 1:
            before, after = item.split("*")
            middle = origin[len(before):len(origin) - len(after)]
            if (len(origin) > len(before) + len(after) and origin.startswith(before) and origin.endswith(after)
                    and re.fullmatch(r"[a-z0-9-]+", middle)):
                return origin
    return None


# The request headers a client sets on a call from another origin: Content-Type and Authorization on every call, and
# Content-Encoding on a sheets upload, which the Sheets sidebar posts gzip-compressed from Google's script origin
# (upload-limits.js syncBody, body_encoding). A preflight that leaves one out makes the browser send nothing: the
# sidebar's every upload failed so from 2026-12-20, when its uploads began to travel compressed, to 2026-12-24.
CORS_ALLOW_HEADERS = "Content-Type, Authorization, Content-Encoding"


def cors_headers(origin: str | None, configured: str) -> list[tuple[str, str]]:
    """The cross-origin headers of each response, a preflight's included, for a request from ``origin``: the origin
    where it is allowed (allowed_origin), the methods, and every request header a client sets (CORS_ALLOW_HEADERS).
    The engine and the chat service both send these (their ``H._cors``)."""
    allowed = allowed_origin(origin, configured)
    return ([("Access-Control-Allow-Origin", allowed), ("Vary", "Origin")] if allowed else []) + [
        ("Access-Control-Allow-Methods", "POST, GET, OPTIONS"), ("Access-Control-Allow-Headers", CORS_ALLOW_HEADERS)]
