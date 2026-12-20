"""Small, dependency-free request guards shared by the HTTP entry points.

These guards are deliberately process-local.  Cloud Run can run several instances, so
they are a last-mile protection against one instance being exhausted, not an accounting
or billing control.  Global quotas belong at the edge or in an authenticated gateway.
"""
from __future__ import annotations

import gzip
import json
import zlib
import re
import threading
import time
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


def workbook_body(payload: dict) -> tuple[bytes, dict]:
    """The exact UTF-8 envelope for a workbook sync. Compress only when plain JSON cannot fit."""
    from engine.request_validation import MAX_REQUEST_BYTES, MAX_WORKBOOK_BYTES

    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(raw) <= MAX_REQUEST_BYTES:
        return raw, {}
    if len(raw) > MAX_WORKBOOK_BYTES:
        raise JSONBodyError("expanded workbook too large", 413)
    packed = gzip.compress(raw, compresslevel=6, mtime=0)
    if len(packed) > MAX_REQUEST_BYTES:
        raise JSONBodyError("compressed workbook too large", 413)
    return packed, {"Content-Encoding": "gzip"}


def workbook_encoding(headers, *, sync: bool) -> str:
    """Reject unsupported or stacked encodings before reading a body or forwarding bytes."""
    values = headers.get_all("Content-Encoding", []) if hasattr(headers, "get_all") else [
        headers.get("Content-Encoding", "")]
    encoding = ",".join(values).strip().lower()
    if encoding in ("", "identity"):
        return ""
    if sync and encoding == "gzip":
        return encoding
    raise JSONBodyError("unsupported content encoding", 415)


def read_json_object(stream, content_length: str | None, max_bytes: int, *,
                     gzip_limit: int | None = None) -> dict:
    """Read one bounded JSON object, rejecting malformed JSON and top-level arrays."""
    length = parse_content_length(content_length, max_bytes)
    if gzip_limit is not None and (not length or gzip_limit <= 0):
        raise JSONBodyError("missing compressed workbook")
    if gzip_limit is None:
        raw = stream.read(length) if length else b"{}"
        if length and len(raw) != length:
            raise JSONBodyError("incomplete request body")
    else:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = bytearray()
        remaining = length
        while remaining:
            chunk = stream.read(min(remaining, 64 * 1024))
            if not chunk:
                raise JSONBodyError("incomplete request body")
            remaining -= len(chunk)
            try:
                raw.extend(decoder.decompress(chunk, gzip_limit - len(raw) + 1))
            except zlib.error as exc:
                raise JSONBodyError("invalid gzip workbook") from exc
            if len(raw) > gzip_limit or decoder.unconsumed_tail:
                raise JSONBodyError("expanded workbook too large", 413)
            if decoder.unused_data or (decoder.eof and remaining):
                raise JSONBodyError("expected one complete gzip workbook")
        if not decoder.eof:
            raise JSONBodyError("expected one complete gzip workbook")
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise JSONBodyError("invalid JSON payload") from exc
    if not isinstance(value, dict):
        raise JSONBodyError("request must be a JSON object")
    return value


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
