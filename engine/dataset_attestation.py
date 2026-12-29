"""Authenticated transport for orchestrator-emitted dataset-semantics operations.

The browser-facing engine accepts ordinary data questions directly, but only the orchestrator is
allowed to mint conversation claims. Both services share one deployment secret and sign the exact
operation list together with the verified Firebase UID. Both derive that UID from the same ID token;
the storage principal would not do, because only the engine can resolve it (engine.auth). The stored
operation keeps only the server-generated ``attested`` marker; the transport signature never enters
conversation state or the model context.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import os

HEADER = "X-Prereasoner-Dataset-Attestation"
_VERSION = "v1"


def shared_key() -> bytes | None:
    """The secret the engine and the chat service share, for these signatures and the page tokens (engine/page_token.py)."""
    value = os.environ.get("DATASET_ATTESTATION_KEY", "")
    if value:
        return value.encode("utf-8")
    if os.environ.get("APP_ENV", "production").strip().lower() in {"development", "test"}:
        return b"prereasoner-local-dataset-attestation"
    return None


def _payload(principal: str, ops) -> bytes:
    return json.dumps(
        {"principal": str(principal), "ops": ops},
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")


def configured() -> bool:
    """Whether this runtime can sign or verify claims under its environment policy."""
    return shared_key() is not None


def sign(principal: str | None, ops) -> str | None:
    """Return a versioned signature, or ``None`` when signing is unavailable."""
    key = shared_key()
    if key is None or not principal or not isinstance(ops, list) or not ops:
        return None
    digest = hmac.new(key, _payload(principal, ops), hashlib.sha256).hexdigest()
    return f"{_VERSION}={digest}"


def verify(principal: str | None, ops, signature: str | None) -> bool:
    """Verify the exact principal/operation payload with constant-time comparison."""
    expected = sign(principal, ops)
    return bool(expected and signature and hmac.compare_digest(expected, str(signature)))


def verify_quotes(raw_ops, user_message, history=None):
    """Return normalized ops and whether every quote is present in the current user message.

    The engine remains the authority for grammar and table binding. This boundary owns provenance:
    a model must not be able to manufacture a quote that the UI later presents as "you said".
    Historical messages are deliberately excluded — the unused ``history`` parameter documents that
    contract (an old statement cannot authenticate a newly emitted operation). Invalid quotes are
    sent without an attestation so the engine returns a deterministic clarify instead of silently
    accepting or dropping the correction.
    """
    if not isinstance(raw_ops, list):
        return raw_ops, False
    user_text = str(user_message or "")
    verified = bool(raw_ops)
    out = []
    for raw in raw_ops:
        op = dict(raw) if isinstance(raw, dict) else raw
        if not isinstance(op, dict):
            verified = False
            out.append(op)
            continue
        basis = op.get("basis")
        if not isinstance(basis, dict):
            verified = False
            out.append(op)
            continue
        quoted = str(basis.get("text", "")).strip()
        if (basis.get("source") != "conversation" or not quoted
                or quoted.casefold() not in user_text.casefold()):
            verified = False
        op["basis"] = {"source": "conversation", "text": quoted}
        out.append(op)
    return out, verified


def uploaded_columns(tables) -> dict[str, tuple[str, ...]]:
    """Each uploaded sheet's header: its ``columns``, else the first CSV row of its ``data``."""
    schemas: dict[str, tuple[str, ...]] = {}
    for table in tables if isinstance(tables, list) else []:
        if not isinstance(table, dict) or not isinstance(table.get("name"), str):
            continue
        header = table.get("columns")
        if not isinstance(header, (list, tuple)):
            try:
                header = next(csv.reader(io.StringIO(str(table.get("data") or ""))))
            except (StopIteration, csv.Error):
                header = []
        schemas[table["name"]] = tuple(str(column) for column in header)
    return schemas


def bind_unambiguous_columns(raw_ops, tables):
    """Repair only the model's unambiguous transcription errors in a table/column pair.

    The model does not receive uploaded CSV contents, so a statement such as
    ``budget is in EUR`` can occasionally put ``budget`` in both the table and column
    fields, or capitalize it (``Budget``). If that column occurs in exactly one uploaded
    table, bind the operation to that table and to the header's own spelling before
    signing it; a case-only difference counts when exactly one header column matches.
    Ambiguous or otherwise invalid operations remain unchanged and are rejected by the
    engine's existing validator.
    """
    if not isinstance(raw_ops, list) or not isinstance(tables, list):
        return raw_ops
    schemas = uploaded_columns(tables)

    def spelled(columns, name):
        """The header's own spelling of ``name``: exact, else its one case-insensitive match."""
        if not isinstance(name, str):
            return None
        if name in columns:
            return name
        folded = [column for column in columns if column.casefold() == name.casefold()]
        return folded[0] if len(folded) == 1 else None

    bound = []
    for raw in raw_ops:
        if not isinstance(raw, dict):
            bound.append(raw)
            continue
        op = dict(raw)
        table_name, column = op.get("table"), op.get("column")
        if table_name in schemas:
            # "responses"/"Budget": the table is right, only the column's case is not.
            header_column = spelled(schemas[table_name], column)
            if header_column is not None:
                op["column"] = header_column
        elif isinstance(table_name, str):
            # "Budget"/"Budget": the column was also written as the table.
            candidates = [
                (name, spelled(columns, column)) for name, columns in schemas.items()
                if spelled(columns, table_name) is not None and spelled(columns, column) is not None
            ]
            if len(candidates) == 1:
                op["table"], op["column"] = candidates[0]
        bound.append(op)
    return bound
